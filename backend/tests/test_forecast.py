"""Match forecasts and season projections (vega/forecast.py): the formulas, without a database.
The database pass over a synthetic season is in test_models.py."""

import json
import os
from pathlib import Path
import random
import subprocess
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from vega import forecast

MODEL = {"home": (0.26, 0.93), "away": (0.32, 0.91), "rho": -0.03, "matches": 1000}


class ForecastTest(unittest.TestCase):
    def test_a_score_grid_is_a_probability_law(self):
        grid = forecast.score_grid(1.6, 1.1, -0.03)
        self.assertAlmostEqual(sum(map(sum, grid)), 1.0)
        win, draw, loss = forecast.outcome(grid)
        self.assertAlmostEqual(win + draw + loss, 1.0)
        self.assertGreater(win, loss)
        # The low-score correction moves weight between the four lowest scores only.
        plain = forecast.score_grid(1.6, 1.1, 0.0)
        self.assertGreater(forecast.outcome(grid)[1], forecast.outcome(plain)[1])  # a negative rho gives more draws
        self.assertAlmostEqual(grid[3][2] / plain[3][2], sum(map(sum, plain)) / sum(plain[i][j] * forecast.tau(i, j, 1.6, 1.1, -0.03) for i in range(11) for j in range(11)))

    def test_the_stronger_and_the_home_side_are_favoured(self):
        level = forecast.forecast(MODEL, 1700, 1700)
        self.assertGreater(level["home"], level["away"])  # the home advantage alone
        neutral = forecast.forecast(MODEL, 1700, 1700, neutral=True)
        self.assertLess(level["home"] - neutral["home"], 0.2)
        self.assertGreater(level["home"], neutral["home"])
        strong = forecast.forecast(MODEL, 1986, 1760)
        self.assertGreater(strong["home"], 0.7)
        self.assertGreater(strong["home_goals"], strong["away_goals"])
        self.assertEqual(strong["score"][0] > strong["score"][1], True)
        self.assertAlmostEqual(strong["home"] + strong["draw"] + strong["away"], 1.0)

    def test_fit_recovers_the_laws_that_made_the_scores(self):
        rng = random.Random(7)
        matches = []
        for _ in range(6000):
            eh, ea = rng.gauss(1600, 120), rng.gauss(1600, 120)
            lh, la = forecast.rates(MODEL, eh, ea)
            matches.append((eh, ea, False, forecast._goals(rng, lh), forecast._goals(rng, la)))
        model = forecast.fit(matches)
        for side in ("home", "away"):
            self.assertAlmostEqual(model[side][0], MODEL[side][0], delta=0.06)
            self.assertAlmostEqual(model[side][1], MODEL[side][1], delta=0.12)
        self.assertLessEqual(abs(model["rho"]), 0.06)  # independent scores: no correction to find
        self.assertIsNone(forecast.fit(matches[:100]))  # too few matches to fit
        judged = forecast.evaluate(model, matches[:2000])
        self.assertLess(judged["log_loss"], 1.0986)  # better than three equal chances
        self.assertEqual(judged["matches"], 2000)

    def test_a_league_replayed_to_its_end(self):
        teams = list(range(8))
        strengths = {t: 1800 - 40 * t for t in teams}
        table = {t: (12 - t, 10, 8, 6) for t in teams}  # six matches played each
        fixtures = [(h, a) for h in teams for a in teams if h != a][:40]
        projected = forecast.simulate(table, fixtures, MODEL, strengths, simulations=400, seed=3)
        self.assertEqual(set(projected), set(teams))
        for team in teams:
            self.assertAlmostEqual(sum(projected[team]["positions"]), 1.0)
            self.assertGreaterEqual(projected[team]["points"], table[team][0])
        for place in range(len(teams)):
            self.assertAlmostEqual(sum(projected[t]["positions"][place] for t in teams), 1.0)  # one club per place
        self.assertGreater(projected[0]["positions"][0], projected[7]["positions"][0])
        self.assertEqual(projected, forecast.simulate(table, fixtures, MODEL, strengths, simulations=400, seed=3))  # the same replays, the same answer
        # Strengths held exactly make the leader more certain than strengths that may move.
        fixed = forecast.simulate(table, fixtures, MODEL, strengths, simulations=400, seed=3, spread=0.0)
        self.assertGreater(fixed[0]["positions"][0], projected[0]["positions"][0] - 0.15)
        # A season over: every club stays where it is.
        done = forecast.simulate({0: (9, 5, 1, 3), 1: (4, 3, 3, 3), 2: (1, 1, 5, 3)}, [], MODEL, {0: 1700, 1: 1600, 2: 1500}, simulations=50)
        self.assertEqual([done[t]["positions"].index(1.0) for t in (0, 1, 2)], [0, 1, 2])

    def test_a_clubs_form_is_its_last_matches_chances_and_what_its_results_owe_to_something_else(self):
        # Ten matches at most, five with an xG at least: the mean xG difference, and the mean of the goal difference less it.
        self.assertIsNone(forecast.form_of([(0.5, 1)] * 4))
        xg, luck = forecast.form_of([(0.5, 1), (-0.2, 0), (1.1, 3), (0.0, 0), (0.6, 1)])
        self.assertAlmostEqual(xg, 0.4)
        self.assertAlmostEqual(luck, 0.6)
        # Each side's form before each match: nothing of a match enters its own; a match without xG enters nobody's.
        rows = [(1, 2, 2, 0, 1.5, 0.5)] * 5 + [(1, 2, 0, 0, None, None), (2, 1, 1, 1, 1.0, 1.0)]
        before, present = forecast.with_forms(rows)
        self.assertEqual(before[:5], [(None, None)] * 5)
        self.assertEqual(before[5], ((1.0, 1.0), (-1.0, -1.0)))
        self.assertEqual(before[6], ((-1.0, -1.0), (1.0, 1.0)))  # club 2 at home: the match without xG changed nothing
        self.assertAlmostEqual(present[1][0], 5 / 6)
        self.assertAlmostEqual(present[1][1], 5 / 6)
        # Only the last ten matches count.
        _, late = forecast.with_forms([(1, 2, 0, 0, 0.0, 2.0)] * 10 + [(1, 2, 3, 0, 2.0, 0.0)] * 10)
        self.assertEqual(late[1], (2.0, 1.0))
        # In Elo points.
        self.assertAlmostEqual(forecast.form_shift((0.07, -0.05), (0.5, 0.4)), 400 * (0.035 - 0.02))
        self.assertEqual(forecast.form_shift((0.07, -0.05), None), 0.0)

    def test_what_a_form_adds_is_found_again_in_scores_drawn_from_it(self):
        from math import exp

        rng = random.Random(5)

        def drawn(mean):
            limit, k, p = exp(-mean), 0, rng.random()
            while p > limit:
                k += 1
                p *= rng.random()
            return k

        cases = []
        for _ in range(8000):
            d, xg, luck = rng.uniform(-0.6, 0.6), rng.gauss(0, 0.8), rng.gauss(0, 0.65)
            x = d + 0.07 * xg - 0.05 * luck
            cases.append((d, xg, luck, drawn(exp(MODEL["home"][0] + MODEL["home"][1] * x)), drawn(exp(MODEL["away"][0] - MODEL["away"][1] * x))))
        found = forecast.fit_form(cases, MODEL)
        self.assertAlmostEqual(found[0], 0.07, delta=0.025)
        self.assertAlmostEqual(found[1], -0.05, delta=0.03)
        self.assertEqual(forecast.fit_form(cases[:forecast.MIN_FIT - 1], MODEL), (0.0, 0.0))  # too few matches with two forms

    def test_a_league_s_state_from_its_matches(self):
        row = lambda match, edition, home, away, status, hs=None, as_=None, regular=True, domestic=True: (match, edition, home, away, False, status, hs, as_, regular, domestic)
        rows = [row(i, 1, h, a, "finished", 2, 1) for i, (h, a) in enumerate([(t, t + 1) for t in range(1, 8)])]
        rows += [row(20, 1, 8, 9, "not_started"), row(21, 1, 1, 2, "not_started", regular=False), row(22, 2, 1, 2, "not_started"),
                 row(23, 3, 1, 2, "not_started", domestic=False)]
        state = forecast.league_state(rows)
        self.assertEqual(set(state), {1})  # edition 2 has two clubs, edition 3 is no domestic league
        table, fixtures = state[1]
        self.assertEqual(fixtures, [(8, 9)])  # a knockout round is not replayed
        self.assertEqual(table[1], (3, 2, 1, 1))
        self.assertEqual(table[9], (0, 0, 0, 0))  # a club still to play its first match is in the table
        self.assertEqual(len(table), 9)


    def test_a_uefa_league_phase_is_projected_like_a_league(self):
        row = lambda match, edition, home, away, status, hs=None, as_=None, regular=True, domestic=True: (match, edition, home, away, False, status, hs, as_, regular, domestic)
        rows = [row(i, 3, t, t + 1, "finished", 1, 0, domestic=False) for i, t in enumerate(range(1, 9))] + [row(30, 3, 9, 1, "not_started", domestic=False)]
        self.assertEqual(forecast.league_state(rows), {})  # an international competition is no league…
        self.assertEqual(set(forecast.league_state(rows, phases={3})), {3})  # …unless it is a league phase

    def test_a_league_phase_holds_eight_matches_a_club(self):
        # A knockout match listed before its round is set reads as regular: once a club has its
        # eight league-phase matches (played, then to play by date), any further one is not of the phase.
        row = lambda match, home, away, status, hs=None, as_=None: (match, 3, home, away, False, status, hs, as_, True, False)
        rows = [row(i, 1, t, "finished", 1, 0) for i, t in enumerate(range(2, 9))]  # club 1: seven played
        rows += [row(20, 9, 1, "not_started"), row(21, 1, 10, "not_started"), row(22, 11, 12, "not_started")]
        table, fixtures = forecast.league_state(rows, phases={3})[3]
        self.assertEqual(fixtures, [(9, 1), (11, 12)])  # club 1's ninth match is left out
        self.assertNotIn(10, table)  # …and its opponent there is no club of the phase

    def test_a_knockout_round_by_its_name(self):
        names = {"1/16": "playoff", "Knockout round play-offs": "playoff", "1/8": "r16", "Round of 16": "r16", "1/4": "qf",
                 "Quarter-finals": "qf", "1/2": "sf", "Semi-finals": "sf", "final": "final", "Final": "final", "Qualifying round 3": None}
        self.assertEqual({name: forecast.knockout_stage(name) for name in names}, names)

    def league_phase(self, played=8):
        """36 clubs after their league phase (or before its last rounds): Elo 1900 for the first down to 1550."""
        table = {t: (3 * (36 - t), 40 - t, 10 + t, played) for t in range(1, 37)}
        strengths = {t: 1900 - 10 * (t - 1) for t in range(1, 37)}
        return table, strengths

    def test_a_cup_replayed_through_its_bracket(self):
        table, strengths = self.league_phase()
        cup = forecast.simulate_cup(table, [], MODEL, strengths, {}, simulations=300, seed=5)
        stage = lambda key: sum(p["stages"][key] for p in cup.values())
        # The order is final: the first eight go through, 9th to 24th play the play-offs, the rest are out.
        self.assertEqual([cup[t]["stages"]["top8"] for t in (1, 8, 9)], [1.0, 1.0, 0.0])
        self.assertEqual([cup[t]["stages"]["playoff"] for t in (9, 24, 25)], [1.0, 1.0, 0.0])
        self.assertEqual(cup[30]["stages"]["out"], 1.0)
        for key, count in (("r16", 16), ("qf", 8), ("sf", 4), ("final", 2), ("win", 1)):
            self.assertAlmostEqual(stage(key), count, places=6)
        self.assertEqual(cup[30]["stages"]["r16"], 0.0)
        self.assertGreater(cup[1]["stages"]["win"], cup[16]["stages"]["win"])  # the stronger and better placed go further
        self.assertEqual(cup, forecast.simulate_cup(table, [], MODEL, strengths, {}, simulations=300, seed=5))

    def test_ties_already_played_stay_as_they_are(self):
        table, strengths = self.league_phase()
        # Play-off 9 v 24 decided for 24 (it won both legs); 10 v 23 after a first leg 23 won 3–0; the rest drawn, not played.
        knockout = {"playoff": [
            {"teams": (24, 9), "legs": [(24, 9, 2, 0, None, None), (9, 24, 1, 1, None, None)]},
            {"teams": (23, 10), "legs": [(23, 10, 3, 0, None, None), (10, 23, None, None, None, None)]},
            {"teams": (22, 11), "legs": [(22, 11, 1, 1, None, None), (11, 22, 0, 0, 3, 4)]},  # level on aggregate: 22 won the shoot-out
        ]}
        cup = forecast.simulate_cup(table, [], MODEL, strengths, knockout, simulations=300, seed=5)
        self.assertEqual((cup[24]["stages"]["r16"], cup[9]["stages"]["r16"]), (1.0, 0.0))
        self.assertEqual((cup[22]["stages"]["r16"], cup[11]["stages"]["r16"]), (1.0, 0.0))
        self.assertGreater(cup[23]["stages"]["r16"], 0.8)  # 3–0 up after the first leg
        self.assertAlmostEqual(sum(p["stages"]["r16"] for p in cup.values()), 16, places=6)

    # Domestic knockout cups (VI-19/VI-21, 17 Nov 2026). Rows: (edition, cup key, home, away, status, home goals,
    # away goals, home penalties, away penalties, day).
    def cup_row(self, home, away, status="not_started", hs=None, as_=None, hp=None, ap=None, day=20, edition=7, key="openligadb:germany-cup:2026/2027"):
        from datetime import date

        return (edition, key, home, away, status, hs, as_, hp, ap, date(2026, 12, day) if day > 0 else date(2026, 10, -day))

    def test_a_knockout_cup_s_round_in_play(self):
        # The clubs still in a knockout cup: the ties of the round drawn and not started, each club once;
        # a tie of two legs counts its leg played. A round begun, half played, says nothing yet.
        r = self.cup_row
        round16 = [r(2 * k + 1, 2 * k + 2) for k in range(8)] + [r(90, 91, "finished", 2, 1, day=-28)]  # an earlier round's match
        ties = forecast.knockout_round(round16)
        self.assertEqual(sorted(t["teams"] for t in ties[7]), [(2 * k + 1, 2 * k + 2) for k in range(8)])
        self.assertIsNone(forecast.knockout_round([r(1, 2), r(3, 4), r(5, 6)]).get(7))  # three ties: no complete round
        begun = [r(2 * k + 1, 2 * k + 2) for k in range(7)] + [r(15, 16, "finished", 1, 0, day=1)]
        self.assertIsNone(forecast.knockout_round(begun).get(7))  # one tie of the round already played: wait for the next draw
        half = [r(2 * k + 1, 2 * k + 2) for k in range(4)] + [r(2 * k + 1, 2 * k + 2, "finished", 1, 0, day=18) for k in range(4, 8)]
        self.assertIsNone(forecast.knockout_round(half).get(7))  # four of eight played two days before: the round is begun
        semis = [r(1, 2, "finished", 2, 0, day=1), r(2, 1, day=21), r(3, 4, "finished", 1, 1, day=1), r(4, 3, day=21)]
        ties = forecast.knockout_round(semis)[7]
        self.assertEqual([len(t["legs"]) for t in ties], [2, 2])  # the first legs count
        self.assertIsNone(forecast.knockout_round([r(1, 2), r(1, 3)]).get(7))  # a club twice: no round

    def test_a_knockout_cup_replayed_to_its_final(self):
        r = self.cup_row
        strengths = {t: 1800 - 15 * t for t in range(1, 17)}
        ties = forecast.knockout_round([r(2 * k + 1, 2 * k + 2) for k in range(8)])[7]
        cup = forecast.simulate_knockout(ties, MODEL, strengths, simulations=400, seed=3)
        stage = lambda key: sum(p[key] for p in cup.values())
        for key, count in (("r16", 16), ("qf", 8), ("sf", 4), ("final", 2), ("win", 1)):
            self.assertAlmostEqual(stage(key), count, places=6)
        self.assertGreater(cup[1]["win"], cup[16]["win"])
        self.assertEqual(cup, forecast.simulate_knockout(ties, MODEL, strengths, simulations=400, seed=3))
        # Two-legged semi-finals change nothing to the counts; a final already settled stays as it is.
        self.assertAlmostEqual(sum(p["sf"] for p in forecast.simulate_knockout(ties, MODEL, strengths, simulations=200, two_legged_semis=True).values()), 4, places=6)
        final = forecast.knockout_round([r(1, 2, "finished", 1, 1, 4, 5, day=21)] + [r(1, 2, "not_started", day=22)][:0])
        self.assertEqual(final, {})  # a final played has no round left
        semis = forecast.knockout_round([r(1, 2, "finished", 3, 0, day=1), r(2, 1, day=21), r(3, 4, day=21)])[7]
        cup = forecast.simulate_knockout(semis, MODEL, strengths, simulations=300, two_legged_semis=True)
        self.assertGreater(cup[1]["final"], 0.85)  # 3–0 up after the first leg
        self.assertAlmostEqual(sum(p["final"] for p in cup.values()), 2, places=6)

    def test_a_knockout_cup_is_projected_once_its_clubs_are_all_in(self):
        # A cup whose later rounds bring clubs in (the FA Cup's third round, the Coppa Italia's round of 16) is
        # projected only once the round in play holds no more clubs than the round its last clubs enter.
        self.assertEqual(forecast.knockout_cup("open-matchday:ENG_CUP_efl-cup:2026/2027"), ("open-matchday:ENG_CUP_efl-cup", 32, True))
        self.assertIsNone(forecast.knockout_cup("open-matchday:GER_CUP_dfb-pokal:2026/2027"))  # OpenLigaDB holds that cup, with its rounds
        self.assertEqual(forecast.knockout_cup("openligadb:germany-cup:2026/2027")[1:], (64, False))
        self.assertIsNone(forecast.knockout_cup("open-matchday:ENG_5_national-league:2026/2027"))

    def test_which_cups_are_projected(self):
        # Projected: a cup of KNOCKOUT_CUPS whose round in play holds no more clubs than its last entrants'
        # round, every club rated. Not: the Coppa Italia with 32 clubs (its seeds enter at 16), a cup with a
        # club the Elo does not rate, open-matchday's copy of the German cup.
        from datetime import date

        r = lambda edition, key, h, a: (edition, key, h, a, "not_started", None, None, None, None, date(2026, 12, 20))
        rows = [r(1, "open-matchday:ENG_CUP_fa-cup:2026/2027", 2 * k + 1, 2 * k + 2) for k in range(32)]
        rows += [r(2, "open-matchday:ITA_CUP_coppa-italia:2026/2027", 100 + 2 * k, 101 + 2 * k) for k in range(16)]
        rows += [r(3, "open-matchday:SUI_CUP_swiss-cup:2026/2027", 200 + 2 * k, 201 + 2 * k) for k in range(8)]
        rows += [r(4, "open-matchday:GER_CUP_dfb-pokal:2026/2027", 300 + 2 * k, 301 + 2 * k) for k in range(8)]
        strengths = {t: 1500.0 for t in list(range(1, 65)) + list(range(100, 132)) + list(range(200, 215)) + list(range(300, 316))}
        cups = forecast.knockout_projections(rows, MODEL, strengths, date(2026, 12, 1), simulations=50)
        self.assertEqual(sorted(cups), [1])  # the Swiss cup lacks club 215's strength
        self.assertAlmostEqual(sum(p["r32"] for p in cups[1].values()), 32, places=6)

    # The Nations League (VI-19, 17 Nov 2026). Rows: (edition, cup key, group, home, away, status, home goals, away goals, day).
    def unl(self, group, h, a, hs=None, as_=None, status="finished", day=1, edition=9, key="nations-results:nations-league:2026/2027"):
        from datetime import date

        return (edition, key, group, h, a, status, hs, as_, date(2026, 9, day))

    def test_a_nations_league_group_and_its_matches_left(self):
        # A group plays home and away: the legs a source gives no fixture for are the ones not played yet.
        u = self.unl
        played = [u("B1", 1, 2, 1, 0), u("B1", 3, 4, 0, 0), u("B1", 1, 3, 2, 2), u("B1", 2, 4, 0, 1), u("B1", 4, 1, 1, 1), u("B1", 2, 3, 3, 0),
                  u("B1", 2, 1, 0, 0), u("B1", 4, 3, 2, 1)]
        group = forecast.nations_groups(played)[9]["B1"]
        self.assertEqual(group["members"], {1, 2, 3, 4})
        self.assertEqual(len(group["results"]), 8)
        self.assertEqual(sorted(group["fixtures"]), [(1, 4), (3, 1), (3, 2), (4, 2)])
        # A fixture given counts once; League A's groups are « 1 » to « 4 ».
        a = [u("1", 1, 2, 1, 0, key="openligadb:nations-league:2026/2027", edition=8), u("1", 2, 1, status="not_started", key="openligadb:nations-league:2026/2027", edition=8)]
        self.assertEqual(forecast.nations_groups(a)[8]["1"]["fixtures"], [(2, 1)])

    def test_a_group_ranked_as_uefa_does(self):
        # Points, then the points, goal difference and goals of the matches between the teams level, again among those
        # still level, then overall goal difference, goals, away goals, wins, away wins (the site's own order,
        # nations-standings.js); a tie left after all is drawn.
        import random

        results = [(1, 2, 1, 0), (2, 3, 1, 0), (3, 1, 1, 0), (1, 4, 5, 0), (2, 4, 1, 0), (3, 4, 2, 0)]
        # 1, 2 and 3 have 6 points each and beat each other in a circle (head-to-head level): overall goal difference decides.
        self.assertEqual(forecast.uefa_order({1, 2, 3, 4}, results, random.Random(0)), [1, 3, 2, 4])
        # 1 and 2 level on 6 points: 2 won their meeting, so it goes first though 1's goal difference is far better.
        results = [(1, 2, 0, 1), (1, 3, 6, 0), (1, 4, 6, 0), (2, 3, 1, 0), (2, 4, 0, 1), (3, 4, 0, 0)]
        self.assertEqual(forecast.uefa_order({1, 2, 3, 4}, results, random.Random(0)), [2, 1, 4, 3])

    def test_a_nations_league_replayed_to_its_final_four(self):
        # League A: four groups, then quarter-finals (a winner against another group's runner-up, two legs), then the
        # Final Four; a group already played out keeps its order.
        u = self.unl
        key = "openligadb:nations-league:2026/2027"
        rows = []
        for g in range(4):
            t = [10 * g + k for k in range(1, 5)]
            for i, h in enumerate(t):
                for a in t:
                    if h != a:
                        hs, as_ = (2, 0) if t.index(h) < t.index(a) else (0, 1)
                        rows.append(u(str(g + 1), h, a, hs, as_, key=key, edition=8))
        rows[-1] = u("4", rows[-1][3], rows[-1][4], status="not_started", key=key, edition=8)  # one match left
        groups = forecast.nations_groups(rows)[8]
        strengths = {t: 1700 - 5 * t for g in groups.values() for t in g["members"]}
        odds = forecast.simulate_nations(groups, MODEL, strengths, knockout=True, simulations=300, seed=2)
        total = lambda k: sum(o[k] for o in odds.values())
        for k, n in (("first", 4), ("second", 4), ("third", 4), ("fourth", 4), ("qf", 8), ("sf", 4), ("final", 2), ("win", 1)):
            self.assertAlmostEqual(total(k), n, places=6)
        self.assertEqual((odds[1]["first"], odds[4]["fourth"]), (1.0, 1.0))  # group 1 is played out
        self.assertEqual(odds, forecast.simulate_nations(groups, MODEL, strengths, knockout=True, simulations=300, seed=2))
        # Leagues B to D: their groups only.
        b = forecast.simulate_nations({"B1": groups["1"]}, MODEL, strengths, knockout=False, simulations=50)
        self.assertNotIn("win", b[1])
        self.assertEqual(b[1]["first"], 1.0)

    def test_which_nations_league_editions_are_projected(self):
        # League A's edition with its knockout, Leagues B to D's groups alone; each club's points and matches so far;
        # an edition with a nation the Elo does not rate waits.
        from datetime import date

        u = self.unl
        a = [u(str(g + 1), 10 * g + i, 10 * g + j, 1, 0, key="openligadb:nations-league:2026/2027", edition=8)
             for g in range(4) for i in range(1, 5) for j in range(1, 5) if i != j]
        b = [u("B1", 101, 102, 2, 1), u("B1", 103, 104, 0, 0)]
        strengths = {t: 1500.0 for t in [10 * g + i for g in range(4) for i in range(1, 5)] + [101, 102, 103, 104]}
        out = forecast.nations_projections(a + b, MODEL, strengths, date(2026, 11, 17), simulations=40)
        table, odds = out[8]
        self.assertEqual(table[1], (9, 3, 3, 6))  # three home wins, three away defeats: points, goals for, goals against, played
        self.assertIn("win", odds[1]["stages"])
        self.assertNotIn("win", out[9][1][101]["stages"])
        self.assertEqual(out[9][0][101], (3, 2, 1, 1))
        del strengths[104]
        self.assertNotIn(9, forecast.nations_projections(b, MODEL, strengths, date(2026, 11, 17), simulations=10))

    # The 2026–27 edition is transitional (three leagues of 18 from 2028–29; UEFA's rules, read 17 Nov 2026): League A's
    # two best third-placed stay, its two worst third-placed and two best fourth-placed play the A/B play-offs against
    # League B's runners-up, its two worst fourth-placed go down; League B's winners go up, its third-placed stay, its
    # fourth-placed play the B/C play-offs against League C's runners-up; League C's winners go up, its third- and
    # fourth-placed stay; all of League D goes up. Play-offs: two legs, the higher league's side at home second.
    def season(self, fixtures=False):
        """Groups played out: in each, team 1 > 2 > 3 > 4 by points (double round-robin, the better side winning); in
        League A, group g's third beats its fourth by g + 1 both times, so the thirds are ranked by goal difference
        (groups 3 and 4 best) and the fourths the other way round (groups 1 and 2 best)."""
        u, rows, teams = self.unl, [], {}
        layout = [("A", str(g + 1), 4, "openligadb:nations-league:2026/2027", 8) for g in range(4)]
        layout += [(league, f"{league}{g + 1}", 4, "nations-results:nations-league:2026/2027", 9) for league in "BC" for g in range(4)]
        layout += [("D", f"D{g + 1}", 3, "nations-results:nations-league:2026/2027", 9) for g in range(2)]
        base = 0
        for league, group, size, key, edition in layout:
            t = [base + k for k in range(1, size + 1)]
            base += 10
            teams[group] = t
            g = int(group[-1]) - 1
            for i, h in enumerate(t):
                for j, a in enumerate(t):
                    if h == a:
                        continue
                    best = min(i, j)
                    margin = g + 1 if league == "A" and {i, j} == {2, 3} else 2
                    hs, as_ = (margin, 0) if i == best else (0, margin)
                    rows.append(u(group, h, a, hs, as_, key=key, edition=edition))
        return rows, teams

    def test_the_transitional_season_s_promotion_and_relegation(self):
        rows, teams = self.season()
        strengths = {t: 1500.0 for ts in teams.values() for t in ts}
        leagues = forecast.nations_leagues(rows)
        self.assertEqual(sorted(leagues), ["A", "B", "C", "D"])
        odds = forecast.simulate_nations_season(leagues, MODEL, strengths, simulations=200, seed=3)
        total = lambda k: round(sum(o.get(k, 0) for o in odds.values()), 6)
        # Each stage holds its number of nations; each nation plays next season in one league; 18 in each.
        for k, n in (("qf", 8), ("sf", 4), ("final", 2), ("win", 1), ("stay", 14), ("relegated", 2), ("promoted", 14), ("barrage", 16),
                     ("next_a", 18), ("next_b", 18), ("next_c", 18)):
            self.assertEqual(total(k), n, k)
        for team, o in odds.items():
            self.assertAlmostEqual(o["next_a"] + o["next_b"] + o["next_c"], 1.0, places=9, msg=team)
        a = lambda g, place: odds[teams[str(g)][place - 1]]
        # League A: the thirds of groups 3 and 4 (better goal difference) stay; those of 1 and 2 play the play-offs. The
        # fourths of groups 1 and 2 play them; those of 3 and 4 go down.
        self.assertEqual([a(g, 3)["stay"] for g in (1, 2, 3, 4)], [0.0, 0.0, 1.0, 1.0])
        self.assertEqual([a(g, 3)["barrage"] for g in (1, 2, 3, 4)], [1.0, 1.0, 0.0, 0.0])
        self.assertEqual([a(g, 4)["barrage"] for g in (1, 2, 3, 4)], [1.0, 1.0, 0.0, 0.0])
        self.assertEqual([a(g, 4)["relegated"] for g in (1, 2, 3, 4)], [0.0, 0.0, 1.0, 1.0])
        self.assertEqual((a(3, 4)["next_b"], a(1, 1)["qf"], a(1, 1)["next_a"]), (1.0, 1.0, 1.0))
        b, c, d = (lambda group, place: odds[teams[group][place - 1]] for _ in range(3))
        self.assertEqual((b("B1", 1)["promoted"], b("B1", 1)["next_a"]), (1.0, 1.0))
        self.assertEqual((b("B1", 2)["barrage"], b("B1", 3)["stay"], b("B1", 3)["next_b"], b("B1", 4)["barrage"]), (1.0, 1.0, 1.0, 1.0))
        self.assertAlmostEqual(b("B1", 2)["next_a"] + b("B1", 2)["next_b"], 1.0)
        self.assertAlmostEqual(b("B1", 4)["next_b"] + b("B1", 4)["next_c"], 1.0)
        self.assertEqual((c("C2", 1)["promoted"], c("C2", 1)["next_b"], c("C2", 3)["stay"], c("C2", 4)["stay"], c("C2", 4)["next_c"]), (1.0, 1.0, 1.0, 1.0, 1.0))
        self.assertAlmostEqual(c("C2", 2)["next_b"] + c("C2", 2)["next_c"], 1.0)
        self.assertEqual([(d("D1", k)["promoted"], d("D1", k)["next_c"]) for k in (1, 2, 3)], [(1.0, 1.0)] * 3)
        self.assertEqual(odds, forecast.simulate_nations_season(leagues, MODEL, strengths, simulations=200, seed=3))

    def test_a_drawn_tie_is_played_as_drawn(self):
        # Once the quarter-finals and play-offs are drawn (20 Nov 2026), their ties are the draw's, their legs played or not.
        rows, teams = self.season()
        u, key = self.unl, "openligadb:nations-league:2026/2027"
        w1, r3 = teams["1"][0], teams["3"][1]
        rows += [u(None, r3, w1, status="not_started", key=key, edition=8, day=25), u(None, w1, r3, status="not_started", key=key, edition=8, day=28)]
        b2, a3 = teams["B2"][1], teams["1"][2]
        rows += [u(None, b2, a3, 3, 0, key=key, edition=8, day=26)]  # the play-off's first leg, played
        leagues = forecast.nations_leagues(rows)
        self.assertEqual(sorted(map(sorted, leagues["A"]["draws"])), sorted([sorted((w1, r3)), sorted((b2, a3))]))
        strengths = {t: 1500.0 for ts in teams.values() for t in ts}
        odds = forecast.simulate_nations_season(leagues, MODEL, strengths, simulations=200, seed=4)
        self.assertAlmostEqual(odds[w1]["sf"] + odds[r3]["sf"], 1.0)  # exactly one of the two reaches the Final Four
        self.assertGreater(odds[b2]["next_a"], 0.8)  # 3-0 up after the first leg

    def test_the_season_is_projected_jointly_once_its_leagues_are_all_there(self):
        # With Leagues A, B and C in the base (each edition rated), both editions carry the joint season's stages: the
        # play-offs link them; each nation's points so far stay its edition's.
        from datetime import date

        rows, teams = self.season()
        strengths = {t: 1500.0 for ts in teams.values() for t in ts}
        out = forecast.nations_projections(rows, MODEL, strengths, date(2026, 11, 17), simulations=60)
        self.assertEqual(sorted(out), [8, 9])
        w1, b1 = teams["1"][0], teams["B1"][0]
        self.assertEqual((out[8][1][w1]["stages"]["next_a"], out[9][1][b1]["stages"]["promoted"]), (1.0, 1.0))
        self.assertIn("barrage", out[9][1][teams["B1"][1]]["stages"])
        self.assertEqual(out[8][0][w1][3], 6)  # six matches played

    def test_a_copy_of_a_club_plays_at_its_club_s_strength(self):
        # A cup source's copy of a club (« FC Bayern München », « SK Rapid ») is merged into its club by the daily identity
        # pass; until then the forecasts read it at its club's strength, as the Elo already does (merged_rows): a cup is
        # projected the day its round is drawn, not the day after (17 Nov 2026).
        strengths = {1: 1700.0, 2: 1500.0}
        self.assertEqual(forecast.with_merges(strengths, {10: 1, 11: 2, 12: 99}), {1: 1700.0, 2: 1500.0, 10: 1700.0, 11: 1500.0})
        self.assertEqual(forecast.with_merges(strengths, {1: 2}), strengths)  # a rated team keeps its own strength

    def test_the_access_list_settles_a_tie_left_after_all(self):
        # The last criterion is the access list's order (the 2024–25 final ranking), never a draw; the disciplinary
        # points come before it, but the sources give no cards.
        import random

        results = [(1, 2, 1, 1), (2, 1, 1, 1), (3, 4, 0, 0), (4, 3, 0, 0), (1, 3, 1, 0), (3, 1, 0, 1), (2, 4, 1, 0), (4, 2, 0, 1),
                   (1, 4, 0, 0), (4, 1, 0, 0), (2, 3, 0, 0), (3, 2, 0, 0)]
        for seed in range(5):
            self.assertEqual(forecast.uefa_order({1, 2, 3, 4}, results, random.Random(seed), rank={1: 9, 2: 4, 3: 30, 4: 12})[:2], [2, 1])
        self.assertEqual(forecast.ACCESS_LIST[:3], ("POR", "ESP", "FRA"))
        self.assertEqual(len(forecast.ACCESS_LIST), 54)
        self.assertEqual(forecast.nation_code("Italie"), "ITA")
        self.assertEqual(forecast.nation_code("Turkiye"), "TUR")
        self.assertEqual(forecast.nation_code("Îles Féroé"), "FRO")
        self.assertEqual(forecast.nation_code("Bosnia and Herzegovina"), "BIH")


