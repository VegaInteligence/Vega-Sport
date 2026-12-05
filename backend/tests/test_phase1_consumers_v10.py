"""Strict TDD tests for GH #410 / VI-214 (Phase 1.2 backend consumers on Score Vega v10 + RDS).

Written BEFORE implementing Phase 1.2 changes, directly from docs/FAILURE_MODES_GH410_PHASE1_CONSUMERS.md.
"""

from datetime import date, timedelta
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from vega import breakout, forecast, lineup, returns, team_fit


FORECAST_MODEL = {"home": (0.26, 0.93), "away": (0.32, 0.91), "rho": -0.03}


class LineupV2Test(unittest.TestCase):
    def test_p12_1a_ewma_usual_uses_current_rates_so_unchanged_xi_has_zero_deviation(self):
        # Same XI plays 8 matches; player 1's own rate rises each match.
        # Old v1 averaged stale past sums, creating a spurious positive deviation even when XI never changed.
        matches = [(m, 1, 2, 0.0, 1, 1) for m in range(1, 9)]
        starters = {}
        appearances = {}
        for m in range(1, 9):
            starters[(m, 1)] = list(range(101, 112))
            starters[(m, 2)] = list(range(201, 212))
            appearances[m] = (
                [(101, "goalkeeper", 90.0, 0.0), (201, "goalkeeper", 90.0, 0.0)]
                + [(p, "central_midfielder", 90.0, 2.0 if p == 102 else 0.0) for p in range(102, 112)]
                + [(p, "central_midfielder", 90.0, 0.0) for p in range(202, 212)]
            )
        kept, _, _ = lineup.deviations(matches, appearances, starters, {})
        self.assertEqual(lineup.MODEL_VERSION, "lineup-v2")
        self.assertTrue(len(kept) >= 2)
        for _, dev, _, _ in kept:
            self.assertAlmostEqual(dev, 0.0, places=9)

    def test_p12_1b_measured_goalkeeper_enters_lineup_sum_while_unmeasured_does_not(self):
        measured = [(1, "goalkeeper", 3.0, 900.0, True)] + [(1, "central_midfielder", 0.0, 900.0, True)] * 10
        unmeasured = [(1, "goalkeeper", 3.0, 900.0, False)] + [(1, "central_midfielder", 0.0, 900.0, True)] * 10
        sum_m = lineup.side_sums(measured)[1]
        sum_u = lineup.side_sums(unmeasured)[1]
        self.assertGreater(sum_m, 0.0)
        self.assertAlmostEqual(sum_u, 0.0, places=9)

    def test_p12_1c_exact_league_opponents_avoids_jensen_bias(self):
        # Heterogeneous league: mean opponent is 1500, but actual opponents are polarized [1250, 1250, 1750, 1750].
        opps = [1250.0, 1250.0, 1750.0, 1750.0]
        mean_opp = sum(opps) / len(opps)
        exact_pts = lineup.points_against_league(FORECAST_MODEL, 1750.0, opps, shift=0.0)
        mean_pts = lineup.points(FORECAST_MODEL, 1750.0, mean_opp, shift=0.0)
        manual_exact = sum(lineup.points(FORECAST_MODEL, 1750.0, o, shift=0.0) for o in opps) / len(opps)
        self.assertAlmostEqual(exact_pts, manual_exact, places=12)
        self.assertNotAlmostEqual(exact_pts, mean_pts, places=3)
        # replace() accepts list of opponent Elos directly
        shift, gain = lineup.replace(FORECAST_MODEL, 44.8, 1750.0, opps, 0.3, 0.0)
        expected_gain = lineup.points_against_league(FORECAST_MODEL, 1750.0, opps, shift) - exact_pts
        self.assertAlmostEqual(gain, expected_gain, places=12)


class BreakoutV3Test(unittest.TestCase):
    def test_p12_2_version_and_exceedance_probability_and_sql_contract(self):
        self.assertEqual(breakout.MODEL_VERSION, "breakout-v3")
        # At threshold: P(theta >= threshold) = 0.5
        self.assertAlmostEqual(breakout.exceedance_probability(8.0, 450.0, 8.0), 0.5, places=6)
        # Above threshold: more minutes => strictly higher certainty (exceedance probability)
        p_low_min = breakout.exceedance_probability(11.0, 270.0, 8.0)
        p_high_min = breakout.exceedance_probability(11.0, 900.0, 8.0)
        self.assertGreater(p_high_min, p_low_min)
        self.assertTrue(0.5 < p_low_min < p_high_min < 1.0)
        # SQL uses v10 agg.player_level.own, unified birth_date coalesce, and universe partitioning
        self.assertIn("agg.player_level", breakout.FLAG)
        self.assertIn("provider_players", breakout.FLAG)
        self.assertIn("universe", breakout.FLAG)


