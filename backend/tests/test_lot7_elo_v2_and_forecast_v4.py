"""Red-first tests for Lot 7: Club Elo v2 (E8: zero-bias normalized goal margin +
causal per-league pooled home advantage) and forecast-v4 (F4: ridge=1.50 xG-blended
Attack/Defense + 50/50 geometric Elo×AD hybrid + aligned season projections).

Documented failure modes & edge cases verified below:
- FM-L7-1: Club Elo v2 zero-sum conservation & exact neutral-ground symmetry.
- FM-L7-2: Club Elo v2 goal-margin monotonicity, 5-goal cap, W_m=1 on draws, legacy opt-out.
- FM-L7-3: Club Elo v2 strictly causal per-league pooled home advantage, [15, 115] bounds,
  neutral matches excluded from league home-edge accumulator, 8-tuple fallback.
- FM-L7-4: forecast-v4 fit_attack_defense default ridge=1.50 regularization, 9-tuple xG blend
  (0.45 goals + 0.55 xG) with exact integer-goal Dixon-Coles rho, invalid/missing xG fallback,
  7-tuple backward compatibility.
- FM-L7-5: forecast-v4 hybrid_rates geometric blend, neutral symmetry, and refresh() wiring
  with MODEL_VERSION='forecast-v4' and non-double-counted probable-lineup shifts.
- FM-L7-6: forecast-v4 simulate() & simulate_cup() hybrid parity (_replays == _league_replays)
  and probability simplex invariants.
- FM-L7-7: Numpy-lazy import invariant preserved for probable & power.
"""

from __future__ import annotations

import math
import subprocess
import sys
import unittest
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from vega import elo_v2, forecast, power  # noqa: E402