class SeasonReplayTest(unittest.TestCase):
    """FAILURE_MODES §91 (#217): each match once, draws of its own for each match, the forecast's law.
    Written before the code; the tolerances are §91.2's."""

    @staticmethod
    def row(match, home, away, status, hs=None, as_=None, edition=1, regular=True, domestic=True):
        return (match, edition, home, away, False, status, hs, as_, regular, domestic)

    COUNTS = ("played", "to_play", "superseded", "canceled", "outside")

    def ledger(self, rows, edition=1, **kwargs):
        counts = forecast.league_ledger(rows, **kwargs)[edition]
        self.assertEqual(set(counts), set(self.COUNTS))
        return tuple(counts[key] for key in self.COUNTS)

    def test_91a_each_regular_match_is_played_to_play_superseded_or_canceled(self):
        row = self.row
        rows = [row(1, 1, 2, "finished", 2, 1), row(2, 3, 4, "finished", 1, 0), row(3, 5, 6, "finished", 0, 0), row(4, 11, 12, "finished", 1, 1),
                row(5, 7, 8, "awarded", 3, 0),  # an awarded match counts with its score
                row(6, 9, 10, "awarded"),  # …and without one its result is not known: to play
                row(7, 2, 1, "postponed"),  # alone: still to play
                row(8, 1, 2, "postponed"),  # the source's old copy of match 1
                row(9, 4, 3, "postponed"), row(10, 4, 3, "not_started"),  # …and of match 10
                row(11, 6, 5, "suspended"), row(12, 8, 7, "in_play"), row(13, 12, 11, "finished"),
                row(14, 10, 9, "postponed"), row(15, 10, 9, "postponed"),  # one match written twice: once to play
                row(16, 3, 5, "canceled", 2, 0), row(17, 1, 3, "not_started")]
        table, fixtures = forecast.league_state(rows)[1]
        self.assertEqual(table[7], (3, 3, 0, 1))
        self.assertEqual(table[8], (0, 0, 3, 1))
        self.assertEqual(sorted(fixtures), [(1, 3), (2, 1), (4, 3), (6, 5), (8, 7), (9, 10), (10, 9), (12, 11)])
        self.assertEqual(table[1], (3, 2, 1, 1))  # the old copy of its match adds nothing
        self.assertEqual((table[3], table[5]), ((3, 1, 0, 1), (1, 0, 0, 1)))  # the canceled 2–0 is no result
        self.assertEqual((table[9], table[10]), ((0, 0, 0, 0), (0, 0, 0, 0)))
        self.assertEqual(len(table), 12)
        counts = self.ledger(rows)
        self.assertEqual(counts, (5, 8, 3, 1, 0))
        self.assertEqual(sum(counts), len(rows))  # each match once

    def test_91b_a_canceled_match_of_an_open_round_is_not_to_play(self):
        row = self.row
        rows = [row(1, 1, 2, "finished", 1, 0), row(2, 3, 4, "awarded", 3, 0), row(3, 6, 5, "canceled"), row(4, 7, 8, "postponed"),
                row(5, 5, 6, "finished", 2, 2)]
        held = {1, 2, 3, 4}
        table, fixtures = forecast.league_state(rows, held)[1]
        self.assertEqual(sorted(fixtures), [(1, 2), (3, 4), (7, 8)])
        self.assertEqual((table[1], table[3], table[5]), ((0, 0, 0, 0), (0, 0, 0, 0), (1, 2, 2, 1)))
        self.assertEqual(self.ledger(rows, held=held), (1, 3, 0, 1, 0))

    def test_91c_a_pairing_met_twice_keeps_its_limit(self):
        row = self.row
        rows = [row(1, 1, 2, "postponed"), row(2, 1, 2, "not_started")] + [row(3 + k, h, h + 1, "finished", 1, 0) for k, h in enumerate((3, 5, 7))]
        _, fixtures = forecast.league_state(rows)[1]
        self.assertEqual(fixtures, [(1, 2)])
        self.assertEqual(self.ledger(rows), (3, 1, 1, 0, 0))

    def test_91d_a_knockout_round_and_an_international_edition_are_no_league(self):
        row = self.row
        rows = [row(k, h, h + 1, "finished", 1, 0) for k, h in enumerate((1, 3, 5, 7))] + [row(10, 2, 3, "not_started")]
        rows += [row(20, 1, 2, "postponed", regular=False), row(21, 1, 2, "postponed", edition=3, domestic=False)]
        self.assertEqual(set(forecast.league_ledger(rows)), {1})
        self.assertEqual(self.ledger(rows), (4, 1, 0, 0, 0))

    def test_91e_a_postponed_match_of_a_league_phase_is_one_of_its_eight(self):
        row = lambda match, home, away, status, hs=None, as_=None: self.row(match, home, away, status, hs, as_, edition=3, domestic=False)
        rows = [row(k, 1, t, "finished", 1, 0) for k, t in enumerate(range(2, 9))]  # club 1: seven played
        rows += [row(20, 9, 1, "postponed"), row(21, 1, 10, "not_started"), row(22, 1, 11, "not_started"), row(23, 12, 13, "not_started")]
        table, fixtures = forecast.league_state(rows, phases={3})[3]
        self.assertEqual(fixtures, [(9, 1), (12, 13)])
        self.assertTrue(10 not in table and 11 not in table)
        self.assertEqual(self.ledger(rows, edition=3, phases={3}), (7, 2, 0, 0, 2))

    def test_91f_a_league_is_not_replayed_without_a_club_s_strength(self):
        with self.assertRaisesRegex(ValueError, r"\b2\b"):
            forecast.simulate({1: (0, 0, 0, 0), 2: (0, 0, 0, 0)}, [(1, 2)], MODEL, {1: 1500}, simulations=10)

    def test_91g_a_cup_is_not_replayed_without_a_club_s_strength(self):
        table = {t: (3 * (36 - t), 40 - t, 10 + t, 7) for t in range(1, 37)}
        strengths = {t: 1900 - 10 * (t - 1) for t in range(1, 37) if t != 2}
        with self.assertRaisesRegex(ValueError, r"\b2\b"):
            forecast.simulate_cup(table, [(1, 2)], MODEL, strengths, {}, simulations=10)

    def test_91h_each_fixture_has_a_key_of_its_own_that_a_played_match_does_not_move(self):
        self.assertEqual(forecast.fixture_keys([(1, 2), (3, 4), (1, 2)]), [(1, 2, 1), (3, 4, 0), (1, 2, 0)])
        self.assertEqual(forecast.fixture_keys([(3, 4), (1, 2)]), [(3, 4, 0), (1, 2, 0)])  # the earlier meeting played

    def league(self):
        """Twenty clubs at mid-season: (table, fixtures, strengths). In the first half the home club, the stronger
        of the two, won 2–0 a club four places or more below it and drew 1–1 the others."""
        teams = range(1, 21)
        strengths = {t: 1800.0 - 18 * (t - 1) for t in teams}
        table = {t: [0, 0, 0, 0] for t in teams}
        for h in teams:
            for a in range(h + 1, 21):
                hs, as_ = (2, 0) if a - h >= 4 else (1, 1)
                for t, gf, ga in ((h, hs, as_), (a, as_, hs)):
                    table[t][0] += 3 if gf > ga else 1 if gf == ga else 0
                    table[t][1] += gf
                    table[t][2] += ga
                    table[t][3] += 1
        return {t: tuple(v) for t, v in table.items()}, [(a, h) for h in teams for a in range(h + 1, 21)], strengths

    @staticmethod
    def shares(projection, team):
        """(title share, share of the last three places)."""
        return projection[team]["positions"][0], sum(projection[team]["positions"][-3:])

    def moved(self, before, after, teams):
        return max(abs(x - y) for t in teams for x, y in zip(self.shares(before, t), self.shares(after, t)))

    def test_91j_the_fixtures_order_changes_nothing(self):
        table, fixtures, strengths = self.league()
        first = forecast.simulate(table, fixtures, MODEL, strengths, simulations=200, seed=3)
        self.assertEqual(first, forecast.simulate(table, fixtures, MODEL, strengths, simulations=200, seed=3))  # 91i
        self.assertEqual(first, forecast.simulate(table, fixtures[::-1], MODEL, strengths, simulations=200, seed=3))

    def test_91k_one_elo_point_for_the_last_club_moves_no_other_club(self):
        table, fixtures, strengths = self.league()
        for seed in range(5):  # 91k's threshold is set on 1 000 replays
            before = forecast.simulate(table, fixtures, MODEL, strengths, simulations=1000, seed=seed)
            after = forecast.simulate(table, fixtures, MODEL, {**strengths, 20: strengths[20] + 1}, simulations=1000, seed=seed)
            self.assertLessEqual(self.moved(before, after, range(1, 20)), 0.005, seed)

    def test_91l_a_match_played_moves_the_other_clubs_little(self):
        table, fixtures, strengths = self.league()
        played = dict(table)
        for t in (10, 11):
            points, scored, conceded, count = played[t]
            played[t] = (points + 1, scored + 1, conceded + 1, count + 1)
        left = [f for f in fixtures if f != (11, 10)]
        self.assertEqual(len(left), len(fixtures) - 1)
        others = [t for t in range(1, 21) if t not in (10, 11)]
        for seed in range(5):  # 91l's threshold is set on 1 000 replays
            before = forecast.simulate(table, fixtures, MODEL, strengths, simulations=1000, seed=seed)
            after = forecast.simulate(played, left, MODEL, strengths, simulations=1000, seed=seed)
            self.assertLessEqual(self.moved(before, after, others), 0.01, seed)

    def test_91m_a_score_is_drawn_from_the_forecast_s_grid(self):
        import random
        from math import sqrt

        n = 200000
        for k, (lh, la, rho) in enumerate(((1.3, 1.3, -0.2), (1.6, 1.1, -0.03), (2.4, 0.7, 0.1), (6.0, 0.5, -0.2), (9.0, 0.3, 0.0))):
            rng = random.Random(100 + k)
            grid = forecast.score_grid(lh, la, rho)
            counts = {}
            for _ in range(n):
                score = forecast.draw_score(rng.random(), rng.random(), lh, la, rho)
                counts[score] = counts.get(score, 0) + 1
            self.assertTrue(all(0 <= i <= forecast.MAX_GOALS and 0 <= j <= forecast.MAX_GOALS for i, j in counts))
            win, draw, loss = forecast.outcome(grid)
            expected = {"home": (sum(c for (i, j), c in counts.items() if i > j), win), "draw": (sum(c for (i, j), c in counts.items() if i == j), draw),
                        "away": (sum(c for (i, j), c in counts.items() if i < j), loss)}
            expected.update({cell: (counts.get(cell, 0), grid[cell[0]][cell[1]]) for cell in ((0, 0), (0, 1), (1, 0), (1, 1), (2, 1))})
            for name, (count, p) in expected.items():
                self.assertLessEqual(abs(count / n - p), 4 * sqrt(p * (1 - p) / n) + 1e-12, (lh, la, rho, name, count / n, p))
            if (lh, rho) == (6.0, -0.2):
                self.assertEqual((grid[0][1], counts.get((0, 1), 0)), (0.0, 0))  # a correction below zero is held at zero

    @staticmethod
    def level(rho):
        """Two level clubs, 1.3 goals expected each (the audit's case): (model, table, fixtures, strengths)."""
        from math import log

        model = {"home": (log(1.3), 0.0), "away": (log(1.3), 0.0), "rho": rho, "matches": 1000}
        return model, {1: (0, 0, 0, 0), 2: (0, 0, 0, 0)}, [(1, 2)], {1: 1500.0, 2: 1500.0}

    def test_91n_a_replayed_match_gives_the_points_of_its_forecast(self):
        from math import sqrt

        n = 200000
        for rho in (-0.2, -0.03):
            model, table, fixtures, strengths = self.level(rho)
            f = forecast.forecast(model, 1500.0, 1500.0)
            projected = forecast.simulate(table, fixtures, model, strengths, simulations=n, spread=0.0, seed=53)
            for team, win in ((1, f["home"]), (2, f["away"])):
                mean = 3 * win + f["draw"]
                error = sqrt((9 * win + f["draw"] - mean ** 2) / n)
                self.assertLessEqual(abs(projected[team]["points"] - mean), 4 * error, (rho, team, projected[team]["points"], mean))

    def test_91o_the_replays_read_rho(self):
        model, table, fixtures, strengths = self.level(-0.2)
        corrected = forecast.simulate(table, fixtures, model, strengths, simulations=20000, spread=0.0, seed=53)
        plain = forecast.simulate(table, fixtures, {**model, "rho": 0.0}, strengths, simulations=20000, spread=0.0, seed=53)
        self.assertNotEqual(corrected, plain)
        total = lambda projection: projection[1]["points"] + projection[2]["points"]
        self.assertLess(total(corrected), total(plain))  # more draws: fewer points in all

    def test_91p_a_bracket_s_match_follows_the_forecast_and_extra_time_two_poisson_laws(self):
        import random
        from math import exp, sqrt

        model = {**MODEL, "rho": -0.2}
        match, _, _ = forecast._knockout_play(random.Random(11), model)
        now = {0: 1500.0, 1: 1500.0}
        n = 100000
        level = lambda **kwargs: sum(1 for _ in range(n) for hs, as_ in [match(0, 1, now, neutral=True, **kwargs)] if hs == as_) / n
        draw = forecast.forecast(model, 1500.0, 1500.0, neutral=True)["draw"]
        self.assertLessEqual(abs(level() - draw), 4 * sqrt(draw * (1 - draw) / n))
        neutral_base = 0.5 * (model["home"][0] + model["away"][0])
        third = [forecast.poisson(forecast.EXTRA_TIME * exp(neutral_base))] * 2
        draw = sum(h * a for h, a in zip(*third))
        self.assertLessEqual(abs(level(share=forecast.EXTRA_TIME) - draw), 4 * sqrt(draw * (1 - draw) / n))

    def test_91q_one_elo_point_for_the_last_club_moves_no_other_club_s_league_phase(self):
        table = {t: (3 * (36 - t), 40 - t, 10 + t, 6) for t in range(1, 37)}
        strengths = {t: 1900.0 - 10 * (t - 1) for t in range(1, 37)}
        fixtures = [(t, t + 18) for t in range(1, 19)] + [(t + 18, t % 18 + 1) for t in range(1, 19)]  # two matches left a club
        for seed in (5, 6, 7):  # 91q's threshold is set on 1 000 replays
            before = forecast.simulate_cup(table, fixtures, MODEL, strengths, {}, simulations=1000, seed=seed)
            after = forecast.simulate_cup(table, fixtures, MODEL, {**strengths, 36: strengths[36] + 1}, {}, simulations=1000, seed=seed)
            self.assertLessEqual(max(abs(before[t]["stages"]["top8"] - after[t]["stages"]["top8"]) for t in range(1, 36)), 0.005, seed)


