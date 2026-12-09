"""Regression tests for mathematical & statistical coherence across Ballon d'Or v3,
Score Vega v11, Elo v2, GK Fisher information, honest engine versions, atomic Club Elo
invalidation (migration 226), and PostgreSQL 18 query parity / EXPLAIN verification."""

from __future__ import annotations

import ast
import os
import sys
import unittest
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "backend" / "tests"))

from prerequisites import required  # noqa: E402
from template_base import fresh  # noqa: E402
from vega import arrival_grades, award, elo_v2, level, open_matchday_restore, power, rounds, unified_engine as ue  # noqa: E402

try:
    import psycopg
except ImportError:
    psycopg = None

DSN = os.environ.get("VEGA_V2_AGG_TEST_DSN") or os.environ.get("VEGA_V2_TEST_DSN")


def _local_allowed(dsn):
    if not dsn:
        return False
    u = urlparse(dsn)
    return u.hostname in ("127.0.0.1", "localhost", "::1") and u.path.startswith("/vega_v2_")


def _max_temp_written_blocks(plan_node):
    cur = int(plan_node.get("Temp Written Blocks") or 0)
    for child in plan_node.get("Plans") or ():
        cur = max(cur, _max_temp_written_blocks(child))
    return cur


class ScoringMathematicalCoherenceTest(unittest.TestCase):
    """Offline mathematical, statistical, and structural coherence tests."""

    def test_fix1_ballon_dor_uses_deterministic_facteur_rivaux_not_end_of_season_monte_carlo(self):
        pl_elos = {10: 2020.0, 11: 1950.0, 12: 1920.0, 13: 1880.0, 14: 1860.0}
        bundes_elos = {20: 1970.0, 21: 1930.0, 22: 1840.0, 23: 1830.0, 24: 1790.0}
        l1_elos = {30: 1950.0, 31: 1765.0, 32: 1750.0, 33: 1735.0, 34: 1700.0}
        max_riv = award.max_rivals_reference({100: pl_elos, 200: bundes_elos, 300: l1_elos})

        inputs = {
            "editions": {
                100: (award.LEAGUE, 1826.0, None, None, None, "ENG"),
                200: (award.LEAGUE, 1740.0, None, None, None, "DEU"),
                300: (award.LEAGUE, 1682.0, None, None, None, "FRA"),
                301: (award.NATIONAL_CUP, None, None, "open-cups:FRA:coupe", None, "FRA"),
            },
            "teams": {
                (100, 10): {"played": 38, "matches": 38, "national": False},
                (200, 20): {"played": 34, "matches": 34, "national": False},
                (300, 30): {"played": 34, "matches": 34, "national": False},
                (300, 31): {"played": 34, "matches": 34, "national": False},
                (301, 999): {"played": 6, "matches": 6, "national": False},
            },
            "progress": {100: (380, 380), 200: (306, 306), 300: (306, 306)},
            "ranks": {(100, 10): 1, (200, 20): 1, (300, 30): 1, (300, 31): 1},
            "strongest": 1826.0,
            "country_leagues": {"ENG": 1826.0, "DEU": 1740.0, "FRA": 1682.0},
            "country_club_elos": {"ENG": pl_elos, "DEU": bundes_elos, "FRA": l1_elos},
            "club_leagues": {},
            "league_club_elos": {100: pl_elos, 200: bundes_elos, 300: l1_elos},
            "max_rivals_elo": max_riv,
            "minutes": {
                (100, 10): {1: 3420.0},
                (200, 20): {2: 3060.0},
                (300, 30): {3: 3060.0},
                (300, 31): {4: 3060.0},
                (301, 999): {5: 540.0},
            },
            "honoured": {(301, 999): ("winner", None)},
            "windows": {},
            "seen": set(),
        }
        hs = {h["player"]: h for h in award.honours_of(inputs, {1, 2, 3, 4, 5})}
        pl_val = 0.50 * hs[1]["factor"]
        bundes_val = 0.50 * hs[2]["factor"]
        psg_val = 0.50 * hs[3]["factor"]
        monaco_val = 0.50 * hs[4]["factor"]
        d2_cup_factor = hs[5]["factor"]

        uel = award.COMPETITION_VALUE["europa_league"]
        self.assertAlmostEqual(pl_val, 0.500, places=6)
        self.assertGreater(bundes_val, uel)
        self.assertGreater(monaco_val, uel)
        self.assertLess(psg_val, uel)
        self.assertGreater(psg_val, 0.25)
        self.assertAlmostEqual(d2_cup_factor, award.facteur_rivaux(None, l1_elos, max_rivals_elo=max_riv), places=6)
        self.assertGreater(d2_cup_factor, hs[3]["factor"])
        self.assertEqual(award.settings()["league_factor_mode"], "top3_rivals_gaussian")
        # Unfinished split/playoff league must receive strictly 0 credit (never fall back to ranks + finished/total)
        inputs_split = {
            **inputs,
            "progress": {**inputs["progress"], 100: (200, 380)},
            "excluded_unfinished_leagues": {100},
        }
        hs_split = {h["player"]: h for h in award.honours_of(inputs_split, {1})}
        self.assertEqual(hs_split[1]["progress"], 0.0)
        self.assertIsNone(hs_split[1]["league_rank"])
        self.assertEqual(award.honour_value(award.LEAGUE, league_rank=hs_split[1]["league_rank"], progress=hs_split[1]["progress"], factor=hs_split[1]["factor"]), 0.0)
        # Tuple and dict appearances treat explicit 0.0 stake identically
        self.assertEqual(award.stakes_weighted_share([(90.0, 90.0, 0.0)]), 0.0)
        self.assertEqual(award.stakes_weighted_share([{"minutes": 90.0, "duration": 90.0, "stake": 0.0}]), 0.0)

    def test_fix2_score_vega_live_tau_transfers_women_anchor_fb_offset_and_headline_identity(self):
        base_stats = {}
        for specs in list(power.OUTFIELD_BLOCKS.values()) + list(level.V10_OUTFIELD_BLOCKS.values()):
            for spec in specs:
                base_stats[spec[0]] = None
                if len(spec) > 3 and spec[3]:
                    base_stats[spec[3]] = None

        def _row(pid, tid, comp_id, own_elo, opp_elo, goals, shots_on, mid, role=level.CENTRE_FORWARD, pos_id=100):
            return {
                **base_stats,
                "match_id": mid,
                "player_id": pid,
                "team_id": tid,
                "competition_id": comp_id,
                "competition_season_id": comp_id * 10,
                "role": role,
                "position_id": pos_id,
                "minutes_played": 90,
                "is_starter": True,
                "national": False,
                "delta": 0.0,
                "own_elo": own_elo,
                "opponent_elo": opp_elo,
                "goals": goals,
                "np_goals": goals,
                "assists": 0,
                "xg": 0.8 if goals else 0.1,
                "npxg": 0.8 if goals else 0.1,
                "xa": 0.1,
                "shots": 4 if goals else 1,
                "shots_on_target": shots_on,
                "key_passes": 2 if goals else 0,
                "accurate_passes": 20,
                "accurate_passes_total": 25,
                "touches": 35,
                "tackles": 1,
                "interceptions": 0,
                "clearances": 0,
                "duels_won": 4,
                "duels_total": 7,
                "aerials_won": 1,
                "aerials_total": 2,
                "dribbles_succeeded": 1,
                "dribbles_total": 2,
                "recoveries": 2,
                "dispossessed": 1,
                "fouls_committed": 1,
                "was_fouled": 1,
                "penalties_won": 0,
                "penalties_conceded": 0,
                "own_goals": 0,
                "errors_led_to_goal": 0,
                "goals_prevented": None,
            }

        rows = []
        mid = 1
        for i in range(20):
            rows.append(_row(1, 10, 1, 1826.0, 1826.0, 1, 2, mid)); mid += 1   # PL strong (+)
            rows.append(_row(2, 20, 2, 1521.0, 1521.0, 1, 2, mid)); mid += 1   # MLS strong (+)
            rows.append(_row(3, 11, 1, 1826.0, 1826.0, 0, 0, mid)); mid += 1   # PL weak (-)
            rows.append(_row(4, 21, 2, 1521.0, 1521.0, 0, 0, mid)); mid += 1   # MLS weak (-)
            # Mid-season movers (symmetric +/-): 10 games PL (1826) + 10 games MLS (1521) -> exact mean(tau) = 0.77987
            rows.append(_row(7, 10 if i < 10 else 20, 1 if i < 10 else 2, 1826.0 if i < 10 else 1521.0, 1826.0 if i < 10 else 1521.0, 1, 2, mid)); mid += 1
            rows.append(_row(9, 11 if i < 10 else 21, 1 if i < 10 else 2, 1826.0 if i < 10 else 1521.0, 1826.0 if i < 10 else 1521.0, 0, 0, mid)); mid += 1
            # Women top league (comp 3 at 1500 Elo) + UWCL-only club (comp 99 unmeasured, own_elo 1800!)
            rows.append(_row(5, 30, 3, 1500.0, 1500.0, 1, 2, mid)); mid += 1
            rows.append(_row(6, 31, 3, 1500.0, 1500.0, 0, 0, mid)); mid += 1
            rows.append(_row(8, 32, 99, 1800.0, 1800.0, 1, 2, mid)); mid += 1  # unmeasured league -> MUST NOT poison women_ref_elo!
            rows.append(_row(10, 33, 99, 1800.0, 1800.0, 0, 0, mid)); mid += 1

        reading = level.read(rows, league_elos={1: 1826.0, 2: 1521.0, 3: 1500.0})
        self.assertIn("league_elo", reading)
        self.assertIn("league_elo_buckets", reading)
        # Player 8 (unmeasured league 99, own_elo=1800) must NOT leak own_elo into league_elo!
        self.assertNotIn(8, reading["league_elo"])
        self.assertAlmostEqual(reading["league_elo"][1], 1826.0, places=6)
        self.assertAlmostEqual(reading["league_elo"][2], 1521.0, places=6)
        self.assertAlmostEqual(reading["league_elo"][5], 1500.0, places=6)

        scored = {
            p: {"universe": "women" if p in (5, 6, 8, 10) else "men", "eligible": True, "linked": p not in (8, 10)}
            for p in (1, 2, 3, 4, 5, 6, 7, 8, 9, 10)
        }
        people = level.people_of(reading, scored)
        refs = {
            "lam": {(p, b): 100.0 for p in level.OUTFIELD for b in range(level.NB)},
            "sd": {(p, b): 1.0 for p in level.OUTFIELD for b in range(level.NB)},
            "rho": {(a, b): 0.5 for a in (True, False) for b in range(level.NB)},
            "delta": {(a, b): 0.0 for a in (True, False) for b in range(level.NB)},
            "prices": {p: [level.E * w for w in level.announced(p)] for p in level.OUTFIELD},
            "centres": {"men": {level.CENTRE_FORWARD: 0.0}, "women": {level.CENTRE_FORWARD: 0.0}},
        }
        out = level.levels(reading["cells"], {}, refs, people)
        tau_mls = ue.league_translation(1521.0)
        self.assertGreater(out[1]["blocks"], 0.0)
        self.assertAlmostEqual(out[2]["blocks"] / out[1]["blocks"], tau_mls, places=4)
        # Mid-season mover gets exact mean(tau) = 0.5*(1 + tau_mls) (~0.7799), NOT tau(mean_elo) (~0.9065)!
        self.assertAlmostEqual(out[7]["blocks"] / out[1]["blocks"], 0.5 * (1.0 + tau_mls), places=4)
        # Negative excess is never forgiven
        self.assertLess(out[3]["blocks"], 0.0)
        self.assertAlmostEqual(out[4]["blocks"], out[3]["blocks"], places=6)
        # Women's top league (1500) stays anchored at 1780 (tau=1.0), NOT poisoned by player 8's own_elo=1800!
        self.assertAlmostEqual(refs["women_ref_elo"], 1500.0, places=6)
        self.assertAlmostEqual(out[5]["blocks"], out[1]["blocks"], places=4)
        self.assertTrue(level.SETTINGS.get("league_translation_live"))

        # Cross-season transfer (before_league_elo): PL 3000m last year + MLS 1500m now blends at 0.5 weight
        c_now = level.empty_cell()
        c_now[level.MINUTES] = 1500.0
        for b in range(level.NB):
            c_now[level.BLOCK_MINUTES + b] = 1500.0
            c_now[level.BLOCK_SUMS + b] = 15.0
        c_prev = level.empty_cell()
        c_prev[level.MINUTES] = 3000.0
        for b in range(level.NB):
            c_prev[level.BLOCK_MINUTES + b] = 3000.0
            c_prev[level.BLOCK_SUMS + b] = 30.0
        p_stay_mls = {"share": 0.5, "club": 0.0, "universe": "men", "reference": True, "eligible": True, "linked": True, "league_elo": 1521.0}
        p_mover = {**p_stay_mls, "before_league_elo": (1826.0, 3000.0)}
        out_xfer = level.levels(
            {(10, level.CENTRE_FORWARD, 1): c_now, (11, level.CENTRE_FORWARD, 1): c_now},
            {(10, level.CENTRE_FORWARD, 1): c_prev, (11, level.CENTRE_FORWARD, 1): c_prev},
            refs,
            {10: p_stay_mls, 11: p_mover},
        )
        # Mover retains 0.5 * 3000 = 1500 weighted PL mins -> tau = 0.5*(tau_mls + 1.0) vs stay_mls tau_mls
        self.assertAlmostEqual(out_xfer[11]["blocks"] / out_xfer[10]["blocks"], (0.5 * (tau_mls + 1.0)) / tau_mls, places=4)

        # Men's FULL_BACK -1.05 offset is NEVER shrunk at tau=0.35, AND headline level === weighted positions!
        c_pos = level.empty_cell()
        c_pos[level.MINUTES] = 1800.0
        c_neg = level.empty_cell()
        c_neg[level.MINUTES] = 1800.0
        for b in range(level.NB):
            c_pos[level.BLOCK_MINUTES + b] = 1800.0
            c_pos[level.BLOCK_SUMS + b] = 20.0
            c_neg[level.BLOCK_MINUTES + b] = 1800.0
            c_neg[level.BLOCK_SUMS + b] = -20.0
        p_weak = {"share": 0.5, "club": 0.0, "universe": "men", "reference": True, "eligible": True, "linked": True, "league_elo": 1300.0}
        fb_cb_refs = {**refs, "centres": {"men": {level.FULL_BACK: 0.0, level.CENTRE_BACK: 0.0}}}
        out_fb = level.levels(
            {
                (20, level.FULL_BACK, 1): c_pos,
                (21, level.CENTRE_BACK, 1): c_pos,
                (22, level.FULL_BACK, 1): c_pos,
                (22, level.CENTRE_BACK, 1): c_neg,
            },
            {},
            fb_cb_refs,
            {20: p_weak, 21: p_weak, 22: p_weak},
        )
        # Headline level of multi-position player 22 equals exact share-weighted average of displayed positions!
        weighted_pos_lvl = sum(x["share"] * x["level"] for x in out_fb[22]["positions"].values())
        self.assertAlmostEqual(out_fb[22]["level"], weighted_pos_lvl, places=9)
        # Positive FB at tau=0.35 has exact -1.05 offset below its translated excess (NOT -0.3675!)
        fb_raw = out_fb[20]["positions"][level.FULL_BACK]["value"]
        self.assertAlmostEqual(out_fb[20]["blocks"], 0.35 * fb_raw - 1.05, places=6)

        # _mixed_components preserves 5-element keeper_exposure and dict gk_secondary
        mixed_c = level._mixed_components(
            {(1, level.GOALKEEPER, 1): {"keeper_exposure": [1.0, 2.0, 3.0, 90.0, 0.8], "gk_secondary": {"dist": [1.0, 90.0]}}},
            {(1, level.GOALKEEPER, 1): {"keeper_exposure": [2.0, 4.0, 6.0, 180.0, 1.6], "gk_secondary": {"dist": [2.0, 180.0]}}},
        )
        self.assertEqual(len(mixed_c[1][level.GOALKEEPER]["keeper_exposure"]), 5)
        self.assertAlmostEqual(mixed_c[1][level.GOALKEEPER]["keeper_exposure"][4], 1.6, places=6)
        self.assertAlmostEqual(mixed_c[1][level.GOALKEEPER]["gk_secondary"]["dist"][0], 2.0, places=6)

    def test_fix3_mathematical_coherence_bridge_gk_fisher_and_stationary_award(self):
        # 3a) Club <-> Nation bridge fallback & endpoint guardrail
        self.assertAlmostEqual(elo_v2.bridge_elo(2120.0), 1860.0, places=6)
        self.assertAlmostEqual(elo_v2.bridge_elo(2050.0), 1825.0, places=6)
        self.assertAlmostEqual(elo_v2.bridge_elo(1850.0), 1725.0, places=6)
        self.assertAlmostEqual(elo_v2.bridge_elo(900.0), 1250.0, places=6)
        # Pathological high-intercept/high-slope WLS fit projecting Spain 2120 -> 2248 must fall back!
        bad_q = {f"T{i}": 1690.0 + 0.90 * (r - 1500.0) for i, r in enumerate((1300.0, 1500.0, 1700.0, 1900.0, 2100.0))}
        bad_n = {f"T{i}": r for i, r in enumerate((1300.0, 1500.0, 1700.0, 1900.0, 2100.0))}
        bad_m = {f"T{i}": 5000.0 for i in range(5)}
        self.assertTrue(elo_v2.fit_club_nation_bridge(bad_q, bad_n, bad_m)["fallback"])

        # 3b) GK Fisher sensitivity is linear in w_s so gk_fisher_rate_by_group() is strictly unbiased across w=0.60/1.00/1.40!
        theta = 0.25
        p_s = 0.40
        rates = {}
        for w in (0.60, 1.00, 1.40):
            # Expected score residual E[xGOT - goal] = theta * p * (1 - p); use 1000 matches so prior v0 is negligible
            shot = {"xgot": p_s, "is_goal": False, "weight": w}
            _, v_s = ue.ledger_gk_match(t_m=1.0, shots_on_target=[shot])
            self.assertAlmostEqual(v_s, w * p_s * (1.0 - p_s), places=9)
            l_exp = 0.75 * w * theta * p_s * (1.0 - p_s)
            m_list = [{"omega": 1.0, "l_gk": l_exp, "v_gk": v_s, "group": "g"}] * 20000
            rates[w] = ue.gk_fisher_rate_by_group(m_list, v_0=1.0)["g"]
        self.assertAlmostEqual(rates[0.60], rates[1.00], places=3)
        self.assertAlmostEqual(rates[1.40], rates[1.00], places=3)

        # 3c) award.individual stationary_v3:
        # (i) neutral 0.0 imputation on missing blocks (no variance-inflating rescaling)
        # (ii) group-level asymmetric tau -> cancelling (+x, -x) in MLS yields EXACT J == 0.0 (zero Jensen drag!)
        # (iii) tiny 5-min cameo does not distort role s95
        refs = {
            "prices": {level.WINGER: [10.0, 4.0, 2.0, 2.0, 2.0]},
            "sd": {(level.WINGER, b): 1.0 for b in range(5)},
            "lam": {(level.WINGER, b): 3000.0 for b in range(5)},
        }
        people = {
            p: {"position": level.WINGER, "universe": "men", "reference": True, "eligible": True, "linked": True, "top_division": True, "measured": True}
            for p in (1, 2, 3, 4, 5)
        }
        matches = [
            {"player_id": 1, "team_id": 10, "position": level.WINGER, "minutes": 900.0, "scores": [5.0, 0.0, 0.0, 0.0, 0.0], "stakes": 1.0, "env_elo": 1780.0},
            {"player_id": 2, "team_id": 10, "position": level.WINGER, "minutes": 900.0, "scores": [5.0, None, None, None, None], "stakes": 1.0, "env_elo": 1780.0},
            # Neutral player 3 in MLS (1521): +5 and -5 must cancel to EXACT 0.0!
            {"player_id": 3, "team_id": 20, "position": level.WINGER, "minutes": 90.0, "scores": [5.0, 0.0, 0.0, 0.0, 0.0], "stakes": 1.0, "env_elo": 1521.0},
            {"player_id": 3, "team_id": 20, "position": level.WINGER, "minutes": 90.0, "scores": [-5.0, 0.0, 0.0, 0.0, 0.0], "stakes": 1.0, "env_elo": 1521.0},
            # Player 4 tiny 5-minute cameo with huge per-90 rate -> filtered out of s95 calibration
            {"player_id": 4, "team_id": 10, "position": level.WINGER, "minutes": 5.0, "scores": [10.0, 0.0, 0.0, 0.0, 0.0], "stakes": 1.0, "env_elo": 1780.0},
            # Player 5 identical to Player 1 except in MLS (1521) -> exact tau(1521) = 0.55974 (NOT rounded bucket tau(1525))!
            {"player_id": 5, "team_id": 20, "position": level.WINGER, "minutes": 900.0, "scores": [5.0, 0.0, 0.0, 0.0, 0.0], "stakes": 1.0, "env_elo": 1521.0},
        ]
        res = award.individual({}, refs, people, award_matches=matches, mode="stationary_v3")
        self.assertAlmostEqual(res[1]["individual"], res[2]["individual"], places=9)
        self.assertAlmostEqual(res[3]["individual"], 0.0, places=9)
        self.assertAlmostEqual(res[5]["individual"] / res[1]["individual"], ue.league_translation(1521.0), places=6)
        self.assertIn("partial_block_imputation", award._INDIVIDUAL_SETTINGS_KEYS)
        self.assertIn("stationary_group_tau", award._INDIVIDUAL_SETTINGS_KEYS)

    def test_fix4_honest_engine_versions_and_no_dead_import_in_arrival_grades(self):
        self.assertEqual(power.MATCH_GRADE_ENGINE_VERSION, "match-grade-v1")
        self.assertEqual(arrival_grades.ENGINE_VERSION, "match-grade-v1")
        self.assertIn("g.engine_version IS DISTINCT FROM EXCLUDED.engine_version", power.GRADE_UPSERT)
        tree = ast.parse((ROOT / "backend/vega/arrival_grades.py").read_text())
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    imported.add(alias.name)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name)
        self.assertNotIn("unified_engine", imported)
        enriched = rounds.season_race_enriched([(1, 10, 90, 1.0, "centre_forward")] * 3, {10: 3})
        self.assertEqual(enriched[0]["engine_version"], "season-race-v8")
        v11 = rounds.season_race_v11(
            [{"player_id": 1, "team_id": 10, "role": "centre_forward", "matches_20": 3, "minutes": 270.0, "possible_minutes": 270.0, "level": 9.0}]
        )
        self.assertEqual(v11[0]["engine_version"], "season-race-v11")

    def test_fix5_migration_226_club_elo_runs_hygiene_and_wiring(self):
        mig = (ROOT / "backend/sql/226_club_elo_runs.sql").read_text()
        self.assertIn("-- vega:online", mig)
        self.assertIn("SET LOCAL lock_timeout = '3s'", mig)
        self.assertIn("CREATE TABLE IF NOT EXISTS agg.club_elo_runs", mig)
        self.assertNotIn("REFERENCES", mig)
        self.assertNotIn("TO vega_read", mig)
        self.assertIn("226_club_elo_runs.sql", open_matchday_restore.REVIEWED_SCHEMAS)
        worker_src = (ROOT / "backend/vega/worker.py").read_text()
        power_src = (ROOT / "backend/vega/power.py").read_text()
        self.assertIn("agg.club_elo_runs", worker_src)
        self.assertIn("elo_v2.CLUB_MARGIN_LAM", worker_src)
        self.assertIn("INSERT INTO agg.club_elo_runs", power_src)
        self.assertIn("c.margin_lam AS club_lam", power_src)

    def test_fix6_award_season_binding_checks(self):
        for name, sql in (
            ("LEAGUE_CLUB_ELOS", award.LEAGUE_CLUB_ELOS),
            ("LEAGUE_POINTS_REMAINING", award.LEAGUE_POINTS_REMAINING),
            ("INTL_TEAM_MATCH_STAKES", award.INTL_TEAM_MATCH_STAKES),
            ("SEEN", award.SEEN),
        ):
            self.assertIn("ANY(%(seasons)s)", sql, f"{name} must bind season_id array")
        self.assertIn("m.season_id = tp.season_id", award.LEAGUE_CLUB_ELOS)


