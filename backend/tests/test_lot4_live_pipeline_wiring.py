"""Red-first tests for Lot 4: Live SQL/worker pipeline wiring of Award v3, Score Vega v11, Match Grade v2, and Season Race v11."""

from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from vega import award, level, power, rounds, unified_engine as ue  # noqa: E402

MODELS_DSN = os.environ.get("VEGA_V2_MODELS_TEST_DSN")
DSN = MODELS_DSN or os.environ.get("VEGA_V2_LOT0_TEST_DSN")


class Lot4LiveWiringUnitTest(unittest.TestCase):
    """L4-1..L4-5 live pipeline wiring contracts (unit-level)."""

    def test_l4_1_honours_of_wires_facteur_rivaux_and_preserves_single_league_anchor(self):
        # Multi-league: PL (#1 2020, #2 1960, #3 1930, #4 1870 -> ref_rivals=1920) vs Ligue 1 (PSG 1950 vs OM 1760/MON 1740/LIL 1730)
        pl_elos = {10: 2020.0, 11: 1960.0, 12: 1930.0, 13: 1870.0}
        l1_elos = {1: 1950.0, 2: 1760.0, 3: 1740.0, 4: 1730.0, 5: 1700.0}
        max_riv = award.max_rivals_reference({100: pl_elos, 200: l1_elos})
        self.assertAlmostEqual(max_riv, 1920.0, places=6)

        inputs = {
            "editions": {
                200: (award.LEAGUE, 1682.0, None, None, None, "FRA"),
            },
            "teams": {
                (200, 1): {"played": 34, "matches": 34, "national": False},
                (200, 3): {"played": 34, "matches": 34, "national": False},
            },
            "progress": {200: (340, 340)},
            "ranks": {(200, 1): 1, (200, 3): 1},  # compare PSG winning L1 vs Monaco winning L1
            "strongest": 1826.0,
            "country_leagues": {"FRA": 1682.0},
            "club_leagues": {},
            "league_club_elos": {200: l1_elos},
            "max_rivals_elo": max_riv,
            "minutes": {(200, 1): {101: 3060.0}, (200, 3): {301: 3060.0}},
            "honoured": {},
            "windows": {},
            "seen": set(),
        }
        hs = {h["player"]: h for h in award.honours_of(inputs, {101, 301})}
        # Deterministic zero-look-ahead facteur_rivaux (02 §3.A): Monaco winning L1 against PSG
        # strictly outscores PSG cruising L1 (> UEL 0.36 vs < UEL 0.36), bounded within (0, 0.50].
        self.assertAlmostEqual(
            hs[101]["factor"],
            award.facteur_rivaux(1, l1_elos, max_rivals_elo=max_riv),
            places=6,
        )
        self.assertAlmostEqual(
            hs[301]["factor"],
            award.facteur_rivaux(3, l1_elos, max_rivals_elo=max_riv),
            places=6,
        )
        self.assertGreater(hs[301]["factor"], hs[101]["factor"])
        self.assertTrue(0.20 < 0.50 * hs[101]["factor"] < 0.36)
        self.assertTrue(0.36 < 0.50 * hs[301]["factor"] <= 0.50)

        # Single-league DB: champion (#1) faces #2..#4 == league's own ref_rivals -> factor == 1.0!
        single_ref = award.max_rivals_reference({200: l1_elos})
        self.assertAlmostEqual(
            award.facteur_rivaux(1, l1_elos, max_rivals_elo=single_ref),
            1.0,
            places=6,
        )

    def test_l4_2_evaluate_applies_continuous_back_to_back_bonus_and_compute_persists_digest(self):
        people = {
            p: {
                "individual": float(p),
                "position": level.WINGER,
                "team": 1,
                "universe": "men",
                "reference": True,
                "eligible": True,
                "linked": True,
                "top_division": True,
                "measured": True,
            }
            for p in (1, 2, 3)
        }
        honours = [
            # p=1 defended UCL with share_prev = 0.80 -> full +15% bonus!
            {"player": 1, "team": 1, "edition": 50, "kind": award.INTERNATIONAL, "reached": "winner",
             "league_rank": None, "progress": None, "factor": 1.0, "prestige": 1.234, "family": "champions_league",
             "share": 1.0, "value": None, "reason": None, "b2b_bonus": award.back_to_back_bonus(0.80)},
            # p=2 had 5% cameo in previous edition -> 0% bonus!
            {"player": 2, "team": 1, "edition": 50, "kind": award.INTERNATIONAL, "reached": "winner",
             "league_rank": None, "progress": None, "factor": 1.0, "prestige": 1.234, "family": "champions_league",
             "share": 1.0, "value": None, "reason": None, "b2b_bonus": award.back_to_back_bonus(0.05)},
        ]
        cards = {p: (0, 900.0) for p in people}
        rows, scored_h, _ = award.evaluate(people, honours, cards)
        by_p = {h["player"]: h["value"] for h in scored_h}
        self.assertAlmostEqual(by_p[2], 0.78, places=6)
        self.assertAlmostEqual(by_p[1], 0.78 * 1.15, places=6)
        self.assertGreater(rows[1]["collective"], rows[2]["collective"])

        # compute() wires prev_won_shares into honours_of() and persists prev_won_digest in spreads
        digest_map = {"champions_league": {"season": 2024, "run_id": 99, "digest": "abc123"}}
        inputs = {
            "editions": {50: (award.INTERNATIONAL, None, 1.234, None, "champions_league", None)},
            "teams": {(50, 1): {"played": 13, "matches": 13, "national": False}},
            "progress": {},
            "ranks": {},
            "strongest": 1826.0,
            "country_leagues": {},
            "club_leagues": {},
            "minutes": {(50, 1): {1: 1170.0, 2: 1170.0}},
            "honoured": {(50, 1): ("winner", None)},
            "windows": {},
            "seen": set(),
            "cards": cards,
            "prev_won_shares": {("champions_league", 1): 0.80, ("champions_league", 2): 0.05},
            "prev_won_digest": digest_map,
        }
        c_rows, _, used = award.compute(people, inputs, None)
        self.assertAlmostEqual(c_rows[1]["collective"], 0.78 * 1.15, places=6)
        self.assertAlmostEqual(c_rows[2]["collective"], 0.78, places=6)
        self.assertEqual(used.get("prev_won_digest"), digest_map)

    def test_l4_3_honours_of_wires_staked_shares_and_rank_secured_zero_december_trophy(self):
        # Unfinished league in December (18/38 played): leader A has 40 pts, B..E have 35..28 with 20 games left -> rank_secured = 5 -> 0 trophy!
        # Unfinished league in May (37/38 played): leader A has 85 pts, B has 80 with 1 game left -> rank_secured = 1 -> full 0.50!
        inputs = {
            "editions": {
                10: (award.LEAGUE, 1826.0, None, None, None, "ENG"),
                20: (award.LEAGUE, 1826.0, None, None, None, "ENG"),
                30: (award.INTERNATIONAL, None, 1.234, None, "champions_league", None),
            },
            "teams": {
                (10, 1): {"played": 18, "matches": 38, "national": False},
                (20, 1): {"played": 37, "matches": 38, "national": False},
                (30, 1): {"played": 7, "matches": 7, "national": False},
            },
            "progress": {10: (180, 380), 20: (370, 380)},
            "ranks": {(10, 1): 1, (20, 1): 1},
            "league_tables": {
                10: ({1: 40, 2: 35, 3: 34, 4: 30, 5: 28}, {1: 20, 2: 20, 3: 20, 4: 20, 5: 20}),
                20: ({1: 85, 2: 80, 3: 75, 4: 70, 5: 65}, {1: 1, 2: 1, 3: 1, 4: 1, 5: 1}),
            },
            "strongest": 1826.0,
            "country_leagues": {},
            "club_leagues": {},
            "minutes": {
                (10, 1): {101: 1620.0},
                (20, 1): {101: 3330.0},
                (30, 1): {101: 270.0, 102: 360.0},
            },
            "staked_shares": {
                (30, 1): {101: 0.606, 102: 0.394},  # KO starter (101) > group-stage-only (102)
            },
            "honoured": {(30, 1): ("winner", None)},
            "windows": {},
            "seen": set(),
        }
        hs = {(h["edition"], h["player"]): h for h in award.honours_of(inputs, {101, 102})}
        # December league: rank_secured == 5 -> honour_value == 0.0 (zero fictitious December trophy!)
        self.assertEqual(
            award.honour_value(
                hs[(10, 101)]["kind"],
                league_rank=hs[(10, 101)]["league_rank"],
                progress=hs[(10, 101)]["progress"],
                factor=hs[(10, 101)]["factor"],
            ),
            0.0,
        )
        # Clinched May league: rank_secured == 1 -> full 0.50!
        self.assertAlmostEqual(
            award.honour_value(
                hs[(20, 101)]["kind"],
                league_rank=hs[(20, 101)]["league_rank"],
                progress=hs[(20, 101)]["progress"],
                factor=hs[(20, 101)]["factor"],
            ),
            0.50,
            places=6,
        )
        # UCL uses staked_shares -> KO starter (0.606) beats group-stage-only (0.394)
        self.assertAlmostEqual(hs[(30, 101)]["share"], 0.606, places=6)
        self.assertAlmostEqual(hs[(30, 102)]["share"], 0.394, places=6)

    def test_l4_4_level_asymmetric_league_translation_and_gk_fisher_variance(self):
        # Asymmetric league translation: positive blocks scaled by tau(league_elo), negative blocks NEVER forgiven!
        c_pos = level.empty_cell()
        c_pos[level.MINUTES] = 1800.0
        for b in range(level.NB):
            c_pos[level.BLOCK_MINUTES + b] = 1800.0
            c_pos[level.BLOCK_SUMS + b] = 20.0  # +1.0/90 positive
        c_neg = level.empty_cell()
        c_neg[level.MINUTES] = 1800.0
        for b in range(level.NB):
            c_neg[level.BLOCK_MINUTES + b] = 1800.0
            c_neg[level.BLOCK_SUMS + b] = -20.0  # -1.0/90 negative
        refs = {
            "lam": {(p, b): 100.0 for p in level.OUTFIELD for b in range(level.NB)},
            "sd": {(p, b): 1.0 for p in level.OUTFIELD for b in range(level.NB)},
            "rho": {(a, b): 0.5 for a in (True, False) for b in range(level.NB)},
            "delta": {(a, b): 0.0 for a in (True, False) for b in range(level.NB)},
            "prices": {p: [level.E * w for w in level.announced(p)] for p in level.OUTFIELD},
            "centres": {"men": {level.CENTRE_FORWARD: 0.0}},
        }
        people = {
            1: {"share": 0.8, "club": 0.0, "league_elo": 1826.0, "universe": "men", "reference": True, "eligible": True, "linked": True},
            2: {"share": 0.8, "club": 0.0, "league_elo": 1521.0, "universe": "men", "reference": True, "eligible": True, "linked": True},
            3: {"share": 0.8, "club": 0.0, "league_elo": 1826.0, "universe": "men", "reference": True, "eligible": True, "linked": True},
            4: {"share": 0.8, "club": 0.0, "league_elo": 1521.0, "universe": "men", "reference": True, "eligible": True, "linked": True},
        }
        out = level.levels(
            {
                (1, level.CENTRE_FORWARD, 10): c_pos,
                (2, level.CENTRE_FORWARD, 20): c_pos,
                (3, level.CENTRE_FORWARD, 10): c_neg,
                (4, level.CENTRE_FORWARD, 20): c_neg,
            },
            {},
            refs,
            people,
        )
        tau_mls = ue.league_translation(1521.0)
        self.assertAlmostEqual(out[2]["blocks"] / out[1]["blocks"], tau_mls, places=4)
        # Negative excess is NEVER forgiven by a lower tau!
        self.assertAlmostEqual(out[4]["blocks"], out[3]["blocks"], places=6)

        # GK Fisher variance path in _value() uses KEEPER_V0 when 5th slot v_gk is present in keeper_exposure
        c_gk = level.empty_cell()
        c_gk[level.MINUTES] = 1800.0
        c_gk[level.KEEPER_MINUTES] = 1800.0
        c_gk[level.KEEPER_GOALS] = 6.0
        _, pos_map, _ = level._value(
            {level.GOALKEEPER: [1800.0, 1800.0, c_gk]},
            refs,
            comp_mine={level.GOALKEEPER: {"keeper_exposure": [6.0, 60.0, 70.0, 1800.0, 15.0]}},
        )
        expected_gk = level.GOAL * level.KEEPER_V90_REF * (6.0 / (15.0 + level.KEEPER_V0))
        self.assertAlmostEqual(pos_map[level.GOALKEEPER][0], expected_gk, places=6)

    def test_l4_5_rounds_race_row_v11_metadata_and_scale_compat(self):
        rows = [
            (1, 10, 90, 1.0, "attacking_midfielder"),
            (1, 10, 90, 1.0, "attacking_midfielder"),
            (1, 10, 90, 1.0, "attacking_midfielder"),
            (2, 11, 90, 0.5, "wide_midfielder"),
            (2, 11, 90, 0.5, "wide_midfielder"),
            (2, 11, 90, 0.5, "wide_midfielder"),
        ]
        enriched = rounds.season_race_enriched(rows, {10: 3, 11: 3}, scale=36.0)
        self.assertEqual([r["player_id"] for r in enriched], [1, 2])
        self.assertEqual(enriched[0]["role"], "attacking_midfielder")
        self.assertEqual(enriched[1]["role"], "wide_midfielder")
        # Exact scale compatibility: grade(z) == score(level)
        z0, lvl0, sc0 = enriched[0]["z"], enriched[0]["level"], enriched[0]["score"]
        self.assertAlmostEqual(lvl0, z0 * (36.0 / 4.0), places=9)
        self.assertAlmostEqual(100.0 / (1.0 + 10.0 ** (-z0 / 4.0)), sc0, places=9)