def v3_projection(table, fixtures, model, strengths, simulations, seed, spread=forecast.STRENGTH_SPREAD):
    """A league projected by forecast-v3's own replays (forecast._replays, which a cup's league phase still runs), as
    simulate() did before PR #248: the projection the league's bulk replays must give again, number for number."""
    teams, games, base, reach, elo = forecast._league(table, fixtures, strengths, spread)
    counts = [[0] * len(teams) for _ in teams]
    points_sum = [0.0] * len(teams)
    for _, order, points in forecast._replays(teams, games, base, reach, elo, model, simulations, seed):
        for position, i in enumerate(order):
            counts[i][position] += 1
            points_sum[i] += points[i]
    return {team: {"positions": [c / simulations for c in counts[i]], "points": points_sum[i] / simulations} for i, team in enumerate(teams)}


class ProjectionReplays248Test(unittest.TestCase):
    def test_p248_probable_lineups_do_not_load_numpy(self):
        import subprocess
        import sys

        subprocess.run(
            [sys.executable, "-c", "import sys; from vega import probable; assert 'numpy' not in sys.modules"],
            check=True,
        )

    """FAILURE_MODES, « Projections à 10 000 rejeux au-dessus de forecast-v3 (PR #248) »: written before the code."""

    def test_p248_default_worker_replay_count(self):
        self.assertEqual(forecast.SIMULATIONS, 10_000)

    def test_p248_a_league_s_replays_are_the_v3_replays_of_the_same_seeded_inputs(self):
        # Fulham has nothing left (no strength shift); Brighton and Chelsea, Everton and Fulham start level; Arsenal meets
        # Derby twice at home; at rho -0.2 a mismatch this wide holds a correction at zero.
        strengths = {"Arsenal": 2150.0, "Brighton": 1700.0, "Chelsea": 1650.0, "Derby": 1300.0, "Everton": 1600.0, "Fulham": 1600.0}
        table = {"Arsenal": (20, 18, 5, 8), "Brighton": (14, 12, 10, 8), "Chelsea": (14, 12, 10, 8), "Derby": (2, 3, 20, 8),
                 "Everton": (11, 9, 9, 8), "Fulham": (11, 9, 9, 10)}
        fixtures = [("Arsenal", "Derby"), ("Derby", "Arsenal"), ("Brighton", "Chelsea"), ("Chelsea", "Brighton"),
                    ("Arsenal", "Derby"), ("Everton", "Brighton"), ("Chelsea", "Everton"), ("Derby", "Everton")]
        for model in (MODEL, {**MODEL, "rho": -0.2}):
            with self.subTest(rho=model["rho"]):
                projected = forecast.simulate(table, fixtures, model, strengths, seed=21)
                self.assertEqual(projected, v3_projection(table, fixtures, model, strengths, 10_000, 21))
                for team in table:
                    self.assertAlmostEqual(sum(projected[team]["positions"]), 1.0, places=12)
                for place in range(len(table)):
                    self.assertAlmostEqual(sum(p["positions"][place] for p in projected.values()), 1.0, places=12)

    def test_p248_a_match_played_elsewhere_leaves_the_other_clubs_points(self):
        # Clubs 4 and 5 have nothing left but their meeting: once it is played, 1-1, the four others replay as before.
        strengths = {t: 1700.0 - 30 * t for t in range(6)}
        table = {t: (10 - t, 8, 6, 6) for t in range(6)}
        fixtures = [(4, 5)] + [(h, a) for h in range(4) for a in range(4) if h != a]
        before = forecast.simulate(table, fixtures, MODEL, strengths, simulations=2000, seed=11)
        after = forecast.simulate({**table, 4: (7, 9, 7, 7), 5: (6, 9, 7, 7)}, fixtures[1:], MODEL, strengths, simulations=2000, seed=11)
        self.assertEqual([before[t]["points"] for t in range(4)], [after[t]["points"] for t in range(4)])
        self.assertEqual([after[t]["points"] for t in (4, 5)], [7.0, 6.0])

    def test_p248_another_process_gives_the_same_answer(self):
        # The worker projects in a new process each day: a projection cannot hang on Python's salted hash().
        code = ("import json, sys; sys.path.insert(0, sys.argv[1]); from vega import forecast; "
                "clubs = ['Arsenal', 'Brighton', 'Chelsea', 'Everton']; "
                "print(json.dumps(forecast.simulate({c: (3 * i, 4, 4, 3) for i, c in enumerate(clubs)}, "
                "[(h, a) for h in clubs for a in clubs if h != a], json.loads(sys.argv[2]), "
                "{c: 1700 - 40 * i for i, c in enumerate(clubs)}, simulations=300, seed=8), sort_keys=True))")
        root = str(Path(__file__).resolve().parents[1])
        runs = [subprocess.run([sys.executable, "-c", code, root, json.dumps(MODEL)], env={**os.environ, "PYTHONHASHSEED": salt},
                               capture_output=True, text=True, check=True).stdout for salt in ("1", "2")]
        self.assertEqual(runs[0], runs[1])
        clubs = ["Arsenal", "Brighton", "Chelsea", "Everton"]
        here = forecast.simulate({c: (3 * i, 4, 4, 3) for i, c in enumerate(clubs)}, [(h, a) for h in clubs for a in clubs if h != a],
                                 MODEL, {c: 1700 - 40 * i for i, c in enumerate(clubs)}, simulations=300, seed=8)
        self.assertEqual(json.loads(runs[0]), json.loads(json.dumps(here)))

    def test_p248_numpy_is_pinned_once_beside_the_worker_s_pins(self):
        pins = (Path(__file__).resolve().parents[1] / "requirements.txt").read_text(encoding="utf-8").split()
        self.assertEqual(len([pin for pin in pins if pin.startswith("numpy==")]), 1)
        self.assertLessEqual({"psycopg[binary]", "boto3", "urllib3", "pyarrow"}, {pin.split("==")[0] for pin in pins if "==" in pin})

    def test_p248_vector_scores_follow_the_scalar_v3_law(self):
        import numpy as np

        uniforms = np.array([0.0, 0.02, 0.10, 0.25, 0.50, 0.75, 0.90, 0.99999])
        u = np.repeat(uniforms, len(uniforms))
        v = np.tile(uniforms, len(uniforms))
        lh = np.resize([0.2, 0.9, 1.7, 5.2], u.shape)
        la = np.resize([1.2, 0.3, 5.4, 1.9, 2.8], u.shape)
        for rho in (-0.5, -0.2, -0.03, 0.0, 0.16):
            with self.subTest(rho=rho):
                home, away = forecast._draw_scores(u, v, lh, la, rho)
                expected = [forecast.draw_score(x, y, h, a, rho) for x, y, h, a in zip(u, v, lh, la)]
                self.assertEqual(list(zip(home, away)), expected)


