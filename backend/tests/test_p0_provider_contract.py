"""TDD + PG18 integration tests for GH #401 / VI-209 (P0 provider contract).

Failure modes documented first in docs/FAILURE_MODES_GH401_PROVIDER_CONTRACT.md:
  - PC-1: Opta cups (cup_key IS NULL, kind='cup') excluded from agg.league_levels & league_level_seasons
          and never classified as LEAGUE in award.py, while retained in Elo & inter-league links, and
          legacy PitchAPI leagues (kind IS NULL) stay included.
  - PC-2: Opta position decoding (opta_position_id in Python & SQL) fixes defender:32 / wing back:35
          inversion, decodes side/formation accurately, aligns sub AM -> 'O', and power.PLAYER_MATCHES
          decodes Opta-only lineups while preserving PitchAPI tactical slots.
  - PC-3: progressive_carries / progressive_passes zero restoration in power.restore_zeros,
          passes_into_final_third coalesce from opta_player_match_extra in PLAYER_MATCHES, and
          own-goal credited-team normalization helper.
  - PC-4: agg.performance_values joins agg.match_zeros identically to api.player_appearances,
          eliminating false P0 percentiles on PitchAPI zeros & ensuring PitchAPI/Opta parity.
"""

from datetime import date, datetime, timezone
import os
from pathlib import Path
import sys
import unittest

import psycopg

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))

from template_base import fresh
from vega import award, level, power
from vega.panna import catalog as panna_catalog


DSN = os.environ.get("VEGA_V2_MODELS_TEST_DSN")


class TestPC1CupsOutOfLeagueLevels(unittest.TestCase):
    """PC-1: Opta domestic & continental cups never enter home_leagues / league_seasons / award LEAGUE."""

    def test_home_leagues_and_league_seasons_exclude_non_league_kind_but_keep_legacy_tuples(self):
        # Row layout of power.ELO_MATCHES (+ col 13: is_non_league):
        # (id, season, kickoff, home, away, hs, as_, neutral, match_date, comp_id, has_cup_key, is_intl, cup_key, is_non_league)
        t0 = datetime(2025, 9, 1, 18, 0, tzinfo=timezone.utc)
        d0 = date(2025, 9, 1)
        # Comp 10 = LaLiga (kind='league' -> is_non_league=False)
        # Comp 20 = Legacy PitchAPI league (13-tuple without col 13 -> treated as league)
        # Comp 30 = Opta Copa del Rey (cup_key=None, country='ESP', kind='cup' -> is_non_league=True)
        # Comp 40 = Opta Copa Libertadores (cup_key=None, country='SAM', kind='cup' -> is_non_league=True)
        matches = [
            (1, 2025, t0, 101, 102, 2, 1, False, d0, 10, False, False, None, False),
            (2, 2025, t0, 101, 102, 1, 0, False, d0, 30, False, False, None, True),
            (3, 2025, t0, 101, 102, 0, 1, False, d0, 30, False, False, None, True),
            (4, 2025, t0, 101, 102, 3, 0, False, d0, 30, False, False, None, True),
            (5, 2025, t0, 201, 202, 1, 1, False, d0, 20, False, False, None),  # legacy 13-tuple
            (6, 2025, t0, 101, 201, 2, 0, False, d0, 40, False, False, None, True),
        ]
        # Even though clubs 101 & 102 played 3 matches in comp 30 (Copa del Rey) and 1 in comp 10 (LaLiga),
        # their home league MUST be 10 (LaLiga), never 30 (Copa del Rey) or 40 (Libertadores).
        leagues = power.home_leagues(matches)
        self.assertEqual(leagues[101], 10)
        self.assertEqual(leagues[102], 10)
        self.assertEqual(leagues[201], 20)
        self.assertNotIn(30, leagues.values())
        self.assertNotIn(40, leagues.values())

        # Cross-league cup match #6 (101 in league 10 vs 201 in league 20) MUST STILL create a league link!
        links = power.league_links(matches, leagues)
        self.assertEqual(links[(10, 20)], 1)

        # league_seasons MUST NOT emit rows for comp 30 or comp 40
        elo_rows = [
            (1, 101, 2025, t0, 1500.0, 1510.0, 0.5, 1.0),
            (1, 102, 2025, t0, 1500.0, 1490.0, 0.5, 0.0),
            (5, 201, 2025, t0, 1500.0, 1500.0, 0.5, 0.5),
            (5, 202, 2025, t0, 1500.0, 1500.0, 0.5, 0.5),
        ]
        ls = power.league_seasons(elo_rows, matches)
        self.assertIn((10, 2025), ls)
        self.assertIn((20, 2025), ls)
        self.assertNotIn((30, 2025), ls)
        self.assertNotIn((40, 2025), ls)

    def test_award_prestige_supports_opta_major_tournaments_and_cup_country_classification(self):
        # Opta major tournaments must carry prestige > 1.0 even without a PitchAPI provider_key
        self.assertGreater(award._prestige(None, None, opta_key="UEFA_Champions_League"), 1.0)
        self.assertGreater(award._prestige(None, None, opta_key="UEFA_Euros"), 1.0)
        self.assertGreater(award._prestige(None, None, opta_key="Copa_America"), 1.0)
        self.assertGreater(award._prestige(None, None, opta_key="AFCON"), 1.0)
        self.assertGreater(award._prestige(None, None, opta_key="FIFA_World_Cup"), 1.0)
        self.assertGreater(award._prestige(None, None, opta_key="Club_World_Cup"), 1.0)
        self.assertGreater(award._prestige(None, None, opta_key="Copa_Libertadores"), 1.0)
        # Domestic cup has prestige 1.0 (not an international prestige tournament)
        self.assertEqual(award._prestige(None, None, opta_key="Copa_del_Rey"), 1.0)