@required(psycopg is not None and _local_allowed(DSN), "requires local disposable PostgreSQL 18 DSN and psycopg")
class ScoringCoherencePgE2ETest(unittest.TestCase):
    """Live PG 18 verification of agg.club_elo_runs invalidation, award SQL parity & EXPLAIN
    (0 Temp Written Blocks), GRADE_UPSERT engine-tag healing & xmin idempotence, and award.refresh b2b preservation."""

    @classmethod
    def setUpClass(cls):
        cls.db = fresh(DSN)
        cls.x = cls.db.execute

    @classmethod
    def tearDownClass(cls):
        for schema in ("api", "ops", "agg", "core"):
            cls.db.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        cls.db.close()

    def test_pg_1_club_elo_runs_version_and_param_invalidation_in_elo_due_and_stale_rankings(self):
        from psycopg.types.json import Jsonb
        from vega import worker

        self.x("INSERT INTO core.seasons(id, label) VALUES (2025, '2025/2026') ON CONFLICT DO NOTHING")
        r1 = self.x(
            "INSERT INTO agg.power_runs(kind, method_version, status, started_at, finished_at) "
            "VALUES ('elo', %s, 'published', now() - interval '2 minutes', now() - interval '2 minutes') RETURNING id",
            (power.METHOD_VERSION,),
        ).fetchone()[0]
        cnt, digest = self.x(power.NATION_SET).fetchone()
        self.x(
            "INSERT INTO agg.nation_elo_runs(run_id, version, k, start_date, national_teams, national_teams_md5) VALUES (%s, %s, 30, '2021-07-01', %s, %s)",
            (r1, power.NATION_ELO_VERSION, cnt, digest),
        )
        try:
            # 1) Missing agg.club_elo_runs row -> elo_due is True
            self.assertTrue(worker.elo_due(self.db))
            # 2) Stale version -> elo_due is True
            self.x(
                "INSERT INTO agg.club_elo_runs(run_id, version, margin_lam, margin_a, margin_b, pooled_home_prior) VALUES (%s, 'club-elo-v1', %s, %s, %s, %s)",
                (r1, elo_v2.CLUB_MARGIN_LAM, elo_v2.CLUB_MARGIN_A, elo_v2.CLUB_MARGIN_B, elo_v2.POOLED_HOME_PRIOR),
            )
            self.assertTrue(worker.elo_due(self.db))
            # 3) Matching version BUT different margin_lam -> elo_due is STILL True!
            self.x(
                "UPDATE agg.club_elo_runs SET version = %s, margin_lam = 0.25 WHERE run_id = %s",
                (power.CLUB_ELO_VERSION, r1),
            )
            self.assertTrue(worker.elo_due(self.db))
            # 4) Exact version + all 4 calibrated parameters -> elo_due is False!
            self.x(
                "UPDATE agg.club_elo_runs SET margin_lam = %s WHERE run_id = %s",
                (elo_v2.CLUB_MARGIN_LAM, r1),
            )
            self.assertFalse(worker.elo_due(self.db))
            # 5) Verify NATION_STALE wakes season 2025 when served Elo has a different margin_lam than what 2025 read
            self.x(
                "INSERT INTO agg.power_runs(kind, season_id, method_version, status, started_at, finished_at, players) "
                "VALUES ('players', 2025, %s, 'published', now() - interval '1 minute', now() - interval '1 minute', 5)",
                (power.METHOD_VERSION,),
            )
            self.x(
                "INSERT INTO agg.level_runs(season_id, version, status, started_at, finished_at, players, settings) "
                "VALUES (2025, %s, 'published', now() - interval '1 minute', now() - interval '1 minute', 5, %s)",
                (level.LEVEL_VERSION, Jsonb(level.SETTINGS)),
            )
            self.assertEqual(power.stale_rankings(self.db, include_award=False), [])
            # Supersede r1 and publish r2 with altered margin_lam -> stale_rankings wakes [2025]!
            self.x("UPDATE agg.power_runs SET status = 'superseded' WHERE id = %s", (r1,))
            r2 = self.x(
                "INSERT INTO agg.power_runs(kind, method_version, status, started_at, finished_at) "
                "VALUES ('elo', %s, 'published', now(), now()) RETURNING id",
                (power.METHOD_VERSION,),
            ).fetchone()[0]
            self.x(
                "INSERT INTO agg.nation_elo_runs(run_id, version, k, start_date, national_teams, national_teams_md5) VALUES (%s, %s, 30, '2021-07-01', %s, %s)",
                (r2, power.NATION_ELO_VERSION, cnt, digest),
            )
            self.x(
                "INSERT INTO agg.club_elo_runs(run_id, version, margin_lam, margin_a, margin_b, pooled_home_prior) VALUES (%s, %s, 0.75, %s, %s, %s)",
                (r2, power.CLUB_ELO_VERSION, elo_v2.CLUB_MARGIN_A, elo_v2.CLUB_MARGIN_B, elo_v2.POOLED_HOME_PRIOR),
            )
            self.assertEqual(power.stale_rankings(self.db, include_award=False), [2025])
        finally:
            worker._ELO_CLEAN_WATERMARK.clear()
            self.x("DELETE FROM agg.club_elo_runs")
            self.x("DELETE FROM agg.nation_elo_runs")
            self.x("DELETE FROM agg.level_runs")
            self.x("DELETE FROM agg.power_runs")

    def test_pg_2_award_refactored_queries_except_all_parity_and_explain_zero_temp_spill(self):
        # Seed minimal multi-season fixtures covering season 2024 and 2025, finished + awarded + international ET + SEEN.
        from vega.store import Store

        self.x("INSERT INTO core.countries(code, name_fr) VALUES ('ENG', 'Angleterre') ON CONFLICT DO NOTHING")
        with self.db.transaction():
            Store(self.db).season("2024/2025")
            Store(self.db).season("2025/2026")
        c_lg = self.x("INSERT INTO core.competitions(name, country_code, kind) VALUES ('Parity League', 'ENG', 'league') RETURNING id").fetchone()[0]
        c_in = self.x("INSERT INTO core.competitions(name, kind) VALUES ('Parity UCL', 'international') RETURNING id").fetchone()[0]
        cs_lg = self.x("INSERT INTO core.competition_seasons(competition_id, season_id) VALUES (%s, 2024) RETURNING id", (c_lg,)).fetchone()[0]
        cs_in = self.x("INSERT INTO core.competition_seasons(competition_id, season_id) VALUES (%s, 2024) RETURNING id", (c_in,)).fetchone()[0]
        r_fin = self.x("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'Final', 'final') RETURNING id", (cs_in,)).fetchone()[0]
        t1 = self.x("INSERT INTO core.teams(name, country_code) VALUES ('Club Alpha', 'ENG') RETURNING id").fetchone()[0]
        t2 = self.x("INSERT INTO core.teams(name, country_code) VALUES ('Club Beta', 'ENG') RETURNING id").fetchone()[0]
        n1 = self.x("INSERT INTO core.teams(name, country_code, is_national) VALUES ('Nation One', 'ENG', true) RETURNING id").fetchone()[0]
        p1 = self.x("INSERT INTO core.players(name) VALUES ('Player One') RETURNING id").fetchone()[0]
        pr = self.x("INSERT INTO agg.power_runs(kind, method_version, status) VALUES ('elo', %s, 'published') RETURNING id", (power.METHOD_VERSION,)).fetchone()[0]
        self.x(
            "INSERT INTO agg.team_power(season_id, team_id, scope, elo, elo_change, matches, rank, run_id) "
            "VALUES (2024, %s, 'clubs', 1900.0, 0.0, 10, 1, %s), (2024, %s, 'clubs', 1820.0, 0.0, 10, 2, %s)",
            (t1, pr, t2, pr),
        )
        m1 = self.x(
            "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) "
            "VALUES (%s, 2024, '2025-03-01', 'finished', %s, %s, 2, 1, 'opta') RETURNING id",
            (cs_lg, t1, t2),
        ).fetchone()[0]
        self.x(
            "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) "
            "VALUES (%s, 2024, '2025-03-08', 'awarded', %s, %s, 3, 0, 'opta')",
            (cs_lg, t2, t1),
        )
        m_in = self.x(
            "INSERT INTO core.matches(competition_season_id, season_id, round_id, match_date, status, home_team_id, away_team_id, home_score, away_score, home_score_et, away_score_et, source) "
            "VALUES (%s, 2024, %s, '2025-05-31', 'finished', %s, %s, 1, 1, 2, 1, 'opta') RETURNING id",
            (cs_in, r_fin, n1, t2),
        ).fetchone()[0]
        self.x(
            "INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played) VALUES (2024, %s, %s, %s, 90), (2024, %s, %s, %s, 120)",
            (m1, t1, p1, m_in, n1, p1),
        )
        seasons = [2024, 2025]
        # Bidirectional EXCEPT ALL parity vs legacy unfiltered SQL + EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)
        pairs = [
            (
                "LEAGUE_CLUB_ELOS",
                award.LEAGUE_CLUB_ELOS,
                """SELECT m.competition_season_id, tp.team_id, tp.elo::float8
                   FROM agg.team_power tp
                   JOIN (SELECT DISTINCT m.competition_season_id, m.season_id, t.team_id FROM core.matches m
                         CROSS JOIN LATERAL (VALUES (m.home_team_id), (m.away_team_id)) t(team_id)
                         WHERE m.competition_season_id = ANY(%(editions)s) AND m.status = 'finished') m
                     ON m.team_id = tp.team_id AND m.season_id = tp.season_id
                   WHERE tp.scope = 'clubs' AND tp.elo IS NOT NULL""",
                {"seasons": seasons, "editions": [cs_lg]},
            ),
            (
                "LEAGUE_POINTS_REMAINING",
                award.LEAGUE_POINTS_REMAINING,
                """SELECT m.competition_season_id, t.team_id,
                     sum(CASE WHEN m.status IN ('finished', 'awarded') AND m.home_score IS NOT NULL AND m.away_score IS NOT NULL THEN
                       CASE WHEN t.won THEN 3 WHEN m.home_score = m.away_score THEN 1 ELSE 0 END ELSE 0 END)::int AS pts,
                     count(*) FILTER (WHERE m.status NOT IN ('finished', 'awarded', 'canceled'))::int AS rem
                   FROM core.matches m CROSS JOIN LATERAL (VALUES (m.home_team_id, m.home_score > m.away_score), (m.away_team_id, m.away_score > m.home_score)) t(team_id, won)
                   WHERE m.competition_season_id = ANY(%(editions)s) AND m.status <> 'canceled' GROUP BY 1, 2""",
                {"seasons": seasons, "editions": [cs_lg]},
            ),
            (
                "INTL_TEAM_MATCH_STAKES",
                award.INTL_TEAM_MATCH_STAKES,
                """SELECT m.competition_season_id, t.team_id, m.id, r.stage::text, r.name,
                     (m.home_score_et IS NOT NULL AND m.away_score_et IS NOT NULL)
                   FROM core.matches m LEFT JOIN core.rounds r ON r.id = m.round_id
                   CROSS JOIN LATERAL (VALUES (m.home_team_id), (m.away_team_id)) t(team_id)
                   WHERE m.competition_season_id = ANY(%(editions)s) AND m.status = 'finished'""",
                {"seasons": seasons, "editions": [cs_in]},
            ),
            (
                "SEEN",
                award.SEEN,
                """SELECT DISTINCT s.team_id, s.player_id
                   FROM core.matches m JOIN core.player_match_stats s ON s.season_id = m.season_id AND s.match_id = m.id AND s.team_id = ANY(%(nations)s)
                   WHERE m.home_team_id = ANY(%(nations)s) OR m.away_team_id = ANY(%(nations)s)
                   UNION
                   SELECT CASE g.side WHEN 'home' THEN m.home_team_id ELSE m.away_team_id END, g.player_id
                   FROM core.international_goals g JOIN core.matches m ON m.id = g.match_id
                   WHERE m.competition_season_id = ANY(%(editions)s) AND g.player_id IS NOT NULL AND NOT g.own_goal""",
                {"seasons": seasons, "nations": [n1], "editions": [cs_in]},
            ),
        ]
        for label, new_sql, old_sql, params in pairs:
            diff_ab = self.x(f"({new_sql}) EXCEPT ALL ({old_sql})", params).fetchall()
            diff_ba = self.x(f"({old_sql}) EXCEPT ALL ({new_sql})", params).fetchall()
            self.assertEqual(diff_ab, [], f"{label} new - old mismatch")
            self.assertEqual(diff_ba, [], f"{label} old - new mismatch")
            plan = self.x(f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {new_sql}", params).fetchone()[0][0]["Plan"]
            self.assertEqual(_max_temp_written_blocks(plan), 0, f"{label} spilled temp blocks")

        # Verify GRADE_UPSERT heals stale match-grade-v2 -> match-grade-v1 once and keeps xmin stable on repeat!
        pr_p = self.x(
            "INSERT INTO agg.power_runs(kind, season_id, method_version, status) VALUES ('players', 2024, %s, 'published') RETURNING id",
            (power.METHOD_VERSION,),
        ).fetchone()[0]
        self.x(
            "INSERT INTO agg.player_match_grades(season_id, match_id, player_id, award_season, team_id, role, minutes, z, first_z, ref_season, run_id, engine_version) "
            "VALUES (2024, %s, %s, 2024, %s, 'centre_forward', 90, 1.25, 1.25, 2024, %s, 'match-grade-v2')",
            (m1, p1, t1, pr_p),
        )
        with self.db.transaction():
            power.write_match_grades(self.db, 2024, [(2024, m1, p1, t1, "centre_forward", 90, 1.25, 1900.0, 1820.0)], 2024, pr_p)
        ver1, xmin1 = self.x(
            "SELECT engine_version, xmin::text FROM agg.player_match_grades WHERE season_id = 2024 AND match_id = %s AND player_id = %s",
            (m1, p1),
        ).fetchone()
        self.assertEqual(ver1, "match-grade-v1")
        with self.db.transaction():
            power.write_match_grades(self.db, 2024, [(2024, m1, p1, t1, "centre_forward", 90, 1.25, 1900.0, 1820.0)], 2024, pr_p)
        ver2, xmin2 = self.x(
            "SELECT engine_version, xmin::text FROM agg.player_match_grades WHERE season_id = 2024 AND match_id = %s AND player_id = %s",
            (m1, p1),
        ).fetchone()
        self.assertEqual(ver2, "match-grade-v1")
        self.assertEqual(xmin1, xmin2, "Identical GRADE_UPSERT must be a zero-MVCC-bloat no-op")

        # Verify award.refresh() preserves b2b_bonus (0.78 * 1.15 = 0.897) and prev_won_digest!
        from psycopg.types.json import Jsonb

        lr = self.x(
            "INSERT INTO agg.level_runs(season_id, version, status, players, settings) VALUES (2024, %s, 'published', 1, %s) RETURNING id",
            (level.LEVEL_VERSION, Jsonb(level.SETTINGS)),
        ).fetchone()[0]
        spreads_init = {
            "individual": [0.0, 1.0],
            "collective": [0.0, 0.2],
            "fair_play": {"centre_forward": [0.0, 1.0, 0.0]},
            "collective_scale": {"mode": "concave_bounded", "c": 1.0, "source": "fixed"},
            "prev_won_digest": {"champions_league": {"season": 2023, "run_id": 1, "digest": "abc"}},
        }
        ar = self.x(
            "INSERT INTO agg.award_runs(season_id, version, status, level_run_id, reference_season, players, settings, spreads) "
            "VALUES (2024, %s, 'published', %s, 2024, 1, %s, %s) RETURNING id",
            (award.AWARD_VERSION, lr, Jsonb(award.settings()), Jsonb(spreads_init)),
        ).fetchone()[0]
        self.x(
            "INSERT INTO agg.player_award(season_id, player_id, team_id, position, universe, eligible, linked, top_division, measured, "
            "individual, collective, card_points, fair_play_minutes, fair_play, z_individual, z_collective, z_fair_play, level, score, rank, run_id) "
            "VALUES (2024, %s, %s, 'centre_forward', 'men', true, true, true, true, 1.5, 0.897, 0, 90.0, 0.0, 1.5, 0.59, 0.0, 1.5, 65.0, 1, %s)",
            (p1, t1, ar),
        )
        self.x(
            "INSERT INTO agg.player_award_honours(season_id, player_id, team_id, competition_season_id, kind, reached, league_rank, progress, "
            "factor, prestige, share, value, reason, family, run_id) "
            "VALUES (2024, %s, %s, %s, 'international', 'winner', NULL, 1.0, 1.0, 1.0, 1.0, 0.897, NULL, 'champions_league', %s)",
            (p1, t1, cs_in, ar),
        )
        self.assertEqual(award.refresh(self.db, 2024), 1)
        val_after = float(self.x("SELECT value FROM agg.player_award_honours WHERE season_id = 2024 AND player_id = %s", (p1,)).fetchone()[0])
        self.assertAlmostEqual(val_after, 0.897, places=6, msg="award.refresh must preserve b2b_bonus (0.897, not 0.780)")
        digest_after = self.x("SELECT spreads -> 'prev_won_digest' FROM agg.award_runs WHERE season_id = 2024 AND status = 'published'").fetchone()[0]
        self.assertEqual(digest_after, spreads_init["prev_won_digest"])

        # Verify agg.level_cells_digest() changes when prior-season agg.player_level.league_level changes!
        self.x(
            "INSERT INTO agg.player_level_cells(season_id, player_id, position, team_id, minutes, finishing_minutes, creation_minutes, "
            "progression_minutes, defence_minutes, retention_minutes, finishing_sum, creation_sum, progression_sum, defence_sum, retention_sum, "
            "keeper_minutes, goals_prevented, run_id) VALUES (2024, %s, 'centre_forward', %s, 90, 90, 90, 90, 90, 90, 1, 0, 0, 0, 0, 0, 0, %s)",
            (p1, t1, lr),
        )
        self.x(
            "INSERT INTO agg.player_level(season_id, player_id, position, team_id, universe, eligible, linked, minutes, level, own, blocks, starts, "
            "club, start_share, club_level, score, rank, position_rank, run_id, measured, league_level, dominance) "
            "VALUES (2024, %s, 'centre_forward', %s, 'men', true, true, 90, 5.0, 4.0, 4.0, 0.0, 1.0, 1.0, 0.5, 60.0, 1, 1, %s, true, 0.5, 0.0)",
            (p1, t1, lr),
        )
        d1 = self.x("SELECT agg.level_cells_digest(2024::smallint, %s)", (level.LEVEL_VERSION,)).fetchone()[0]
        self.x("UPDATE agg.player_level SET league_level = 0.25 WHERE season_id = 2024 AND player_id = %s", (p1,))
        d2 = self.x("SELECT agg.level_cells_digest(2024::smallint, %s)", (level.LEVEL_VERSION,)).fetchone()[0]
        self.assertNotEqual(d1, d2, "agg.level_cells_digest must invalidate when prior-season league_level changes")


if __name__ == "__main__":
    unittest.main()
