"""TDD & PG18 E2E tests for GH #402 / VI-210 (P0-2 Match Engine, Opta Clock & SQL/API).

Failure modes documented first in docs/FAILURE_MODES_GH402_MATCH_ENGINE.md (ME-1..ME-7).
Zero pyarrow imports so this module executes on any Python CI shard.
"""

from datetime import date, datetime, timedelta, timezone
from math import exp, log
import os
from pathlib import Path
import random
import sys
import unittest
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from prerequisites import required  # noqa: E402
from template_base import fresh  # noqa: E402
from vega import calculator, forecast, inplay, models, probable, rounds, xg  # noqa: E402

try:
    import psycopg
except ImportError:
    psycopg = None

DSN = os.environ.get("VEGA_V2_MODELS_TEST_DSN") or os.environ.get("VEGA_V2_TEST_DSN")
MODEL_ASYM = {"home": (0.26, 0.93), "away": (0.02, 0.87), "rho": -0.05, "matches": 5000}


class TestME1NeutralAndDixonColes(unittest.TestCase):
    def test_me1a_neutral_rates_and_forecast_are_strictly_symmetric(self):
        lh, la = forecast.rates(MODEL_ASYM, 1700, 1700, neutral=True)
        self.assertAlmostEqual(lh, la, places=12)
        expected_base = 0.5 * (MODEL_ASYM["home"][0] + MODEL_ASYM["away"][0])
        self.assertAlmostEqual(lh, exp(expected_base), places=12)

        f_eq = forecast.forecast(MODEL_ASYM, 1700, 1700, neutral=True)
        self.assertAlmostEqual(f_eq["home"], f_eq["away"], places=12)

        r_ab = forecast.rates(MODEL_ASYM, 1820, 1640, neutral=True)
        r_ba = forecast.rates(MODEL_ASYM, 1640, 1820, neutral=True)
        self.assertAlmostEqual(r_ab[0], r_ba[1], places=12)
        self.assertAlmostEqual(r_ab[1], r_ba[0], places=12)

        # Non-neutral must still favor the home side unchanged.
        r_home = forecast.rates(MODEL_ASYM, 1700, 1700, neutral=False)
        self.assertGreater(r_home[0], r_home[1])

    def test_me1b_drawn_unplayed_final_is_played_on_neutral_ground(self):
        now = {1: 1700.0, 2: 1700.0}
        n = 4000
        wins_a = 0
        rng = random.Random(42)
        _, _, final = forecast._knockout_play(rng, MODEL_ASYM)
        unplayed_legs = [(1, 2, None, None, None, None)]
        for _ in range(n):
            if final(1, 2, unplayed_legs, now) == 1:
                wins_a += 1
        share_a = wins_a / n
        # Without neutral=True, team 1 would win ~58% instead of ~50%.
        self.assertAlmostEqual(share_a, 0.5, delta=0.035)

    def test_me1c_simulate_supports_neutral_fixtures_and_matches_scalar_replays(self):
        table = {1: (0, 0, 0, 0), 2: (0, 0, 0, 0)}
        strengths = {1: 1700.0, 2: 1700.0}
        projected = forecast.simulate(table, [(1, 2, True)], MODEL_ASYM, strengths, simulations=8000, spread=0.0, seed=7)
        self.assertAlmostEqual(projected[1]["points"], projected[2]["points"], delta=0.06)
        # Scalar _replays and vectorized _league_replays must agree identically on neutral fixtures.
        teams, games, base, reach, elo = forecast._league(table, [(1, 2, True)], strengths, 0.0)
        scalar_pts = [0.0, 0.0]
        for _, _, pts in forecast._replays(teams, games, base, reach, elo, MODEL_ASYM, 200, 13):
            scalar_pts[0] += pts[0]
            scalar_pts[1] += pts[1]
        vec = forecast.simulate(table, [(1, 2, True)], MODEL_ASYM, strengths, simulations=200, spread=0.0, seed=13)
        self.assertAlmostEqual(vec[1]["points"], scalar_pts[0] / 200, places=12)
        self.assertAlmostEqual(vec[2]["points"], scalar_pts[1] / 200, places=12)

    def test_me1d_dixon_coles_fit_normalizes_and_recovers_rho_with_extreme_mismatches(self):
        rng = random.Random(19)
        true_model = {"home": (0.25, 0.90), "away": (0.05, 0.90), "rho": -0.12, "matches": 5000}
        matches = []
        for k in range(5000):
            # Include extreme mismatches (lh > 4) where unchecked tau(0, 1) = 1 + lh * rho could turn negative.
            if k < 400:
                eh, ea = 2250.0, 1450.0
            else:
                eh, ea = rng.gauss(1600, 150), rng.gauss(1600, 150)
            lh, la = forecast.rates(true_model, eh, ea, False)
            hs, as_ = forecast.draw_score(rng.random(), rng.random(), lh, la, true_model["rho"])
            matches.append((eh, ea, False, hs, as_))
        fitted = forecast.fit(matches)
        self.assertIsNotNone(fitted)
        self.assertAlmostEqual(fitted["rho"], -0.12, delta=0.04)
        # Verify exact normalized log-likelihood matches score_grid (never ignores -log Z when tau clamps to 0).
        extreme = [(2600.0, 1400.0, False, 0, 0)] * 300 + [(1600.0, 1600.0, False, 1, 1)] * 250
        ll_neg = forecast._rho_log_likelihood(extreme, true_model, -0.20)
        ll_grid = 0.0
        for eh, ea, n, hs, as_ in extreme:
            lh, la = forecast.rates(true_model, eh, ea, n)
            grid = forecast.score_grid(lh, la, -0.20)
            p_plain = forecast.poisson(lh)[hs] * forecast.poisson(la)[as_]
            ll_grid += log(grid[hs][as_] / p_plain)
        self.assertAlmostEqual(ll_neg, ll_grid, places=5)