class TestPC2OptaPositionDecoding(unittest.TestCase):
    """PC-2: Opta position decoding via (position, position_side, sub_position, formation)."""

    def test_opta_position_id_decodes_all_tactical_roles(self):
        fn = panna_catalog.opta_position_id
        # 1. Goalkeeper
        self.assertEqual(fn("Goalkeeper", "Centre", None, "4-3-3"), 11)
        self.assertEqual(power.role_of("4-3-3", 11, 105), "goalkeeper")

        # 2. Centre-back in 4-back (Pau Cubarsí case!)
        cb_pos = fn("Defender", "Centre", None, "4-2-3-1")
        self.assertEqual(power.role_of("4-2-3-1", cb_pos, 105), "centre_back")
        self.assertTrue(level.centre_back_slot(cb_pos))
        # Defender with NULL side defaults to centre_back (NOT full_back!)
        cb_default = fn("Defender", None, None, "4-3-3")
        self.assertEqual(power.role_of("4-3-3", cb_default, 105), "centre_back")
        self.assertTrue(level.centre_back_slot(cb_default))
        # Left/Centre & Centre/Right defenders are CBs
        for side in ("Left/Centre", "Centre/Right"):
            p = fn("Defender", side, None, "4-4-2")
            self.assertEqual(power.role_of("4-4-2", p, 105), "centre_back", side)
            self.assertTrue(level.centre_back_slot(p), side)

        # 3. Full-backs in 4-back (Left / Right)
        lb_pos = fn("Defender", "Left", None, "4-3-3")
        rb_pos = fn("Defender", "Right", None, "4-3-3")
        self.assertEqual(power.role_of("4-3-3", lb_pos, 105), "full_back")
        self.assertEqual(power.role_of("4-3-3", rb_pos, 105), "full_back")
        self.assertFalse(level.centre_back_slot(lb_pos))
        self.assertFalse(level.centre_back_slot(rb_pos))

        # 4. Back-3 defenders (Left / Centre / Right are ALL centre-backs, Centre is axial % 10 == 5)
        lcb3 = fn("Defender", "Left", None, "3-4-3")
        ccb3 = fn("Defender", "Centre", None, "3-4-3")
        rcb3 = fn("Defender", "Right", None, "3-4-3")
        for p in (lcb3, ccb3, rcb3):
            self.assertEqual(power.role_of("3-4-3", p, 105), "centre_back")
            self.assertTrue(level.centre_back_slot(p))
        self.assertEqual(ccb3 % 10, 5)

        # 5. Wing Back -> ALWAYS full_back (and in core.position_group 'D', i.e. 30..39 or 51/59!)
        for side, fm in (("Left", "3-4-3"), ("Right", "5-3-2"), (None, "3-5-2")):
            wb = fn("Wing Back", side, None, fm)
            self.assertEqual(power.role_of(fm, wb, 105), "full_back", (side, fm))
            self.assertFalse(level.centre_back_slot(wb))
            self.assertTrue(wb in (51, 59) or 30 <= wb <= 39, f"wing back {wb} must map to group 'D'")

        # 6. Midfielders: 4-3-3 Left/Right -> central_midfielder; 4-4-2 Left/Right -> wide_midfielder; 3-4-3 -> full_back
        cm_left = fn("Midfielder", "Left", None, "4-3-3")
        self.assertEqual(power.role_of("4-3-3", cm_left, 105), "central_midfielder")
        wm_left = fn("Midfielder", "Left", None, "4-4-2")
        self.assertEqual(power.role_of("4-4-2", wm_left, 105), "winger")
        self.assertEqual(level._winger_slot(wm_left), level.WIDE_MIDFIELDER)
        wb_343 = fn("Midfielder", "Right", None, "3-4-3")
        self.assertEqual(power.role_of("3-4-3", wb_343, 105), "full_back")

        # 7. Attacking Midfielder: Left/Right -> winger (Lamine Yamal / Olise!); Centre -> attacking_midfielder
        rw_am = fn("Attacking Midfielder", "Right", None, "4-2-3-1")
        self.assertEqual(power.role_of("4-2-3-1", rw_am, 105), "winger")
        self.assertEqual(level._winger_slot(rw_am), level.WINGER)
        cam = fn("Attacking Midfielder", "Centre", None, "4-2-3-1")
        self.assertEqual(power.role_of("4-2-3-1", cam, 105), "winger")
        self.assertEqual(level._winger_slot(cam), level.ATTACKING_MIDFIELDER)
        # Even in 3-4-2-1, wide AM must NOT become full_back!
        rw_3421 = fn("Attacking Midfielder", "Right", None, "3-4-2-1")
        self.assertEqual(power.role_of("3-4-2-1", rw_3421, 105), "winger")
        self.assertEqual(level._winger_slot(rw_3421), level.WINGER)

        # 8. Forward / Striker: Left/Right in 4-3-3 -> winger (Salah/Saka/Vinícius!); in 4-4-2 or Centre -> centre_forward
        rw_433 = fn("Forward", "Right", None, "4-3-3")
        self.assertEqual(power.role_of("4-3-3", rw_433, 105), "winger")
        self.assertEqual(level._winger_slot(rw_433), level.WINGER)
        st_433 = fn("Striker", "Centre", None, "4-3-3")
        self.assertEqual(power.role_of("4-3-3", st_433, 105), "centre_forward")
        st_442 = fn("Striker", "Left", None, "4-4-2")
        self.assertEqual(power.role_of("4-4-2", st_442, 105), "centre_forward")

        # 9. Substitutes: attacking midfielder maps to 3 ('O', same line as starter 85)
        self.assertEqual(fn("Substitute", None, "Attacking Midfielder", "4-2-3-1"), 3)
        self.assertEqual(panna_catalog.OPTA_SUB_POSITION_ID["attacking midfielder"], 3)
        self.assertEqual(panna_catalog.OPTA_POSITION_ID["defender"], 35)
        self.assertIn(panna_catalog.OPTA_POSITION_ID["wing back"], (32, 38, 51, 59))


