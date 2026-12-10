"""A forecast read everywhere as it was published (FAILURE_MODES.md §92): the terms a forecast is written with
(vega/forecast.py), without a database. Written before the code. The base's cases are in test_models.py."""

from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from math import exp
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from vega import forecast

MODEL = {"home": (0.26, 0.93), "away": (0.32, 0.91), "rho": -0.03, "matches": 1000}
AD = {"league_mu": {7: 0.20}, "attack": {1: 0.35, 2: -0.10}, "defense": {1: -0.25, 2: 0.15}, "home_adv": 0.22, "rho": -0.08}


class PublishedTermsTest(unittest.TestCase):
    def test_92a_terms_of_the_elo_alone_change_nothing(self):
        terms = forecast.match_terms(MODEL, None, 7, 1, 2, 1700, 1600)
        self.assertEqual(terms, (MODEL["rho"], 1.0, 1.0))
        for home, away, neutral in ((1700, 1600, False), (1500, 1500, True), (2400, 1300, False)):
            self.assertEqual(forecast.forecast_with(MODEL, terms, home, away, neutral), forecast.forecast(MODEL, home, away, neutral))
        # No bound on the Elo's own expected goals: 2400 against 1300 at home is above 6.
        self.assertGreater(forecast.forecast_with(MODEL, terms, 2400, 1300)["home_goals"], 6.0)
        self.assertEqual(forecast.forecast_with(MODEL, None, 1700, 1600), forecast.forecast(MODEL, 1700, 1600))

    def test_92b_hybrid_terms_give_what_refresh_published(self):
        rho, home, away = forecast.match_terms(MODEL, AD, 7, 1, 2, 1700, 1600)
        hybrid = forecast.hybrid_rates(MODEL, AD, 7, 1, 2, 1700, 1600)
        elo = forecast.rates(MODEL, 1700, 1600)
        self.assertEqual(rho, AD["rho"])
        self.assertAlmostEqual(home, hybrid[0] / elo[0], places=12)
        self.assertAlmostEqual(away, hybrid[1] / elo[1], places=12)
        self.assertNotAlmostEqual(home, 1.0, places=2)
        # Strengths moved by a form and a line-up, home ground: the hybrid times exp(slope x the shifts' gap), as before.
        shifts = (35.0, -20.0)
        gap = (shifts[0] - shifts[1]) / 400
        f = forecast.forecast_with(MODEL, (rho, home, away), 1700 + shifts[0], 1600 + shifts[1])
        self.assertAlmostEqual(f["home_goals"], hybrid[0] * exp(MODEL["home"][1] * gap), places=10)
        self.assertAlmostEqual(f["away_goals"], hybrid[1] * exp(-MODEL["away"][1] * gap), places=10)
        grid = forecast.score_grid(f["home_goals"], f["away_goals"], AD["rho"])
        self.assertEqual((f["home"], f["draw"], f["away"]), forecast.outcome(grid))
        self.assertEqual(f["score"], forecast.likely_score(grid))
        # The hybrid's bounds hold on the published expected goals.
        high = forecast.forecast_with(MODEL, (rho, 9.0, 0.001), 1700, 1600)
        self.assertEqual((high["home_goals"], high["away_goals"]), (6.0, 0.05))

    def test_92c_on_neutral_ground_the_order_of_the_sides_changes_nothing(self):
        one = forecast.match_terms(MODEL, AD, 7, 1, 2, 1700, 1600, True)
        other = forecast.match_terms(MODEL, AD, 7, 2, 1, 1600, 1700, True)
        self.assertAlmostEqual(one[1], other[2], places=12)
        self.assertAlmostEqual(one[2], other[1], places=12)
        a = forecast.forecast_with(MODEL, one, 1700 + 40, 1600, True)
        b = forecast.forecast_with(MODEL, other, 1600, 1700 + 40, True)
        self.assertAlmostEqual(a["home_goals"], b["away_goals"], places=12)
        self.assertAlmostEqual(a["away_goals"], b["home_goals"], places=12)
        self.assertAlmostEqual(a["home"], b["away"], places=12)

    def test_92d_refresh_writes_each_forecast_s_terms(self):
        now = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
        kickoff = now + timedelta(days=2)
        elos = {1: 1600.0, 2: 1600.0, 3: 1550.0, 4: 1550.0, 5: 1500.0, 6: 1500.0}
        observed = []
        for idx in range(40):
            d = date(2026, 9, 1) + timedelta(days=idx)
            observed.append((elos[1], elos[3], False, 1, 0, 1, 3, 2.8, 0.4, 10, d))
            observed.append((elos[2], elos[4], False, 1, 0, 2, 4, 0.4, 0.4, 10, d))
            observed.append((elos[3], elos[1], False, 0, 1, 3, 1, 0.4, 2.8, 10, d))
            observed.append((elos[4], elos[2], False, 0, 1, 4, 2, 0.4, 0.4, 10, d))
        # 7001: two clubs the Attack/Defense fit knows, at home; 7002: two clubs it has never seen (the Elo alone).
        season_rows = [
            (7001, 100, 1, 2, False, "not_started", None, None, True, True, kickoff, False, 10, False),
            (7002, 100, 5, 6, False, "not_started", None, None, True, True, kickoff, False, 10, False),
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
            def __init__(self): self.copies = {}; self.statements = []
            @contextmanager
            def transaction(self): yield
            def cursor(self): return FakeCursor(sink=self.copies)
            def execute(self, sql, params=None):
                s = " ".join(sql.split())
                self.statements.append(s)
                if "FROM core.matches m JOIN agg.team_elo eh" in s: return FakeCursor(observed)
                if "th.is_national IS TRUE" in s: return FakeCursor([])
                if "FROM core.matches m JOIN core.competition_seasons cs" in s and "WHERE m.season_id = %s" in s:
                    return FakeCursor(season_rows)
                if "FROM agg.team_power" in s: return FakeCursor(list(elos.items()))
                if s == "SELECT now()": return FakeCursor([(now,)])
                if "INSERT INTO agg.forecast_models" in s: return FakeCursor([(99,)])
                return FakeCursor([])

        fake_identity = types.SimpleNamespace(pairs=lambda _conn: ([],))
        fake_sources = types.SimpleNamespace(identity=fake_identity)
        fake_rounds = types.SimpleNamespace(open_league_matches=lambda _conn, _season, now=None: frozenset())
        conn = FakeConn()
        with patch.object(forecast, "MIN_FIT", 20), \
             patch.dict(sys.modules, {"vega.sources": fake_sources, "vega.sources.identity": fake_identity, "vega.rounds": fake_rounds}):
            self.assertEqual(forecast.refresh(conn, 2026)[0], 2)
            # The pass's two fits, as it makes them.
            model = forecast.fit([row[:5] for row in observed])
            ad = forecast.fit_attack_defense(
                [(r[9], r[5], r[6], r[2], r[3], r[4], r[10], r[7], r[8]) for r in observed], as_of=now.date(),
                ridge=forecast.AD_CLUB_RIDGE, scope="clubs", xg_weight=forecast.AD_XG_WEIGHT)
        (sql, staged), = [(sql, rows) for sql, rows in conn.copies.items() if "_mf_stage" in sql]
        self.assertIn("model_id, rho, home_scale, away_scale", " ".join(sql.split()))
        rows = {row[0]: row for row in staged}
        # The hybrid match: the Attack/Defense fit's rho, scales that are not 1, and the numbers published before
        # (the hybrid at the two strengths alone, times exp(slope x the gap of the two forms)).
        hybrid = rows[7001]
        terms = forecast.match_terms(model, ad, 10, 1, 2, 1600.0, 1600.0)
        self.assertEqual(tuple(hybrid[-3:]), terms)
        self.assertEqual(terms[0], ad["rho"])
        self.assertNotAlmostEqual(terms[1], 1.0, places=2)
        lh, la = forecast.hybrid_rates(model, ad, 10, 1, 2, 1600.0, 1600.0)
        gap = (hybrid[11] - hybrid[12]) / 400
        self.assertAlmostEqual(hybrid[5], lh * exp(model["home"][1] * gap), places=10)
        self.assertAlmostEqual(hybrid[6], la * exp(-model["away"][1] * gap), places=10)
        self.assertEqual(tuple(hybrid[2:5]), forecast.outcome(forecast.score_grid(hybrid[5], hybrid[6], ad["rho"])))
        # The Elo-only match: the Elo fit's rho, 1 and 1, the Elo's forecast.
        plain = rows[7002]
        self.assertEqual(tuple(plain[-3:]), (model["rho"], 1.0, 1.0))
        self.assertEqual(plain[5], forecast.forecast(model, 1500.0 + plain[11], 1500.0 + plain[12])["home_goals"])
        # Written with the forecasts, the rows of forecasts gone removed, and the kept forecast reads their rho.
        written = [s for s in conn.statements if "INSERT INTO agg.match_forecast_terms" in s]
        self.assertEqual(len(written), 1)
        self.assertIn("FROM pg_temp._mf_stage", written[0])
        self.assertIn("(match_id, season_id, model_id, rho, home_scale, away_scale)", written[0])  # 92e′: the forecast's own model
        removed = [s for s in conn.statements if s.startswith("DELETE FROM agg.match_forecast_terms")]
        self.assertEqual(removed, [" ".join(forecast.TERMS_GONE.split())])
        self.assertIn("f.match_id = t.match_id AND f.model_id = t.model_id", removed[0])
        self.assertLess(conn.statements.index(removed[0]), conn.statements.index(written[0]))
        kept = [s for s in conn.statements if "INSERT INTO agg.match_forecast_log" in s]
        self.assertEqual(len(kept), 1)
        self.assertIn("coalesce(t.rho, o.rho)", kept[0])
        self.assertIn("LEFT JOIN agg.match_forecast_terms t ON t.match_id = f.match_id AND t.model_id = f.model_id", kept[0])


if __name__ == "__main__":
    unittest.main()
