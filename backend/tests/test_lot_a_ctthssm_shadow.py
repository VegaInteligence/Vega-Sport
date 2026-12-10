"""Lot A (Model 2) tests: Opta Leak #6+ quarantine & CT-THSSM v3.1 + NeighborProp shadow engine.

Covers both offline mathematical/causality invariants and real PG 18 E2E verification
(migration 227, partition-pruned loaders, 0 temp spill EXPLAIN, xmin idempotence, and
shadow comparison against forecast-v4).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import tempfile
import time
import unittest

import numpy as np

from vega import ctthssm, xg


def _max_temp_written_blocks(plan: dict) -> int:
    cur = int(plan.get("Temp Written Blocks", 0) or 0)
    for child in plan.get("Plans") or ():
        cur = max(cur, _max_temp_written_blocks(child))
    return cur


class OptaLeakQuarantineTest(unittest.TestCase):
    def test_leak6_and_hindsight_qualifiers_quarantined(self):
        for qid in ("214", "113", "154", "146", "147", "230", "231", "102", "103", "82", "138"):
            self.assertNotIn(qid, xg.PRESHOT_QUALIFIER_MAP)
            self.assertIn(qid, xg.POSTSHOT_QUALIFIER_IDS)
        self.assertEqual(xg.LEAKED_PRESHOT_QUALIFIER_IDS, frozenset({"214", "113", "154"}))
        parsed = xg.extract_preshot_qualifiers(
            "214:1,113:1,154:1,146:92,147:48,230:97,231:50,15:,22:1,29:0,108:false"
        )
        self.assertEqual(parsed, {"header": True, "regular_play": True, "assisted": False, "volley": False})


class CTTHSSMUnitMathTest(unittest.TestCase):
    def test_rank1_schur_neighbor_prop_exact_parity(self):
        """Verify Proposition 4 rank-1 Schur write-back matches exact dense P_rg P_gg^{-1} dm_g to <1e-12."""
        st = ctthssm.SparseBlockOUState(mode="neighbor_prop", max_neighbors=36, max_prop_rest=None)
        keys_all = ["g:mu", "ca:1", "pa:10", "pa:11", "pa:99"]
        for k in keys_all:
            st.ensure_and_advance(k, 0, kappa=0.001, q_inf=0.30, init_mean=0.0)
        # Seed SPD off-diagonal covariance between active group {ca:1, pa:10, pa:11} and non-block neighbor pa:99
        st.cov["pa:10"]["pa:99"] = st.cov["pa:99"]["pa:10"] = -0.08
        st.cov["pa:11"]["pa:99"] = st.cov["pa:99"]["pa:11"] = 0.04
        st.cov["ca:1"]["pa:99"] = st.cov["pa:99"]["ca:1"] = -0.05
        st.cov["pa:10"]["pa:11"] = st.cov["pa:11"]["pa:10"] = -0.03

        active = ["g:mu", "ca:1", "pa:10", "pa:11"]
        grps = [-1, 0, 0, 0]
        vs = np.array([1.0, 1.0, 0.39, 0.39], dtype=np.float64)

        # Build exact dense oracle for the group {ca:1, pa:10, pa:11} + rest {pa:99}
        mu_b, P_b = st.extract_block(active)
        P_gg = P_b[1:, 1:].copy()
        P_rg = np.array([[st.cov["pa:99"]["ca:1"], st.cov["pa:99"]["pa:10"], st.cov["pa:99"]["pa:11"]]], dtype=np.float64)
        m_r0 = st.m["pa:99"]
        v_r0 = st.v["pa:99"]

        Pv = P_b @ vs
        s_var = float(vs @ Pv)
        lam = 1.2
        y_obs = 2.1
        den = lam * s_var + 0.32
        alpha = (y_obs - lam) / den
        beta = lam / den
        mu_new = mu_b + Pv * alpha
        P_new = P_b - np.outer(Pv, Pv) * beta

        # Exact dense Schur reference
        dm_g = (mu_new - mu_b)[1:]
        dP_gg = (P_b - P_new)[1:, 1:]
        W = P_rg @ np.linalg.inv(P_gg)
        m_r_oracle = float(m_r0 + (W @ dm_g)[0])
        v_r_oracle = float(v_r0 - (W @ dP_gg @ W.T)[0, 0])
        P_rg_oracle = (W @ P_new[1:, 1:])[0]

        st.write_back_rank1(
            active, vs, mu_new, P_new, Pv, alpha, beta, grps, 0,
            lambda _: 0.001, lambda _: 0.30,
        )
        self.assertAlmostEqual(st.m["pa:99"], m_r_oracle, places=12)
        self.assertAlmostEqual(st.v["pa:99"], v_r_oracle, places=12)
        for idx, kg in enumerate(("ca:1", "pa:10", "pa:11")):
            self.assertAlmostEqual(st.cov["pa:99"].get(kg, 0.0), float(P_rg_oracle[idx]), places=12)

    def test_j2_open_injury_zero_end_date_causality_invariance(self):
        """Prefix-mutation invariant: mutating end_date must NEVER change J-2 open-injury output."""
        inj_a = [("2026-03-01", "2026-03-20", "hamstring injury")]
        inj_b = [("2026-03-01", None, "hamstring injury")]
        inj_c = [("2026-03-01", "2026-03-05", "hamstring injury")]
        r_a = ctthssm.get_causal_j2_open_injury(inj_a, "2026-03-10", last_squad_iso="2026-02-28")
        r_b = ctthssm.get_causal_j2_open_injury(inj_b, "2026-03-10", last_squad_iso="2026-02-28")
        r_c = ctthssm.get_causal_j2_open_injury(inj_c, "2026-03-10", last_squad_iso="2026-02-28")
        self.assertEqual(r_a, r_b)
        self.assertEqual(r_a, r_c)
        self.assertTrue(r_a["is_open"])
        self.assertEqual(r_a["reason_group"], "muscle_joint")

        # Self-healing closure when player reappears in a matchday squad strictly after onset
        r_closed = ctthssm.get_causal_j2_open_injury(inj_a, "2026-03-10", last_squad_iso="2026-03-06")
        self.assertFalse(r_closed["is_open"])
        self.assertEqual(r_closed["reason_group"], "closed_by_squad")

        # Expiration past severity cap (illness cap = 30 days)
        r_exp = ctthssm.get_causal_j2_open_injury([("2026-01-01", None, "flu")], "2026-03-10", last_squad_iso=None)
        self.assertFalse(r_exp["is_open"])
        self.assertEqual(r_exp["reason_group"], "expired_cap")

    def test_t60_injury_history_union_merge_and_strict_cutoff(self):
        injs = [
            ("2026-01-01", "2026-01-20", "hamstring"),  # 20 days
            ("2026-01-15", "2026-01-30", "hamstring"),  # overlaps -> union is Jan 1..30 = 30 days
            ("2026-02-10", "2026-02-18", "knock"),      # end_date = t - 1d -> MUST BE EXCLUDED!
        ]
        hist = ctthssm.get_causal_t60_injury_history(injs, "2026-02-19")
        self.assertAlmostEqual(hist["days_missed_365d"], 30.0)
        self.assertAlmostEqual(hist["days_since_last_end"], 20.0)
        self.assertEqual(hist["recent_return_rust"], 1.0)

    def test_stints_probable_mixture_and_fast_counterfactual_swap(self):
        # Build synthetic 10-match history where player "101" dominates attack & "199" is weak
        h_starters_strong = [str(100 + i) for i in range(11)]
        a_starters = [str(200 + i) for i in range(11)]
        matches = []
        base_d = date(2025, 8, 10)
        for idx in range(10):
            md = (base_d + timedelta(days=idx * 7)).isoformat()
            events = [
                {"event_type": "substitution", "team_id": 1, "minute": 70, "minute_added": 0, "period": "second_half", "player_id": 101, "related_player_id": 199},
            ]
            shots = [
                {"team_id": 1, "minute": 25, "minute_added": 0, "period": "first_half", "xg": 1.6, "is_own_goal": False},
                {"team_id": 1, "minute": 55, "minute_added": 0, "period": "second_half", "xg": 1.1, "is_own_goal": False},
                {"team_id": 2, "minute": 80, "minute_added": 0, "period": "second_half", "xg": 0.9, "is_own_goal": False},
            ]
            stints = ctthssm.build_match_stints(1, 2, h_starters_strong, a_starters, events, shots)
            self.assertEqual(len(stints), 2)
            self.assertIn("101", stints[0]["h_players"])
            self.assertIn("199", stints[1]["h_players"])
            matches.append({
                "match_id": idx + 1,
                "competition": "1",
                "match_date": md,
                "home_team_id": 1,
                "away_team_id": 2,
                "home_goals": 3,
                "away_goals": 1,
                "h_starters": h_starters_strong,
                "a_starters": a_starters,
                "h_subs": ["199"],
                "a_subs": [],
                "stints": stints,
            })

        engine = ctthssm.CTTHSSMEngine()
        fit = engine.fit_chronological(matches)
        h_before = fit["state_hash"]

        # Predict match (read-only invariant)
        pred = engine.predict_match(1, 2, "1", "2025-11-01", home_xi=h_starters_strong, away_xi=a_starters)
        self.assertAlmostEqual(pred["home_win"] + pred["draw"] + pred["away_win"], 1.0, places=6)
        self.assertGreater(pred["home_win"], pred["away_win"])
        self.assertGreater(pred["epistemic_sd_home"], 0.0)
        self.assertEqual(engine.state_hash(), h_before, "predict_match must be strictly read-only")

        # Counterfactual swap: replacing strong 101 with weak 199 must decrease home xPts and run in <50ms
        t0 = time.perf_counter()
        cf = engine.simulate_counterfactual_swap(
            1, 2, "1", "2025-11-01", h_starters_strong, a_starters,
            side="home", out_player_id="101", in_player_id="199",
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self.assertLess(cf["delta_xpts"], 0.0)
        self.assertLess(cf["delta_xg_for"], 0.0)
        self.assertLess(elapsed_ms, 50.0)
        self.assertEqual(engine.state_hash(), h_before)

        # J-2 K=16 Gumbel-top-k probable-XI mixture determinism
        h_cands = [{"player_id": p, "is_gk": (i == 0), "start_prob": 0.90 if i < 11 else 0.35} for i, p in enumerate(h_starters_strong + ["199", "198"])]
        a_cands = [{"player_id": p, "is_gk": (i == 0), "start_prob": 0.85} for i, p in enumerate(a_starters)]
        m1 = engine.predict_j2_probable_mixture(1, 2, "1", "2025-11-01", h_cands, a_cands, "seed:42", k_samples=16)
        m2 = engine.predict_j2_probable_mixture(1, 2, "1", "2025-11-01", h_cands, a_cands, "seed:42", k_samples=16)
        self.assertAlmostEqual(m1["home_win"], m2["home_win"], places=12)
        self.assertAlmostEqual(m1["home_win"] + m1["draw"] + m1["away_win"], 1.0, places=6)

    def test_load_config_from_json(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "cfg.json"
            p.write_text(json.dumps({
                "core": {"rho_dc": -0.062, "player_weight": 0.80},
                "tm_offsets": {"arm_name": "A5_TM_Calibrated", "use_frozen_mv_offset": True, "beta_mv_att": 0.045},
            }), encoding="utf-8")
            core_cfg, tm_cfg = ctthssm.load_config_from_json(p)
            self.assertAlmostEqual(core_cfg.rho_dc, -0.062)
            self.assertAlmostEqual(core_cfg.player_weight, 0.80)
            self.assertEqual(tm_cfg.arm_name, "A5_TM_Calibrated")
            self.assertTrue(tm_cfg.use_frozen_mv_offset)
            self.assertAlmostEqual(tm_cfg.beta_mv_att, 0.045)

    def test_codex_regressions_half_clock_missing_xg_squad_mv_neutral_and_sub_tracking(self):
        # 1. First-half stoppage sub (45+6) must strictly precede second-half shot (46)
        h_st = [str(10 + i) for i in range(11)]
        a_st = [str(30 + i) for i in range(11)]
        stints = ctthssm.build_match_stints(
            1, 2, h_st, a_st,
            events=[{"event_type": "substitution", "team_id": 1, "minute": 45, "minute_added": 6, "period": "first_half", "player_id": 10, "related_player_id": 99}],
            shots=[{"team_id": 1, "minute": 46, "minute_added": 0, "period": "second_half", "xg": 0.75, "is_own_goal": False}],
        )
        self.assertEqual(len(stints), 2)
        self.assertIn("10", stints[0]["h_players"])
        self.assertAlmostEqual(stints[0]["yh_xg"], 0.0, places=6)
        self.assertIn("99", stints[1]["h_players"])
        self.assertAlmostEqual(stints[1]["yh_xg"], 0.75, places=6)

        # 2. Missing shot coverage falls back to regulation goals (not fabricated 0.0) and skips conversion update
        stints_no_xg = ctthssm.build_match_stints(
            1, 2, h_st, a_st,
            events=[], shots=[], has_xg_coverage=False, fallback_home_goals=2, fallback_away_goals=1,
        )
        self.assertAlmostEqual(sum(s["yh_xg"] for s in stints_no_xg), 2.0, places=6)
        self.assertAlmostEqual(sum(s["ya_xg"] for s in stints_no_xg), 1.0, places=6)

        tm_cfg = ctthssm.TMOffsetConfig(
            arm_name="A_SquadMV", use_squad_mv_offset=True, beta_squad_mv_att=0.25, beta_squad_mv_def=0.15,
        )
        eng = ctthssm.CTTHSSMEngine(tm_config=tm_cfg)
        # Seed squad MV EMA counts for clubs 1 (rich) and 2 (poor)
        eng.comp_logmv_sum["1"] = 60.0
        eng.comp_logmv_cnt["1"] = 40
        eng.club_logmv_ema["1"] = 3.0
        eng.club_logmv_cnt["1"] = 20
        eng.club_logmv_ema["2"] = 0.5
        eng.club_logmv_cnt["2"] = 20

        # Fit 1 match without xG coverage (st_cv must stay untouched!) + 1 match with sub "99"
        eng.fit_chronological([
            {"match_id": 1, "competition": "1", "match_date": "2025-09-01", "home_team_id": 1, "away_team_id": 2,
             "home_goals": 2, "away_goals": 1, "is_neutral": True, "has_xg_coverage": False,
             "h_starters": h_st, "a_starters": a_st, "h_subs": ["99"], "a_subs": [], "stints": stints_no_xg},
            {"match_id": 2, "competition": "1", "match_date": "2025-09-08", "home_team_id": 1, "away_team_id": 2,
             "home_goals": 1, "away_goals": 0, "is_neutral": True, "has_xg_coverage": True,
             "h_starters": h_st, "a_starters": a_st, "h_subs": ["99"], "a_subs": [], "stints": stints},
        ])
        # Sub-only player "99" entered pitch in stint 2 -> must have p_appearances >= 1
        self.assertGreaterEqual(eng.p_appearances["99"], 1)

        # 3. Squad-MV offset must be applied during predict_match (even on team_prior!)
        pred_squad = eng.predict_match(1, 2, "1", "2025-09-15", is_neutral=True, xi_source="team_prior")
        eng_no_sq = ctthssm.CTTHSSMEngine()
        eng_no_sq.st_cr = eng.st_cr
        eng_no_sq.st_cv = eng.st_cv
        pred_plain = eng_no_sq.predict_match(1, 2, "1", "2025-09-15", is_neutral=True, xi_source="team_prior")
        self.assertGreater(pred_squad["home_xg"], pred_plain["home_xg"])
        self.assertLess(pred_squad["away_xg"], pred_plain["away_xg"])

        # 4. Neutral venue removes home advantage symmetrically
        p_home = eng_no_sq.predict_match(1, 1, "1", "2025-09-15", is_neutral=False, xi_source="team_prior")
        p_neut = eng_no_sq.predict_match(1, 1, "1", "2025-09-15", is_neutral=True, xi_source="team_prior")
        self.assertGreater(p_home["home_win"], p_home["away_win"])
        self.assertAlmostEqual(p_neut["home_win"], p_neut["away_win"], places=6)

    def test_tier1_peer_review_regressions(self):
        # 1. Missing away starters must keep n_a=11 (never red_diff=+10!) and second_yellow reduces n_h to 10 once
        h_st = [str(10 + i) for i in range(11)]
        stints = ctthssm.build_match_stints(
            1, 2, h_st, [],
            events=[
                {"event_type": "second_yellow", "team_id": 1, "minute": 40, "minute_added": 0, "period": "first_half", "player_id": 10},
                {"event_type": "red_card", "team_id": 1, "minute": 40, "minute_added": 0, "period": "first_half", "player_id": 10},
            ],
            shots=[{"team_id": 1, "minute": 60, "minute_added": 0, "period": "second_half", "xg": 0.4, "is_own_goal": False}],
        )
        self.assertEqual(len(stints), 2)
        self.assertEqual(stints[0]["n_h"], 11)
        self.assertEqual(stints[0]["n_a"], 11)
        self.assertEqual(stints[1]["n_h"], 10)
        self.assertEqual(stints[1]["n_a"], 11)
        self.assertEqual(stints[0]["a_players"], [])

        # 2. team_prior uses last known XI instead of zeroing player latents
        a_st = [str(30 + i) for i in range(11)]
        eng = ctthssm.CTTHSSMEngine()
        eng.fit_chronological([
            {"match_id": 1, "competition": "1", "match_date": "2025-09-01", "home_team_id": 1, "away_team_id": 2,
             "home_goals": 3, "away_goals": 0, "h_starters": h_st, "a_starters": a_st, "h_subs": [], "a_subs": [],
             "stints": ctthssm.build_match_stints(1, 2, h_st, a_st, [], [{"team_id": 1, "minute": 20, "minute_added": 0, "period": "first_half", "xg": 2.4, "is_own_goal": False}])},
        ])
        self.assertEqual(eng.team_last_xi["1"], h_st)
        p_prior = eng.predict_match(1, 2, "1", "2025-09-08", xi_source="team_prior")
        p_exact = eng.predict_match(1, 2, "1", "2025-09-08", home_xi=h_st, away_xi=a_st, xi_source="confirmed")
        self.assertAlmostEqual(p_prior["home_xg"], p_exact["home_xg"], places=8)
        self.assertEqual(p_prior["xi_source"], "team_prior")

        # 3. Counterfactual swap rejects duplicating an already-active player
        with self.assertRaises(ValueError):
            eng.simulate_counterfactual_swap(
                1, 2, "1", "2025-09-08", h_st, a_st,
                side="home", out_player_id=h_st[0], in_player_id=h_st[1],
            )

        # 4. J-2 probable mixture falls back cleanly when <11 candidates or missing GK
        bad_cands = [{"player_id": p, "is_gk": False, "start_prob": 0.9} for p in h_st]
        fb = eng.predict_j2_probable_mixture(1, 2, "1", "2025-09-08", bad_cands, bad_cands, "seed:fb")
        self.assertEqual(fb["xi_source"], "team_prior")

        # 5. load_config_from_json accepts research off_cfg / frozen_v3_cfg keys and _resolve_dsn validates
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "v31.json"
            p.write_text(json.dumps({
                "frozen_v3_cfg": {"rho_dc": -0.055},
                "off_cfg": {"arm_name": "A3_SquadMeanMV", "beta_mv_att": 0.06682, "beta_squad_mv_att": 0.04626},
            }), encoding="utf-8")
            c_cfg, t_cfg = ctthssm.load_config_from_json(p)
            self.assertAlmostEqual(c_cfg.rho_dc, -0.055)
            self.assertEqual(t_cfg.arm_name, "A3_SquadMeanMV")
            self.assertAlmostEqual(t_cfg.beta_squad_mv_att, 0.04626)
        self.assertEqual(ctthssm._resolve_dsn("postgresql://unit-test"), "postgresql://unit-test")


DSN = os.environ.get("VEGA_V2_AGG_TEST_DSN") or os.environ.get("VEGA_V2_TEST_DSN")


@unittest.skipUnless(DSN, "Set VEGA_V2_AGG_TEST_DSN or VEGA_V2_TEST_DSN to run Lot A PG 18 E2E tests")
class CTTHSSMPgE2ETest(unittest.TestCase):
    def setUp(self):
        from template_base import fresh

        self.db = fresh(DSN)
        self.x = self.db.execute

    def tearDown(self):
        try:
            self.db.execute("DROP SCHEMA IF EXISTS api, ops, agg, core CASCADE")
        finally:
            self.db.close()

    def test_migration_227_refresh_shadow_explain_xmin_and_compare(self):
        from vega.store import Store

        Store(self.db).season("2024/2025")
        self.x("INSERT INTO core.countries(code, name_fr) VALUES ('ENG', 'Angleterre') ON CONFLICT DO NOTHING")
        comp = self.x("INSERT INTO core.competitions(name, country_code, kind) VALUES ('Premier League', 'ENG', 'league') RETURNING id").fetchone()[0]
        cs = self.x("INSERT INTO core.competition_seasons(competition_id, season_id) VALUES (%s, 2024) RETURNING id", (comp,)).fetchone()[0]
        t1 = self.x("INSERT INTO core.teams(name, country_code) VALUES ('Arsenal', 'ENG') RETURNING id").fetchone()[0]
        t2 = self.x("INSERT INTO core.teams(name, country_code) VALUES ('Chelsea', 'ENG') RETURNING id").fetchone()[0]

        h_pids = [
            self.x("INSERT INTO core.players(name, position_id, birth_date) VALUES (%s, %s, '1999-05-01') RETURNING id", (f"H{i}", 11 if i == 0 else 2)).fetchone()[0]
            for i in range(12)
        ]
        a_pids = [
            self.x("INSERT INTO core.players(name, position_id, birth_date) VALUES (%s, %s, '2000-03-10') RETURNING id", (f"A{i}", 11 if i == 0 else 2)).fetchone()[0]
            for i in range(11)
        ]
        self.x(
            "INSERT INTO core.player_market_values(player_id, valued_at, value_eur, source, as_of) VALUES (%s, '2024-07-01', 50000000, 'transfermarkt', '2024-07-01')",
            (h_pids[1],),
        )
        self.x(
            "INSERT INTO core.player_injuries(player_id, kind, label, start_date, end_date, source, as_of) VALUES (%s, 'injury', 'hamstring', '2024-06-01', '2024-06-20', 'transfermarkt', '2024-07-01')",
            (h_pids[1],),
        )

        # Seed finished match with lineups, sub, and shots
        m_fin = self.x(
            "INSERT INTO core.matches(competition_season_id, season_id, match_date, kickoff_at, status, home_team_id, away_team_id, home_score, away_score, source) "
            "VALUES (%s, 2024, '2024-09-10', '2024-09-10T18:00:00Z', 'finished', %s, %s, 2, 0, 'pitchapi') RETURNING id",
            (cs, t1, t2),
        ).fetchone()[0]
        for idx, pid in enumerate(h_pids):
            self.x(
                "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, position_id) VALUES (2024, %s, %s, %s, %s, %s)",
                (m_fin, t1, pid, idx < 11, 11 if idx == 0 else 2),
            )
        for idx, pid in enumerate(a_pids):
            self.x(
                "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, position_id) VALUES (2024, %s, %s, %s, true, %s)",
                (m_fin, t2, pid, 11 if idx == 0 else 2),
            )
        self.x(
            "INSERT INTO core.match_events(season_id, match_id, team_id, seq, event_type, minute, period, player_id, related_player_id) "
            "VALUES (2024, %s, %s, 1, 'substitution', 72, 'second_half', %s, %s)",
            (m_fin, t1, h_pids[10], h_pids[11]),
        )
        self.x(
            "INSERT INTO core.shots(season_id, match_id, team_id, shot_no, period, minute, player_id, x, y, xg, outcome) "
            "VALUES (2024, %s, %s, 1, 'first_half', 20, %s, 95.0, 34.0, 0.65, 'goal'), "
            "       (2024, %s, %s, 2, 'second_half', 60, %s, 92.0, 31.0, 0.45, 'goal')",
            (m_fin, t1, h_pids[1], m_fin, t1, h_pids[2]),
        )

        # Seed upcoming match (with confirmed XI) inside 14-day horizon
        now_t = datetime(2024, 9, 15, 12, 0, tzinfo=timezone.utc)
        m_up = self.x(
            "INSERT INTO core.matches(competition_season_id, season_id, match_date, kickoff_at, status, home_team_id, away_team_id, source) "
            "VALUES (%s, 2024, '2024-09-20', '2024-09-20T18:00:00Z', 'not_started', %s, %s, 'pitchapi') RETURNING id",
            (cs, t1, t2),
        ).fetchone()[0]
        self.x(
            "INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2024, %s, %s, 'home', true), (2024, %s, %s, 'away', true)",
            (m_up, t1, m_up, t2),
        )
        for idx, pid in enumerate(h_pids[:11]):
            self.x(
                "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, position_id) VALUES (2024, %s, %s, %s, true, %s)",
                (m_up, t1, pid, 11 if idx == 0 else 2),
            )
        for idx, pid in enumerate(a_pids[:11]):
            self.x(
                "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, position_id) VALUES (2024, %s, %s, %s, true, %s)",
                (m_up, t2, pid, 11 if idx == 0 else 2),
            )

        # Check 0 Temp Written Blocks on partition-pruned loaders
        for sql_q, params in (
            ("SELECT lp.match_id, lp.player_id FROM core.lineup_players lp WHERE lp.season_id = ANY(%s::smallint[]) AND lp.match_id = ANY(%s::integer[])", ([2024], [m_fin])),
            ("SELECT s.match_id, s.xg FROM core.shots s WHERE s.season_id = ANY(%s::smallint[]) AND s.match_id = ANY(%s::integer[])", ([2024], [m_fin])),
        ):
            plan = self.x(f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {sql_q}", params).fetchone()[0][0]["Plan"]
            self.assertEqual(_max_temp_written_blocks(plan), 0)

        # First shadow refresh (A3_SquadMeanMV default) + parallel MV-free A0 coexistence
        res1 = ctthssm.refresh_shadow(self.db, [2024], tm_config=ctthssm.A3_SQUAD_MEAN_MV_CONFIG, now=now_t)
        res_a0 = ctthssm.refresh_shadow(self.db, [2024], tm_config=ctthssm.A0_PURE_OPTA_CONFIG, now=now_t)
        self.assertFalse(res1["reused_run"])
        self.assertFalse(res_a0["reused_run"])
        self.assertNotEqual(res1["run_id"], res_a0["run_id"])
        self.assertEqual(res1["matches_processed"], 1)
        self.assertEqual(res1["forecasts_written"], 1)
        self.assertEqual(
            self.x("SELECT count(*) FROM agg.ctthssm_runs WHERE status = 'published'").fetchone()[0],
            2,
        )
        # Strict shadow guarantee: agg.match_forecasts stays untouched!
        self.assertEqual(self.x("SELECT count(*) FROM agg.match_forecasts").fetchone()[0], 0)
        self.assertEqual(
            self.x(
                "SELECT xi_source FROM agg.match_forecast_v5 WHERE season_id = 2024 AND match_id = %s AND arm_name = %s",
                (m_up, ctthssm.A3_ARM_NAME),
            ).fetchone()[0],
            "confirmed",
        )

        xmin_f1 = self.x(
            "SELECT xmin::text FROM agg.match_forecast_v5 WHERE season_id = 2024 AND match_id = %s AND arm_name = %s",
            (m_up, ctthssm.A3_ARM_NAME),
        ).fetchone()[0]
        xmin_l1 = self.x(
            "SELECT xmin::text FROM agg.match_forecast_v5_log WHERE season_id = 2024 AND match_id = %s AND arm_name = %s",
            (m_up, ctthssm.A3_ARM_NAME),
        ).fetchone()[0]

        # Second identical shadow refresh must reuse run and leave xmin untouched (zero MVCC churn!)
        res2 = ctthssm.refresh_shadow(self.db, [2024], tm_config=ctthssm.A3_SQUAD_MEAN_MV_CONFIG, now=now_t + timedelta(minutes=10))
        self.assertTrue(res2["reused_run"])
        self.assertEqual(res2["run_id"], res1["run_id"])
        xmin_f2 = self.x(
            "SELECT xmin::text FROM agg.match_forecast_v5 WHERE season_id = 2024 AND match_id = %s AND arm_name = %s",
            (m_up, ctthssm.A3_ARM_NAME),
        ).fetchone()[0]
        xmin_l2 = self.x(
            "SELECT xmin::text FROM agg.match_forecast_v5_log WHERE season_id = 2024 AND match_id = %s AND arm_name = %s",
            (m_up, ctthssm.A3_ARM_NAME),
        ).fetchone()[0]
        self.assertEqual(xmin_f1, xmin_f2)
        self.assertEqual(xmin_l1, xmin_l2)

        # ON DELETE RESTRICT protects historical match_forecast_v5_log from accidental run deletion
        with self.assertRaises(Exception):
            with self.db.transaction():
                self.x("DELETE FROM agg.ctthssm_runs WHERE id = %s", (res1["run_id"],))

        # Finish m_up and seed forecast-v4 log to verify shadow comparison report + stale v5 cleanup
        self.x("UPDATE core.matches SET status = 'finished', home_score = 2, away_score = 1 WHERE id = %s", (m_up,))
        self.x(
            "INSERT INTO agg.match_forecast_log(match_id, season_id, home_win, draw, away_win, home_goals, away_goals, rho, home_elo, away_elo, home_form, away_form, model_version, kickoff_at, first_computed_at, computed_at) "
            "VALUES (%s, 2024, 0.45, 0.28, 0.27, 1.4, 1.1, -0.05, 1800, 1780, 0, 0, 'forecast-v4', '2024-09-20T18:00:00Z', '2024-09-15T12:00:00Z', '2024-09-15T12:00:00Z')",
            (m_up,),
        )
        cmp_rep = ctthssm.compare_shadow_vs_v4(self.db, arm_name=ctthssm.A3_ARM_NAME)
        self.assertEqual(cmp_rep["matched_finished"], 1)
        self.assertIsNotNone(cmp_rep["delta_ll"])
        self.assertIn("confirmed", cmp_rep["by_xi_source"])
        self.assertEqual(len(cmp_rep["biggest_disagreements"]), 1)

        # Next refresh after m_up finishes prunes stale agg.match_forecast_v5 while preserving match_forecast_v5_log
        res3 = ctthssm.refresh_shadow(self.db, [2024], tm_config=ctthssm.A3_SQUAD_MEAN_MV_CONFIG, now=datetime(2024, 9, 22, 12, 0, tzinfo=timezone.utc))
        self.assertEqual(res3["matches_processed"], 2)
        self.assertEqual(
            self.x("SELECT count(*) FROM agg.match_forecast_v5 WHERE arm_name = %s", (ctthssm.A3_ARM_NAME,)).fetchone()[0],
            0,
        )
        self.assertEqual(
            self.x("SELECT count(*) FROM agg.match_forecast_v5_log WHERE arm_name = %s", (ctthssm.A3_ARM_NAME,)).fetchone()[0],
            1,
        )


if __name__ == "__main__":
    unittest.main()
