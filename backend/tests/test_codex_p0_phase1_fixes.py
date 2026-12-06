"""TDD tests for Codex review fixes (Lot B: PRs #405, #406, #412, #413).

Documented in docs/FAILURE_MODES_CODEX_BACKEND_P0_P1.md.
"""

from datetime import date
import inspect
from pathlib import Path
import unittest

from vega import award, breakout, calculator, forecast, level, lineup, open_matchday_restore, probable, returns, team_fit
from tools import evaluate_level, evaluate_xg

ROOT = Path(__file__).resolve().parents[1]


class TestCodexPR405(unittest.TestCase):
    def test_cb_405_1_opta_prestige_includes_caf_cl_and_migration_208(self):
        self.assertEqual(award.family_of(opta_key="CAF_CL"), "caf_champions_league")
        self.assertAlmostEqual(award.COMPETITION_VALUE["caf_champions_league"], 0.16)
        self.assertIn("CAF_CL", award.OPTA_PRESTIGE)
        self.assertGreater(award.OPTA_PRESTIGE["CAF_CL"], 1.0)
        self.assertIn("208_codex_p0_phase1_fixes.sql", open_matchday_restore.REVIEWED_SCHEMAS)
        sql = (ROOT / "sql" / "208_codex_p0_phase1_fixes.sql").read_text(encoding="utf-8")
        self.assertIn("CAF_CL", sql)

    def test_cb_405_2_panna_ingest_refreshes_final_third_for_opta_only_matches(self):
        src = (ROOT / "vega" / "panna" / "ingest.py").read_text(encoding="utf-8")
        # Preserves PitchAPI values during upsert, then updates Opta-only rows where no PitchAPI match link exists.
        self.assertIn("SET passes_into_final_third = u.", src)
        idx = src.index("SET passes_into_final_third = u.")
        snippet = src[idx:idx + 700]
        self.assertIn("provider = 'pitchapi'", snippet)
        self.assertIn("NOT EXISTS", snippet)

    def test_cb_405_3_migration_208_refreshes_performance_distribution(self):
        sql = (ROOT / "sql" / "208_codex_p0_phase1_fixes.sql").read_text(encoding="utf-8")
        self.assertIn("agg.refresh_performance_distribution", sql)


class TestCodexPR406(unittest.TestCase):
    def test_cb_406_1_forecast_refresh_ignores_neutral_bool_in_strength_check(self):
        src = inspect.getsource(forecast.refresh)
        self.assertNotIn("for team in game", src)
        self.assertIn("for home, away, *_ in games", src)

    def test_cb_406_2_and_4_opta_fallback_spot_canonical_sides_and_coarse_defender(self):
        # Opta ingest assigns coarse pos=32 to EVERY Defender regardless of side.
        # Right defender with coarse pos=32 MUST land on right (y=0.88), left on left (y=0.12), centre in middle (y=0.50).
        _, _, y_right = probable._opta_fallback_spot(32, None, None, "Defender", "Right", None)
        _, _, y_left = probable._opta_fallback_spot(32, None, None, "Defender", "Left", None)
        _, _, y_centre = probable._opta_fallback_spot(32, None, None, "Defender", "Centre", None)
        self.assertAlmostEqual(y_right, 0.88)
        self.assertAlmostEqual(y_left, 0.12)
        self.assertAlmostEqual(y_centre, 0.50)

        # When pos is None, synthesized position_id must match panna/catalog.py:
        # Left defender = 32, Right defender = 38, Centre defender = 35; Left WB = 51, Right WB = 59.
        pos_ld, _, y_ld = probable._opta_fallback_spot(None, None, None, "Defender", "Left", None)
        pos_rd, _, y_rd = probable._opta_fallback_spot(None, None, None, "Defender", "Right", None)
        pos_lwb, _, y_lwb = probable._opta_fallback_spot(None, None, None, "Wing Back", "Left", None)
        pos_rwb, _, y_rwb = probable._opta_fallback_spot(None, None, None, "Wing Back", "Right", None)
        self.assertEqual((pos_ld, y_ld), (32, 0.12))
        self.assertEqual((pos_rd, y_rd), (38, 0.88))
        self.assertEqual((pos_lwb, y_lwb), (51, 0.12))
        self.assertEqual((pos_rwb, y_rwb), (59, 0.88))

        # When side is empty and canonical ID is already known, 32/51 -> left (0.12), 38/59 -> right (0.88).
        self.assertAlmostEqual(probable._opta_fallback_spot(32, None, None, None, None, None)[2], 0.12)
        self.assertAlmostEqual(probable._opta_fallback_spot(38, None, None, None, None, None)[2], 0.88)
        self.assertAlmostEqual(probable._opta_fallback_spot(51, None, None, None, None, None)[2], 0.12)
        self.assertAlmostEqual(probable._opta_fallback_spot(59, None, None, None, None, None)[2], 0.88)

    def test_cb_406_3_migration_208_club_squad_excludes_quarantined_valuations(self):
        sql = (ROOT / "sql" / "208_codex_p0_phase1_fixes.sql").read_text(encoding="utf-8")
        self.assertIn("CREATE OR REPLACE FUNCTION api.club_squad", sql)
        idx = sql.index("FROM core.player_market_values x")
        snippet = sql[idx:idx + 500]
        self.assertIn("x.source = 'transfermarkt'", snippet)
        self.assertIn("x.value_eur >= 0", snippet)
        self.assertIn("ops.provider_links", snippet)
        self.assertIn("quarantined_at IS NOT NULL", snippet)

    def test_cb_406_5_game_state_has_et_excludes_direct_shootout(self):
        self.assertNotIn("home_penalty_score IS NOT NULL", calculator.GAME_STATE_GOALS_SQL)
        self.assertIn("m.home_score_et IS NOT NULL OR m.away_score_et IS NOT NULL", calculator.GAME_STATE_GOALS_SQL)