class TestME2InplayOptaClockAndSecondYellow(unittest.TestCase):
    def test_me2a_second_yellow_deduplication_and_period_clock_normalization(self):
        # Opta first-half stoppage: (47, 0, 'first_half') -> (45, 2) -> band 2 (Q3), NOT Q4.
        m1, a1 = inplay.normalize_clock(47, 0, "first_half")
        self.assertEqual((m1, a1), (45, 2))
        self.assertEqual(inplay.band(m1, a1), 2)

        # Opta second-half stoppage: (94, 0, 'second_half') -> (90, 4) -> band 6, remaining decays properly.
        m2, a2 = inplay.normalize_clock(94, 0, "second_half")
        self.assertEqual((m2, a2), (90, 4))
        self.assertEqual(inplay.band(m2, a2), 6)
        profile = [0.13, 0.14, 0.18, 0.16, 0.16, 0.16, 0.07]
        self.assertAlmostEqual(inplay.remaining(profile, m2, a2), 0.035, places=6)

        # Opta-only second_yellow counts as 1 red; PitchAPI second_yellow + red_card for same player deduplicates to 1.
        opta_rows = [
            (20, 0, "goal", 7, 101, "first_half"),
            (47, 0, "goal", 9, 201, "first_half"),
            (65, 0, "second_yellow", 9, 202, "second_half"),
            (94, 0, "goal", 7, 102, "second_half"),
        ]
        ev_opta = inplay.match_events(opta_rows, 7, 2, 1)
        self.assertEqual(
            ev_opta,
            [(20, 0, "goal", "home"), (45, 2, "goal", "away"), (65, 0, "red", "away"), (90, 4, "goal", "home")],
        )

        pitchapi_dup = [
            (20, 0, "goal", 7, 101, "first_half"),
            (65, 0, "second_yellow", 9, 202, "second_half"),
            (65, 0, "red_card", 9, 202, "second_half"),
        ]
        ev_pa = inplay.match_events(pitchapi_dup, 7, 1, 0)
        self.assertEqual(sum(1 for e in ev_pa if e[2] == "red"), 1)

    def test_me2c_inplay_sql_filters_penalties_et_and_orders_matches(self):
        self.assertIn("home_score_90", inplay.MATCHES)
        self.assertIn("ORDER BY m.id", inplay.MATCHES)
        self.assertIn("second_yellow", inplay.EVENTS)
        self.assertIn("penalties", inplay.EVENTS)
        self.assertIn("extra_time", inplay.EVENTS)


