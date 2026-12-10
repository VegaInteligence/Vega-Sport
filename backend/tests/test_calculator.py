"""Season aggregates on a hand-built league whose every expected value is known."""

import math, os, sys, unittest
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
try:
    import psycopg
except ImportError:
    psycopg = None
DSN = os.environ.get("VEGA_V2_AGG_TEST_DSN")

from vega import agg_schema
from vega.metric_catalog import NOT_METRICS, PLAYER_METRICS, TEAM_METRICS
from template_base import fresh


def xpts(a, b):
    """Independent Poisson model, same as club-scout.js outcomeChances."""
    pa = [math.exp(-max(a, 0.01)) * max(a, 0.01) ** i / math.factorial(i) for i in range(11)]
    pb = [math.exp(-max(b, 0.01)) * max(b, 0.01) ** j / math.factorial(j) for j in range(11)]
    win = sum(pa[i] * pb[j] for i in range(11) for j in range(11) if i > j)
    draw = sum(pa[i] * pb[i] for i in range(11))
    return 3 * win + draw


class GeneratedMigrationTest(unittest.TestCase):
    def test_committed_agg_migration_matches_the_catalog(self):
        committed = (ROOT / "sql" / "009_agg_validated.sql").read_text(encoding="utf-8")
        self.assertEqual(committed, agg_schema.migration_sql())


