"""Evaluate forecasts saved before kick-off separately from reconstructed probabilities."""

from datetime import datetime, timedelta, timezone
import unittest

from tools import evaluate_forecast as ev


KICK = datetime(2026, 12, 10, 20, tzinfo=timezone.utc)


def logged(key, version="forecast-v4", country="GER", lead=timedelta(hours=1)):
    return dict(match=key, kickoff=KICK, computed_at=KICK - lead, competition="Bundesliga", country=country,
                home="A", away="B", home_goals=2, away_goals=1, home_win=.7, draw=.2, away_win=.1,
                expected_home=2, expected_away=1, rho=-.03, model_version=version)


class PublishedForecasts(unittest.TestCase):
    def test_compare_like_for_like_in_each_model_and_competition(self):
        rows = [logged("first", "forecast-v3"), logged("second"), logged("third", country="AUT"),
                logged("fourth"), logged("late", lead=timedelta(0)), logged("stale", lead=timedelta(days=16))]
        data = ev.from_log(rows)
        self.assertEqual(data["provenance"]["log"], {"rows": 6, "judged": 4, "stale": 2})
        data["matches"][1]["market"] = dict(home=.7, draw=.2, away=.1)
        data["matches"][3]["forecast"] = dict(home=.1, draw=.2, away=.7)
        report = ev.report(data)
        self.assertTrue(report["real_performance"])
        self.assertEqual(report["matches"], 4)
        self.assertEqual(report["market"]["matches"], 1)
        self.assertEqual(report["market"]["difference"]["log_loss"], 0)
        older, newer = report["by_model"]
        self.assertEqual((older["model_version"], older["matches"]), ("forecast-v3", 1))
        self.assertNotIn("market", older)
        self.assertEqual((newer["model_version"], newer["matches"]), ("forecast-v4", 3))
        self.assertEqual(newer["market"]["matches"], 1)
        comps = {part["country"]: part for part in newer["by_competition"]}
        self.assertEqual(set(comps), {"AUT", "GER"})
        self.assertNotIn("market", comps["AUT"])
        self.assertEqual(comps["GER"]["matches"], 2)
        pair = comps["GER"]["market"]
        self.assertEqual(pair["forecast"], pair["market"])
        self.assertNotEqual(pair["forecast"], comps["GER"]["forecast"])
        self.assertEqual(report, ev.report(data))

    def test_reconstructions_and_undated_legacy_files_cannot_establish_publication(self):
        data = ev.from_log([logged("one")])
        for kind in ("synthetic", "backtest", "kickoff-point"):
            data["provenance"]["kind"] = kind
            self.assertFalse(ev.report(data)["real_performance"], kind)
        data["provenance"]["kind"] = "log"
        data["matches"][0].pop("kickoff")
        self.assertFalse(ev.report(data)["real_performance"])

    def test_dated_snapshot_uses_only_pre_match_data_and_never_guesses_a_model(self):
        data = ev.from_log([logged("one")])
        data["provenance"] = {"kind": "snapshot", "description": "saved API response"}
        match = data["matches"][0]
        match.pop("model_version")
        report = ev.report(data)
        self.assertTrue(report["real_performance"])
        self.assertIsNone(report["by_model"][0]["model_version"])
        match["date"] = "2026-12-09"
        with self.assertRaises(ev.Rejected):
            ev.report(data)
        match["date"] = "2026-12-10"
        for stamp in (None, "invalid", "2026-12-10T18:00:00", "2026-12-10T21:00:00+01:00",
                      "2026-12-10T20:01:00Z", "2025-01-01T10:00:00Z"):
            match["computed_at"] = stamp
            with self.assertRaises(ev.Rejected, msg=str(stamp)):
                ev.report(data)