class TestCodexPR412(unittest.TestCase):
    def test_cb_412_1_conjugate_component_shrinkage_wired_into_levels_and_read_inputs(self):
        # Build two centre-forwards with IDENTICAL per-90 finishing_execution (+0.25 goals/npxg) and npxg rate,
        # but Player 1 has small sample (180 min, 0.8 npxG) while Player 2 has huge sample (3600 min, 24.0 npxG).
        # With conjugate component shrinkage wired in, Player 2 MUST outscore Player 1 in finishing talent
        # even when cell block_sums/block_minutes are identical per-minute or when components carry prior shrinkage.
        def mk_cell(mins):
            c = level.empty_cell()
            c[level.MINUTES] = mins
            for b in range(level.NB):
                c[level.BLOCK_MINUTES + b] = mins
                c[level.BLOCK_SUMS + b] = 0.0
            return c

        now = {
            (1, level.CENTRE_FORWARD, 10): mk_cell(180.0),
            (2, level.CENTRE_FORWARD, 10): mk_cell(3600.0),
            (3, level.CENTRE_FORWARD, 10): mk_cell(2700.0),
            (4, level.CENTRE_FORWARD, 10): mk_cell(2700.0),
        }
        now_components = {
            (1, level.CENTRE_FORWARD, 10): {
                "npxg": [1.6, 0.8, 0.8, 180.0],
                "shots_on_target": [4.0, 2.0, 2.0, 180.0],
                "finishing_execution": [0.4, 0.8, 0.68, 180.0],  # +50% over npxG on tiny sample
            },
            (2, level.CENTRE_FORWARD, 10): {
                "npxg": [32.0, 16.0, 16.0, 3600.0],
                "shots_on_target": [80.0, 40.0, 40.0, 3600.0],
                "finishing_execution": [8.0, 16.0, 13.6, 3600.0],  # +50% over npxG on huge sample
            },
            (3, level.CENTRE_FORWARD, 10): {
                "npxg": [12.0, 12.0, 12.0, 2700.0],
                "shots_on_target": [30.0, 30.0, 30.0, 2700.0],
                "finishing_execution": [0.0, 12.0, 10.2, 2700.0],
            },
            (4, level.CENTRE_FORWARD, 10): {
                "npxg": [6.0, 12.0, 12.0, 2700.0],
                "shots_on_target": [15.0, 30.0, 30.0, 2700.0],
                "finishing_execution": [-4.0, 12.0, 10.2, 2700.0],
            },
        }
        refs = {
            "lam": {(pos, b): 3000.0 for pos in level.OUTFIELD for b in range(level.NB)},
            "sd": {(pos, b): 1.0 for pos in level.OUTFIELD for b in range(level.NB)},
            "prices": {pos: [level.E * w for w in level.announced(pos)] for pos in level.OUTFIELD},
            "rho": {(near, b): 0.5 for near in (True, False) for b in range(level.NB)},
            "delta": {(near, b): 0.0 for near in (True, False) for b in range(level.NB)},
        }
        people = {
            pid: {"share": 0.8, "club": 0.0, "league_level": 0.0, "dominance": 0.0, "universe": "men", "reference": True, "eligible": True}
            for pid in (1, 2, 3, 4)
        }
        out = level.levels(now, {}, refs, people, now_components=now_components)
        fin_small = out[1]["positions"][level.CENTRE_FORWARD]["talents"][0]
        fin_large = out[2]["positions"][level.CENTRE_FORWARD]["talents"][0]
        fin_avg = out[3]["positions"][level.CENTRE_FORWARD]["talents"][0]
        fin_poor = out[4]["positions"][level.CENTRE_FORWARD]["talents"][0]
        self.assertGreater(fin_large, fin_small, "3600-min sustained finishing must outrank 180-min identical rate")
        self.assertGreater(fin_small, fin_avg, "positive small sample still above average")
        self.assertGreater(fin_avg, fin_poor, "average player outranks poor finisher")

        # Also check read_inputs selects c.components and power.py passes before_components to level.season
        self.assertIn("c.components", inspect.getsource(level.read_inputs))
        self.assertIn("before_components", inspect.getsource(level.season))
        self.assertIn("before_components", (ROOT / "vega" / "power.py").read_text(encoding="utf-8"))

    def test_cb_412_2_evaluate_xg_uses_shot_no_not_s_id(self):
        self.assertNotIn("s.id", evaluate_xg.DB_SHOTS_SQL)
        self.assertIn("s.shot_no", evaluate_xg.DB_SHOTS_SQL)

    def test_cb_412_3_start_shares_includes_zero_start_club_stint(self):
        # Club A (team 1): 5 verified 11-starter matches, player 1 starts all 5 (450 min) -> share 1.0
        # Club B (team 2): 5 verified 11-starter matches, player 1 comes off bench in all 5 (450 min, 0 starts) -> share 0.0
        # Minutes-weighted share across Club A and Club B MUST be 0.5, NOT 1.0!
        rows = []
        for m in range(1, 6):
            for p in range(1, 12):
                rows.append({"match_id": m, "team_id": 1, "player_id": p, "minutes_played": 90.0, "is_starter": True, "national": False})
        for m in range(6, 11):
            for p in range(101, 112):
                rows.append({"match_id": m, "team_id": 2, "player_id": p, "minutes_played": 90.0, "is_starter": True, "national": False})
            rows.append({"match_id": m, "team_id": 2, "player_id": 1, "minutes_played": 90.0, "is_starter": False, "national": False})
        shares = level.start_shares(rows)
        self.assertAlmostEqual(shares[1], 0.5, places=4)

    def test_cb_412_4_evaluate_level_splits_by_season_not_row_count(self):
        self.assertIn("a.season_id", evaluate_level.DB_PANEL_SQL)
        # Single-season panel: NO earlier season exists, so walk-forward must NOT fit beta_scale on future/same-season rows.
        single_season = {
            "schema": evaluate_level.SCHEMA,
            "provenance": {"kind": "synthetic"},
            "players": [
                {
                    "season_id": 2024,
                    "player_id": i,
                    "position": "centre_forward",
                    "team_id": str(i % 4),
                    "moved": False,
                    "s1": {"own": float(i - 5), "league_elo": 1650.0, "club_elo": 1700.0, "start_share": 0.8, "minutes": 1800.0},
                    "s2": {"own": float(i - 5), "league_elo": 1650.0, "club_elo": 1700.0, "start_share": 0.8, "minutes": 1800.0, "target_level": float(i) * 3.0},
                }
                for i in range(1, 11)
            ],
        }
        rep = evaluate_level.report(single_season)
        # With only 1 season in panel, beta_scale cannot leak from same-season split -> must be 0.0 and evaluate all 10 rows.
        self.assertEqual(rep["walk_forward"]["v10_scale_challenger"]["beta_scale"], 0.0)
        self.assertEqual(rep["walk_forward"]["v10"]["n"], 10)

        # Synthetic multi-season generator must emit multiple distinct season_id values and split strictly by season_id.
        syn = evaluate_level.synthetic(seed=42, n_players=120)
        seasons = {p["season_id"] for p in syn["players"]}
        self.assertGreaterEqual(len(seasons), 2)
        rep_syn = evaluate_level.report(syn)
        self.assertGreater(rep_syn["walk_forward"]["v10"]["n"], 0)
        self.assertLess(rep_syn["walk_forward"]["v10"]["n"], len(syn["players"]))

    def test_cb_412_5_cup_matches_preserve_domestic_league_context(self):
        # Real Madrid (team 1, Elo 1950) plays in La Liga (comp 10, Elo 1650) AND Champions League (comp 99, not in league_elos).
        # In the cup match, league_c must reflect La Liga (1650 -> +0.375) and dominance (1950 - 1650)/400 = +0.75, NOT 0!
        from vega import power
        stat_keys = {
            spec[0] for specs in power.OUTFIELD_BLOCKS.values() for spec in specs
        } | {
            spec[3] for specs in power.OUTFIELD_BLOCKS.values() for spec in specs if len(spec) > 3 and spec[3]
        }
        base_row = {k: None for k in stat_keys}
        rows = [
            {
                **base_row,
                "match_id": 1, "competition_id": 10, "competition_season_id": 10, "team_id": 1, "player_id": 1,
                "role": "centre_forward", "position_id": 105, "minutes_played": 90.0, "is_starter": True, "national": False,
                "own_elo": 1950.0, "opponent_elo": 1600.0, "delta": -0.875,
                "npxg": 0.6, "np_goals": 1.0, "shots_on_target": 2.0, "touches": 40.0,
            },
            {
                **base_row,
                "match_id": 2, "competition_id": 99, "competition_season_id": 99, "team_id": 1, "player_id": 1,
                "role": "centre_forward", "position_id": 105, "minutes_played": 90.0, "is_starter": True, "national": False,
                "own_elo": 1950.0, "opponent_elo": 1900.0, "delta": -0.125,
                "npxg": 0.5, "np_goals": 0.0, "shots_on_target": 1.0, "touches": 35.0,
            },
        ]
        reading = level.read(rows, league_elos={10: 1650.0})
        self.assertAlmostEqual(reading["league_level"][1], (1650.0 - 1500.0) / 400.0, places=5)
        self.assertAlmostEqual(reading["dominance"][1], (1950.0 - 1650.0) / 400.0, places=5)


