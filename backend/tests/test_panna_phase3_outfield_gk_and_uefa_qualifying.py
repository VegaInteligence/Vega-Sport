"""End-to-end failure-mode tests for GH #379 / VI-199:
- FM-1B/1C: Opta load_player_stats and load_xmetrics must never pollute outfield rows with GK columns.
- FM-1D: level.judge and power.assign_roles must ignore polluted goals_prevented=0.0 on outfielders.
- FM-1E: Chunked idempotent repair cleans outfield GK pollution while preserving real & emergency GKs.
- FM-2A/2B/2C: Opta UEFA summer qualifying matches are isolated into core.rounds(stage='qualifying'),
  preventing SportScore standings disqualification and season projection explosion.
"""

from datetime import date, datetime, timezone
from pathlib import Path
import os
import tempfile
import unittest

import psycopg
import pyarrow as pa
import pyarrow.parquet as pq

from vega import calculator, forecast, level, power
from vega.panna import ingest, reconcile
from vega.store import migrate as apply_migrations


TEST_DSN = os.environ.get("VEGA_V2_PANNADATA_E2E_DSN") or os.environ.get("VEGA_V2_TEST_DSN")


def _write_parquet(directory: Path, name: str, data: dict) -> Path:
    path = directory / name
    pq.write_table(pa.table(data), path)
    return path