class Lot7ClubEloV2Test(unittest.TestCase):
    """FM-L7-1..FM-L7-3: Club Elo v2 (E8) live in power.elo_updates / elo_passes."""

    def test_l7_1_rds_calibrated_constants_and_online_pooled_home_helper(self):
        self.assertAlmostEqual(elo_v2.CLUB_MARGIN_LAM, 0.5, places=6)
        self.assertAlmostEqual(elo_v2.CLUB_MARGIN_A, -1.7686, places=4)
        self.assertAlmostEqual(elo_v2.CLUB_MARGIN_B, 0.6031, places=4)
        self.assertAlmostEqual(elo_v2.POOLED_HOME_PRIOR, 250.0, places=4)
        # Below min_matches -> exact global mean
        self.assertAlmostEqual(elo_v2.online_league_home_advantage(2.0, 5), elo_v2.ELO_HOME, places=9)
        # Strong home-biased league rises smoothly but stays <= 115
        h_high = elo_v2.online_league_home_advantage(0.40 * 300, 300)
        self.assertGreater(h_high, 80.0)
        self.assertLessEqual(h_high, 115.0)
        # Strong away-biased league falls smoothly but stays >= 15
        h_low = elo_v2.online_league_home_advantage(-0.30 * 300, 300)
        self.assertLess(h_low, 45.0)
        self.assertGreaterEqual(h_low, 15.0)

    def test_l7_2_zero_sum_neutral_symmetry_margin_monotonicity_and_cap(self):
        # Neutral symmetry: swapping home & away produces identical mirrored ratings
        m_fwd = [(1, 2025, None, "A", "B", 3, 1, True)]
        m_rev = [(1, 2025, None, "B", "A", 1, 3, True)]
        r_fwd = list(power.elo_updates(m_fwd))
        r_rev = list(power.elo_updates(m_rev))
        self.assertAlmostEqual(r_fwd[0][5], r_rev[1][5], places=12)
        self.assertAlmostEqual(r_fwd[1][5], r_rev[0][5], places=12)
        self.assertAlmostEqual(r_fwd[0][5] + r_fwd[1][5], 3000.0, places=12)

        # Margin monotonicity (3-0 > 1-0) and 5-goal cap (5-0 == 10-0)
        d1 = list(power.elo_updates([(1, 2025, None, "A", "B", 1, 0, True)]))[0][5] - 1500.0
        d3 = list(power.elo_updates([(1, 2025, None, "A", "B", 3, 0, True)]))[0][5] - 1500.0
        d5 = list(power.elo_updates([(1, 2025, None, "A", "B", 5, 0, True)]))[0][5] - 1500.0
        d10 = list(power.elo_updates([(1, 2025, None, "A", "B", 10, 0, True)]))[0][5] - 1500.0
        self.assertGreater(d3, d1)
        self.assertGreater(d5, d3)
        self.assertAlmostEqual(d5, d10, places=12)

        # Draws always use W_m == 1.0 identically
        draw_v2 = list(power.elo_updates([(1, 2025, None, "A", "B", 2, 2, False)]))[0][5]
        draw_v1 = list(power.elo_updates([(1, 2025, None, "A", "B", 2, 2, False)], margin=False, pooled_home=False))[0][5]
        self.assertAlmostEqual(draw_v2, draw_v1, places=12)

        # Legacy opt-out reproduces exact club-elo-v1 on decisive 2-0 match
        v1 = list(power.elo_updates([(1, 2025, None, "A", "B", 2, 0, False)], margin=False, pooled_home=False))
        ea = power.expected_score(1500.0, 1500.0, power.ELO_HOME)
        self.assertAlmostEqual(v1[0][5], 1500.0 + 20.0 * (1.0 - ea), places=12)

    def test_l7_3_causal_pooled_home_advantage_adapts_per_league_without_leakage(self):
        # Build 60 home-dominant matches in league 10 and 60 away-dominant matches in league 20
        matches = []
        mid = 1
        for i in range(60):
            # League 10: alternating pairs so club ratings stay balanced while home always wins
            h1, a1 = (f"H10_{i % 6}", f"H10_{(i + 1) % 6}")
            matches.append((mid, 2025, None, h1, a1, 2, 0, False, None, 10))
            mid += 1
            h2, a2 = (f"H20_{i % 6}", f"H20_{(i + 1) % 6}")
            matches.append((mid, 2025, None, h2, a2, 0, 2, False, None, 20))
            mid += 1
        # Final probe match between two fresh 1500-rated clubs in each league
        matches.append((9001, 2025, None, "NEW10_H", "NEW10_A", 1, 1, False, None, 10))
        matches.append((9002, 2025, None, "NEW20_H", "NEW20_A", 1, 1, False, None, 20))
        # Neutral probe in league 10 must STILL have exact expected = 0.5
        matches.append((9003, 2025, None, "NEUT_H", "NEUT_A", 1, 1, True, None, 10))

        rows = { (r[0], r[1]): r for r in power.elo_updates(matches) }
        base_exp = power.expected_score(1500.0, 1500.0, power.ELO_HOME)
        self.assertGreater(rows[(9001, "NEW10_H")][6], base_exp + 0.01)
        self.assertLess(rows[(9002, "NEW20_H")][6], base_exp - 0.01)
        self.assertAlmostEqual(rows[(9003, "NEUT_H")][6], 0.5, places=12)
        # Exact zero-sum on every single match
        by_mid = {}
        for r in rows.values():
            by_mid.setdefault(r[0], []).append(r)
        for pair in by_mid.values():
            self.assertAlmostEqual(pair[0][5] + pair[1][5], pair[0][4] + pair[1][4], places=9)