@unittest.skipUnless(DSN and psycopg, "requires disposable local agg DB and psycopg")
class CalculatorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        target = urlparse(DSN)
        if target.hostname not in ("localhost", "127.0.0.1", "::1") or target.path != "/vega_v2_agg_test":
            raise RuntimeError("dedicated local agg DB required")
        from vega.store import connect_local, Store

        cls.db = connect_local(DSN)
        if cls.db.execute(
            "SELECT to_regnamespace('core') IS NULL AND to_regnamespace('agg') IS NULL AND to_regnamespace('ops') IS NULL"
        ).fetchone()[0] is not True:
            raise RuntimeError("test DB must be empty")
        cls.db = fresh(DSN, cls.db)
        with cls.db.transaction():
            Store(cls.db).season("2025/2026")
        cls.build()

    @classmethod
    def tearDownClass(cls):
        cls.db.execute("DROP SCHEMA IF EXISTS api,ops,agg,core CASCADE")
        cls.db.close()

    @classmethod
    def build(cls):
        x = cls.db.execute
        x("INSERT INTO core.competitions(id,name) VALUES(1,'League')")
        x("INSERT INTO core.competition_seasons(id,competition_id,season_id,native_label) VALUES(1,1,2025,'2025/2026')")
        x("INSERT INTO core.teams(id,name) VALUES(1,'Alpha'),(2,'Bravo'),(3,'Charlie')")
        x("INSERT INTO core.players(id,name) VALUES(10,'Ten'),(11,'Eleven')")
        x("INSERT INTO core.rounds(id,competition_season_id,name,stage) VALUES(1,1,'Matchday 1','regular'),(2,1,'Final','final')")
        x("""INSERT INTO core.matches(id,competition_season_id,season_id,source,round_id,status,home_team_id,away_team_id,home_score,away_score) VALUES
            (1,1,2025,'pitchapi',1,'finished',1,2,2,1),
            (2,1,2025,'pitchapi',1,'finished',2,3,0,0),
            (3,1,2025,'pitchapi',1,'finished',3,1,1,3),
            (4,1,2025,'pitchapi',1,'not_started',1,3,NULL,NULL),
            (5,1,2025,'pitchapi',2,'finished',1,3,0,4)""")
        x("""INSERT INTO core.match_coverage(season_id,match_id,events) VALUES
            (2025,1,'ok'),(2025,2,'ok'),(2025,3,'unavailable'),(2025,4,'pending'),(2025,5,'unavailable')""")
        x("""INSERT INTO core.team_match_stats(season_id,match_id,team_id,period,xg,passes,accurate_passes,possession_pct) VALUES
            (2025,1,1,'all',1.8,400,340,55),(2025,1,2,'all',0.9,300,240,45),
            (2025,2,2,'all',NULL,350,280,50),(2025,2,3,'all',0.5,350,290,50),
            (2025,3,3,'all',1.0,250,200,40),(2025,3,1,'all',2.2,450,400,60)""")
        x("""INSERT INTO core.player_match_stats(season_id,match_id,team_id,player_id,minutes_played,goals,xg,accurate_passes,accurate_passes_total,top_speed_kmh) VALUES
            (2025,1,1,10,90,1,0.8,40,50,31.5),
            (2025,3,1,10,45,2,NULL,20,NULL,33.0),
            (2025,1,2,11,90,1,0.4,30,40,NULL)""")
        x("""INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter) VALUES
            (2025,1,1,10,true),(2025,3,1,10,false),(2025,1,2,11,true)""")
        x("""INSERT INTO core.match_events(season_id,match_id,team_id,seq,event_type,minute,period,score_home,score_away) VALUES
            (2025,1,1,1,'goal',10,'first_half',1,0),(2025,1,2,2,'goal',35,'first_half',1,1),(2025,1,1,3,'goal',80,'second_half',2,1)""")

    def player(self, pid, *cols):
        return self.db.execute(
            f"SELECT {','.join(cols)} FROM agg.player_season_stats WHERE player_id=%s AND competition_season_id=1", (pid,)
        ).fetchone()

    def team(self, tid, *cols):
        return self.db.execute(
            f"SELECT {','.join(cols)} FROM agg.team_season_stats WHERE team_id=%s AND competition_season_id=1", (tid,)
        ).fetchone()

    def test_1_catalog_covers_every_numeric_source_column(self):
        known = {}
        for m in (*PLAYER_METRICS, *TEAM_METRICS):
            known.setdefault(m.table, set()).add(m.column)
        for table in ("player_match_stats", "player_match_advanced", "team_match_stats", "team_match_advanced"):
            numeric = {
                c for (c,) in self.db.execute(
                    "SELECT column_name FROM information_schema.columns WHERE table_schema='core' AND table_name=%s AND data_type IN ('smallint','integer','real','double precision','numeric')",
                    (table,),
                )
            } - {"season_id", "match_id", "team_id", "player_id"}
            full = "core." + table
            missing = numeric - known.get(full, set()) - NOT_METRICS[full]
            self.assertEqual(missing, set(), table)

    def test_1b_every_metric_has_a_definition(self):
        from vega.metric_catalog import PLAYER_RATIOS, TEAM_RATIOS

        expected = len(PLAYER_METRICS) + len(TEAM_METRICS) + len(PLAYER_RATIOS) + len(TEAM_RATIOS)
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM agg.metric_definitions WHERE source_family <> 'derived'").fetchone()[0], expected
        )
        # The club indicators of api.team_season, minus the two keys that are also raw metrics.
        from vega.models import TEAM_INDICATORS

        self.assertEqual(
            self.db.execute("SELECT count(*) FROM agg.metric_definitions WHERE source_family = 'derived'").fetchone()[0],
            len(TEAM_INDICATORS) - 2,
        )
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM agg.metric_definitions WHERE label_fr IS NOT NULL").fetchone()[0],
            len(TEAM_INDICATORS) + 27,
        )
        self.assertEqual(
            self.db.execute("SELECT aggregation,numerator_key,denominator_key FROM agg.metric_definitions WHERE entity_type='team' AND key='ppda'").fetchone(),
            ("ratio", "opponent_passes", "defensive_actions"),
        )

    def test_2_full_refresh(self):
        from vega.calculator import refresh_competition_season

        refresh_competition_season(self.db, 1)
        # Player 10: xG exists on 90 of 135 minutes, so xG/90 = 0.8, never 0.8/135*90.
        apps, starts, minutes, goals, goals_n, goals_min, xg, xg_n, xg_min = self.player(
            10, "appearances", "starts", "minutes", "goals_sum", "goals_n", "goals_min", "xg_sum", "xg_n", "xg_min"
        )
        self.assertEqual((apps, starts, minutes, goals, goals_n, goals_min), (2, 1, 135, 3, 2, 135))
        self.assertAlmostEqual(xg, 0.8, places=5)
        self.assertEqual((xg_n, xg_min), (1, 90))
        num, den, n = self.player(10, "pass_completion_num", "pass_completion_den", "pass_completion_n")
        self.assertEqual((num, den, n), (40, 50, 1))
        self.assertAlmostEqual(self.player(10, "top_speed_kmh_max")[0], 33.0, places=4)
        # Team Alpha: the final is excluded from the standings, not from the season totals.
        matches, won, gf, ga, pts, cs, xp, xpm = self.team(
            1, "matches", "won", "goals_for", "goals_against", "points", "clean_sheets", "xpts", "xpts_matches"
        )
        self.assertEqual((matches, won, gf, ga, pts, cs), (3, 2, 5, 6, 6, 0))
        self.assertAlmostEqual(xp, xpts(1.8, 0.9) + xpts(2.2, 1.0), places=3)
        self.assertEqual(xpm, 2)
        self.assertAlmostEqual(self.team(1, "for_xg_sum")[0], 4.0, places=4)
        self.assertEqual(self.team(1, "for_xg_n")[0], 2)
        self.assertAlmostEqual(self.team(1, "against_xg_sum")[0], 1.9, places=4)
        # Bravo has no xG in match 2: one xPts match only.
        self.assertEqual(self.team(2, "xpts_matches")[0], 1)
        num, den = self.team(1, "for_pass_completion_num", "for_pass_completion_den")
        self.assertEqual((num, den), (740, 850))
        self.assertEqual(self.team(1, "for_possession_pct_n")[0], 2)
        standings = self.db.execute(
            "SELECT team_id,position,played,points FROM agg.standings WHERE competition_season_id=1 ORDER BY position"
        ).fetchall()
        self.assertEqual(standings, [(1, 1, 2, 6), (2, 2, 2, 1), (3, 3, 2, 1)])
        # Game states: only matches whose events reach the final score count.
        alpha = self.db.execute(
            "SELECT matches,scored_first,scored_first_won,scored_first_points,points_dropped_from_lead,minutes_leading,minutes_level FROM agg.team_game_states WHERE team_id=1"
        ).fetchone()
        self.assertEqual(alpha, (1, 1, 1, 3, 0, 38, 55))
        bravo = self.db.execute(
            "SELECT matches,conceded_first,conceded_first_lost,goalless,points_from_behind FROM agg.team_game_states WHERE team_id=2"
        ).fetchone()
        self.assertEqual(bravo, (2, 1, 1, 1, 0))

    def test_3_dirty_scopes_are_processed_and_published(self):
        from vega.calculator import process_dirty

        self.db.execute("UPDATE core.matches SET home_score=2,away_score=2 WHERE id=1")
        self.db.execute("DELETE FROM core.player_match_stats WHERE player_id=11")
        self.db.execute(
            "INSERT INTO ops.dirty_scopes(scope_kind,player_id,team_id,competition_season_id) VALUES('player_season',11,2,1),('team_season',NULL,1,1),('competition_season',NULL,NULL,1)"
        )
        self.assertEqual(process_dirty(self.db), 3)
        # Only the edition's cohorts (1 club + 4 position groups) remain, queued for the models.
        self.assertEqual(
            self.db.execute("SELECT scope_kind::text, count(*) FROM ops.dirty_scopes GROUP BY 1").fetchall(), [("cohort", 5)]
        )
        self.assertIsNone(self.player(11, "minutes"))
        self.assertEqual(self.team(1, "drawn", "points"), (1, 4))
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM ops.resource_versions WHERE published_at IS NOT NULL").fetchone()[0], 3
        )

    def test_3b_scopes_are_cleared_in_the_order_the_collector_marks_them(self):
        from vega.calculator import process_dirty
        from vega.store import dirty_scope_order

        # Queued oldest first in the reverse of the collector's order of marking.
        queued = [("team_season", None, 2), ("team_season", None, 1), ("player_season", 11, 2), ("player_season", 10, 1), ("competition_season", None, None)]
        for age, (kind, player, team) in enumerate(queued):
            self.db.execute(
                "INSERT INTO ops.dirty_scopes(scope_kind,player_id,team_id,competition_season_id,queued_at) VALUES(%s,%s,%s,1,now() - make_interval(secs => %s))",
                (kind, player, team, 100 - age),
            )
        scopes = {
            row[0]: row[1:]
            for row in self.db.execute("SELECT id,scope_kind::text,player_id,team_id FROM ops.dirty_scopes WHERE scope_kind<>'cohort'")
        }
        cleared = []

        class Recorder:
            def __init__(self, conn):
                self._conn = conn

            def __getattr__(self, name):
                return getattr(self._conn, name)

            def execute(self, query, params=None, **kwargs):
                if isinstance(query, str) and query.startswith("DELETE FROM ops.dirty_scopes"):
                    cleared.append(scopes[params[0]])
                return self._conn.execute(query, params, **kwargs)

        self.assertEqual(process_dirty(Recorder(self.db)), 5)
        self.assertEqual(len(cleared), 5)
        self.assertEqual(cleared, sorted(cleared, key=lambda scope: dirty_scope_order(*scope)))
        self.assertEqual(cleared[0], ("competition_season", None, None))
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM ops.dirty_scopes WHERE scope_kind<>'cohort'").fetchone()[0], 0
        )

    def test_4_xpts_function_matches_the_site_model(self):
        p_win, p_draw, p_loss, value = self.db.execute("SELECT (agg.xpts_v1(1.8,0.9)).*").fetchone()
        self.assertAlmostEqual(value, xpts(1.8, 0.9), places=4)
        self.assertAlmostEqual(p_win + p_draw + p_loss, 1, places=4)
        self.assertIsNone(self.db.execute("SELECT agg.xpts_v1(NULL,1.0)").fetchone()[0])
        self.assertEqual(
            self.db.execute("SELECT core.pct(3,0), core.per90(1,0), core.age_on('2000-06-15','2026-06-14')").fetchone(),
            (None, None, 25),
        )