class ReturnsV3Test(unittest.TestCase):
    def test_p12_3a_transfermarkt_anchoring_club_match_indexing_and_role_split(self):
        self.assertEqual(returns.MODEL_VERSION, "returns-v3")
        start = date(2026, 1, 3)
        weeks = [start + timedelta(days=7 * i) for i in range(25)]
        clubs = {1: weeks}
        # Player 1 (outfield): plays weeks 0..7, injured weeks 8..13, back week 14 (30m), DNP week 15 (0m), plays week 16 (60m).
        seq_out = [(weeks[w], 1, 90) for w in range(8)] + [(weeks[14], 1, 30), (weeks[16], 1, 60)]
        # Player 2 (goalkeeper): plays weeks 0..7, suspended weeks 8..13, back week 14 (90m), week 15 (90m).
        seq_gk = [(weeks[w], 1, 90) for w in range(8)] + [(weeks[14], 1, 90), (weeks[15], 1, 90)]
        absences = {
            1: [("injury", weeks[8], weeks[13])],
            2: [("suspension", weeks[8], weeks[13])],
        }
        r1 = returns.returns_of(seq_out, clubs, absences=absences[1])
        self.assertEqual(len(r1), 1)
        self.assertEqual(r1[0]["absence_source"], "injury")
        # Strictly as-of safe: a future injury starting AFTER return must NOT tag this return.
        r1_future = returns.returns_of(seq_out, clubs, absences=[("injury", weeks[18], weeks[20])])
        self.assertEqual(r1_future[0]["absence_source"], "lineup_gap")
        # Club-match indexing counts DNP week 15 as 0 minutes on match_no = 2!
        minimum, returns.MIN_RETURNS = returns.MIN_RETURNS, 1
        try:
            pts = returns.curve_by_role(
                {1: seq_out, 2: seq_gk},
                clubs,
                roles={1: "central_midfielder", 2: "goalkeeper"},
                absences=absences,
            )
            # Outfield: match 1 = 30m, match 2 = 0m (DNP!), match 3 = 60m
            self.assertAlmostEqual(pts[("30_59", 1, "outfield")][1], 30.0)
            self.assertAlmostEqual(pts[("30_59", 2, "outfield")][1], 0.0)
            self.assertAlmostEqual(pts[("30_59", 3, "outfield")][1], 60.0)
            # Goalkeeper separated into its own role_group
            self.assertAlmostEqual(pts[("30_59", 1, "goalkeeper")][1], 90.0)
        finally:
            returns.MIN_RETURNS = minimum


class TeamFitV2Test(unittest.TestCase):
    def test_p12_4a_universe_split_separate_effort_denominators_and_unified_cards(self):
        self.assertEqual(team_fit.MODEL_VERSION, "team-fit-v2")
        # Universe split: 30 men with values 0..29, 30 women with values 100..129.
        # Lowest woman (100) must get ~2nd centile among women, NOT 100th centile pooled with men!
        rows = [("men", "centre_back", float(i)) for i in range(30)] + [("women", "centre_back", 100.0 + i) for i in range(30)]
        centiles = team_fit.cohort_centiles(rows)
        self.assertEqual(centiles[0], round(100 * 0.5 / 30))
        self.assertEqual(centiles[30], round(100 * 0.5 / 30))

        # Separate denominators: distance known in 6 matches, running known in ONLY 2 matches (500 each), sprints None in all.
        # running_p90 must be 500 (over 180 mins), NOT 166.7 (over 540 mins), and sprints_p90 must be None (NOT 0.0!).
        stats = []
        for m in range(1, 7):
            run = 500.0 if m <= 2 else None
            stats.append((1, 10, m, 90, 10, 20, 3, 1, 1, 2, 1, 1, 2, 1, 10000.0, run, None))
            stats.append((2, 10, m, 90, 30, 20, 3, 1, 1, 2, 1, 1, 2, 1, 10000.0, 400.0, 10.0))
        raw = {r[0]: r for r in team_fit.players_of(stats, [(10, m, 50.0) for m in range(1, 7)], [], [(1, "winger"), (2, "winger")])}
        built = {r[0]: r for r in team_fit.rows_of(list(raw.values()))}
        idx_run = team_fit.COLUMNS.index("running_p90") - 1
        idx_spr = team_fit.COLUMNS.index("sprints_p90") - 1
        self.assertAlmostEqual(built[1][idx_run], 500.0, places=3)
        self.assertIsNone(built[1][idx_spr])

        # SQL _POINTS uses bool_or deduplication (second_yellow + red_card = 3, not 1+2+2=5) and event coverage filter
        self.assertIn("bool_or", team_fit._POINTS)
        self.assertIn("second_yellow", team_fit._POINTS)


if __name__ == "__main__":
    unittest.main()