class TestOutfieldGkAndUefaQualifyingPure(unittest.TestCase):
    """Pure unit/contract checks for FM-1D and FM-2B."""

    def test_fm1d_level_and_power_ignore_zero_goals_prevented_sentinel(self):
        # An outfield player mis-filed at pos=0 with polluted goals_prevented=0.0 must NOT be dropped as GK.
        rows = [
            {
                "match_id": 1, "player_id": 10, "team_id": 1, "position_id": 65,
                "minutes_played": 90, "formation": "4-3-3", "top": 105,
                "goals_prevented": 0.0, "saves": None, "high_claims": None, "punches": None, "sweeper_actions": None,
                "national": False,
            },
            {
                "match_id": 2, "player_id": 10, "team_id": 1, "position_id": 0,
                "minutes_played": 30, "formation": "4-3-3", "top": 105,
                "goals_prevented": 0.0, "saves": None, "high_claims": None, "punches": None, "sweeper_actions": None,
                "national": False,
            },
            # An outfield sub with position_id=None, no prior slot minutes, and polluted goals_prevented=0.0
            # must NOT be assigned role='goalkeeper' by power.assign_roles!
            {
                "match_id": 3, "player_id": 20, "team_id": 1, "position_id": None,
                "minutes_played": 25, "formation": "4-3-3", "top": 105,
                "goals_prevented": 0.0, "saves": None, "high_claims": None, "punches": None, "sweeper_actions": None,
                "national": False,
            },
            # A real keeper with position_id=None and real non-zero goals_prevented=-0.4 MUST still be goalkeeper.
            {
                "match_id": 4, "player_id": 30, "team_id": 1, "position_id": None,
                "minutes_played": 90, "formation": "4-3-3", "top": 105,
                "goals_prevented": -0.4, "saves": None, "high_claims": None, "punches": None, "sweeper_actions": None,
                "national": False,
            },
        ]
        assigned = power.assign_roles(rows)
        by_key = {(r["match_id"], r["player_id"]): r["role"] for r in assigned}
        self.assertNotIn((3, 20), by_key, "outfield sub with polluted goals_prevented=0.0 must not become goalkeeper")
        self.assertEqual(by_key[(4, 30)], "goalkeeper")

        judged = level.judge(assigned, level.main_roles(assigned), set())
        p10_matches = [r["match_id"] for r in judged if r["player_id"] == 10]
        self.assertEqual(sorted(p10_matches), [1, 2], "outfield player's sub match with polluted goals_prevented=0.0 must be kept at main role")

    def test_fm2b_conference_league_six_match_cap_and_knockout_sql(self):
        # KNOCKOUT SQL must explicitly exclude stage='qualifying'.
        self.assertIn("qualifying", forecast.KNOCKOUT.lower())
        # Conference League (l_2WZ2tt) has 6 league-phase matches per club; UCL/UEL have 8.
        self.assertEqual(forecast.LEAGUE_PHASE_MATCHES_BY_CUP["l_0bfbkO"], 8)
        self.assertEqual(forecast.LEAGUE_PHASE_MATCHES_BY_CUP["l_38d9HA"], 8)
        self.assertEqual(forecast.LEAGUE_PHASE_MATCHES_BY_CUP["l_2WZ2tt"], 6)
        # 8 clubs each play 6 finished games, plus a 7th un-rounded knockout fixture:
        # passing phases={772: 6} must classify the 7th match as 'outside', not 'to_play'.
        rows = []
        mid = 1
        clubs = list(range(1, 9))
        for i in range(6):
            for j in range(0, 8, 2):
                h = clubs[(j + i) % 8]
                a = clubs[(j + i + 1) % 8]
                rows.append((mid, 772, h, a, False, "finished", 1, 0, True, False, datetime(2026, 10 + (i // 2), 1 + i, tzinfo=timezone.utc), False))
                mid += 1
        # 7th un-rounded fixture (knockout play-off listed before round is set)
        rows.append((mid, 772, 1, 2, False, "not_started", None, None, True, False, datetime(2027, 2, 18, tzinfo=timezone.utc), False))
        table, fixtures = forecast.league_state(rows, phases={772: 6})[772]
        ledger = forecast.league_ledger(rows, phases={772: 6})[772]
        self.assertEqual(len(table), 8)
        self.assertEqual(fixtures, [])
        self.assertEqual(ledger["outside"], 1)


@unittest.skipUnless(TEST_DSN, "requires disposable local test DB (VEGA_V2_PANNADATA_E2E_DSN / VEGA_V2_TEST_DSN)")
class TestOutfieldGkAndUefaQualifyingE2E(unittest.TestCase):
    """End-to-end PostgreSQL tests covering Opta ingest, repair, standings, and forecasts."""

    @classmethod
    def setUpClass(cls):
        from template_base import is_disposable_local_dsn

        if not is_disposable_local_dsn(TEST_DSN):
            raise RuntimeError("Disposable local test database required")
        cls.conn = psycopg.connect(TEST_DSN, autocommit=True)
        with cls.conn.cursor() as cur:
            cur.execute("DROP SCHEMA IF EXISTS core, agg, api, ops CASCADE")
        apply_migrations(cls.conn)
        cls.conn.autocommit = False

    @classmethod
    def tearDownClass(cls):
        cls.conn.close()

    def setUp(self):
        self.conn.rollback()
        with self.conn.transaction():
            self.conn.execute(
                """TRUNCATE core.matches, core.rounds, core.competition_seasons, core.competitions,
                            core.teams, core.players, core.provider_ids, core.seasons,
                            core.standings_official, core.opta_lineup_details,
                            core.opta_player_match_extra, core.opta_player_xmetrics,
                            agg.standings, agg.player_season_stats, ops.dirty_scopes,
                            ops.family_provenance, ops.identity_review, ops.resource_versions
                   RESTART IDENTITY CASCADE"""
            )
            self.conn.execute("INSERT INTO core.countries(code) VALUES ('ENG'), ('ESP'), ('TUR'), ('AZE'), ('INT-2') ON CONFLICT DO NOTHING")
            self.conn.execute("INSERT INTO core.seasons(id, label) VALUES (2026, '2026/2027') ON CONFLICT DO NOTHING")
            self.conn.execute("SELECT core.ensure_season_partitions(2026)")

    def _seed_match_and_players(self):
        with self.conn.transaction():
            cid = self.conn.execute(
                "INSERT INTO core.competitions(name, country_code, kind, tier) VALUES ('La Liga', 'ESP', 'league', 1) RETURNING id"
            ).fetchone()[0]
            self.conn.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('competition', 'opta', 'La_Liga', %s, true)",
                (cid,),
            )
            csid = self.conn.execute(
                "INSERT INTO core.competition_seasons(competition_id, season_id, native_label, is_current) VALUES (%s, 2026, '2026/2027', true) RETURNING id",
                (cid,),
            ).fetchone()[0]
            t_home = self.conn.execute("INSERT INTO core.teams(name, country_code) VALUES ('FC Barcelona', 'ESP') RETURNING id").fetchone()[0]
            t_away = self.conn.execute("INSERT INTO core.teams(name, country_code) VALUES ('Atletico Madrid', 'ESP') RETURNING id").fetchone()[0]
            self.conn.execute(
                """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current)
                   VALUES ('team', 'opta', 'ot_barca', %s, true), ('team', 'opta', 'ot_atleti', %s, true)""",
                (t_home, t_away),
            )
            # Match 1: PitchAPI-covered match linked to Opta (like m_0fuQ35)
            m_pitch = self.conn.execute(
                """INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source)
                   VALUES (%s, 2026, '2026-12-02', 'finished', %s, %s, 2, 1, 'pitchapi') RETURNING id""",
                (csid, t_home, t_away),
            ).fetchone()[0]
            self.conn.execute(
                """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current)
                   VALUES ('match', 'pitchapi', 'm_0fuQ35', %s, true), ('match', 'opta', 'om_barca_atleti', %s, true)""",
                (m_pitch, m_pitch),
            )
            # Players: Pedri (outfield starter), Ferran (outfield sub), Joan Garcia (starting GK),
            # Szczesny (sub GK with core.players.position_id=11), Giroud (emergency outfield GK).
            p_pedri = self.conn.execute("INSERT INTO core.players(name, position_id) VALUES ('Pedri', 75) RETURNING id").fetchone()[0]
            p_ferran = self.conn.execute("INSERT INTO core.players(name, position_id) VALUES ('Ferran Torres', 105) RETURNING id").fetchone()[0]
            p_gk = self.conn.execute("INSERT INTO core.players(name, position_id) VALUES ('Joan Garcia', 11) RETURNING id").fetchone()[0]
            p_subgk = self.conn.execute("INSERT INTO core.players(name, position_id) VALUES ('Wojciech Szczesny', 11) RETURNING id").fetchone()[0]
            p_emerg = self.conn.execute("INSERT INTO core.players(name, position_id) VALUES ('Olivier Giroud', 105) RETURNING id").fetchone()[0]
            for ok, pid in (
                ("op_pedri", p_pedri),
                ("op_ferran", p_ferran),
                ("op_gk", p_gk),
                ("op_subgk", p_subgk),
                ("op_emerg", p_emerg),
            ):
                self.conn.execute(
                    "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('player', 'opta', %s, %s, true)",
                    (ok, pid),
                )
            # Seed PitchAPI lineup_players + initial clean PitchAPI player_match_stats
            self.conn.execute(
                """INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, lineup_order, position_id)
                   VALUES (2026, %s, %s, %s, true, 1, 11),
                          (2026, %s, %s, %s, true, 6, 66),
                          (2026, %s, %s, %s, false, 12, 3),
                          (2026, %s, %s, %s, false, 13, 0),
                          (2026, %s, %s, %s, true, 9, 115)""",
                (m_pitch, t_home, p_gk, m_pitch, t_home, p_pedri, m_pitch, t_home, p_ferran, m_pitch, t_home, p_subgk, m_pitch, t_home, p_emerg),
            )
            self.conn.execute(
                """INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, position_id, minutes_played, touches, xg, xa)
                   VALUES (2026, %s, %s, %s, 66, 90, 88, 0.06, 0.24)""",
                (m_pitch, t_home, p_pedri),
            )
        return m_pitch, t_home, (p_pedri, p_ferran, p_gk, p_subgk, p_emerg)

    def test_fm1b_1c_load_player_stats_and_xmetrics_never_pollute_outfielders(self):
        m_pitch, _t_home, (p_pedri, p_ferran, p_gk, p_subgk, p_emerg) = self._seed_match_and_players()
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            ps_path = _write_parquet(
                d,
                "opta_player_stats.parquet",
                {
                    "match_id": ["om_barca_atleti"] * 5,
                    "team_id": ["ot_barca"] * 5,
                    "player_id": ["op_pedri", "op_ferran", "op_gk", "op_subgk", "op_emerg"],
                    "player_name": ["Pedri", "Ferran Torres", "Joan Garcia", "Wojciech Szczesny", "Olivier Giroud"],
                    "position": ["Midfielder", "Substitute", "Goalkeeper", "Substitute", "Striker"],
                    "sub_position": [None, "Forward", None, "Goalkeeper", None],
                    "minsPlayed": [90, 20, 75, 15, 90],
                    "touches": [88, 18, 35, 8, 25],
                    "goalsConceded": [1, 1, 1, 0, 0],
                    "saves": [None, None, 3, None, 1],
                    "divingSave": [None, None, 1, None, 1],
                    "totalPass": [70, 12, 25, 6, 15],
                    "accuratePass": [64, 10, 22, 5, 11],
                },
            )
            ingest.load_player_stats(self.conn, ps_path, {}, {"ESP"})

            xm_path = _write_parquet(
                d,
                "opta_xmetrics_bymatch.parquet",
                {
                    "match_id": ["om_barca_atleti"] * 5,
                    "team_id": ["ot_barca"] * 5,
                    "player_id": ["op_pedri", "op_ferran", "op_gk", "op_subgk", "op_emerg"],
                    "minutes": [90, 20, 75, 15, 90],
                    "xg": [0.08, 0.35, 0.0, 0.0, 0.4],
                    "npxg": [0.08, 0.35, 0.0, 0.0, 0.4],
                    "xgot": [0.04, 0.20, 0.0, 0.0, 0.1],
                    "xa": [0.24, 0.05, 0.0, 0.0, 0.0],
                    "gsaa": [0.0, 0.0, 0.55, 0.0, 0.32],
                    "xgot_faced": [0.0, 0.0, 1.55, 0.0, 0.32],
                    "goals_conceded": [1, 1, 1, 0, 0],
                },
            )
            ingest.load_xmetrics(self.conn, xm_path)

        rows = {
            r[0]: r[1:]
            for r in self.conn.execute(
                """SELECT player_id, goals_conceded, saves, diving_saves, goals_prevented, xgot_faced, xg, xa
                   FROM core.player_match_stats WHERE season_id = 2026 AND match_id = %s""",
                (m_pitch,),
            ).fetchall()
        }
        # Pedri & Ferran (outfield): ALL keeper columns MUST remain NULL!
        for pid, label in ((p_pedri, "Pedri"), (p_ferran, "Ferran")):
            gc, saves, div, gp, xgf, xg, xa = rows[pid]
            self.assertIsNone(gc, f"{label} goals_conceded must be NULL")
            self.assertIsNone(saves, f"{label} saves must be NULL")
            self.assertIsNone(div, f"{label} diving_saves must be NULL")
            self.assertIsNone(gp, f"{label} goals_prevented must be NULL")
            self.assertIsNone(xgf, f"{label} xgot_faced must be NULL")
            self.assertIsNotNone(xg, f"{label} xg must be populated")
            self.assertIsNotNone(xa, f"{label} xa must be populated")
        # Joan Garcia (starting GK): keeper columns populated!
        self.assertEqual(rows[p_gk][0], 1)
        self.assertEqual(rows[p_gk][1], 3)
        self.assertAlmostEqual(rows[p_gk][3], 0.55, places=3)
        self.assertAlmostEqual(rows[p_gk][4], 1.55, places=3)
        # Szczesny (sub GK): keeper columns populated (even 0 saves / 0 xgot_faced)!
        self.assertEqual(rows[p_subgk][0], 0)
        self.assertEqual(rows[p_subgk][1], 0)
        self.assertEqual(rows[p_subgk][3], 0.0)
        self.assertEqual(rows[p_subgk][4], 0.0)
        # Giroud (emergency outfield GK with saves=1, gsaa=0.32): keeper columns preserved!
        self.assertEqual(rows[p_emerg][1], 1)
        self.assertAlmostEqual(rows[p_emerg][3], 0.32, places=3)
        self.assertAlmostEqual(rows[p_emerg][4], 0.32, places=3)

    def test_fm1e_repair_outfield_keeper_pollution_dry_run_apply_idempotent(self):
        from vega.panna.repair_outfield_and_uefa import repair_outfield_keeper_pollution

        m_pitch, t_home, (p_pedri, p_ferran, p_gk, p_subgk, p_emerg) = self._seed_match_and_players()
        with self.conn.transaction():
            # Insert polluted rows simulating current prod RDS state
            self.conn.execute(
                """UPDATE core.player_match_stats
                   SET goals_conceded = 1, xgot_faced = 0.0, goals_prevented = 0.0
                   WHERE season_id = 2026 AND match_id = %s AND player_id = %s""",
                (m_pitch, p_pedri),
            )
            self.conn.execute(
                """INSERT INTO core.player_match_stats
                     (season_id, match_id, team_id, player_id, position_id, minutes_played, touches,
                      saves, goals_conceded, xgot_faced, goals_prevented)
                   VALUES
                     (2026, %s, %s, %s, NULL, 20, 15, 0, 1, 0.0, 0.0),
                     (2026, %s, %s, %s, 11, 75, 30, 0, 0, 0.0, 0.0),
                     (2026, %s, %s, %s, NULL, 15, 8, 0, 0, 0.0, 0.0),
                     (2026, %s, %s, %s, 115, 90, 25, 1, 0, 0.4, 0.4)""",
                (m_pitch, t_home, p_ferran, m_pitch, t_home, p_gk, m_pitch, t_home, p_subgk, m_pitch, t_home, p_emerg),
            )
            # Clear lineup position for sub GK to prove primary_position='Goalkeeper' protects him even with NULL pos!
            self.conn.execute(
                "UPDATE core.lineup_players SET position_id = NULL WHERE season_id = 2026 AND match_id = %s AND player_id IN (%s, %s)",
                (m_pitch, p_ferran, p_subgk),
            )

        dry = repair_outfield_keeper_pollution(self.conn, apply=False, chunk_matches=2)
        self.assertEqual(dry["candidate_rows"], 2)
        self.assertEqual(dry["updated_rows"], 0)

        applied = repair_outfield_keeper_pollution(self.conn, apply=True, chunk_matches=2)
        self.assertEqual(applied["updated_rows"], 2)

        again = repair_outfield_keeper_pollution(self.conn, apply=True, chunk_matches=2)
        self.assertEqual(again["updated_rows"], 0, "repair must be strictly idempotent")

        rows = {
            r[0]: r[1:]
            for r in self.conn.execute(
                "SELECT player_id, saves, goals_conceded, xgot_faced, goals_prevented FROM core.player_match_stats WHERE season_id = 2026 AND match_id = %s",
                (m_pitch,),
            ).fetchall()
        }
        self.assertEqual(rows[p_pedri], (None, None, None, None))
        self.assertEqual(rows[p_ferran], (None, None, None, None))
        # Starting GK, NULL-pos sub GK (primary_position='Goalkeeper'), and emergency outfield GK MUST be untouched!
        self.assertEqual(rows[p_gk], (0, 0, 0.0, 0.0))
        self.assertEqual(rows[p_subgk], (0, 0, 0.0, 0.0))
        self.assertEqual(rows[p_emerg][0], 1)

    def test_fm2a_2c_uefa_qualifying_isolation_and_sportscore_requalification(self):
        from vega.panna.repair_outfield_and_uefa import repair_uefa_qualifying_rounds

        with self.conn.transaction():
            # Seed UCL (l_0bfbkO) + Premier League (domestic) in 2026
            c_ucl = self.conn.execute(
                "INSERT INTO core.competitions(name, country_code, kind, tier) VALUES ('Champions League', 'INT-2', 'cup', 1) RETURNING id"
            ).fetchone()[0]
            c_epl = self.conn.execute(
                "INSERT INTO core.competitions(name, country_code, kind, tier) VALUES ('Premier League', 'ENG', 'league', 1) RETURNING id"
            ).fetchone()[0]
            self.conn.execute(
                """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current)
                   VALUES ('competition', 'pitchapi', 'l_0bfbkO', %s, true),
                          ('competition', 'opta', 'UCL', %s, true),
                          ('competition', 'pitchapi', 'l_1epl00', %s, true),
                          ('competition', 'opta', 'EPL', %s, true)""",
                (c_ucl, c_ucl, c_epl, c_epl),
            )
            cs_ucl = self.conn.execute(
                "INSERT INTO core.competition_seasons(competition_id, season_id, native_label, is_current) VALUES (%s, 2026, '2026/2027', true) RETURNING id",
                (c_ucl,),
            ).fetchone()[0]
            cs_epl = self.conn.execute(
                "INSERT INTO core.competition_seasons(competition_id, season_id, native_label, is_current) VALUES (%s, 2026, '2026/2027', true) RETURNING id",
                (c_epl,),
            ).fetchone()[0]
            r_ucl_1 = self.conn.execute(
                "INSERT INTO core.rounds(competition_season_id, name, seq, stage) VALUES (%s, '1', 1, 'regular') RETURNING id",
                (cs_ucl,),
            ).fetchone()[0]
            # Teams: 2 UCL league-phase clubs + 2 UCL qualifying-only clubs
            t_rm = self.conn.execute("INSERT INTO core.teams(name, country_code) VALUES ('Real Madrid', 'ESP') RETURNING id").fetchone()[0]
            t_ars = self.conn.execute("INSERT INTO core.teams(name, country_code) VALUES ('Arsenal', 'ENG') RETURNING id").fetchone()[0]
            t_fener = self.conn.execute("INSERT INTO core.teams(name, country_code) VALUES ('Fenerbahce', 'TUR') RETURNING id").fetchone()[0]
            t_sabah = self.conn.execute("INSERT INTO core.teams(name, country_code) VALUES ('Sabah FK', 'AZE') RETURNING id").fetchone()[0]
            for ok, tid in (("ot_rm", t_rm), ("ot_ars", t_ars), ("ot_fener", t_fener), ("ot_sabah", t_sabah)):
                self.conn.execute(
                    "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('team', 'opta', %s, %s, true)",
                    (ok, tid),
                )
            # 1 real UCL league-phase match (PitchAPI, Sept 2026) + SportScore official standings covering ONLY t_rm & t_ars!
            m_lp = self.conn.execute(
                """INSERT INTO core.matches(competition_season_id, season_id, round_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source)
                   VALUES (%s, 2026, %s, '2026-09-16', 'finished', %s, %s, 2, 1, 'pitchapi') RETURNING id""",
                (cs_ucl, r_ucl_1, t_rm, t_ars),
            ).fetchone()[0]
            self.conn.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match', 'pitchapi', 'm_ucllp1', %s, true)",
                (m_lp,),
            )
            self.conn.execute(
                """INSERT INTO core.standings_official(competition_season_id, team_id, position, played, won, drawn, lost, goals_for, goals_against, points, source, as_of, basis)
                   VALUES (%s, %s, 1, 1, 1, 0, 0, 2, 1, 3, 'sportscore', now(), ARRAY[1,1,0,0,2,1]::smallint[]),
                          (%s, %s, 2, 1, 0, 0, 1, 1, 2, 0, 'sportscore', now(), ARRAY[1,0,0,1,1,2]::smallint[])""",
                (cs_ucl, t_rm, cs_ucl, t_ars),
            )
            # Pre-existing polluted Opta summer qualifying match with round_id=NULL (August 2026)
            m_old_q = self.conn.execute(
                """INSERT INTO core.matches(competition_season_id, season_id, round_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source)
                   VALUES (%s, 2026, NULL, '2026-08-12', 'finished', %s, %s, 3, 0, 'opta') RETURNING id""",
                (cs_ucl, t_fener, t_sabah),
            ).fetchone()[0]
            self.conn.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match', 'opta', 'om_ucl_old_q', %s, true)",
                (m_old_q,),
            )
            calculator.refresh_competition_season(self.conn, cs_ucl)

        # BEFORE repair: SportScore official table is disqualified -> api.standings shows 4 teams with source='vega'!
        before_rows = self.conn.execute(
            "SELECT team_id, source FROM api.standings WHERE competition_season_id = %s ORDER BY position",
            (cs_ucl,),
        ).fetchall()
        self.assertEqual(len(before_rows), 4)
        self.assertEqual({r[1] for r in before_rows}, {"vega"})

        # Step 1: Test repair_uefa_qualifying_rounds (dry-run then apply with refresh_forecasts on autocommit=False conn, then idempotent)
        dry = repair_uefa_qualifying_rounds(self.conn, apply=False)
        self.assertEqual(dry["candidate_matches"], 1)
        self.assertEqual(dry["updated_matches"], 0)

        self.assertFalse(self.conn.autocommit)
        applied = repair_uefa_qualifying_rounds(self.conn, apply=True, refresh_forecasts=True)
        self.assertEqual(applied["updated_matches"], 1)
        self.assertIn(2026, applied["forecasts_refreshed"])
        self.assertFalse(self.conn.autocommit, "Round 2 P0-1: caller autocommit=False must be restored")
        # Open an independent second connection to verify writes were truly COMMITTED (not silently rolled back!)
        with psycopg.connect(TEST_DSN, autocommit=True) as verifier:
            ver_rows = verifier.execute(
                "SELECT team_id, source FROM api.standings WHERE competition_season_id = %s ORDER BY position",
                (cs_ucl,),
            ).fetchall()
            self.assertEqual(len(ver_rows), 2)
            self.assertEqual({r[1] for r in ver_rows}, {"sportscore"})

        again = repair_uefa_qualifying_rounds(self.conn, apply=True)
        self.assertEqual(again["updated_matches"], 0)

        # AFTER repair: api.standings immediately re-qualifies SportScore's 2-club official table!
        after_rows = self.conn.execute(
            "SELECT team_id, source FROM api.standings WHERE competition_season_id = %s ORDER BY position",
            (cs_ucl,),
        ).fetchall()
        self.assertEqual(len(after_rows), 2)
        self.assertEqual({r[1] for r in after_rows}, {"sportscore"})

        # Step 2: Test preventive ingest (reconcile_matches) for NEW UCL qualifying vs Sept UCL vs August EPL!
        fixtures = [
            {
                "match_id": "om_ucl_new_q", "season_id": 2026, "season_raw": "2026-2027", "competition": "UCL",
                "match_date": date(2026, 7, 22), "match_status": "Played",
                "home_team": "Sabah FK", "away_team": "Fenerbahce",
                "home_team_id": "ot_sabah", "away_team_id": "ot_fener",
                "home_score": 1, "away_score": 2, "home_score_ht": 0, "away_score_ht": 1,
                "venue_id": None, "venue_name": None, "venue_latitude": None, "venue_longitude": None,
                "venue_neutral": False, "referee_id": None, "referee_name": None, "attendance": None,
            },
            {
                "match_id": "om_ucl_sept", "season_id": 2026, "season_raw": "2026-2027", "competition": "UCL",
                "match_date": date(2026, 9, 29), "match_status": "Played",
                "home_team": "Arsenal", "away_team": "Real Madrid",
                "home_team_id": "ot_ars", "away_team_id": "ot_rm",
                "home_score": 1, "away_score": 1, "home_score_ht": 0, "away_score_ht": 0,
                "venue_id": None, "venue_name": None, "venue_latitude": None, "venue_longitude": None,
                "venue_neutral": False, "referee_id": None, "referee_name": None, "attendance": None,
            },
            {
                "match_id": "om_epl_aug", "season_id": 2026, "season_raw": "2026-2027", "competition": "EPL",
                "match_date": date(2026, 8, 16), "match_status": "Played",
                "home_team": "Arsenal", "away_team": "Real Madrid",
                "home_team_id": "ot_ars", "away_team_id": "ot_rm",
                "home_score": 2, "away_score": 0, "home_score_ht": 1, "away_score_ht": 0,
                "venue_id": None, "venue_name": None, "venue_latitude": None, "venue_longitude": None,
                "venue_neutral": False, "referee_id": None, "referee_name": None, "attendance": None,
            },
        ]
        with self.conn.transaction():
            reconcile.reconcile_matches(
                self.conn,
                fixtures,
                {"UCL": c_ucl, "EPL": c_epl},
                {"ot_rm": t_rm, "ot_ars": t_ars, "ot_fener": t_fener, "ot_sabah": t_sabah},
                {2026},
            )
        stages = dict(
            self.conn.execute(
                """SELECT p.provider_key, r.stage::text
                   FROM core.provider_ids p
                   JOIN core.matches m ON m.id = p.entity_id
                   LEFT JOIN core.rounds r ON r.id = m.round_id
                   WHERE p.entity_type = 'match' AND p.provider = 'opta'
                     AND p.provider_key IN ('om_ucl_new_q', 'om_ucl_sept', 'om_epl_aug')"""
            ).fetchall()
        )
        self.assertEqual(stages["om_ucl_new_q"], "qualifying", "July UCL Opta match must be tagged qualifying")
        self.assertIsNone(stages["om_ucl_sept"], "September UCL match must NOT be tagged qualifying")
        self.assertIsNone(stages["om_epl_aug"], "August domestic EPL match must NOT be tagged qualifying")

    def test_audit_regressions_sub_position_codes_opta_quiet_sub_gk_self_heal_and_dirty_agg(self):
        """Covers audit findings P0-1, P1-1, P1-2, P1-4, P2-1, P2-2, P2-4."""
        from vega.panna.repair_outfield_and_uefa import repair_outfield_keeper_pollution

        # P2-1: power.PLAYER_MATCHES must select s.saves so has_keeper_evidence works on DB rows.
        self.assertIn("s.saves", power.PLAYER_MATCHES)
        # P2-2: invalid chunk_matches rejected cleanly.
        with self.assertRaises(ValueError):
            repair_outfield_keeper_pollution(self.conn, apply=False, chunk_matches=0)

        with self.conn.transaction():
            cid = self.conn.execute(
                "INSERT INTO core.competitions(name, country_code, kind, tier) VALUES ('La Liga', 'ESP', 'league', 1) RETURNING id"
            ).fetchone()[0]
            self.conn.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('competition', 'opta', 'La_Liga', %s, true)",
                (cid,),
            )
            csid = self.conn.execute(
                "INSERT INTO core.competition_seasons(competition_id, season_id, native_label, is_current) VALUES (%s, 2026, '2026/2027', true) RETURNING id",
                (cid,),
            ).fetchone()[0]
            t1 = self.conn.execute("INSERT INTO core.teams(name, country_code) VALUES ('Club A', 'ESP') RETURNING id").fetchone()[0]
            t2 = self.conn.execute("INSERT INTO core.teams(name, country_code) VALUES ('Club B', 'ESP') RETURNING id").fetchone()[0]
            self.conn.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('team', 'opta', 'ot_a', %s, true), ('team', 'opta', 'ot_b', %s, true)",
                (t1, t2),
            )
            # Opta-only match (NO PitchAPI match key)
            m_opta = self.conn.execute(
                """INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source, updated_at)
                   VALUES (%s, 2026, '2026-11-10', 'finished', %s, %s, 1, 1, 'opta', '2026-11-10T22:00:00Z') RETURNING id""",
                (csid, t1, t2),
            ).fetchone()[0]
            self.conn.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match', 'opta', 'om_opta_only', %s, true)",
                (m_opta,),
            )
            self.conn.execute(
                "INSERT INTO ops.family_provenance(match_id, family, provider) VALUES (%s, 'player_stats', 'opta')",
                (m_opta,),
            )
            # Players with core.players.position_id = NULL (Opta-only players!)
            p_sub_def = self.conn.execute("INSERT INTO core.players(name) VALUES ('Sub Defender') RETURNING id").fetchone()[0]
            p_sub_gk_quiet = self.conn.execute("INSERT INTO core.players(name) VALUES ('Opta Quiet Sub GK') RETURNING id").fetchone()[0]
            p_emerg_hc = self.conn.execute("INSERT INTO core.players(name) VALUES ('Emergency HighClaim') RETURNING id").fetchone()[0]
            for ok, pid in (("op_sdef", p_sub_def), ("op_sgk", p_sub_gk_quiet), ("op_ehc", p_emerg_hc)):
                self.conn.execute(
                    "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('player', 'opta', %s, %s, true)",
                    (ok, pid),
                )
            # Seed opta_lineup_details for quiet Opta sub GK + polluted pre-existing row for sub defender + emergency GK with high_claims=1
            self.conn.execute(
                """INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, position, sub_position, minutes_played)
                   VALUES (2026, %s, %s, %s, 'Substitute', 'Goalkeeper', 15)""",
                (m_opta, t1, p_sub_gk_quiet),
            )
            self.conn.execute(
                """INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, position_id, minutes_played, touches,
                      saves, goals_conceded, high_claims, xgot_faced, goals_prevented)
                   VALUES (2026, %s, %s, %s, 1, 25, 18, 0, 1, NULL, 0.0, 0.0),
                          (2026, %s, %s, %s, NULL, 15, 8, 0, 0, 0, 0.0, 0.0),
                          (2026, %s, %s, %s, 115, 90, 30, 0, 0, 1, 0.0, 0.0)""",
                (m_opta, t1, p_sub_def, m_opta, t1, p_sub_gk_quiet, m_opta, t1, p_emerg_hc),
            )
            calculator.refresh_competition_season(self.conn, csid)

        # Pre-repair: agg.player_season_stats holds polluted goals_conceded_sum=1 for p_sub_def
        pre_agg = self.conn.execute(
            "SELECT goals_conceded_sum, goals_prevented_n FROM agg.player_season_stats WHERE player_id = %s AND competition_season_id = %s",
            (p_sub_def, csid),
        ).fetchone()
        self.assertEqual(pre_agg, (1, 1))

        # Run repair with refresh_agg=True: cleans p_sub_def ONLY, preserves Opta quiet sub GK (P1-2) AND emergency high_claims GK,
        # touches core.matches.updated_at (P0-1), enqueues & refreshes agg.player_season_stats, and marks cohorts (Round 2 P1-1)!
        res = repair_outfield_keeper_pollution(self.conn, apply=True, refresh_agg=True, chunk_matches=10)
        self.assertEqual(res["updated_rows"], 1)
        self.assertEqual(res["dirty_editions_queued"], 1)
        self.assertEqual(res["refreshed_editions"], 1)
        cohort_dirty = self.conn.execute(
            "SELECT count(*) FROM ops.dirty_scopes WHERE scope_kind = 'cohort'"
        ).fetchone()[0]
        self.assertGreater(cohort_dirty, 0, "Round 2 P1-1: refresh_agg=True MUST call models.mark_cohorts so outfield cohorts rebuild")

        post_agg = self.conn.execute(
            "SELECT goals_conceded_sum, goals_prevented_n FROM agg.player_season_stats WHERE player_id = %s AND competition_season_id = %s",
            (p_sub_def, csid),
        ).fetchone()
        self.assertEqual(post_agg, (None, 0), "P0-1: agg.player_season_stats must be clean after repair + refresh_agg")

        m_upd = self.conn.execute("SELECT updated_at FROM core.matches WHERE id = %s", (m_opta,)).fetchone()[0]
        self.assertGreater(m_upd, datetime(2026, 11, 11, tzinfo=timezone.utc), "P0-1: finished match updated_at must advance for worker.due_seasons")

        # Quiet Opta sub GK and emergency high_claims outfielder MUST keep their keeper stats!
        pms_after = {
            r[0]: r[1:]
            for r in self.conn.execute(
                "SELECT player_id, saves, goals_conceded, high_claims, xgot_faced, goals_prevented FROM core.player_match_stats WHERE season_id = 2026 AND match_id = %s",
                (m_opta,),
            ).fetchall()
        }
        self.assertEqual(pms_after[p_sub_def], (None, None, None, None, None))
        self.assertEqual(pms_after[p_sub_gk_quiet], (0, 0, 0, 0.0, 0.0), "P1-2: Opta quiet sub GK must NOT be wiped")
        self.assertEqual(pms_after[p_emerg_hc], (0, 0, 1, 0.0, 0.0), "P1-4: emergency GK with high_claims=1 must NOT be wiped")

        # Test P1-1 (OPTA_SUB_POSITION_ID line codes 0/1/2/3 on subs, NEVER starter slots 11/32/75/105!)
        # + P1-4 (load_player_stats self-heal on Opta-owned match & load_xmetrics preserving high_claims=1 emergency GK!)
        with self.conn.transaction():
            # Re-pollute p_sub_def to prove load_player_stats self-heals on Opta-owned replay
            self.conn.execute(
                "UPDATE core.player_match_stats SET goals_conceded = 2, position_id = NULL WHERE season_id = 2026 AND match_id = %s AND player_id = %s",
                (m_opta, p_sub_def),
            )
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            ps_path = _write_parquet(
                d,
                "opta_player_stats.parquet",
                {
                    "match_id": ["om_opta_only"] * 3,
                    "team_id": ["ot_a"] * 3,
                    "player_id": ["op_sdef", "op_sgk", "op_ehc"],
                    "player_name": ["Sub Defender", "Opta Quiet Sub GK", "Emergency HighClaim"],
                    "position": ["Substitute", "Substitute", "Striker"],
                    "sub_position": ["Defender", "Goalkeeper", None],
                    "minsPlayed": [25, 15, 90],
                    "touches": [18, 8, 30],
                    "goalsConceded": [2, 0, 0],
                    "saves": [None, 0, 0],
                    "totalHighClaim": [None, 0, 1],
                },
            )
            ingest.load_player_stats(self.conn, ps_path, {}, {"ESP"})
            xm_path = _write_parquet(
                d,
                "opta_xmetrics_bymatch.parquet",
                {
                    "match_id": ["om_opta_only"] * 3,
                    "team_id": ["ot_a"] * 3,
                    "player_id": ["op_sdef", "op_sgk", "op_ehc"],
                    "minutes": [25, 15, 90],
                    "xg": [0.1, 0.0, 0.2],
                    "npxg": [0.1, 0.0, 0.2],
                    "xgot": [0.0, 0.0, 0.1],
                    "xa": [0.05, 0.0, 0.0],
                    "gsaa": [0.0, 0.0, 0.0],
                    "xgot_faced": [0.0, 0.0, 0.0],
                },
            )
            ingest.load_xmetrics(self.conn, xm_path)

        final = {
            r[0]: r[1:]
            for r in self.conn.execute(
                "SELECT player_id, position_id, goals_conceded, xgot_faced, goals_prevented FROM core.player_match_stats WHERE season_id = 2026 AND match_id = %s",
                (m_opta,),
            ).fetchall()
        }
        self.assertEqual(final[p_sub_def][0], 1, "P1-1: Substitute Defender must get line code 1, NOT starter slot 32")
        self.assertIsNone(final[p_sub_def][1], "P1-4: load_player_stats must self-heal polluted goals_conceded on Opta-owned replay")
        self.assertIsNone(final[p_sub_def][2])
        self.assertIsNone(final[p_sub_def][3])
        self.assertEqual(final[p_sub_gk_quiet][0], 0, "P1-1: Substitute Goalkeeper must get line code 0, NOT starter slot 11")
        self.assertEqual(final[p_sub_gk_quiet][2], 0.0, "P1-2: Opta quiet sub GK keeps xgot_faced=0.0")
        self.assertEqual(final[p_emerg_hc][2], 0.0, "P1-4: emergency GK with high_claims=1 keeps xgot_faced=0.0")
        self.assertEqual(final[p_emerg_hc][3], 0.0, "P1-4: emergency GK with high_claims=1 keeps goals_prevented=0.0")