class TestCodexPR413(unittest.TestCase):
    def test_cb_413_2_lineup_read_passes_measured_gks(self):
        src = inspect.getsource(lineup.read)
        self.assertIn("agg.player_level", src)
        self.assertIn("measured_gks", src)

    def test_cb_413_5_breakout_legacy_fallback_excludes_players_already_in_v10(self):
        # Legacy fallback branch must exclude any player_id already emitted by the v10 branch (even if position != legacy role).
        self.assertIn("lv2.player_id = p.player_id", breakout._SOURCE_CTE)

    def test_cb_413_7_returns_absences_does_not_fabricate_start_from_absent_since(self):
        self.assertNotIn("absent_since", returns.ABSENCES)
        self.assertIn("start_date IS NOT NULL", returns.ABSENCES)

    def test_cb_413_8_returns_current_counts_trailing_dnps_through_today(self):
        # Player misses 40 days, returns on day 100 (plays 30 min), then club plays 5 more matches (days 103..115) where player is DNP.
        # Today = day 116 -> club has played 6 matches since return (> MATCHES_BACK=5), so current() MUST return None!
        # And if club only played 2 more matches (total 3 <= 5), matches_back MUST be 3 and minutes_back = (30 + 0 + 0) / 3 = 10.0!
        base = date(2026, 1, 1)
        from datetime import timedelta
        team_dates = {
            1: [base + timedelta(days=d) for d in (1, 8, 15, 22, 29, 36, 43, 50, 57, 64, 71, 78, 85, 100, 103, 106, 109, 112, 115, 118, 121, 124)]
        }
        # Pre-absence regular appearances: 4 matches of 90 min, then absent 40+ days, returns day 100 for 30 min.
        apps = [
            (base + timedelta(days=1), 1, 90),
            (base + timedelta(days=8), 1, 90),
            (base + timedelta(days=15), 1, 90),
            (base + timedelta(days=22), 1, 90),
            (base + timedelta(days=100), 1, 30),
        ]
        # 2 trailing DNPs by day 107 -> 3 club matches since return: [30, 0, 0]
        cur_mid = returns.current(apps, team_dates, base + timedelta(days=107))
        self.assertIsNotNone(cur_mid)
        self.assertEqual(cur_mid["matches_back"], 3)
        self.assertAlmostEqual(cur_mid["minutes_back"], 10.0, places=3)

        # 8 trailing DNPs by day 125 -> 9 club matches since return > MATCHES_BACK (8) -> None
        cur_late = returns.current(apps, team_dates, base + timedelta(days=125))
        self.assertIsNone(cur_late)

    def test_cb_413_9_team_fit_card_denominators_use_event_covered_minutes_only(self):
        # Player 1 plays 10 matches of 90 min (900 min total):
        # - 5 matches are event-covered (450 min, 2 yellow cards = 2 card points -> raw 0.40/90)
        # - 5 matches are NOT event-covered (450 min, 0 cards visible)
        # With event-covered denominators, team_points must be computed over covered minutes (450), NOT 900,
        # and player's card minutes (450) < DISCIPLINE_MINUTES (900) so discipline index must be None!
        def stat_row(player, team, match, mins):
            # player, team, match, mins, 6 shares (touches..), tackles, interceptions, recoveries, fouls, dist, run, sprints
            return (player, team, match, mins, 50, 40, 5, 1, 1, 2, 2, 1, 3, 1, 10000, 1000, 10)

        stats = [stat_row(1, 10, m, 90) for m in range(1, 11)] + [stat_row(2, 10, m, 90) for m in range(1, 11)]
        possession = [(10, m, 50.0) for m in range(1, 11)]
        points = [(1, 1, 1), (2, 1, 1), (1, 2, 2)]  # covered matches 1..5 only
        roles = [(1, "central_midfielder", "men"), (2, "central_midfielder", "men")]
        covered = {1, 2, 3, 4, 5}
        raw = team_fit.players_of(stats, possession, points, roles, covered_matches=covered)
        # Team covered minutes = 2 players * 5 matches * 90 = 900; team points = 4 -> 90 * 4 / 900 = 0.40 (NOT 0.20!)
        p1_raw = [r for r in raw if r[0] == 1][0]
        team_points_idx = 4 + 3 * len(team_fit.SHARES) + 11
        self.assertAlmostEqual(p1_raw[team_points_idx], 0.4, places=5)
        rows = team_fit.rows_of(raw)
        p1_row = [r for r in rows if r[0] == 1][0]
        # p1 only has 450 event-covered minutes (< DISCIPLINE_MINUTES=900), so discipline_index (idx -4) must be None
        # (wait: fouls_p90 is known on 900 min so discipline_index uses fouls ratio if cards_ratio is None — wait:
        # check cards_p90: when covered_minutes < DISCIPLINE_MINUTES, cards_p90 or cards_ratio must use covered_minutes!)
        # Specifically, player 1's card rate uses covered minutes 450, NOT 900!
        # team_points = 0.4, role mean = 90 * 4 / 900 = 0.4, p1 shrunk_rate(2, 450, 0.4) = (2 + 4) / ((450+900)/90) = 6/15 = 0.40
        # Whereas with uncovered 900 min bug: team_points = 0.2, role mean = 0.2, shrunk_rate(2, 900, 0.2) = (2+2)/20 = 0.20!
        cards_p90 = p1_row[team_fit.COLUMNS.index("card_points_p90") - 1]
        self.assertAlmostEqual(cards_p90, 0.4, places=5)


if __name__ == "__main__":
    unittest.main()