class TestME3CalculatorPure(unittest.TestCase):
    def test_me3a_match_states_reconstructs_opta_goals_stoppage_and_extra_time(self):
        # Opta goals carry team_id & period (score_home/score_away are NULL in core.match_events).
        # 1H goal at 45+3 (48' first_half), 2H equalizer at 90+6 (96' second_half), ET winner at 112' (extra_time).
        goals = [
            (48, 0, 10, "first_half"),
            (96, 0, 20, "second_half"),
            (112, 0, 10, "extra_time"),
        ]
        states = calculator._match_states(10, 20, (2, 1), goals, extra_time=True)
        self.assertIsNotNone(states)
        s_home = states[10]
        self.assertEqual(s_home["outcome"], "win")
        self.assertEqual(s_home["first"], "for")
        # In an extra-time match, 1H stoppage clamps to 45' and 2H stoppage clamps to 90':
        # 0..45 level (45m), 45..90 leading (45m), 90..112 level (22m), 112..120 leading (8m) => 67m level, 53m leading, 120m total.
        self.assertAlmostEqual(s_home["spans"]["level"], 45.0 + 22.0, places=6)
        self.assertAlmostEqual(s_home["spans"]["lead"], 45.0 + 8.0, places=6)
        self.assertAlmostEqual(s_home["spans"]["behind"], 0.0, places=6)
        self.assertAlmostEqual(sum(s_home["spans"].values()), 120.0, places=6)

        # In regulation (no ET), a 90+6 stoppage winner is placed at real minute 96 (NOT 90.06), end = 97.
        reg_goals = [(48, 0, 10, "first_half"), (96, 0, 20, "second_half")]
        reg_states = calculator._match_states(10, 20, (1, 1), reg_goals, extra_time=False)
        self.assertAlmostEqual(reg_states[10]["spans"]["lead"], 51.0, places=6)  # 45..96
        self.assertAlmostEqual(sum(reg_states[10]["spans"].values()), 97.0, places=6)

    def test_me3b_standings_sql_includes_awarded(self):
        self.assertIn("'awarded'", calculator.STANDINGS_SQL)
        self.assertIn("'awarded'", calculator.STANDINGS_STALE_SQL)

    def test_me3d_metric_aggregates_guards_non_finite_reals(self):
        self.assertIn("NaN", calculator.PLAYER_SQL)
        self.assertIn("Infinity", calculator.PLAYER_SQL)


class TestME4ProbablePure(unittest.TestCase):
    def test_me4a_backup_gk_from_unused_bench_replaces_absent_starter_gk(self):
        roles = {
            1: "goalkeeper",
            20: "goalkeeper",
            **{p: "centre_back" for p in range(2, 6)},
            **{p: "central_midfielder" for p in range(7, 11)},
            12: "centre_forward",
            13: "centre_forward",
            14: "centre_forward",
        }
        xi = (1, 2, 3, 4, 5, 7, 8, 9, 10, 12, 13)
        spots = {
            1: (11, 0.1, 0.5),
            2: (32, 0.3, 0.88), 3: (34, 0.3, 0.63), 4: (36, 0.3, 0.38), 5: (38, 0.3, 0.13),
            7: (73, 0.6, 0.8), 8: (74, 0.6, 0.6), 9: (76, 0.6, 0.4), 10: (77, 0.6, 0.2),
            12: (104, 0.87, 0.65), 13: (106, 0.87, 0.35),
        }
        window = [
            probable.Entry(
                day=date(2026, 9, 6) + timedelta(days=7 * k),
                starters=xi,
                roles={p: roles[p] for p in xi},
                came=frozenset(xi),
                match_id=8000 + k,
                competition_id=30,
                opponent_id=3,
                formation="4-4-2",
                spots=spots,
                shirts={p: p for p in (*xi, 20, 14)},
                sheet=frozenset((*xi, 20, 14)),  # backup GK 20 is unused on bench every match
                ctype="L",
                opp_elo=1500.0,
            )
            for k in range(6)
        ]
        injury = {"kind": "injury", "label": "Hamstring", "start": date(2026, 11, 20), "end": None, "remaining": None}
        for method in ("probable-v1", "probable-v2", "probable-v3"):
            with self.subTest(method=method):
                t = probable.Target(9000, 2026, date(2026, 12, 1), 1, 2, "home", 30, "L", 1500.0, five=True)
                res = probable.predict(window, t, roles.get, {1: injury}, set(), method=method)
                starters = {p: pos for p, pos, *_ in res["starters"]}
                self.assertEqual(len(starters), 11, f"{method} dropped to 10 players despite unused backup GK on sheet")
                self.assertIn(20, starters)
                self.assertEqual(starters[20], 11)

    def test_me4b_same_day_injury_marks_player_absent_without_retrospective_leakage(self):
        day = date(2026, 11, 28)
        ep = [{"start": day, "end": None, "kind": "illness", "label": "Flu"}]
        # Has not played on match day -> absent on match day.
        self.assertIsNotNone(probable.injury_absence(ep, day - timedelta(days=4), day))
        # Already played on match day (retrospective) -> NOT leaked as pre-match absence.
        self.assertIsNone(probable.injury_absence(ep, day, day))