class TestPC3ProgressionZerosAndOwnGoals(unittest.TestCase):
    """PC-3: progressive_carries / progressive_passes zero restoration & own-goal credited team."""

    def test_restore_zeros_handles_progressive_carries_and_passes_safely(self):
        # Match 1 supports progressive_carries (p1 has 3) -> measured p2 with None gets 0.0
        # Match 2 does NOT support progressive_carries (both None) -> stays None!
        rows = [
            {"match_id": 1, "competition_season_id": 10, "measured": True, "progressive_carries": 3.0, "progressive_passes": 4.0},
            {"match_id": 1, "competition_season_id": 10, "measured": True, "progressive_carries": None, "progressive_passes": None},
            {"match_id": 2, "competition_season_id": 10, "measured": True, "progressive_carries": None, "progressive_passes": None},
            {"match_id": 2, "competition_season_id": 10, "measured": True, "progressive_carries": None, "progressive_passes": None},
        ]
        power.restore_zeros(rows)
        self.assertEqual(rows[1]["progressive_carries"], 0.0)
        self.assertEqual(rows[1]["progressive_passes"], 0.0)
        self.assertIsNone(rows[2]["progressive_carries"])
        self.assertIsNone(rows[2]["progressive_passes"])

    def test_opta_own_goal_normalization_flips_conceding_team_when_score_proves_it(self):
        # Match final score: home=2, away=0.
        # Events: home regular goal (10'), plus own goal tagged with AWAY team (conceding defender's team, 50').
        # Normalizing must flip the own goal to HOME (credited team) so goal counts match (2, 0).
        evs_conceding_tagged = [
            (10, 0, 100, "goal", 10, "first_half", 1, None, False, False, "e1"),
            (50, 0, 200, "goal", 50, "second_half", 2, None, True, False, "e2"),
        ]
        fixed = panna_catalog.normalize_opta_own_goal_teams(evs_conceding_tagged, home_id=100, away_id=200, home_score=2, away_score=0)
        self.assertEqual(fixed[0][2], 100)
        self.assertEqual(fixed[1][2], 100)  # flipped to credited team!

        # Already credited-team tagged: home regular goal + home OG for (2, 0) -> untouched!
        evs_already_credited = [
            (10, 0, 100, "goal", 10, "first_half", 1, None, False, False, "e1"),
            (50, 0, 100, "goal", 50, "second_half", 2, None, True, False, "e2"),
        ]
        kept = panna_catalog.normalize_opta_own_goal_teams(evs_already_credited, home_id=100, away_id=200, home_score=2, away_score=0)
        self.assertEqual([e[2] for e in kept], [100, 100])


