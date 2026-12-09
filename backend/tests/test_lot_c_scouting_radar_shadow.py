"""Lot C (Commercial B2B Scouting & Transfer Radar) tests: Choice-EB exclusion, fair value, breakout-v4, team-fit-v3, and PG 18 E2E."""

from __future__ import annotations

from datetime import date, datetime, timezone
import os
import unittest

from vega import ctthssm, lem_sync, scouting_radar


class ScoutingRadarUnitTest(unittest.TestCase):
    def test_choice_eb_strictly_excluded_from_skill_and_breakout(self):
        """Choice EB (empirically null on transfers, p=0.559) must have ZERO influence on scouting skill or breakout-v4."""
        base_recs = [
            {"player_id": 1, "role": "winger", "arrival_eb": 0.45, "choice_eb": 0.01, "ctthssm_impact": 0.20, "live_own_v11": 6.0},
            {"player_id": 2, "role": "winger", "arrival_eb": 0.15, "choice_eb": 0.90, "ctthssm_impact": -0.05, "live_own_v11": 1.0},
            {"player_id": 3, "role": "goalkeeper", "gk_theta_eb": 0.22, "choice_eb": -0.50, "ctthssm_impact": 0.10, "live_own_v11": 3.0},
        ]
        mut_recs = [dict(r, choice_eb=999.0 if r["player_id"] == 2 else -999.0) for r in base_recs]
        s_base = scouting_radar.compute_composite_scouting_skill(base_recs)
        s_mut = scouting_radar.compute_composite_scouting_skill(mut_recs)
        self.assertEqual(s_base, s_mut)
        self.assertGreater(s_base[1], s_base[2])

        p_hi = scouting_radar.breakout_v4_probability(
            observed_own=7.0, own_threshold=5.0, minutes=900, arrival_eb=0.55, arrival_threshold=0.30, arrival_se=0.08
        )
        p_lo = scouting_radar.breakout_v4_probability(
            observed_own=1.0, own_threshold=5.0, minutes=900, arrival_eb=0.05, arrival_threshold=0.30, arrival_se=0.08
        )
        self.assertGreater(p_hi, 0.80)
        self.assertLess(p_lo, 0.20)

    def test_union_injury_days_24m_and_fair_value_undervalued_detection(self):
        as_of = date(2026, 3, 15)
        days = scouting_radar.union_injury_days_24m(
            [
                (date(2025, 1, 1), date(2025, 1, 20)),   # 20d
                (date(2025, 1, 10), date(2025, 1, 30)),  # overlaps -> union 30d
                (date(2026, 3, 20), date(2026, 4, 1)),   # future -> excluded!
            ],
            as_of,
        )
        self.assertEqual(days, 30)

        # Synthetic 10-player cohort: MV roughly scales with skill, except player 99 is massively undervalued!
        recs = []
        skills = {}
        for i in range(1, 11):
            sk = (i - 5.5) * 0.6
            skills[i] = sk
            recs.append({
                "player_id": i, "role": "winger", "age_years": 22.0,
                "league_level_z": 0.5, "injury_days_24m": 10,
                "market_value_eur": int((5.0 + 3.0 * i) * 1e6),
            })
        # Undervalued gem: top skill (+2.8), cheap MV (4M EUR)
        skills[99] = 2.8
        recs.append({
            "player_id": 99, "role": "winger", "age_years": 21.0,
            "league_level_z": 0.5, "injury_days_24m": 0,
            "market_value_eur": 4_000_000,
        })
        preds, r2 = scouting_radar.fit_fair_value_model(recs, skills)
        self.assertIsNotNone(r2)
        self.assertGreater(preds[99], 4_000_000)

    def test_team_fit_v3_replacement_ranking(self):
        # Train tiny CT-THSSM where 101 > 150 > 199
        engine = ctthssm.CTTHSSMEngine()
        engine.st_cr.ensure_and_advance("pa:101", 10, kappa=0.00085, q_inf=0.35, init_mean=0.45)
        engine.st_cr.ensure_and_advance("pd:101", 10, kappa=0.00085, q_inf=0.35, init_mean=0.20)
        engine.st_cr.ensure_and_advance("pa:150", 10, kappa=0.00085, q_inf=0.35, init_mean=0.65)
        engine.st_cr.ensure_and_advance("pd:150", 10, kappa=0.00085, q_inf=0.35, init_mean=0.30)
        engine.st_cr.ensure_and_advance("pa:199", 10, kappa=0.00085, q_inf=0.35, init_mean=-0.35)
        engine.st_cr.ensure_and_advance("pd:199", 10, kappa=0.00085, q_inf=0.35, init_mean=-0.20)
        h_xi = ["100", "101", "102", "103", "104", "105", "106", "107", "108", "109", "110"]
        a_xi = ["200", "201", "202", "203", "204", "205", "206", "207", "208", "209", "210"]
        ranked = scouting_radar.team_fit_v3_replacement_ranking(
            engine, 1, 2, "1", "2019-01-11", h_xi, a_xi,
            side="home", out_player_id="101",
            candidates=[
                {"player_id": "199", "name": "Weak Sub", "arrival_eb": -0.1, "market_value_eur": 5_000_000},
                {"player_id": "150", "name": "Star Target", "arrival_eb": 0.6, "market_value_eur": 20_000_000, "is_expiring_bosman": True},
            ],
        )
        self.assertEqual(ranked[0]["player_id"], "150")
        self.assertGreater(ranked[0]["delta_xpts"], 0.0)
        self.assertLess(ranked[1]["delta_xpts"], 0.0)


