"""Failing-first tests for GH #432 / VI-223:
- GH432-2: Nordic/European transliteration in sources.normalize() & sportscore._ascii()
- GH432-3: Knockout bracket placeholder exclusion in sportscore._is_bracket_placeholder()
- GH432-4: Multi-conference domestic league admission (MLS/USL) & verified REVIEWED_SPELLINGS
- GH432-5: PG18 migration 211 api.standings playoff authority (multi-conference & completed regular season)
Written strictly BEFORE implementation per AGENTS.md testing discipline.
"""

import os
from pathlib import Path
import sys
import unittest
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from vega import sources
from vega.sources import SourceError, sportscore

try:
    import psycopg
except ImportError:
    psycopg = None

DSN = os.environ.get("VEGA_V2_SOURCES_TEST_DSN")


class GH432SportScoreUnitTests(unittest.TestCase):
    def test_gh432_2_nordic_and_european_transliteration(self):
        # Superligaen Denmark: Brøndby IF -> Brondby IF, Sønderjyske -> Sonderjyske
        self.assertEqual(sources.normalize("Brøndby IF"), sources.normalize("Brondby IF"))
        self.assertEqual(sources.normalize("SønderjyskE"), sources.normalize("Sonderjyske"))
        self.assertEqual(sources.normalize("FC København"), sources.normalize("FC Kobenhavn"))
        self.assertEqual(sources.normalize("FC Nordsjælland"), sources.normalize("FC Nordsjaelland"))
        self.assertEqual(sources.normalize("ŁKS Łódź"), sources.normalize("LKS Lodz"))
        self.assertEqual(sources.normalize("1. FC Nürnberg"), sources.normalize("1. FC Nurnberg"))
        self.assertEqual(sources.normalize("Preußen Münster"), sources.normalize("Preussen Munster"))
        self.assertEqual(sources.normalize("PREUẞEN"), "preussen")
        self.assertEqual(sportscore._ascii("Brøndby IF"), "brondby if")
        self.assertEqual(sportscore._ascii("SønderjyskE"), "sonderjyske")

    def test_gh432_3_bracket_placeholder_detection(self):
        self.assertTrue(sportscore._is_bracket_placeholder("Winner QF 1"))
        self.assertTrue(sportscore._is_bracket_placeholder("Winner QF 4"))
        self.assertTrue(sportscore._is_bracket_placeholder("Loser SF 2"))
        self.assertTrue(sportscore._is_bracket_placeholder("TBD"))
        self.assertTrue(sportscore._is_bracket_placeholder("LAFC/TBD"))
        self.assertTrue(sportscore._is_bracket_placeholder("Seattle Sounders FC/Real Salt Lake"))
        self.assertTrue(sportscore._is_bracket_placeholder("Orlando City/FC Cincinnati"))
        self.assertTrue(sportscore._is_bracket_placeholder("New England Revolution/Philadelphia Union"))
        self.assertTrue(
            sportscore._is_bracket_placeholder(
                "Italy/Northern Ireland/Wales/Bosnia",
                peer_names={"italy", "wales", "france"},
            )
        )
        # Real clubs (including real slash-named clubs like FK Bodø/Glimt and FC Biel/Bienne) must NEVER be placeholders
        for club in (
            "Seattle Sounders FC",
            "Real Salt Lake",
            "Aalborg BK",
            "AC Horsens",
            "B/93",
            "FK Bodø/Glimt",
            "FK Bodo/Glimt",
            "Bodo/Glimt",
            "Bodø/Glimt",
            "FC Biel/Bienne",
        ):
            self.assertFalse(sportscore._is_bracket_placeholder(club), club)
            self.assertFalse(
                sportscore._is_bracket_placeholder(club, peer_names={"rosenborgbk", "moldefk", "vikingfk"}),
                f"{club} with peers",
            )

    def test_gh432_4_conference_leagues_and_reviewed_spellings(self):
        self.assertEqual(sportscore.CONFERENCE_LEAGUES.get("l_0eg6C9"), 2)
        self.assertEqual(sportscore.CONFERENCE_LEAGUES.get("l_3yVUAO"), 2)
        for key_pair, expected in [
            (("t_2DbKZ4", "athleticclubmg"), "Athletic Club"),
            (("t_3rDvcL", "crb"), "CRB AL"),
            (("t_4AU94D", "alahli"), "Al-Ahli Sports Club(Qatar)"),
            (("t_1F6pOH", "qatarsc"), "Qatar Sports Club"),
            (("t_0y7ALv", "ajaxii"), "Ajax Amsterdam U21"),
            (("t_4KzYeQ", "azii"), "AZ Alkmaar Youth"),
            (("t_3aIN36", "psvii"), "Jong PSV Eindhoven Youth"),
            (("t_0euF44", "utrechtii"), "FC Utrecht Youth"),
            (("t_0bRDMy", "toposs"), "FC Oss"),
            (("t_4Q3nr6", "mvv"), "MVV Maastricht"),
        ]:
            self.assertIn(key_pair, sportscore.REVIEWED_SPELLINGS, f"missing reviewed spelling for {key_pair}")
            self.assertIn(expected, sportscore.REVIEWED_SPELLINGS[key_pair])