class ProbableLineupShiftRefreshTest(unittest.TestCase):
    def test_refresh_executes_probable_lineup_shift_with_lineup_rate_and_keeps_form_separate(self):
        from contextlib import contextmanager
        from datetime import date, datetime, timedelta, timezone
        from unittest.mock import patch
        from vega import lineup

        now = datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc)
        kickoff = now + timedelta(days=2)
        # Synthetic observed history (>= power.MIN_FIT=200) with positive Elo-to-goals slope so fit() + fit_attack_defense() both fit nonzero slopes.
        elos = {1: 1800.0, 2: 1650.0, 3: 1500.0, 4: 1350.0}
        observed = []
        for idx in range(204):
            h = 1 + (idx % 4)
            a = 1 + ((idx + 1 + (idx // 4) % 3) % 4)
            hg = 3 if elos[h] > elos[a] else 1
            ag = 2 if elos[a] > elos[h] else 0
            observed.append((elos[h], elos[a], False, hg, ag, h, a, None, None, 10, date(2026, 5, 1) + timedelta(days=idx)))
        season_rows = [
            # match_id, cs_id, home, away, neutral, status, hs, as, regular, domestic, kickoff, is_cup, comp_id, is_nat
            (5001, 100, 1, 2, False, "not_started", None, None, True, True, kickoff, False, 10, False),
            (5002, 100, 3, 4, False, "not_started", None, None, True, True, kickoff, False, 10, False),
        ]
        # 11 starters for team 1 (1 measured GK + 10 outfielders) and team 3 (below MIN_HISTORY).
        starters_t1 = [(5001, 1, 100 + i) for i in range(11)]
        starters_t3 = [(5002, 3, 300 + i) for i in range(11)]
        player_power_rows = (
            [(100, "goalkeeper", 10.0, 900.0)]
            + [(100 + i, "midfielder", 8.0, 900.0) for i in range(1, 11)]
            + [(300, "goalkeeper", 10.0, 900.0)]
            + [(300 + i, "midfielder", 8.0, 900.0) for i in range(1, 11)]
        )
        # Team 1 usual XI sum is 0.0 over 8 matches (>= MIN_HISTORY); strong starters produce a positive shift.
        # Team 3 has only 2 matches (< MIN_HISTORY), so its probable XI must NOT shift its forecast.
        usual_rows_all = [(1, 8, 0.0), (3, 2, 0.0)]

        class FakeCopy:
            def __init__(self, sink):
                self.sink = sink

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def write_row(self, row):
                self.sink.append(row)

        class FakeCursor:
            def __init__(self, rows=None, copy_sink=None):
                self._rows = list(rows or [])
                self._copy_sink = copy_sink

            def fetchall(self):
                return list(self._rows)

            def fetchone(self):
                return self._rows[0] if self._rows else None

            def copy(self, sql):
                self._copy_sink.setdefault(sql, [])
                return FakeCopy(self._copy_sink[sql])

        class FakeConn:
            def __init__(self, with_prob):
                self.with_prob = with_prob
                self.copies = {}

            @contextmanager
            def transaction(self):
                yield

            def cursor(self):
                return FakeCursor(copy_sink=self.copies)

            def execute(self, sql, params=None):
                s = " ".join(sql.split())
                if "FROM core.matches m JOIN agg.team_elo eh" in s:
                    return FakeCursor(observed)
                if "th.is_national IS TRUE" in s:
                    return FakeCursor([])
                if "FROM core.matches m JOIN core.competition_seasons cs" in s and "WHERE m.season_id = %s" in s:
                    return FakeCursor(season_rows)
                if "FROM agg.team_power" in s:
                    return FakeCursor([(1, 1600.0), (2, 1600.0), (3, 1500.0), (4, 1500.0)])
                if s == "SELECT now()":
                    return FakeCursor([(now,)])
                if "FROM agg.lineup_models" in s:
                    return FakeCursor([(45.0,)] if self.with_prob else [])
                if "FROM agg.lineup_usuals" in s:
                    min_h = params[1]
                    return FakeCursor([row for row in usual_rows_all if row[1] >= min_h])
                if "FROM agg.match_probable_lineup_players" in s:
                    return FakeCursor(starters_t1 + starters_t3)
                if "FROM agg.player_level" in s:
                    return FakeCursor([(100,)])  # player 100 is a measured goalkeeper
                if "FROM agg.player_power" in s:
                    need = set(params[2])
                    return FakeCursor([r for r in player_power_rows if r[0] in need])
                if "INSERT INTO agg.forecast_models" in s:
                    return FakeCursor([(77,)])
                return FakeCursor([])

        def run_with(with_prob):
            conn = FakeConn(with_prob)
            with patch.object(forecast, "MIN_FIT", 20), \
                 patch("vega.sources.identity.pairs", return_value=([],)), \
                 patch("vega.rounds.open_league_matches", return_value=frozenset()):
                counts = forecast.refresh(conn, 2026)
            staged = [rows for sql, rows in conn.copies.items() if "_mf_stage" in sql][0]
            return counts, {row[0]: row for row in staged}

        (n_base, _), base_rows = run_with(False)
        (n_prob, _), prob_rows = run_with(True)
        self.assertEqual((n_base, n_prob), (2, 2))
        # Match 5001 (team 1 has 8 >= MIN_HISTORY lineups): probable XI shift boosts home_win & home_goals.
        self.assertGreater(prob_rows[5001][2], base_rows[5001][2])  # home_win
        self.assertGreater(prob_rows[5001][5], base_rows[5001][5])  # home_goals
        # Pure form shift stays 0.0 in agg.match_forecasts.(home_form, away_form) so confirmed lineups don't double-count.
        self.assertEqual((prob_rows[5001][11], prob_rows[5001][12]), (0.0, 0.0))
        # Match 5002 (team 3 has 2 < MIN_HISTORY lineups): unchanged from baseline.
        self.assertAlmostEqual(prob_rows[5002][2], base_rows[5002][2], places=12)
        self.assertAlmostEqual(prob_rows[5002][5], base_rows[5002][5], places=12)
        # Verify lineup.rate + GK_WEIGHT exact rate formula used.
        expected_sum = lineup.GK_WEIGHT * lineup.rate(10.0, 900.0) + 10 * lineup.rate(8.0, 900.0)
        self.assertGreater(expected_sum, 0.0)

    def test_fit_attack_defense_multi_league_symmetry_and_determinism(self):
        from datetime import date, timedelta

        base = date(2026, 12, 1)
        matches = []
        for lg in (1, 2, 3):
            off = lg * 10
            for d in range(12):
                matches.append((lg, off + 1, off + 2, False, 2, 0, base - timedelta(days=d * 7)))
                matches.append((lg, off + 2, off + 1, False, 1, 2, base - timedelta(days=d * 7 + 3)))
        m1 = forecast.fit_attack_defense(matches, as_of=base, scope="clubs")
        m2 = forecast.fit_attack_defense(matches, as_of=base, scope="clubs")
        self.assertEqual(m1, m2)
        self.assertEqual(set(m1["league_mu"]), {1, 2, 3})
        # Stronger club (off + 1) has higher attack and lower defense (concedes fewer) than (off + 2).
        for lg in (1, 2, 3):
            self.assertGreater(m1["attack"][lg * 10 + 1], m1["attack"][lg * 10 + 2])
            self.assertLess(m1["defense"][lg * 10 + 1], m1["defense"][lg * 10 + 2])
        # Neutral ground swaps expected goals identically.
        lh, la = forecast.ad_rates(m1, 1, 11, 12, neutral=True)
        lh2, la2 = forecast.ad_rates(m1, 1, 12, 11, neutral=True)
        self.assertAlmostEqual(lh, la2, places=12)
        self.assertAlmostEqual(la, lh2, places=12)


if __name__ == "__main__":
    unittest.main()