@unittest.skipUnless(DSN and psycopg, "requires disposable local agg DB and psycopg")
class ApiViewTest(CalculatorTest):
    """The api views read the same hand-built league after a full refresh."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from vega.calculator import refresh_competition_season

        refresh_competition_season(cls.db, 1)

    # The inherited calculator tests already ran in CalculatorTest.
    test_1_catalog_covers_every_numeric_source_column = None
    test_1b_every_metric_has_a_definition = None
    test_2_full_refresh = None
    test_3_dirty_scopes_are_processed_and_published = None
    test_4_xpts_function_matches_the_site_model = None

    def one(self, query, params=()):
        return self.db.execute(query, params).fetchone()

    def test_committed_api_migration_matches_the_generator(self):
        from vega import api_schema

        committed = (ROOT / "sql" / "012_api_views.sql").read_text(encoding="utf-8")
        self.assertEqual(committed, api_schema.migration_sql())
        renamed = (ROOT / "sql" / "049_rating_names.sql").read_text(encoding="utf-8")
        self.assertEqual(renamed, api_schema.rating_rename_sql())

    def test_every_view_answers(self):
        views = [r[0] for r in self.db.execute(
            "SELECT table_schema||'.'||table_name FROM information_schema.views WHERE table_schema IN ('api','ops') ORDER BY 1"
        )]
        self.assertEqual(len([v for v in views if v.startswith("api.")]), 225)  # 21 + 5 read API (016) + 3 players (019) + media (020) + 4 matches (021) + 2 (022) + cards (023) + 3 search (024) + 4 archives (025) + 4 rankings (026) + 4 Wikidata (027) + 2 cups (028) + honours (029) + 19 match details and profiles (031) + 2 power rankings (032) + cup tables (035) + power roles (037) + season keys (039) + 12 status page (043) + 2 home settings (044) + home leaders (046) + edition keys (047) + home player rows (048) + presence (053) + 2 performance peers (055) + player match keys (057) + 2 archive seasons (058) + 3 player list (060) + match keys (066) + power role counts (069) + 2 league strength (073) + 3 forecasts (076) + schedule forecasts (078) + pass partners (079) + 3 profile vectors (081) + 2 substitutions (082) + halves and pass edges (083) + 5 in-play (086) + 2 returns (087) + 2 breakouts (088) + action values (089) + 3 line-ups (090) + line-up forecasts (091) + pressing rows and keepers' shots (092) + match grades (099) + team age minutes (100) + player fact coverage (104) + confirmed contracts and market values (106) + grade editions (107) + 3 league rounds (109) + match odds (111) + league fates (112) + provider reader progress (114) + player injuries and injury reads (116) + cup stage odds (122) + team style centiles (123) + cup round opponents (124) + cup team groups (125) + match scoring (132) + player transfers and transfer reads (135) + half coverage (137_half_metric_coverage) + 5 World Cup match reads (138_worldcup_match_reads) + 2 archive details (140_football_data) + archive match aliases (143) + grade status (155) + 8 players page reads (161) + team fit (162) + 2 player levels (167) + home rules v2 (171) + international goals (172) + 4 absences: player suspensions and suspension reads, team absence players, team absences (174) + 2 Ballon d'Or race reads (175) + 2 probable line-ups (176) + 2 match absences: match absence players, match absences (181) + 2 replacement filter views: player replacement ages, player replacement values (190) + 4 site-speed views: season finished matches, dirty editions, edition table form, club season directory (191) + the forecasts kept (194) + 3 home read views: home match meta, home graded appearances, home player names (199) + cup match detail fixtures (200) + 5 cold-cache home read views: home match dates, home window matches, home team names, home team profiles, home weekly grades (201) + opta xMetrics (207) + 9 lean Read API hotpath key/metadata views (215) + home_forecast_log (216) + 2 lean player/club views: match_player_summary, club_directory_sides (217) + 3 lean home views: home_leader_matches, home_finishing_stats, home_player_played (218) + match_highlights (219) + match_forecast_terms (231)
        # The ops views one by one (FAILURE_MODES_OPTIMISATIONS.md GH171-o): freshness, backlog and coverage gaps (012),
        # live reliability (042), the statements' statistics (179).
        self.assertEqual(
            sorted(v for v in views if v.startswith("ops.")),
            ["ops.live_reliability", "ops.statement_stats", "ops.v_backlog", "ops.v_coverage_gaps", "ops.v_freshness"],
        )
        preloaded = "pg_stat_statements" in self.one("SHOW shared_preload_libraries")[0]
        for view in views:
            if view == "ops.statement_stats" and not preloaded:
                # A server that does not preload the module (a local one; CI's does, as the base) refuses the read (GH171-c).
                with self.assertRaises(psycopg.errors.ObjectNotInPrerequisiteState):
                    self.db.execute(f"SELECT * FROM {view} LIMIT 5").fetchall()
                continue
            self.db.execute(f"SELECT * FROM {view} LIMIT 5").fetchall()

    def test_season_values_are_computed_on_covered_minutes(self):
        xg_p90, pass_pct = self.one("SELECT xg_p90, pass_completion_pct FROM api.player_season WHERE player_id=10")
        self.assertAlmostEqual(xg_p90, 0.8, places=4)
        self.assertAlmostEqual(pass_pct, 80.0, places=4)
        # The source's rating is gone (108): Vega grades every match itself.
        self.assertNotIn("rating_avg", [d.name for d in self.db.execute("SELECT * FROM api.player_season LIMIT 0").description])
        ppm, xg_pm, tilt = self.one("SELECT ppm, xg_pm, pass_accuracy_pct FROM api.team_season WHERE team_id=1")
        self.assertAlmostEqual(ppm, 2.0, places=4)
        self.assertAlmostEqual(xg_pm, 2.0, places=4)
        self.assertAlmostEqual(tilt, 100 * 740 / 850, places=3)

    def test_public_ids_and_match_reads(self):
        self.assertEqual(self.one("SELECT api.public_id('match', 1)")[0], "m_v0000001")
        self.assertEqual(self.one("SELECT count(*) FROM api.match_goals WHERE match_id=1")[0], 3)
        self.assertAlmostEqual(
            self.one("SELECT xpts FROM api.match_xpts WHERE match_id=1 AND team_id=1")[0], xpts(1.8, 0.9), places=3
        )
        self.assertEqual(
            self.one("SELECT stage, home_name, away_name FROM api.match_list WHERE match_id=5"),
            ("final", "Alpha", "Charlie"),
        )

    def test_cup_tie_and_standings(self):
        self.assertEqual(
            self.one("SELECT winner_team_id, decided_by, legs FROM api.cup_ties WHERE round_id=2"), (3, "score", 1)
        )
        rows = self.db.execute(
            "SELECT team_id, position, source FROM api.standings WHERE competition_season_id=1 ORDER BY position"
        ).fetchall()
        self.assertEqual([r[0] for r in rows], [1, 2, 3])
        self.assertEqual({r[2] for r in rows}, {"vega"})
        # An official table replaces the computed one only when it holds every club of it (VI-29,
        # FAILURE_MODES_SPORTSCORE.md §2.3 and §4: one official row used to hide the whole table).
        self.db.execute(
            "INSERT INTO core.standings_official(competition_season_id,team_id,position,points,source,as_of) VALUES(1,3,1,9,'sportscore',now())"
        )
        self.assertEqual(
            {r[1] for r in self.db.execute("SELECT team_id, source FROM api.standings WHERE competition_season_id=1").fetchall()},
            {"vega"},
        )
        self.db.execute(
            "INSERT INTO core.standings_official(competition_season_id,team_id,position,points,source,as_of) VALUES(1,1,2,6,'sportscore',now()),(1,2,3,1,'sportscore',now())"
        )
        self.assertEqual(
            self.db.execute("SELECT team_id, source FROM api.standings WHERE competition_season_id=1 ORDER BY position").fetchall(),
            [(3, "sportscore"), (1, "sportscore"), (2, "sportscore")],
        )
        self.db.execute("DELETE FROM core.standings_official")