@unittest.skipUnless(DSN, "requires the local models test database")
class Lot4LivePgE2ETest(unittest.TestCase):
    """Live PostgreSQL E2E verification of write_match_grades v2 columns, rounds.publish v11 columns,
    and award prev_won_digest + back-to-back invalidation."""

    def test_l4_6_live_pg_grades_rounds_and_award_b2b_wiring(self):
        import psycopg
        from psycopg.types.json import Jsonb

        from template_base import fresh

        # CI starts with an empty disposable database. A manually supplied Lot 0 database already has the schema.
        with (fresh(MODELS_DSN) if MODELS_DSN else psycopg.connect(DSN)) as conn:
            conn.autocommit = False
            try:
                cur = conn.cursor()
                cur.execute("INSERT INTO core.countries(code, name_fr) VALUES ('FRA', 'France') ON CONFLICT DO NOTHING")
                cur.execute("INSERT INTO core.seasons(id, label) VALUES (2024, '2024/2025'), (2025, '2025/2026') ON CONFLICT DO NOTHING")
                cur.execute("SELECT core.ensure_season_partitions(2024)")
                cur.execute("SELECT core.ensure_season_partitions(2025)")
                c_l = cur.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('Lot4 League', 'FRA', 'league') RETURNING id").fetchone()[0]
                cs_l = cur.execute("INSERT INTO core.competition_seasons(competition_id, season_id) VALUES (%s, 2025) RETURNING id", (c_l,)).fetchone()[0]
                t1 = cur.execute("INSERT INTO core.teams(name, country_code) VALUES ('Lot4 A', 'FRA') RETURNING id").fetchone()[0]
                t2 = cur.execute("INSERT INTO core.teams(name, country_code) VALUES ('Lot4 B', 'FRA') RETURNING id").fetchone()[0]
                p1 = cur.execute("INSERT INTO core.players(name) VALUES ('Lot4 AM') RETURNING id").fetchone()[0]
                pr = cur.execute("INSERT INTO agg.power_runs(season_id, kind, status, method_version, players) VALUES (2025, 'players', 'published', %s, 1) RETURNING id", (power.METHOD_VERSION,)).fetchone()[0]

                m_ids = []
                for idx in range(3):
                    mid = cur.execute(
                        """INSERT INTO core.matches(competition_season_id, season_id, match_date, kickoff_at, status,
                             home_team_id, away_team_id, home_score, away_score, source)
                           VALUES (%s, 2025, %s, %s, 'finished', %s, %s, 2, 1, 'pitchapi') RETURNING id""",
                        (cs_l, f"2025-09-0{idx + 1}", datetime(2025, 9, idx + 1, 19, tzinfo=timezone.utc), t1, t2),
                    ).fetchone()[0]
                    m_ids.append(mid)

                # 1. power.write_match_grades persists elo_own_pre, elo_opp_pre and honest engine_version!
                power.write_match_grades(
                    conn,
                    2025,
                    [(2025, mid, p1, t1, "attacking_midfielder", 90, 1.2, 1680.0, 1610.0) for mid in m_ids],
                    2025,
                    pr,
                )
                g_row = cur.execute(
                    "SELECT elo_own_pre, elo_opp_pre, engine_version FROM agg.player_match_grades WHERE season_id = 2025 AND match_id = %s AND player_id = %s",
                    (m_ids[0], p1),
                ).fetchone()
                self.assertAlmostEqual(g_row[0], 1680.0, places=3)
                self.assertAlmostEqual(g_row[1], 1610.0, places=3)
                self.assertEqual(g_row[2], power.MATCH_GRADE_ENGINE_VERSION)

                # 2. rounds.publish populates level, score, role, engine_version, cutoff_at on agg.round_season_race!
                cur.execute(
                    """INSERT INTO agg.league_rounds(competition_season_id, round_key, season_id, label, window_start, window_end, matches, played, excused, last_match_at, status)
                       VALUES (%s, 'r3', 2025, 'J3', '2025-09-01T00:00:00Z', '2025-09-04T00:00:00Z', 3, 3, 0, '2025-09-03T21:00:00Z', 'closed')""",
                    (cs_l,),
                )
                for mid in m_ids:
                    cur.execute("INSERT INTO agg.league_round_matches(competition_season_id, round_key, match_id) VALUES (%s, 'r3', %s)", (cs_l, mid))
                rounds.publish(conn, 2025, cs_l, "r3", m_ids)
                r_row = cur.execute(
                    "SELECT z, grade, level, score, role, engine_version, cutoff_at FROM api.round_season_race WHERE competition_season_id = %s AND round_key = 'r3'",
                    (cs_l,),
                ).fetchone()
                self.assertIsNotNone(r_row)
                self.assertAlmostEqual(r_row[1], r_row[3], places=4)
                self.assertEqual(r_row[4], "attacking_midfielder")
                self.assertEqual(r_row[5], rounds.SEASON_RACE_LEGACY_ENGINE_VERSION)
                self.assertIsNotNone(r_row[6])

                # 3. award.prev_won_stale_seasons detects N-1/N-2/N-4 winner digest change!
                lr24 = cur.execute("INSERT INTO agg.level_runs(season_id, version, status, players, settings) VALUES (2024, 'score-vega-v11', 'published', 1, '{}'::jsonb) RETURNING id").fetchone()[0]
                ar24 = cur.execute(
                    "INSERT INTO agg.award_runs(season_id, version, status, level_run_id, reference_season, players, settings, spreads) "
                    "VALUES (2024, %s, 'published', %s, 2024, 1, %s, '{}'::jsonb) RETURNING id",
                    (award.AWARD_VERSION, lr24, Jsonb(award.settings())),
                ).fetchone()[0]
                cur.execute(
                    """INSERT INTO agg.player_award_honours(season_id, player_id, team_id, competition_season_id, kind, reached, factor, prestige, share, value, family, run_id)
                       VALUES (2024, %s, %s, %s, 'international', 'winner', 1.0, 1.234, 0.90, 0.702, 'champions_league', %s)""",
                    (p1, t1, cs_l, ar24),
                )
                lr25 = cur.execute("INSERT INTO agg.level_runs(season_id, version, status, players, settings) VALUES (2025, 'score-vega-v11', 'published', 1, '{}'::jsonb) RETURNING id").fetchone()[0]
                cur.execute(
                    "INSERT INTO agg.award_runs(season_id, version, status, level_run_id, reference_season, players, settings, spreads) "
                    "VALUES (2025, %s, 'published', %s, 2025, 1, %s, %s)",
                    (
                        award.AWARD_VERSION,
                        lr25,
                        Jsonb(award.settings()),
                        Jsonb({"prev_won_digest": {"champions_league": {"season": 2024, "run_id": ar24, "digest": "stale-old-digest"}}}),
                    ),
                )
                self.assertIn(2025, award.due(conn))

                # 4. award.read_inputs executes INTL_TEAM_MATCH_STAKES + unified_engine.award_match_stake live!
                p2 = cur.execute("INSERT INTO core.players(name) VALUES ('Lot4 GroupSub') RETURNING id").fetchone()[0]
                c_ucl = cur.execute(
                    "INSERT INTO core.competitions(name, country_code, kind, is_international) VALUES ('UEFA Champions League', NULL, 'cup', TRUE) RETURNING id"
                ).fetchone()[0]
                cs_ucl = cur.execute(
                    "INSERT INTO core.competition_seasons(competition_id, season_id) VALUES (%s, 2025) RETURNING id",
                    (c_ucl,),
                ).fetchone()[0]
                cur.execute(
                    "INSERT INTO core.competition_prestige(competition_id, prestige, family) VALUES (%s, 1.234, 'champions_league')",
                    (c_ucl,),
                )
                r_grp = cur.execute(
                    "INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'Matchday 1', 'group') RETURNING id",
                    (cs_ucl,),
                ).fetchone()[0]
                r_fin = cur.execute(
                    "INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'Final', 'knockout') RETURNING id",
                    (cs_ucl,),
                ).fetchone()[0]
                m_grp = cur.execute(
                    """INSERT INTO core.matches(competition_season_id, season_id, round_id, match_date, kickoff_at, status,
                         home_team_id, away_team_id, home_score, away_score, source)
                       VALUES (%s, 2025, %s, '2025-10-01', '2025-10-01T19:00:00Z', 'finished', %s, %s, 2, 0, 'pitchapi') RETURNING id""",
                    (cs_ucl, r_grp, t1, t2),
                ).fetchone()[0]
                m_fin = cur.execute(
                    """INSERT INTO core.matches(competition_season_id, season_id, round_id, match_date, kickoff_at, status,
                         home_team_id, away_team_id, home_score, away_score, home_score_et, away_score_et, source)
                       VALUES (%s, 2025, %s, '2026-05-30', '2026-05-30T19:00:00Z', 'finished', %s, %s, 1, 1, 2, 1, 'pitchapi') RETURNING id""",
                    (cs_ucl, r_fin, t1, t2),
                ).fetchone()[0]
                cur.execute(
                    """INSERT INTO core.player_match_stats(season_id, match_id, player_id, team_id, minutes_played)
                       VALUES (2025, %s, %s, %s, 90), (2025, %s, %s, %s, 90)""",
                    (m_grp, p2, t1, m_fin, p1, t1),
                )
                inputs_live = award.read_inputs(conn, 2025)
                sh_ucl = inputs_live["staked_shares"].get((cs_ucl, t1), {})
                # Final (ET with provider-capped 90 min) stake 2.5 vs Group stake 1.0 -> 2.5/3.5 vs 1.0/3.5!
                self.assertAlmostEqual(sh_ucl.get(p1, 0.0), 2.5 / 3.5, places=6)
                self.assertAlmostEqual(sh_ucl.get(p2, 0.0), 1.0 / 3.5, places=6)
                self.assertGreater(sh_ucl.get(p1, 0.0), sh_ucl.get(p2, 0.0))
            finally:
                conn.rollback()


if __name__ == "__main__":
    unittest.main()