@unittest.skipUnless(DSN and psycopg, "requires disposable local sources DB and psycopg")
class GH432StandingsDatabaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from template_base import fresh
        from vega.store import Store

        target = urlparse(DSN)
        if target.hostname not in ("localhost", "127.0.0.1", "::1") or target.path != "/vega_v2_sources_test":
            raise RuntimeError("dedicated local sources DB required")
        cls.db = fresh(DSN)
        with cls.db.transaction():
            Store(cls.db).season("2021/2022")
            Store(cls.db).season("2026/2027")

    @classmethod
    def tearDownClass(cls):
        cls.db.execute("DROP SCHEMA IF EXISTS api,ops,agg,core CASCADE")
        cls.db.close()

    def setUp(self):
        self.tx = self.db.transaction()
        self.tx.__enter__()
        self.addCleanup(self.tx.__exit__, psycopg.Rollback, psycopg.Rollback(), None)

    def _seed_league(self, cs_id, comp_id, comp_key, comp_name, country, team_specs):
        self.db.execute("INSERT INTO core.countries(code) VALUES (%s) ON CONFLICT DO NOTHING", (country,))
        self.db.execute(
            "INSERT INTO core.competitions(id, name, country_code, kind) VALUES (%s, %s, %s, 'league') ON CONFLICT DO NOTHING",
            (comp_id, comp_name, country),
        )
        self.db.execute(
            """INSERT INTO core.provider_ids(entity_type, entity_id, provider, provider_key, is_current)
               VALUES ('competition', %s, 'pitchapi', %s, true) ON CONFLICT DO NOTHING""",
            (comp_id, comp_key),
        )
        self.db.execute(
            """INSERT INTO core.competition_seasons(id, competition_id, season_id, native_label, is_current)
               VALUES (%s, %s, 2026, '2026', true) ON CONFLICT DO NOTHING""",
            (cs_id, comp_id),
        )
        for tid, tkey, tname in team_specs:
            self.db.execute("INSERT INTO core.teams(id, name) VALUES (%s, %s) ON CONFLICT DO NOTHING", (tid, tname))
            self.db.execute(
                """INSERT INTO core.provider_ids(entity_type, entity_id, provider, provider_key, is_current)
                   VALUES ('team', %s, 'pitchapi', %s, true) ON CONFLICT DO NOTHING""",
                (tid, tkey),
            )
            self.db.execute(
                "INSERT INTO core.team_seasons(competition_season_id, team_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                (cs_id, tid),
            )

    def test_gh432_3_4_5_mls_two_conferences_and_playoff_authority(self):
        # 8 real MLS clubs (4 East + 4 West) + 2 bracket placeholders with 0 finished matches
        east = [(801, "t_mls001", "Inter Miami CF"), (802, "t_mls002", "FC Cincinnati"),
                (803, "t_mls003", "Columbus Crew"), (804, "t_mls004", "New England Revolution")]
        west = [(805, "t_mls005", "Seattle Sounders FC"), (806, "t_mls006", "Real Salt Lake"),
                (807, "t_mls007", "Los Angeles FC"), (808, "t_mls008", "San Jose Earthquakes")]
        placeholders = [(891, "t_mls901", "Seattle Sounders FC/Real Salt Lake"),
                        (892, "t_mls902", "Winner QF 1")]
        self._seed_league(8601, 8601, "l_0eg6C9", "MLS", "USA", east + west + placeholders)

        # 1 regular match per pair (all round_id NULL, like real MLS) + 1 extra playoff match pushing 801 & 805 to 2 played
        mid = 900100
        for h, a in [(801, 802), (803, 804), (805, 806), (807, 808)]:
            self.db.execute(
                """INSERT INTO core.matches(id, season_id, competition_season_id, home_team_id, away_team_id,
                     status, home_score, away_score, kickoff_at, match_date, source)
                   VALUES (%s, 2026, 8601, %s, %s, 'finished', 2, 1, '2026-10-15T20:00Z', '2026-10-15', 'pitchapi')""",
                (mid, h, a),
            )
            mid += 1
        # Unplayed placeholder fixture
        self.db.execute(
            """INSERT INTO core.matches(id, season_id, competition_season_id, home_team_id, away_team_id,
                 status, kickoff_at, match_date, source)
               VALUES (%s, 2026, 8601, 891, 892, 'not_started', '2026-12-11T20:00Z', '2026-12-11', 'pitchapi')""",
            (mid,),
        )
        mid += 1

        # First observation from SportScore with "Seattle Sounders" (must NOT tie with placeholder!) and East/West conferences
        from datetime import datetime, timezone
        now = datetime(2026, 11, 1, 12, tzinfo=timezone.utc)
        body = {
            "sport": "football",
            "competition_slug": "united-states-major-league-soccer",
            "tables": [
                {"group": "East", "rows": [
                    {"team": "Inter Miami CF", "pos": 1, "p": 1, "w": 1, "d": 0, "l": 0, "gf": 2, "ga": 1, "pts": 3},
                    {"team": "Columbus Crew", "pos": 2, "p": 1, "w": 1, "d": 0, "l": 0, "gf": 2, "ga": 1, "pts": 3},
                    {"team": "FC Cincinnati", "pos": 3, "p": 1, "w": 0, "d": 0, "l": 1, "gf": 1, "ga": 2, "pts": 0},
                    {"team": "New England Revolution", "pos": 4, "p": 1, "w": 0, "d": 0, "l": 1, "gf": 1, "ga": 2, "pts": 0},
                ]},
                {"group": "West", "rows": [
                    {"team": "Seattle Sounders", "pos": 1, "p": 1, "w": 1, "d": 0, "l": 0, "gf": 2, "ga": 1, "pts": 3},
                    {"team": "Los Angeles FC", "pos": 2, "p": 1, "w": 1, "d": 0, "l": 0, "gf": 2, "ga": 1, "pts": 3},
                    {"team": "Real Salt Lake", "pos": 3, "p": 1, "w": 0, "d": 0, "l": 1, "gf": 1, "ga": 2, "pts": 0},
                    {"team": "San Jose Earthquakes", "pos": 4, "p": 1, "w": 0, "d": 0, "l": 1, "gf": 1, "ga": 2, "pts": 0},
                ]},
            ],
        }
        written, unmatched = sportscore.run(self.db, lambda _u: body, "standings:l_0eg6C9", now)
        self.assertEqual((written, unmatched), (8, 0))

        # Now a playoff match finishes (round_id NULL) and flat agg.standings updates to 2 played for 801 & 805
        self.db.execute(
            """INSERT INTO core.matches(id, season_id, competition_season_id, home_team_id, away_team_id,
                 status, home_score, away_score, kickoff_at, match_date, first_finished_at, source)
               VALUES (%s, 2026, 8601, 801, 805, 'finished', 1, 0, '2026-12-03T20:00Z', '2026-12-03', '2026-12-03T22:00Z', 'pitchapi')""",
            (mid,),
        )
        self.db.execute(
            """INSERT INTO agg.standings(competition_season_id, stage, group_name, team_id, position, played, won, drawn, lost, goals_for, goals_against, points, updated_at)
               SELECT 8601, NULL, NULL, team_id, row_number() OVER (ORDER BY results[2]*3+results[3] DESC, team_id),
                      results[1], results[2], results[3], results[4], results[5], results[6], results[2]*3+results[3], '2026-12-04T00:00Z'
               FROM core.table_results(8601)"""
        )
        # api.standings MUST keep serving official SportScore East & West conferences (NOT flat ungrouped vega!)
        served = self.db.execute(
            "SELECT DISTINCT source, group_name FROM api.standings WHERE competition_season_id = 8601 ORDER BY 1, 2"
        ).fetchall()
        self.assertEqual(served, [("sportscore", "East"), ("sportscore", "West")])

    def test_gh432_5_liga_mx_knockout_preserves_completed_regular_sportscore(self):
        teams = [(810 + i, f"t_lmx{i:03d}", f"LigaMX Club {i}") for i in range(6)]
        self._seed_league(8602, 8602, "l_3v84VE", "Liga MX", "MEX", teams)
        self.db.execute("INSERT INTO core.rounds(id, competition_season_id, name, stage) VALUES (86021, 8602, '1', 'regular'), (86022, 8602, 'Apertura - Semi-finals', 'knockout')")
        # 1 regular match each -> SportScore 1-1 played for all 6 clubs
        mid = 900200
        for h, a in [(810, 811), (812, 813), (814, 815)]:
            self.db.execute(
                """INSERT INTO core.matches(id, season_id, competition_season_id, round_id, home_team_id, away_team_id,
                     status, home_score, away_score, kickoff_at, match_date, source)
                   VALUES (%s, 2026, 8602, 86021, %s, %s, 'finished', 1, 0, '2026-11-01T20:00Z', '2026-11-01', 'pitchapi')""",
                (mid, h, a),
            )
            mid += 1
        # Store SportScore official 1-1 table with basis matching regular season
        self.db.execute(
            """INSERT INTO core.standings_official(competition_season_id, source, stage, group_name, team_id, position, played, won, drawn, lost, goals_for, goals_against, points, basis, as_of)
               SELECT 8602, 'sportscore', NULL, NULL, team_id, row_number() OVER (ORDER BY results[2]*3 DESC, team_id),
                      results[1], results[2], results[3], results[4], results[5], results[6], results[2]*3, results, '2026-11-02T00:00Z'
               FROM core.table_results(8602)"""
        )
        # Knockout starts (1 labelled knockout + 1 unlabelled round_id NULL semi-final leg)
        self.db.execute(
            """INSERT INTO core.matches(id, season_id, competition_season_id, round_id, home_team_id, away_team_id,
                 status, home_score, away_score, kickoff_at, match_date, first_finished_at, source)
               VALUES (%s, 2026, 8602, 86022, 810, 812, 'finished', 2, 1, '2026-12-01T20:00Z', '2026-12-01', '2026-12-01T22:00Z', 'pitchapi'),
                      (%s, 2026, 8602, NULL, 810, 812, 'finished', 1, 0, '2026-12-03T20:00Z', '2026-12-03', '2026-12-03T22:00Z', 'pitchapi')""",
            (mid, mid + 1),
        )
        self.db.execute(
            """INSERT INTO agg.standings(competition_season_id, stage, group_name, team_id, position, played, won, drawn, lost, goals_for, goals_against, points, updated_at)
               SELECT 8602, NULL, NULL, team_id, row_number() OVER (ORDER BY results[2]*3 DESC, team_id),
                      results[1], results[2], results[3], results[4], results[5], results[6], results[2]*3, '2026-12-04T00:00Z'
               FROM core.table_results(8602)"""
        )
        sources_served = [r[0] for r in self.db.execute("SELECT DISTINCT source FROM api.standings WHERE competition_season_id = 8602").fetchall()]
        self.assertEqual(sources_served, ["sportscore"])

    def test_gh432_5_regular_round_advance_and_midseason_null_round_fall_back_to_vega(self):
        # Codex P2: mid-season league after Round 1 (played=1 < 2*(N-1)) with a transient round_id IS NULL match
        # MUST NOT freeze stale SportScore standings.
        teams = [(830 + i, f"t_reg{i:03d}", f"Regular Club {i}") for i in range(4)]
        self._seed_league(8603, 8603, "l_3UiOcj", "Canadian Premier League", "CAN", teams)
        self.db.execute("INSERT INTO core.rounds(id, competition_season_id, name, stage) VALUES (86031, 8603, '1', 'regular'), (86032, 8603, '2', 'regular')")
        self.db.execute(
            """INSERT INTO core.matches(id, season_id, competition_season_id, round_id, home_team_id, away_team_id,
                 status, home_score, away_score, kickoff_at, match_date, source)
               VALUES (900300, 2026, 8603, 86031, 830, 831, 'finished', 1, 0, '2026-04-01T20:00Z', '2026-04-01', 'pitchapi'),
                      (900301, 2026, 8603, 86031, 832, 833, 'finished', 2, 0, '2026-04-01T20:00Z', '2026-04-01', 'pitchapi')"""
        )
        self.db.execute(
            """INSERT INTO core.standings_official(competition_season_id, source, stage, group_name, team_id, position, played, won, drawn, lost, goals_for, goals_against, points, basis, as_of)
               SELECT 8603, 'sportscore', NULL, NULL, team_id, row_number() OVER (ORDER BY results[2]*3 DESC, team_id),
                      results[1], results[2], results[3], results[4], results[5], results[6], results[2]*3, results, '2026-04-02T00:00Z'
               FROM core.table_results(8603)"""
        )
        # Transient round_id IS NULL match in Round 2 (calendar-before-summary): must fall back to Vega!
        self.db.execute(
            """INSERT INTO core.matches(id, season_id, competition_season_id, round_id, home_team_id, away_team_id,
                 status, home_score, away_score, kickoff_at, match_date, first_finished_at, source)
               VALUES (900302, 2026, 8603, NULL, 830, 832, 'finished', 1, 0, '2026-04-08T20:00Z', '2026-04-08', '2026-04-08T22:00Z', 'pitchapi')"""
        )
        self.db.execute(
            """INSERT INTO agg.standings(competition_season_id, stage, group_name, team_id, position, played, won, drawn, lost, goals_for, goals_against, points, updated_at)
               SELECT 8603, NULL, NULL, team_id, row_number() OVER (ORDER BY results[2]*3 DESC, team_id),
                      results[1], results[2], results[3], results[4], results[5], results[6], results[2]*3, '2026-04-09T00:00Z'
               FROM core.table_results(8603)"""
        )
        self.assertEqual([r[0] for r in self.db.execute("SELECT DISTINCT source FROM api.standings WHERE competition_season_id = 8603").fetchall()], ["vega"])

        # Now test a COMPLETED full named double round-robin (4 clubs, 6J = 2*(4-1)) followed by an unlabelled playoff:
        teams_cpl = [(870 + i, f"t_cpl{i:03d}", f"CPL Club {i}") for i in range(4)]
        self._seed_league(8607, 8607, "l_cpl807", "Canadian Premier League", "CAN", teams_cpl)
        self.db.execute("INSERT INTO core.rounds(id, competition_season_id, name, stage) VALUES (86071, 8607, '1', 'regular')")
        mid = 900700
        day = 1
        for i in range(4):
            for j in range(4):
                if i == j:
                    continue
                self.db.execute(
                    """INSERT INTO core.matches(id, season_id, competition_season_id, round_id, home_team_id, away_team_id,
                         status, home_score, away_score, kickoff_at, match_date, source)
                       VALUES (%s, 2026, 8607, 86071, %s, %s, 'finished', 1, 0, %s, %s, 'pitchapi')""",
                    (mid, 870 + i, 870 + j, f"2026-10-{day:02d}T18:00Z", f"2026-10-{day:02d}"),
                )
                mid += 1
                day += 1
        self.db.execute(
            """INSERT INTO core.standings_official(competition_season_id, source, stage, group_name, team_id, position, played, won, drawn, lost, goals_for, goals_against, points, basis, as_of)
               SELECT 8607, 'sportscore', NULL, NULL, team_id, row_number() OVER (ORDER BY results[2]*3 DESC, team_id),
                      results[1], results[2], results[3], results[4], results[5], results[6], results[2]*3, results, '2026-10-20T00:00Z'
               FROM core.table_results(8607)"""
        )
        # Unlabelled playoff strictly after last regular match (0 upcoming regular fixtures): keeps SportScore!
        self.db.execute(
            """INSERT INTO core.matches(id, season_id, competition_season_id, round_id, home_team_id, away_team_id,
                 status, home_score, away_score, kickoff_at, match_date, first_finished_at, source)
               VALUES (%s, 2026, 8607, NULL, 870, 871, 'finished', 2, 1, '2026-11-01T20:00Z', '2026-11-01', '2026-11-01T22:00Z', 'pitchapi')""",
            (mid,),
        )
        self.db.execute(
            """INSERT INTO agg.standings(competition_season_id, stage, group_name, team_id, position, played, won, drawn, lost, goals_for, goals_against, points, updated_at)
               SELECT 8607, NULL, NULL, team_id, row_number() OVER (ORDER BY results[2]*3 DESC, team_id),
                      results[1], results[2], results[3], results[4], results[5], results[6], results[2]*3, '2026-11-02T00:00Z'
               FROM core.table_results(8607)"""
        )
        self.assertEqual([r[0] for r in self.db.execute("SELECT DISTINCT source FROM api.standings WHERE competition_season_id = 8607").fetchall()], ["sportscore"])

    def test_gh432_5_august_qualifying_playoff_does_not_freeze_uefa_league_phase(self):
        # Adversarial #2b: August qualifying play-off (r.stage='playoff') must NOT freeze League Phase (r.stage='group')
        teams = [(880 + i, f"t_ucl{i:03d}", f"UCL Club {i}") for i in range(4)]
        self._seed_league(8608, 8608, "l_0bfbkO", "Champions League", "INT-2", teams)
        self.db.execute(
            """INSERT INTO core.rounds(id, competition_season_id, name, stage)
               VALUES (86080, 8608, 'Play-offs', 'playoff'),
                      (86081, 8608, 'League Stage - Round 1', 'group'),
                      (86082, 8608, 'League Stage - Round 2', 'group')"""
        )
        # August qualifying play-off + September League Phase Round 1
        self.db.execute(
            """INSERT INTO core.matches(id, season_id, competition_season_id, round_id, home_team_id, away_team_id,
                 status, home_score, away_score, kickoff_at, match_date, source)
               VALUES (900800, 2026, 8608, 86080, 880, 881, 'finished', 1, 0, '2026-08-20T19:00Z', '2026-08-20', 'pitchapi'),
                      (900801, 2026, 8608, 86081, 880, 881, 'finished', 2, 0, '2026-09-16T19:00Z', '2026-09-16', 'pitchapi'),
                      (900802, 2026, 8608, 86081, 882, 883, 'finished', 1, 1, '2026-09-16T19:00Z', '2026-09-16', 'pitchapi')"""
        )
        self.db.execute(
            """INSERT INTO core.standings_official(competition_season_id, source, stage, group_name, team_id, position, played, won, drawn, lost, goals_for, goals_against, points, basis, as_of)
               SELECT 8608, 'sportscore', NULL, NULL, team_id, row_number() OVER (ORDER BY results[2]*3+results[3] DESC, team_id),
                      results[1], results[2], results[3], results[4], results[5], results[6], results[2]*3+results[3], results, '2026-09-17T00:00Z'
               FROM core.table_results(8608)"""
        )
        # October League Phase Round 2 finishes -> MUST fall back to fresh Vega (not frozen by August qualifying play-off!)
        self.db.execute(
            """INSERT INTO core.matches(id, season_id, competition_season_id, round_id, home_team_id, away_team_id,
                 status, home_score, away_score, kickoff_at, match_date, first_finished_at, source)
               VALUES (900803, 2026, 8608, 86082, 880, 882, 'finished', 3, 1, '2026-10-01T19:00Z', '2026-10-01', '2026-10-01T21:00Z', 'pitchapi')"""
        )
        self.db.execute(
            """INSERT INTO agg.standings(competition_season_id, stage, group_name, team_id, position, played, won, drawn, lost, goals_for, goals_against, points, updated_at)
               SELECT 8608, NULL, NULL, team_id, row_number() OVER (ORDER BY results[2]*3+results[3] DESC, team_id),
                      results[1], results[2], results[3], results[4], results[5], results[6], results[2]*3+results[3], '2026-10-02T00:00Z'
               FROM core.table_results(8608)"""
        )
        self.assertEqual([r[0] for r in self.db.execute("SELECT DISTINCT source FROM api.standings WHERE competition_season_id = 8608").fetchall()], ["vega"])

    def test_gh432_1_nulls_last_beats_historical_opta_edition(self):
        # Historical Opta edition (is_current IS NULL) must NOT beat live is_current = TRUE edition
        import re

        teams = [(840, "t_tur001", "Galatasaray"), (841, "t_tur002", "Fenerbahce")]
        self._seed_league(8604, 8604, "l_0S1uaf", "Super Lig", "TUR", teams)
        # Historical 2021/2022 edition with is_current = NULL (as Opta backfill writes it) and Vega standings
        self.db.execute(
            """INSERT INTO core.competition_seasons(id, competition_id, season_id, native_label, is_current)
               VALUES (8605, 8604, 2021, '2021/2022', NULL)"""
        )
        for pos, tid in enumerate((840, 841), 1):
            self.db.execute(
                """INSERT INTO agg.standings(competition_season_id, stage, group_name, team_id, position, played, won, drawn, lost, goals_for, goals_against, points, updated_at)
                   VALUES (8605, NULL, NULL, %s, %s, 38, 20, 10, 8, 60, 40, 70, '2022-05-25T00:00Z')""",
                (tid, pos),
            )
            self.db.execute(
                """INSERT INTO core.standings_official(competition_season_id, source, stage, group_name, team_id, position, played, won, drawn, lost, goals_for, goals_against, points, as_of)
                   VALUES (8604, 'sportscore', NULL, NULL, %s, %s, 14, 11, 2, 1, 32, 10, 35, '2026-12-05T00:00Z')""",
                (tid, pos),
            )
        ref_src = (ROOT / "api" / "src" / "routes" / "reference.mjs").read_text(encoding="utf-8")
        m = re.search(r"const rows = await read\(\s*`([\s\S]*?)`,\s*\[competition, season \?\? null\]", ref_src)
        self.assertIsNotNone(m)
        sql = m.group(1).replace("$1", "%s").replace("$2::text", "%s::text")
        cur = self.db.execute(sql, ("l_0S1uaf", None))
        rows = cur.fetchall()
        cols = [d.name for d in cur.description]
        by_col = [dict(zip(cols, r)) for r in rows]
        self.assertEqual(len(by_col), 2)
        self.assertEqual({r["season"] for r in by_col}, {"2026/2027"})
        self.assertEqual({r["source"] for r in by_col}, {"sportscore"})
        # Adversarial #6: when no edition is is_current=TRUE, newer NULL edition (2026/2027) must beat older FALSE edition (2021/2022)
        self.db.execute("UPDATE core.competition_seasons SET is_current = NULL WHERE id = 8604")
        self.db.execute("UPDATE core.competition_seasons SET is_current = false WHERE id = 8605")
        cur2 = self.db.execute(sql, ("l_0S1uaf", None))
        by_col2 = [dict(zip([d.name for d in cur2.description], r)) for r in cur2.fetchall()]
        self.assertEqual({r["season"] for r in by_col2}, {"2026/2027"})

    def test_gh432_2_superligaen_nordic_transliteration_e2e(self):
        from datetime import datetime, timezone

        teams = [(850, "t_dk001", "Brøndby IF"), (851, "t_dk002", "SønderjyskE"),
                 (852, "t_dk003", "FC København"), (853, "t_dk004", "FC Nordsjælland")]
        self._seed_league(8606, 8606, "l_49Zmno", "Superliga", "DEN", teams)
        self.db.execute(
            """INSERT INTO core.matches(id, season_id, competition_season_id, home_team_id, away_team_id,
                 status, home_score, away_score, kickoff_at, match_date, source)
               VALUES (900500, 2026, 8606, 850, 851, 'finished', 2, 1, '2026-11-10T18:00Z', '2026-11-10', 'pitchapi'),
                      (900501, 2026, 8606, 852, 853, 'finished', 1, 0, '2026-11-10T18:00Z', '2026-11-10', 'pitchapi')"""
        )
        body = {
            "sport": "football",
            "competition_slug": "danish-superliga",
            "tables": [{"group": "", "rows": [
                {"team": "Brondby IF", "pos": 1, "p": 1, "w": 1, "d": 0, "l": 0, "gf": 2, "ga": 1, "pts": 3},
                {"team": "FC Kobenhavn", "pos": 2, "p": 1, "w": 1, "d": 0, "l": 0, "gf": 1, "ga": 0, "pts": 3},
                {"team": "Sonderjyske", "pos": 3, "p": 1, "w": 0, "d": 0, "l": 1, "gf": 1, "ga": 2, "pts": 0},
                {"team": "FC Nordsjaelland", "pos": 4, "p": 1, "w": 0, "d": 0, "l": 1, "gf": 0, "ga": 1, "pts": 0},
            ]}],
        }
        written, unmatched = sportscore.run(self.db, lambda _u: body, "standings:l_49Zmno", datetime(2026, 11, 15, 12, tzinfo=timezone.utc))
        self.assertEqual((written, unmatched), (4, 0))


if __name__ == "__main__":
    unittest.main()