@unittest.skipUnless(DSN, "VEGA_V2_MODELS_TEST_DSN not set")
class TestPC4DatabaseProviderContractE2E(unittest.TestCase):
    """PG18 E2E verification of PC-1, PC-2, PC-3, and PC-4 (agg.performance_values + match_zeros)."""

    @classmethod
    def setUpClass(cls):
        cls.conn = fresh(DSN)
        cls.conn.autocommit = True

    @classmethod
    def tearDownClass(cls):
        cls.conn.close()

    def _clean(self):
        with self.conn.transaction():
            self.conn.execute(
                """TRUNCATE core.matches, core.competition_seasons, core.competitions, core.teams, core.players,
                   core.provider_ids, core.seasons, core.countries, agg.power_runs, agg.league_levels,
                   agg.league_level_seasons, agg.team_elo, agg.team_power, agg.match_zeros,
                   agg.performance_distribution RESTART IDENTITY CASCADE"""
            )

    def test_sql_opta_position_id_matches_python_across_matrix(self):
        cases = [
            ("Goalkeeper", "Centre", None, "4-3-3"),
            ("Defender", "Centre", None, "4-2-3-1"),
            ("Defender", "Left", None, "4-2-3-1"),
            ("Defender", "Right", None, "4-3-3"),
            ("Defender", "Left/Centre", None, "4-4-2"),
            ("Defender", None, None, "4-3-3"),
            ("Defender", "Left", None, "3-4-3"),
            ("Defender", "Centre", None, "3-4-3"),
            ("Defender", "Right", None, "3-5-2"),
            ("Wing Back", "Left", None, "3-4-3"),
            ("Wing Back", "Right", None, "5-3-2"),
            ("Wing Back", None, None, None),
            ("Defensive Midfielder", "Centre", None, "4-2-3-1"),
            ("Midfielder", "Left", None, "4-3-3"),
            ("Midfielder", "Left", None, "4-4-2"),
            ("Midfielder", "Right", None, "3-4-3"),
            ("Attacking Midfielder", "Right", None, "4-2-3-1"),
            ("Attacking Midfielder", "Centre", None, "4-2-3-1"),
            ("Attacking Midfielder", "Left", None, "3-4-2-1"),
            ("Forward", "Right", None, "4-3-3"),
            ("Striker", "Centre", None, "4-3-3"),
            ("Striker", "Left", None, "4-4-2"),
            ("Substitute", None, "Attacking Midfielder", "4-2-3-1"),
            ("Substitute", None, "Defender", "4-3-3"),
            ("Substitute", None, "Goalkeeper", "4-3-3"),
        ]
        for pos, side, sub_pos, fm in cases:
            expected = panna_catalog.opta_position_id(pos, side, sub_pos, fm)
            got = self.conn.execute(
                "SELECT core.opta_position_id(%s, %s, %s, %s)", (pos, side, sub_pos, fm)
            ).fetchone()[0]
            self.assertEqual(got, expected, f"SQL/Python mismatch for {(pos, side, sub_pos, fm)}")

    def test_pc1_pc2_pc3_end_to_end_refresh_elo_player_matches_and_award(self):
        self._clean()
        with self.conn.transaction():
            self.conn.execute("INSERT INTO core.countries(code, name_fr) VALUES ('ESP', 'Espagne'), ('ENG', 'Angleterre'), ('SAM', 'Amérique du Sud')")
            self.conn.execute("INSERT INTO core.seasons(id, label) VALUES (2025, '2025/2026')")
            self.conn.execute("SELECT core.ensure_season_partitions(2025::smallint)")
            # 1: Legacy PitchAPI league (kind IS NULL!)
            # 2: Opta domestic league (kind = 'league')
            # 3: Opta domestic cup (kind = 'cup', cup_key IS NULL)
            # 4: Opta continental cup (kind = 'cup', country_code='SAM', cup_key IS NULL)
            self.conn.execute(
                """INSERT INTO core.competitions(id, name, country_code, kind) VALUES
                   (1, 'Premier League', 'ENG', NULL),
                   (2, 'LaLiga', 'ESP', 'league'),
                   (3, 'Copa del Rey', 'ESP', 'cup'),
                   (4, 'Copa Libertadores', 'SAM', 'cup')"""
            )
            self.conn.execute(
                """INSERT INTO core.competition_seasons(id, competition_id, season_id) VALUES
                   (11, 1, 2025), (12, 2, 2025), (13, 3, 2025), (14, 4, 2025)"""
            )
            self.conn.execute(
                """INSERT INTO core.teams(id, name, country_code) VALUES
                   (1, 'Arsenal', 'ENG'), (2, 'Chelsea', 'ENG'),
                   (3, 'Barcelona', 'ESP'), (4, 'Real Madrid', 'ESP')"""
            )
            self.conn.execute(
                """INSERT INTO core.players(id, name) VALUES
                   (10, 'Pau Cubarsi'), (11, 'Alejandro Balde'), (12, 'PitchAPI CB')"""
            )
            # Matches: league matches + Opta cup matches (cup_key IS NULL!)
            self.conn.execute(
                """INSERT INTO core.matches(id, season_id, competition_season_id, match_date, kickoff_at, home_team_id, away_team_id, status, home_score, away_score, source) VALUES
                   (100, 2025, 11, '2025-09-01', '2025-09-01 15:00+00', 1, 2, 'finished', 2, 1, 'sportscore'),
                   (101, 2025, 12, '2025-09-02', '2025-09-02 18:00+00', 3, 4, 'finished', 1, 0, 'opta'),
                   (102, 2025, 13, '2025-09-10', '2025-09-10 19:00+00', 3, 4, 'finished', 2, 0, 'opta'),
                   (103, 2025, 13, '2025-09-17', '2025-09-17 19:00+00', 4, 3, 'finished', 1, 1, 'opta'),
                   (104, 2025, 14, '2025-09-24', '2025-09-24 19:00+00', 1, 3, 'finished', 2, 1, 'opta'),
                   (105, 2025, 14, '2025-10-01', '2025-10-01 19:00+00', 3, 1, 'finished', 2, 0, 'opta')"""
            )
            # Lineups & Opta details on match 101 (Opta-only: pitch_x IS NULL, legacy inverted position_id=32!)
            # and match 100 (PitchAPI: pitch_x IS NOT NULL, fine-grained position_id=34!)
            self.conn.execute(
                """INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed, formation) VALUES
                   (2025, 100, 1, 'home', true, '4-3-3'),
                   (2025, 101, 3, 'home', true, '4-2-3-1')"""
            )
            self.conn.execute(
                """INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, position_id, pitch_x, pitch_y) VALUES
                   (2025, 100, 1, 12, true, 34, 0.25, 0.35),
                   (2025, 101, 3, 10, true, 32, NULL, NULL),
                   (2025, 101, 3, 11, true, 32, NULL, NULL)"""
            )
            self.conn.execute(
                """INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, position, position_side, sub_position) VALUES
                   (2025, 100, 1, 12, 'Defender', 'Left', NULL),
                   (2025, 101, 3, 10, 'Defender', 'Centre', NULL),
                   (2025, 101, 3, 11, 'Defender', 'Left', NULL)"""
            )
            self.conn.execute(
                """INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played, touches, passes_into_final_third) VALUES
                   (2025, 100, 1, 12, 90, 60, 5),
                   (2025, 101, 3, 10, 90, 80, NULL),
                   (2025, 101, 3, 11, 90, 55, NULL)"""
            )
            self.conn.execute(
                """INSERT INTO core.opta_player_match_extra(season_id, match_id, team_id, player_id, successful_final_third_entries) VALUES
                   (2025, 101, 3, 10, 7),
                   (2025, 101, 3, 11, 3)"""
            )

        # 1) refresh_elo must include leagues 1 (NULL kind) and 2 ('league'), and EXCLUDE cups 3 & 4!
        power.refresh_elo(self.conn)
        lvl_ids = {r[0] for r in self.conn.execute("SELECT competition_id FROM agg.league_levels").fetchall()}
        self.assertEqual(lvl_ids, {1, 2})
        season_lvl_ids = {r[0] for r in self.conn.execute("SELECT DISTINCT competition_id FROM agg.league_level_seasons").fetchall()}
        self.assertEqual(season_lvl_ids, {1, 2})
        # Cup matches 102, 103, 104 MUST still be rated in agg.team_elo (and cup 104 links league 1 & 2!)
        elo_mids = {r[0] for r in self.conn.execute("SELECT DISTINCT match_id FROM agg.team_elo").fetchall()}
        self.assertTrue({100, 101, 102, 103, 104} <= elo_mids)
        links = dict(self.conn.execute("SELECT competition_id, links FROM agg.league_levels").fetchall())
        self.assertGreaterEqual(links[1], 1)
        self.assertGreaterEqual(links[2], 1)

        # 2) PLAYER_MATCHES decodes Cubarsi (10) -> CB (35), Balde (11) -> FB (32), preserves PitchAPI CB (12) -> 34,
        #    and coalesces passes_into_final_third from opta_player_match_extra!
        start, end = power.award_year(2025)
        with self.conn.cursor() as cur:
            cur.execute(power.PLAYER_MATCHES, ([2025, 2026], start, end))
            names = [d.name for d in cur.description]
            rows = [dict(zip(names, r)) for r in cur.fetchall()]
        by_pid = {r["player_id"]: r for r in rows}
        self.assertEqual(power.role_of("4-2-3-1", by_pid[10]["position_id"], 105), "centre_back")
        self.assertEqual(power.role_of("4-2-3-1", by_pid[11]["position_id"], 105), "full_back")
        self.assertEqual(by_pid[12]["position_id"], 34)  # PitchAPI preserved!
        self.assertEqual(by_pid[10]["passes_into_final_third"], 7.0)
        self.assertEqual(by_pid[11]["passes_into_final_third"], 3.0)

        # 3) award.read_inputs never classifies Copa del Rey (13) or Copa Libertadores (14) as LEAGUE!
        data = award.read_inputs(self.conn, 2025)
        self.assertEqual(data["editions"][11][0], award.LEAGUE)
        self.assertEqual(data["editions"][12][0], award.LEAGUE)
        self.assertNotEqual(data["editions"].get(13, (None,))[0], award.LEAGUE)
        self.assertNotEqual(data["editions"].get(14, (None,))[0], award.LEAGUE)

    def test_pc4_performance_values_restores_match_zeros_with_dual_provider_parity(self):
        self._clean()
        with self.conn.transaction():
            self.conn.execute("INSERT INTO core.countries(code, name_fr) VALUES ('FRA', 'France')")
            self.conn.execute("INSERT INTO core.seasons(id, label) VALUES (2025, '2025/2026')")
            self.conn.execute("SELECT core.ensure_season_partitions(2025::smallint)")
            self.conn.execute("INSERT INTO core.competitions(id, name, country_code, kind) VALUES (1, 'Ligue 1 PitchAPI', 'FRA', 'league'), (2, 'Ligue 1 Opta', 'FRA', 'league')")
            self.conn.execute("INSERT INTO core.competition_seasons(id, competition_id, season_id) VALUES (10, 1, 2025), (20, 2, 2025)")
            self.conn.execute("INSERT INTO core.teams(id, name, country_code) VALUES (1, 'PSG', 'FRA'), (2, 'OM', 'FRA')")
            self.conn.execute("INSERT INTO core.players(id, name) VALUES (1, 'Mid A'), (2, 'Mid B'), (3, 'Mid C'), (4, 'GK Clean')")
            # Match 100 (PitchAPI edition 10): zeros omitted as NULL, restored via agg.match_zeros
            # Match 200 (Opta edition 20): identical stats, zeros written explicitly as 0
            self.conn.execute(
                """INSERT INTO core.matches(id, season_id, competition_season_id, match_date, home_team_id, away_team_id, status, home_score, away_score, source) VALUES
                   (100, 2025, 10, '2025-10-01', 1, 2, 'finished', 1, 0, 'sportscore'),
                   (200, 2025, 20, '2025-10-01', 1, 2, 'finished', 1, 0, 'opta')"""
            )
            for mid in (100, 200):
                self.conn.execute(
                    """INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, position_id) VALUES
                       (2025, %s, 1, 1, true, 75), (2025, %s, 1, 2, true, 75),
                       (2025, %s, 2, 3, true, 75), (2025, %s, 1, 4, true, 11)""",
                    (mid, mid, mid, mid),
                )
            # PitchAPI match 100: Mid A has 2 chances_created, 1 dribble, 3 passes_into_final_third;
            # Mid B & Mid C have NULL (omitted zeros!) for chances_created & dribbles, and passes_into_final_third=NULL;
            # GK Clean has 0 saves, 0 goals_conceded, goals_prevented=NULL (clean sheet with 0 shots faced) while another GK has goals_prevented=0.2 in edition?
            # Put goals_prevented=0.5 on player 3? No, test match_zeros directly with refresh_match_zeros + explicit z.goals_prevented=true.
            self.conn.execute(
                """INSERT INTO core.player_match_stats(
                     season_id, match_id, team_id, player_id, minutes_played, touches,
                     chances_created, dribbles_succeeded, total_shots, shots_on_target, xg,
                     duels_won, duels_lost, saves, goals_conceded, goals_prevented
                   ) VALUES
                   (2025, 100, 1, 1, 90, 70, 2, 1, 2, 1, 0.3, 4, 2, NULL, NULL, NULL),
                   (2025, 100, 1, 2, 90, 50, NULL, NULL, NULL, NULL, NULL, NULL, 4, NULL, NULL, NULL),
                   (2025, 100, 2, 3, 90, 45, NULL, NULL, NULL, NULL, NULL, 3, NULL, NULL, NULL, NULL),
                   (2025, 100, 1, 4, 90, 25, NULL, NULL, NULL, NULL, NULL, NULL, NULL, 0, 0, NULL),
                   -- Opta identical match 200: explicit 0s!
                   (2025, 200, 1, 1, 90, 70, 2, 1, 2, 1, 0.3, 4, 2, NULL, NULL, NULL),
                   (2025, 200, 1, 2, 90, 50, 0, 0, 0, 0, 0.0, 0, 4, NULL, NULL, NULL),
                   (2025, 200, 2, 3, 90, 45, 0, 0, 0, 0, 0.0, 3, 0, NULL, NULL, NULL),
                   (2025, 200, 1, 4, 90, 25, 0, 0, 0, 0, 0.0, 0, 0, 0, 0, 0.0)"""
            )
            self.conn.execute("SELECT agg.refresh_match_zeros(10)")
            self.conn.execute("SELECT agg.refresh_match_zeros(20)")
            # Simulate edition-level goals_prevented support on match 100 (e.g. opponent keeper faced shots)
            self.conn.execute("UPDATE agg.match_zeros SET goals_prevented = true WHERE season_id = 2025 AND match_id = 100")
            self.conn.execute("SELECT agg.refresh_performance_distribution(10)")
            self.conn.execute("SELECT agg.refresh_performance_distribution(20)")

        # 1) Mid B (player 2, match 100) MUST have chances_created=0.0, dribbles=0.0, duels_won=0.0, duel_rate=0.0 in agg.performance_values!
        vals_p2 = dict(
            self.conn.execute(
                "SELECT metric, value FROM agg.performance_values WHERE season_id=2025 AND match_id=100 AND player_id=2"
            ).fetchall()
        )
        self.assertEqual(vals_p2.get("chances_created"), 0.0)
        self.assertEqual(vals_p2.get("dribbles"), 0.0)
        self.assertEqual(vals_p2.get("shots"), 0.0)
        self.assertEqual(vals_p2.get("xg"), 0.0)
        self.assertEqual(vals_p2.get("duels_won"), 0.0)
        self.assertEqual(vals_p2.get("duel_rate"), 0.0)
        # Unsupported metric passes_final_third (z.passes_into_final_third = FALSE) MUST remain absent!
        self.assertNotIn("passes_final_third", vals_p2)

        # 2) Starting GK Clean (player 4, match 100) MUST have goals_prevented = 0.0!
        vals_gk = dict(
            self.conn.execute(
                "SELECT metric, value FROM agg.performance_values WHERE season_id=2025 AND match_id=100 AND player_id=4"
            ).fetchall()
        )
        self.assertEqual(vals_gk.get("goals_prevented"), 0.0)

        # 3) Dual-provider parity: PitchAPI edition 10 and Opta edition 20 histograms MUST be identical!
        dist_10 = self.conn.execute(
            "SELECT profile_group, metric, value, appearances FROM agg.performance_distribution WHERE competition_season_id=10 ORDER BY 1,2,3"
        ).fetchall()
        dist_20 = self.conn.execute(
            "SELECT profile_group, metric, value, appearances FROM agg.performance_distribution WHERE competition_season_id=20 ORDER BY 1,2,3"
        ).fetchall()
        self.assertEqual(dist_10, dist_20)

        # 4) Verify mid-rank percentile for Mid B's 0 chances_created is 33% (NOT false 0%!)
        row = self.conn.execute(
            """SELECT sum(appearances) AS known,
                      coalesce(sum(appearances) FILTER (WHERE value < 0), 0) AS below,
                      coalesce(sum(appearances) FILTER (WHERE value = 0), 0) AS equal
               FROM agg.performance_distribution
               WHERE competition_season_id=10 AND profile_group='M' AND metric='chances_created'"""
        ).fetchone()
        self.assertEqual(row, (3, 0, 2))
        pct = round((row[1] + row[2] / 2) / row[0] * 100)
        self.assertEqual(pct, 33)


if __name__ == "__main__":
    unittest.main()