class TestME5XgAndME6RoundsPure(unittest.TestCase):
    def test_me5a_xg_shots_excludes_penalty_shootouts(self):
        self.assertIn("period IS DISTINCT FROM 'penalties'", xg._SHOTS)

    def test_me6a_round_state_counts_postponed_match_when_played_later(self):
        t0 = datetime(2026, 11, 6, 19, 0, tzinfo=timezone.utc)
        end = t0 + timedelta(days=1, hours=2)
        before = [("finished", t0), ("finished", t0 + timedelta(days=1)), ("not_started", t0 + timedelta(days=30))]
        st_before = rounds.round_state(before, end + timedelta(hours=6), end)
        self.assertEqual(st_before[:2], ("closed", 2))
        after = [("finished", t0), ("finished", t0 + timedelta(days=1)), ("finished", t0 + timedelta(days=30))]
        st_after = rounds.round_state(after, t0 + timedelta(days=31), t0 + timedelta(days=31))
        self.assertEqual(st_after[0], "closed")
        self.assertEqual(st_after[1], 3)  # > before[1] (2), so rounds.refresh triggers 'amended'


@required(DSN and psycopg, "requires a disposable local PostgreSQL test DB and psycopg")
class TestME7DatabaseAndViewsE2E(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        target = urlparse(DSN)
        if target.hostname not in ("localhost", "127.0.0.1", "::1"):
            raise RuntimeError("local test DB required")
        cls.db = fresh(DSN)
        cls.seed()

    @classmethod
    def tearDownClass(cls):
        cls.db.execute("DROP SCHEMA IF EXISTS api,ops,agg,core CASCADE")
        cls.db.close()

    @classmethod
    def seed(cls):
        x = cls.db.execute
        x("INSERT INTO core.countries(code, name_fr, flag_code) VALUES ('FRA', 'France', 'fr') ON CONFLICT DO NOTHING")
        x("INSERT INTO core.seasons(id, label) VALUES (2024, '2024/2025'), (2025, '2025/2026'), (2026, '2026/2027') ON CONFLICT DO NOTHING")
        x("SELECT core.ensure_season_partitions(2024::smallint)")
        x("SELECT core.ensure_season_partitions(2025::smallint)")
        x("INSERT INTO core.competitions(id, name, country_code, kind) VALUES (1, 'Ligue 1', 'FRA', 'league')")
        x("""INSERT INTO core.competition_seasons(id, competition_id, season_id, native_label, is_current)
             VALUES (10, 1, 2024, '2024/2025', false), (11, 1, 2025, '2025/2026', true)""")
        x("INSERT INTO core.teams(id, name, country_code, is_national) VALUES (1, 'Club A', 'FRA', false), (2, 'Club B', 'FRA', false)")
        x("INSERT INTO core.players(id, name, birth_date) VALUES (101, 'Keeper Sub', '2000-01-01'), (102, 'Outfield Sub', '2001-01-01'), (103, 'Starter Fwd', '1999-01-01')")
        x("INSERT INTO agg.power_runs(id, kind, season_id, method_version, status, started_at, finished_at) VALUES (1, 'players', 2026, 'test', 'published', now(), now())")
        x("INSERT INTO agg.league_levels(competition_id, entry_level, level, teams, links, linked, run_id) VALUES (1, 1600, 1600, 2, 1, true, 1)")

    def test_me7a_home_weight_v2_never_inverts_below_1400(self):
        # Below centre (1400): higher stakes (World Cup final 1.495) must NEVER produce lower importance than stakes 1.0.
        low_reg = self.db.execute("SELECT api.home_weight_v2(1.0, 1200, 1200, 1400, 100, NULL, NULL, 0)").fetchone()[0]
        low_fin = self.db.execute("SELECT api.home_weight_v2(1.495, 1200, 1200, 1400, 100, NULL, NULL, 0)").fetchone()[0]
        self.assertGreaterEqual(low_fin, low_reg)
        self.assertGreaterEqual(low_reg, 0.0)
        # Above centre (1850): exact formula preserved.
        high = self.db.execute("SELECT api.home_weight_v2(1.15 * 1.15, 1900, 1800, 1400, 100, NULL, NULL, 60)").fetchone()[0]
        self.assertAlmostEqual(round(high, 2), 6.52, places=2)

    def test_me7b_club_squad_does_not_leak_current_provider_snapshot_into_historical_season(self):
        x = self.db.execute
        x("""INSERT INTO core.matches(id, competition_season_id, season_id, source, status, home_team_id, away_team_id, home_score, away_score, match_date)
             VALUES (501, 10, 2024, 'pitchapi', 'finished', 1, 2, 2, 0, '2025-03-01'),
                    (502, 11, 2025, 'pitchapi', 'finished', 1, 2, 1, 1, '2025-10-01')
             ON CONFLICT DO NOTHING""")
        x("""INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played)
             VALUES (2024, 501, 1, 103, 90), (2025, 502, 1, 103, 90) ON CONFLICT DO NOTHING""")
        x("""INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id)
             VALUES ('team', 'transfermarkt', '12345', 1) ON CONFLICT DO NOTHING""")
        x("""INSERT INTO core.provider_clubs(provider, provider_key, name, read_on, squad_value_eur, top18_value_eur, average_age, squad_size)
             VALUES ('transfermarkt', '12345', 'Club A', '2026-02-01', 900000000, 800000000, 25.0, 25) ON CONFLICT DO NOTHING""")
        x("""INSERT INTO core.player_market_values(player_id, valued_at, value_eur, source, as_of)
             VALUES (103, '2025-05-01', 45000000, 'transfermarkt', '2025-05-02'),
                    (103, '2026-01-15', 80000000, 'transfermarkt', '2026-01-16') ON CONFLICT DO NOTHING""")

        # Current season (2025) uses provider_clubs snapshot.
        cur = x("SELECT squad_value_eur, read_on FROM api.club_squad(2025::smallint, 1)").fetchone()
        self.assertEqual(cur, (900000000, date(2026, 2, 1)))
        # Historical season (2024) must reconstruct as-of 2025-06-30 from player_market_values (45M), NOT leak 900M!
        hist = x("SELECT squad_value_eur, read_on FROM api.club_squad(2024::smallint, 1)").fetchone()
        self.assertIsNotNone(hist)
        self.assertEqual(hist[0], 45000000)
        self.assertEqual(hist[1], date(2025, 5, 1))

    def test_me2a_me7d_inplay_events_and_finished_guards_in_sql(self):
        x = self.db.execute
        x("""INSERT INTO core.matches(id, competition_season_id, season_id, source, status, home_team_id, away_team_id, home_score, away_score, match_date)
             VALUES (601, 11, 2025, 'opta', 'finished', 1, 2, 1, 0, '2025-11-01'),
                    (602, 11, 2025, 'pitchapi', 'postponed', 1, 2, 2, 1, '2025-11-02'),
                    (603, 11, 2025, 'pitchapi', 'awarded', 1, 2, 3, 0, '2025-11-03')
             ON CONFLICT DO NOTHING""")
        # Match 601: 1 goal (2nd half stoppage 94'), 1 shoot-out penalty goal (must be excluded),
        # 1 Opta second_yellow (player 103), plus a PitchAPI-style pair second_yellow + red_card (player 102 -> 1 dismissal).
        x("""INSERT INTO core.match_events(season_id, match_id, seq, event_type, period, minute, minute_added, team_id, player_id)
             VALUES (2025, 601, 1, 'goal', 'second_half', 94, 0, 1, 103),
                    (2025, 601, 2, 'goal', 'penalties', 120, 0, 2, 102),
                    (2025, 601, 3, 'second_yellow', 'second_half', 70, 0, 1, 103),
                    (2025, 601, 4, 'second_yellow', 'second_half', 80, 0, 2, 102),
                    (2025, 601, 5, 'red_card', 'second_half', 80, 0, 2, 102)
             ON CONFLICT DO NOTHING""")
        ev = x("SELECT kind, minute, side, period FROM api.match_inplay_events WHERE season_id = 2025 AND match_key = 601 ORDER BY seq").fetchall()
        self.assertEqual(len(ev), 3)  # 1 goal (no shootout!), 1 Opta second_yellow, 1 deduped red
        self.assertEqual([r[0] for r in ev], ["goal", "red", "red"])
        self.assertEqual(ev[0][3], "second_half")

        # Postponed match 602 shots & pass edges must be excluded from finished-only views.
        x("""INSERT INTO core.shots(season_id, match_id, shot_no, team_id, player_id, keeper_id, period, outcome, is_on_target, is_blocked, xgot, body_part, is_inside_box, x, y)
             VALUES (2025, 601, 1, 1, 103, 101, 'first_half', 'saved', true, false, 0.35, 'right_foot', true, 95, 34),
                    (2025, 601, 2, 1, 103, 101, 'penalties', 'goal', true, false, 0.79, 'right_foot', true, 94, 34),
                    (2025, 602, 1, 1, 103, 101, 'first_half', 'goal', true, false, 0.50, 'left_foot', true, 96, 34)
             ON CONFLICT DO NOTHING""")
        kt = x("SELECT shots, goals FROM api.keeper_shot_totals WHERE season_id = 2025 AND keeper_key = 101").fetchone()
        self.assertEqual(kt, (1, 0))
        sp = x("SELECT shots, right_foot, left_foot FROM api.player_shot_profile(2025::smallint, 103)").fetchone()
        self.assertEqual(sp, (1, 1, 0))

        # Awarded match 603 counts in STANDINGS_SQL.
        x(calculator.STANDINGS_SQL, {"cs": 11})
        st = {t: (pl, pts) for t, pl, pts in x("SELECT team_id, played, points FROM agg.standings WHERE competition_season_id = 11").fetchall()}
        self.assertGreaterEqual(st[1][0], 2)  # match 601 + awarded match 603 (postponed 602 excluded)

        # ranked_at includes season + 1 (2026) when asked for season 2025.
        ra = rounds.ranked_at(self.db, 2025)
        self.assertIn(2026, ra)

    def test_me3c_me3d_calculator_sub_gk_zeros_and_nan_guard(self):
        x = self.db.execute
        x("""INSERT INTO core.matches(id, competition_season_id, season_id, source, status, home_team_id, away_team_id, home_score, away_score, match_date)
             VALUES (701, 11, 2025, 'pitchapi', 'finished', 1, 2, 0, 0, '2025-11-10') ON CONFLICT DO NOTHING""")
        x("""INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed)
             VALUES (2025, 701, 1, 'home', true) ON CONFLICT DO NOTHING""")
        # Player 101: substitute GK (is_starter=false, lp.position_id=0, stats.position_id=11, saves=0, goals_conceded=0, touches=12)
        # Player 102: substitute outfielder (is_starter=false, lp.position_id=0, stats.position_id=NULL, touches=20, xg='NaN')
        x("""INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, position_id)
             VALUES (2025, 701, 1, 101, false, 0), (2025, 701, 1, 102, false, 0) ON CONFLICT DO NOTHING""")
        x("""INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played, touches, position_id, saves, goals_conceded, xg)
             VALUES (2025, 701, 1, 101, 45, 12, 11, 0, 0, NULL),
                    (2025, 701, 1, 102, 30, 20, NULL, NULL, NULL, 'NaN'::real) ON CONFLICT DO NOTHING""")
        x("SELECT agg.refresh_match_zeros(11)")
        x("""UPDATE agg.match_zeros SET goals_prevented = true, xgot_faced = true, xg = true
             WHERE season_id = 2025 AND match_id = 701""")
        x(calculator.PLAYER_SQL, {"cs": 11, "sid": 2025, "all": False, "players": [101, 102], "teams": [1, 1]})
        gk_row = x("SELECT goals_prevented_sum, xgot_faced_sum FROM agg.player_season_stats WHERE competition_season_id = 11 AND player_id = 101").fetchone()
        of_row = x("SELECT goals_prevented_sum, xgot_faced_sum, xg_sum FROM agg.player_season_stats WHERE competition_season_id = 11 AND player_id = 102").fetchone()
        self.assertEqual(gk_row, (0.0, 0.0))
        self.assertIsNone(of_row[0])
        self.assertIsNone(of_row[1])
        self.assertIsNone(of_row[2])  # NaN filtered out, never poisons aggregate


if __name__ == "__main__":
    unittest.main()