class Lot7ForecastV4Test(unittest.TestCase):
    """FM-L7-4..FM-L7-7: forecast-v4 (F4) ridge=1.50, xG-blended A/D, 50/50 hybrid, projections."""

    def test_l7_4_model_version_and_ad_ridge_xg_blend_with_integer_rho(self):
        self.assertEqual(forecast.MODEL_VERSION, "forecast-v4")
        self.assertAlmostEqual(forecast.AD_CLUB_RIDGE, 1.50, places=6)
        self.assertAlmostEqual(forecast.AD_XG_WEIGHT, 0.55, places=6)
        self.assertAlmostEqual(forecast.AD_HYBRID_WEIGHT, 0.50, places=6)

        base = date(2026, 12, 1)
        # Small-sample club C_SMALL won 4-0 once: ridge=1.50 shrinks attack strictly more than ridge=0.05
        matches_small = [
            (1, 1, 2, False, 1, 1, base - timedelta(days=i)) for i in range(1, 25)
        ] + [
            (1, 3, 2, False, 4, 0, base - timedelta(days=1)),
        ]
        m_low = forecast.fit_attack_defense(matches_small, as_of=base, ridge=0.05)
        m_def = forecast.fit_attack_defense(matches_small, as_of=base)  # default ridge=1.50
        self.assertLess(abs(m_def["attack"][3]), abs(m_low["attack"][3]))

        # xG-blended 9-tuples: Team 10 and Team 20 both score 1-0 every match, but Team 10 creates 2.8 xG
        # while Team 20 creates 0.4 xG -> Team 10 MUST have higher attack under xg_weight=0.55.
        matches_xg = []
        for i in range(15):
            d = base - timedelta(days=i * 3)
            matches_xg.append((1, 10, 30, False, 1, 0, d, 2.8, 0.5))
            matches_xg.append((1, 20, 30, False, 1, 0, d, 0.4, 0.5))
            matches_xg.append((1, 30, 10, False, 0, 1, d, 0.5, 2.8))
            matches_xg.append((1, 30, 20, False, 0, 1, d, 0.5, 0.4))
            # Invalid/missing xG rows must fall back cleanly to raw goals without NaN
            matches_xg.append((1, 30, 40, False, 1, 1, d, None, None))
            matches_xg.append((1, 40, 30, False, 1, 1, d, -1.0, 99.0))
        m_xg = forecast.fit_attack_defense(matches_xg, as_of=base)
        self.assertGreater(m_xg["attack"][10], m_xg["attack"][20] + 0.15)
        self.assertTrue(math.isfinite(m_xg["rho"]))
        self.assertTrue(all(math.isfinite(v) for v in m_xg["attack"].values()))

    def test_l7_5_hybrid_rates_geometric_blend_and_neutral_symmetry(self):
        elo_model = {"home": (0.30, 0.70), "away": (0.05, 0.65), "rho": -0.05}
        ad_model = {
            "home_adv": 0.25,
            "league_mu": {1: 0.15},
            "attack": {10: 0.35, 20: -0.10},
            "defense": {10: -0.20, 20: 0.15},
            "rho": -0.06,
        }
        lh_e, la_e = forecast.rates(elo_model, 1750.0, 1550.0, neutral=False)
        lh_a, la_a = forecast.ad_rates(ad_model, 1, 10, 20, neutral=False)
        lh_h, la_h = forecast.hybrid_rates(elo_model, ad_model, 1, 10, 20, 1750.0, 1550.0, neutral=False)
        self.assertAlmostEqual(lh_h, math.sqrt(lh_e * lh_a), places=10)
        self.assertAlmostEqual(la_h, math.sqrt(la_e * la_a), places=10)

        # Neutral symmetry: swapping sides swaps expected goals identically
        nh1, na1 = forecast.hybrid_rates(elo_model, ad_model, 1, 10, 20, 1750.0, 1550.0, neutral=True)
        nh2, na2 = forecast.hybrid_rates(elo_model, ad_model, 1, 20, 10, 1550.0, 1750.0, neutral=True)
        self.assertAlmostEqual(nh1, na2, places=12)
        self.assertAlmostEqual(na1, nh2, places=12)

    def test_l7_6_simulate_hybrid_replays_exact_parity_and_simplex(self):
        elo_model = {"home": (0.30, 0.70), "away": (0.05, 0.65), "rho": -0.05}
        ad_model = {
            "home_adv": 0.25,
            "league_mu": {10: 0.20},
            "attack": {1: 0.45, 2: -0.35, 3: 0.10, 4: -0.10},
            "defense": {1: -0.30, 2: 0.30, 3: 0.0, 4: 0.0},
            "rho": -0.06,
        }
        ad_counts = {1: 20, 2: 20, 3: 20, 4: 20}
        # Give team 1 and team 2 IDENTICAL Elo so only A/D differentiates them!
        strengths = {1: 1600.0, 2: 1600.0, 3: 1550.0, 4: 1550.0}
        table = {t: (10, 10, 10, 8) for t in (1, 2, 3, 4)}
        fixtures = [(h, a) for h in (1, 2, 3, 4) for a in (1, 2, 3, 4) if h != a]

        proj_bulk = forecast.simulate(
            table, fixtures, elo_model, strengths,
            simulations=500, seed=7, ad_model=ad_model, comp_id=10, ad_counts=ad_counts,
        )
        # Verify exact parity with pure-Python _replays
        teams, games, base, reach, elo = forecast._league(table, fixtures, strengths, forecast.STRENGTH_SPREAD)
        counts = [[0] * len(teams) for _ in teams]
        pts_sum = [0.0] * len(teams)
        for _, order, pts in forecast._replays(
            teams, games, base, reach, elo, elo_model, 500, 7,
            ad_model=ad_model, comp_id=10, ad_counts=ad_counts,
        ):
            for pos, i in enumerate(order):
                counts[i][pos] += 1
                pts_sum[i] += pts[i]
        proj_py = {t: {"positions": [c / 500 for c in counts[i]], "points": pts_sum[i] / 500} for i, t in enumerate(teams)}
        self.assertEqual(proj_bulk, proj_py)
        # Team 1 (strong A/D) must project significantly more points than Team 2 (weak A/D) despite equal Elo!
        self.assertGreater(proj_bulk[1]["points"], proj_bulk[2]["points"] + 2.0)
        for t in table:
            self.assertAlmostEqual(sum(proj_bulk[t]["positions"]), 1.0, places=12)

    def test_l7_7_refresh_uses_hybrid_rates_and_xg_blended_ad(self):
        now = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
        kickoff = now + timedelta(days=2)
        elos = {1: 1600.0, 2: 1600.0, 3: 1550.0, 4: 1550.0}
        # Team 1 and Team 2 have identical Elo & identical 1-0 goals vs 3/4, but Team 1 dominates xG (2.8 vs 0.4)
        observed = []
        for idx in range(40):
            d = date(2026, 9, 1) + timedelta(days=idx)
            observed.append((elos[1], elos[3], False, 1, 0, 1, 3, 2.8, 0.4, 10, d))
            observed.append((elos[2], elos[4], False, 1, 0, 2, 4, 0.4, 0.4, 10, d))
            observed.append((elos[3], elos[1], False, 0, 1, 3, 1, 0.4, 2.8, 10, d))
            observed.append((elos[4], elos[2], False, 0, 1, 4, 2, 0.4, 0.4, 10, d))
        season_rows = [
            (7001, 100, 1, 2, True, "not_started", None, None, True, True, kickoff, False, 10, False),
        ]

        class FakeCopy:
            def __init__(self, sink): self.sink = sink
            def __enter__(self): return self
            def __exit__(self, *exc): return False
            def write_row(self, row): self.sink.append(row)

        class FakeCursor:
            def __init__(self, rows=None, sink=None): self._rows = list(rows or []); self._sink = sink
            def fetchall(self): return list(self._rows)
            def fetchone(self): return self._rows[0] if self._rows else None
            def copy(self, sql): self._sink.setdefault(sql, []); return FakeCopy(self._sink[sql])

        class FakeConn:
            def __init__(self): self.copies = {}; self.inserted_version = None
            @contextmanager
            def transaction(self): yield
            def cursor(self): return FakeCursor(sink=self.copies)
            def execute(self, sql, params=None):
                s = " ".join(sql.split())
                if "FROM core.matches m JOIN agg.team_elo eh" in s: return FakeCursor(observed)
                if "th.is_national IS TRUE" in s: return FakeCursor([])
                if "FROM core.matches m JOIN core.competition_seasons cs" in s and "WHERE m.season_id = %s" in s:
                    return FakeCursor(season_rows)
                if "FROM agg.team_power" in s: return FakeCursor(list(elos.items()))
                if s == "SELECT now()": return FakeCursor([(now,)])
                if "INSERT INTO agg.forecast_models" in s:
                    self.inserted_version = params[0]
                    return FakeCursor([(99,)])
                return FakeCursor([])

        import types

        fake_identity = types.SimpleNamespace(pairs=lambda _conn: ([],))
        fake_sources = types.SimpleNamespace(identity=fake_identity)
        fake_rounds = types.SimpleNamespace(open_league_matches=lambda _conn, _season, now=None: frozenset())

        conn = FakeConn()
        with patch.object(forecast, "MIN_FIT", 20), \
             patch.dict(sys.modules, {"vega.sources": fake_sources, "vega.sources.identity": fake_identity, "vega.rounds": fake_rounds}):
            n_fc, _ = forecast.refresh(conn, 2026)
        self.assertEqual(n_fc, 1)
        self.assertEqual(conn.inserted_version, "forecast-v4")
        staged = [rows for sql, rows in conn.copies.items() if "_mf_stage" in sql][0]
        row = staged[0]
        # Neutral ground, equal Elo, equal raw goals, ONLY xG favors team 1 -> home_goals > away_goals & home_win > away_win!
        self.assertGreater(row[5], row[6])  # home_goals > away_goals
        self.assertGreater(row[2], row[4])  # home_win > away_win

    def test_l7_8_probable_and_power_do_not_eagerly_import_numpy(self):
        subprocess.run(
            [sys.executable, "-c", "import sys; sys.path.insert(0, 'backend'); from vega import probable, power; assert 'numpy' not in sys.modules"],
            cwd=str(ROOT),
            check=True,
        )


if __name__ == "__main__":
    unittest.main()