DSN = os.environ.get("VEGA_V2_AGG_TEST_DSN") or os.environ.get("VEGA_V2_TEST_DSN")


@unittest.skipUnless(DSN, "Set VEGA_V2_AGG_TEST_DSN or VEGA_V2_TEST_DSN to run Lot C PG 18 E2E tests")
class ScoutingRadarPgE2ETest(unittest.TestCase):
    def setUp(self):
        from template_base import fresh

        self.db = fresh(DSN)
        self.x = self.db.execute

    def tearDown(self):
        try:
            self.db.execute("DROP SCHEMA IF EXISTS api, ops, agg, core CASCADE")
        finally:
            self.db.close()

    def test_migration_229_refresh_shadow_xmin_and_reports(self):
        from vega.store import Store

        Store(self.db).season("2024/2025")
        self.x("INSERT INTO core.countries(code, name_fr) VALUES ('FRA', 'France') ON CONFLICT DO NOTHING")
        t1 = self.x("INSERT INTO core.teams(name, country_code) VALUES ('Lille', 'FRA') RETURNING id").fetchone()[0]

        pids = []
        for i in range(8):
            dob = "2004-06-01" if i < 3 else "1997-04-01"
            pid = self.x("INSERT INTO core.players(name, position_id, birth_date) VALUES (%s, 10, %s) RETURNING id", (f"Player{i}", dob)).fetchone()[0]
            pids.append(pid)
            self.x(
                "INSERT INTO core.player_market_values(player_id, valued_at, value_eur, source, as_of) VALUES (%s, '2024-10-01', %s, 'transfermarkt', '2024-10-01')",
                (pid, (3 + 4 * i) * 1_000_000),
            )
            self.x(
                "INSERT INTO core.player_contracts(player_id, team_id, start_date, end_date, source, as_of) VALUES (%s, %s, '2022-07-01', %s, 'transfermarkt', '2024-10-01')",
                (pid, t1, "2025-06-30" if i == 0 else "2028-06-30"),
            )

        # Seed Lot A CT-THSSM run & Lot B LEM run
        ct_run = self.x(
            "INSERT INTO agg.ctthssm_runs(version, arm_name, status, as_of_date) VALUES (%s, 'A0', 'published', '2024-11-01') RETURNING id",
            (ctthssm.MODEL_VERSION,),
        ).fetchone()[0]
        lem_run = self.x(
            "INSERT INTO agg.lem_runs(version, split, status) VALUES (%s, 'prod', 'published') RETURNING id",
            (lem_sync.MODEL_VERSION,),
        ).fetchone()[0]
        for idx, pid in enumerate(pids):
            # Make Player0 (U23 + expiring Bosman + cheap 3M EUR) the highest Arrival EB + CT-THSSM talent!
            arr = 0.85 if idx == 0 else (0.10 + 0.05 * idx)
            ct_off = 0.35 if idx == 0 else (-0.05 + 0.03 * idx)
            self.x(
                "INSERT INTO agg.ctthssm_player_states(run_id, player_id, last_team_id, mu_off, mu_def, sd_off, sd_def) "
                "VALUES (%s, %s, %s, %s, 0.05, 0.15, 0.15)",
                (ct_run, pid, t1, ct_off),
            )
            self.x(
                "INSERT INTO agg.player_lem_season(season_id, player_id, source, n_matches, n_actions, arrival_raw_per_100, arrival_eb_per_100, "
                "choice_raw_per_100, choice_eb_per_100, residual_raw_per_100, residual_eb_per_100, total_epv_eb_per_100, "
                "epv_non_shot_arrival_raw_per_100, epv_non_shot_arrival_eb_per_100, epv_def_raw_per_100, epv_def_eb_per_100, se_arrival, run_id) "
                "VALUES (2024, %s, %s, 15, 700, %s, %s, 0, 0, 0, 0, %s, %s, %s, 0.05, 0.04, 0.07, %s)",
                (pid, lem_sync.SOURCE_LABEL, arr, arr, arr, arr * 0.5, arr * 0.5, lem_run),
            )

        as_of = date(2024, 11, 15)
        now_t = datetime(2024, 11, 15, 12, 0, tzinfo=timezone.utc)
        res1 = scouting_radar.refresh_shadow(self.db, 2024, as_of_date=as_of, now=now_t)
        self.assertFalse(res1["reused_run"])
        self.assertEqual(res1["players_scored"], 8)
        self.assertIsNotNone(res1["valuation_r2"])

        # Strict shadow check: live agg.player_breakouts remains untouched!
        self.assertEqual(self.x("SELECT count(*) FROM agg.player_breakouts").fetchone()[0], 0)

        xmin1 = self.x("SELECT xmin::text FROM agg.scouting_value_radar WHERE season_id = 2024 AND player_id = %s", (pids[0],)).fetchone()[0]
        res2 = scouting_radar.refresh_shadow(self.db, 2024, as_of_date=as_of, now=now_t)
        self.assertTrue(res2["reused_run"])
        xmin2 = self.x("SELECT xmin::text FROM agg.scouting_value_radar WHERE season_id = 2024 AND player_id = %s", (pids[0],)).fetchone()[0]
        self.assertEqual(xmin1, xmin2)

        rep = scouting_radar.top_scouting_targets(self.db, 2024)
        self.assertEqual(rep["expiring_bosman_targets"][0]["player_id"], pids[0])
        self.assertEqual(rep["u23_breakout_v4_targets"][0]["player_id"], pids[0])
        self.assertGreater(rep["undervalued_targets"][0]["value_gap_pct"], 0.0)

        # Suspensions must NOT count toward injury_days_24m, whereas genuine injuries do
        self.x(
            "INSERT INTO core.player_injuries(player_id, kind, start_date, end_date, source, as_of) "
            "VALUES (%s, 'suspension', '2024-09-01', '2024-09-20', 'transfermarkt', '2024-10-01')",
            (pids[1],),
        )
        res3 = scouting_radar.refresh_shadow(self.db, 2024, as_of_date=as_of, now=now_t)
        self.assertTrue(res3["reused_run"])
        self.assertEqual(
            self.x("SELECT injury_days_24m FROM agg.scouting_value_radar WHERE season_id = 2024 AND player_id = %s", (pids[1],)).fetchone()[0],
            0,
        )

        # Updating only contract_expires_on (same player count & as_of_date) must mint a new run via content_fingerprint
        # and update pids[1] while leaving untouched players' xmin unchanged.
        xmin_p2_before = self.x("SELECT xmin::text FROM agg.scouting_value_radar WHERE season_id = 2024 AND player_id = %s", (pids[2],)).fetchone()[0]
        self.x(
            "UPDATE core.player_contracts SET end_date = '2027-06-30' WHERE player_id = %s",
            (pids[1],),
        )
        res4 = scouting_radar.refresh_shadow(self.db, 2024, as_of_date=as_of, now=now_t)
        self.assertFalse(res4["reused_run"])
        self.assertNotEqual(res4["run_id"], res1["run_id"])
        self.assertEqual(
            self.x("SELECT contract_expires_on FROM agg.scouting_value_radar WHERE season_id = 2024 AND player_id = %s", (pids[1],)).fetchone()[0],
            date(2027, 6, 30),
        )
        self.assertEqual(
            xmin_p2_before,
            self.x("SELECT xmin::text FROM agg.scouting_value_radar WHERE season_id = 2024 AND player_id = %s", (pids[2],)).fetchone()[0],
        )


if __name__ == "__main__":
    unittest.main()
