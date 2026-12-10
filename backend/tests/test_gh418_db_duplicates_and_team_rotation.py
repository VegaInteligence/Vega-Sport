"""Contract & PostgreSQL 18.3 E2E tests for GH #418 / VI-218 (PN-109 & PN-110).

Covers:
  - PN-109: Cross-provider duplicate match collision detection (reconcile_matches + Store.save_matches)
    and explicit allowlisted `--mode repair-match-pairs` (fail-closed validation, 1-to-1 pairs, round_id guard,
    HT & alias preservation, core.match_redirects, retained forecast guard + non-destructive pre-lock copy under
    --allow-loser-forecasts, --allow-same-provider without source='opta' fabrication, review closure,
    vega_collect + vega_calc role separation, collect-only AGG_NOT_INSPECTED dry-run).
  - PN-110: Same-provider mid-season team-key split detection (Store.save_matches SAME_PROVIDER_TEAM_SPLIT,
    incremental 2nd-fixture detection + zero false positives on unrelated cross-conference clubs) and reviewed
    `--mode rotate-team-key` (Serie B Italia LR Vicenza 813 / Vicenza 13539 pattern: ignore pre-match h2h &
    forecast lineups on unplayed ghosts, all-score-phase ghost check, single-tx atomic Beat 1 + Beat 2,
    Store-aligned lock order, dated entity_names + as_of standings_official preservation, review closure,
    Beat-3 retained grade team_id rekeying preserving first_z + rebuildable agg.* purge + residual audit,
    vega_collect/vega_calc role separation, zero-write --dry-run).
"""

from contextlib import redirect_stderr, redirect_stdout
from datetime import date, datetime, timezone
import io
import os
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

try:
    import psycopg
except ImportError:
    psycopg = None

from template_base import fresh, is_disposable_local_dsn  # noqa: E402

DSN = os.environ.get("VEGA_V2_PANNADATA_E2E_DSN") or os.environ.get("VEGA_V2_PANNA_TEST_DSN")


class GH418ContractUnitTest(unittest.TestCase):
    """Pure contract & helper unit tests (run locally with zero PG required)."""

    def test_pn109_parse_match_pairs_validation(self):
        from vega.panna.identity_cli import parse_match_pair_specs

        self.assertEqual(
            parse_match_pair_specs(["806003:804730", "804754:38846"]),
            [(806003, 804730), (804754, 38846)],
        )
        # Empty, malformed, self, duplicate dup_mid, duplicate canon_mid, and chained/cyclic pairs MUST fail closed!
        for bad in (
            [],
            ["806003"],
            ["abc:123"],
            ["0:123"],
            ["-5:123"],
            ["804730:804730"],
            ["806003:804730", "806003:804733"],
            ["806003:804730", "806004:804730"],
            ["806003:804730", "804730:999999"],
        ):
            with self.assertRaises(ValueError, msg=f"Must reject {bad!r}"):
                parse_match_pair_specs(bad)

    def test_pn110_choose_rotation_overlap_keeper_rules(self):
        from vega.panna.identity_cli import choose_rotation_overlap_keeper

        # Case 1: dup is finished, canon is postponed scoreless ghost -> dup wins!
        c_ghost = (100, 2026, 50, date(2026, 11, 22), 813, 900, None, None, "postponed", 10, None, None, None, None, None, None, None, None, None, None, None, "pitchapi")
        d_fin = (200, 2026, 50, date(2026, 11, 22), 13539, 900, 2, 1, "finished", 10, datetime(2026, 11, 22, 17, 0, tzinfo=timezone.utc), 1, 0, None, None, None, None, None, None, None, datetime(2026, 11, 22, 14, 0, tzinfo=timezone.utc), "pitchapi")
        loser, keeper, rule = choose_rotation_overlap_keeper(c_ghost, d_fin, played_fact_mids={200}, promote_dup_key=True)
        self.assertEqual((loser[0], keeper[0], rule), (100, 200, "team_rotation_ghost"))

        # Case 2: canon is finished, dup is unplayed ghost -> canon wins!
        c_fin = (101, 2026, 50, date(2026, 10, 5), 813, 901, 1, 0, "finished", 5, datetime(2026, 10, 5, 17, 0, tzinfo=timezone.utc), 1, 0, None, None, None, None, None, None, None, datetime(2026, 10, 5, 14, 0, tzinfo=timezone.utc), "pitchapi")
        d_ghost = (201, 2026, 50, date(2026, 10, 5), 13539, 901, None, None, "not_started", 5, None, None, None, None, None, None, None, None, None, None, None, "pitchapi")
        loser2, keeper2, rule2 = choose_rotation_overlap_keeper(c_fin, d_ghost, played_fact_mids={101}, promote_dup_key=True)
        self.assertEqual((loser2[0], keeper2[0], rule2), (201, 101, "team_rotation_ghost"))

        # Case 3: both unplayed scoreless -> promoted dup key wins when promote_dup_key=True, canon wins when False!
        c_unp = (102, 2026, 50, date(2027, 1, 16), 813, 902, None, None, "not_started", 20, None, None, None, None, None, None, None, None, None, None, None, "pitchapi")
        d_unp = (202, 2026, 50, date(2027, 1, 17), 13539, 902, None, None, "not_started", 20, None, None, None, None, None, None, None, None, None, None, None, "pitchapi")
        l3, k3, r3 = choose_rotation_overlap_keeper(c_unp, d_unp, played_fact_mids=set(), promote_dup_key=True)
        self.assertEqual((l3[0], k3[0], r3), (102, 202, "team_rotation_ghost"))
        l3b, k3b, r3b = choose_rotation_overlap_keeper(c_unp, d_unp, played_fact_mids=set(), promote_dup_key=False)
        self.assertEqual((l3b[0], k3b[0], r3b), (202, 102, "team_rotation_ghost"))

        # Case 4: both played with conflicting scores -> MUST fail closed!
        c_bad = (103, 2026, 50, date(2026, 11, 22), 813, 903, 1, 0, "finished", 10, datetime(2026, 11, 22, 17, 0, tzinfo=timezone.utc), None, None, None, None, None, None, None, None, None, datetime(2026, 11, 22, 14, 0, tzinfo=timezone.utc), "pitchapi")
        d_bad = (203, 2026, 50, date(2026, 11, 22), 13539, 903, 2, 1, "finished", 10, datetime(2026, 11, 22, 17, 0, tzinfo=timezone.utc), None, None, None, None, None, None, None, None, None, datetime(2026, 11, 22, 14, 0, tzinfo=timezone.utc), "pitchapi")
        with self.assertRaises(ValueError):
            choose_rotation_overlap_keeper(c_bad, d_bad, played_fact_mids={103, 203}, promote_dup_key=True)

        # Case 5: both played with matching same-day scores & kickoff within 2h -> pitch_same_day_result!
        d_same = (204, 2026, 50, date(2026, 11, 22), 13539, 903, 1, 0, "finished", 10, datetime(2026, 11, 22, 17, 0, tzinfo=timezone.utc), None, None, None, None, None, None, None, None, None, datetime(2026, 11, 22, 14, 30, tzinfo=timezone.utc), "pitchapi")
        l5, k5, r5 = choose_rotation_overlap_keeper(c_bad, d_same, played_fact_mids={103, 204}, promote_dup_key=True)
        self.assertEqual((l5[0], k5[0], r5), (103, 204, "pitch_same_day_result"))

        # Case 6: both finished same day & score, but kickoff > 2h apart -> MUST fail closed (matches Step B)!
        d_ko_far = (205, 2026, 50, date(2026, 11, 22), 13539, 903, 1, 0, "finished", 10, datetime(2026, 11, 22, 20, 0, tzinfo=timezone.utc), None, None, None, None, None, None, None, None, None, datetime(2026, 11, 22, 17, 30, tzinfo=timezone.utc), "pitchapi")
        with self.assertRaises(ValueError):
            choose_rotation_overlap_keeper(c_bad, d_ko_far, played_fact_mids={103, 205}, promote_dup_key=True)

        # Case 7: postponed row carrying HT 2-0 (no FT score) MUST NOT be classified as a scoreless ghost!
        c_ht_only = (106, 2026, 50, date(2026, 11, 22), 813, 900, None, None, "postponed", 10, None, 2, 0, None, None, None, None, None, None, None, None, "pitchapi")
        with self.assertRaises(ValueError):
            choose_rotation_overlap_keeper(c_ht_only, d_fin, played_fact_mids={200}, promote_dup_key=True)

    def test_module_level_fk_conflict_helper_and_store_tx_cache_contract(self):
        from vega.panna.identity_cli import _preflight_match_merge_pairs
        from vega.panna.reconcile import _find_fk_table_conflict, _load_core_match_table_cols

        # Must import cleanly at module scope & handle empty pair list without touching DB (Astra/Fable P0 #1).
        self.assertTrue(callable(_find_fk_table_conflict))
        self.assertTrue(callable(_load_core_match_table_cols))
        self.assertEqual(_preflight_match_merge_pairs(None, None, []), [])

        # Store hooks must NEVER touch nonexistent _tx_cache()['meta'] or candidate_ids (Astra/Fable P0 #2 & #3).
        store_src = (ROOT / "vega/store.py").read_text(encoding="utf-8")
        self.assertNotIn('_cache_get("meta"', store_src)
        self.assertNotIn('_cache_set("meta"', store_src)
        self.assertNotIn("candidate_ids", store_src)
        self.assertIn("candidate_entity_ids", store_src)
        self.assertIn("self._has_identity_review", store_src)

    def test_cli_exposes_repair_match_pairs_and_rotate_team_key_modes(self):
        from vega.panna import __main__ as panna_main  # noqa: F401
        from vega.panna.identity_cli import repair_match_pairs, rotate_team_key

        self.assertTrue(callable(repair_match_pairs))
        self.assertTrue(callable(rotate_team_key))
        src = (ROOT / "vega/panna/__main__.py").read_text(encoding="utf-8")
        self.assertIn("repair-match-pairs", src)
        self.assertIn("rotate-team-key", src)
        self.assertIn("--pair", src)
        self.assertIn("--allow-loser-forecasts", src)


@unittest.skipUnless(psycopg and DSN and is_disposable_local_dsn(DSN), "disposable local PG 18.3 DSN required")
class GH418PostgresE2ETest(unittest.TestCase):
    """Full PostgreSQL 18.3 E2E tests for PN-109 & PN-110 including vega_collect/vega_calc role separation."""

    def setUp(self):
        self.db = fresh(DSN)
        self.db.autocommit = True

    def tearDown(self):
        if self.db is not None and not self.db.closed:
            self.db.close()

    def _run_cli(self, argv):
        from vega.panna.__main__ import main

        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = main(["--database-url", DSN, *argv])
        return rc, out.getvalue(), err.getvalue()

    def _seed_edition(self, comp_name, country, season_id=2026):
        self.db.execute(
            "INSERT INTO core.countries(code) VALUES (%s) ON CONFLICT DO NOTHING",
            (country,),
        )
        self.db.execute(
            "INSERT INTO core.seasons(id, label) VALUES (%s, %s) ON CONFLICT DO NOTHING",
            (season_id, f"{season_id}/{season_id + 1}"),
        )
        self.db.execute("SELECT core.ensure_season_partitions(%s)", (season_id,))
        cid = self.db.execute(
            "INSERT INTO core.competitions(name, country_code, kind) VALUES (%s, %s, 'league') RETURNING id",
            (comp_name, country),
        ).fetchone()[0]
        ed_id = self.db.execute(
            "INSERT INTO core.competition_seasons(competition_id, season_id, native_label) VALUES (%s, %s, %s) RETURNING id",
            (cid, season_id, str(season_id)),
        ).fetchone()[0]
        return cid, ed_id

    def test_pn109_repair_match_pairs_e2e_preserves_ht_aliases_redirects_and_forecasts(self):
        from vega.panna.identity_cli import repair_match_pairs

        _cid, ed_id = self._seed_edition("Liga MX Test", "MEX", 2026)
        t_h = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Monterrey', 'MEX') RETURNING id").fetchone()[0]
        t_a = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Toluca', 'MEX') RETURNING id").fetchone()[0]
        # Canonical PitchAPI match (with current key + historical alias, NULL HT)
        m_pa = self.db.execute(
            """INSERT INTO core.matches(competition_season_id, season_id, match_date, home_team_id, away_team_id,
                                        home_score, away_score, status, source)
               VALUES (%s, 2026, '2026-12-03', %s, %s, 2, 1, 'finished', 'pitchapi') RETURNING id""",
            (ed_id, t_h, t_a),
        ).fetchone()[0]
        # Duplicate Opta match (same day, HT 2-0!)
        m_op = self.db.execute(
            """INSERT INTO core.matches(competition_season_id, season_id, match_date, home_team_id, away_team_id,
                                        home_score, away_score, home_score_ht, away_score_ht, status, source)
               VALUES (%s, 2026, '2026-12-03', %s, %s, 2, 1, 2, 0, 'finished', 'opta') RETURNING id""",
            (ed_id, t_h, t_a),
        ).fetchone()[0]
        self.db.execute(
            """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES
                 ('match', 'pitchapi', 'm_2gA7Qk', %s, true),
                 ('match', 'pitchapi', 'm_1krs8S', %s, false),
                 ('match', 'opta', 'opta_mx_804754', %s, true)""",
            (m_pa, m_pa, m_op),
        )
        # Put a retained forecast log row on the Opta loser & a pending review row to verify closure!
        self.db.execute(
            """INSERT INTO agg.match_forecast_log(
                 match_id, season_id, home_win, draw, away_win, home_goals, away_goals, rho,
                 home_elo, away_elo, home_form, away_form, model_version, kickoff_at, first_computed_at, computed_at
               ) VALUES (%s, 2026, 0.45, 0.25, 0.30, 1.5, 1.2, -0.02, 1550, 1500, 0.1, 0.0, 'v2',
                         '2026-12-03T20:00:00Z', '2026-12-03T12:00:00Z', '2026-12-03T18:00:00Z')""",
            (m_op,),
        )
        self.db.execute(
            """INSERT INTO ops.identity_review(
                 entity_type, provider, provider_key, provider_name, candidate_entity_ids, reason, status
               ) VALUES ('match', 'opta', 'opta_mx_804754', 'Monterrey vs Toluca', %s, 'CROSS_PROVIDER_DUPLICATE_MATCH', 'pending')""",
            (sorted([m_op, m_pa]),),
        )

        # 1) Inverted order MUST fail closed!
        with self.assertRaises(ValueError):
            repair_match_pairs(self.db, pairs=[(m_pa, m_op)], dry_run=True)

        # 2) Collect-only dry-run without calc_conn MUST NOT certify agg checks (reports AGG_NOT_INSPECTED)!
        self.db.execute("SET ROLE vega_collect")
        try:
            dry_collect = repair_match_pairs(self.db, pairs=[(m_op, m_pa)], dry_run=True)
        finally:
            self.db.execute("RESET ROLE")
        self.assertFalse(dry_collect["agg_inspected"])
        self.assertEqual(dry_collect["pairs"][0]["blocked_reason"], "AGG_NOT_INSPECTED")
        self.assertFalse(dry_collect["pairs"][0]["would_merge"])

        # 3) Full dry-run reports exact plan including retained loser forecast log & makes ZERO writes!
        dry = repair_match_pairs(self.db, pairs=[(m_op, m_pa)], dry_run=True)
        self.assertEqual(dry["status"], "ok")
        self.assertTrue(dry["dry_run"])
        self.assertTrue(dry["agg_inspected"])
        self.assertEqual(dry["pairs_found"], 1)
        self.assertEqual(dry["pairs"][0]["loser_forecast_log"], True)
        self.assertEqual(dry["pairs"][0]["blocked_reason"], "LOSER_RETAINED_FORECAST_LOG")

        # 4) Apply without allow_loser_forecasts MUST fail closed (0 merges, loser still exists)!
        with self.assertRaises(ValueError):
            repair_match_pairs(self.db, pairs=[(m_op, m_pa)], allow_loser_forecasts=False, dry_run=False)
        self.assertIsNotNone(self.db.execute("SELECT 1 FROM core.matches WHERE id=%s", (m_op,)).fetchone())

        # 5) Apply WITH allow_loser_forecasts under role-separated vega_collect + vega_calc!
        with psycopg.connect(DSN, autocommit=True) as calc_c:
            calc_c.execute("SET ROLE vega_calc")
            self.db.execute("SET ROLE vega_collect")
            try:
                res = repair_match_pairs(
                    self.db,
                    pairs=[(m_op, m_pa)],
                    allow_loser_forecasts=True,
                    calc_conn=calc_c,
                    dry_run=False,
                )
            finally:
                self.db.execute("RESET ROLE")
                calc_c.execute("RESET ROLE")
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["agg_status"], "ok")
        self.assertEqual(res["matches_merged"], 1)
        self.assertEqual(res["reviews_closed"], 1)
        # Loser deleted, redirect created, HT 2-0 preserved, all 3 provider_ids preserved, forecast copied, review closed!
        self.assertIsNone(self.db.execute("SELECT 1 FROM core.matches WHERE id=%s", (m_op,)).fetchone())
        self.assertEqual(
            self.db.execute("SELECT home_score_ht, away_score_ht FROM core.matches WHERE id=%s", (m_pa,)).fetchone(),
            (2, 0),
        )
        self.assertEqual(
            self.db.execute("SELECT match_id FROM core.match_redirects WHERE old_match_id=%s", (m_op,)).fetchone()[0],
            m_pa,
        )
        pids = {
            (r[0], r[1], r[2])
            for r in self.db.execute(
                "SELECT provider::text, provider_key, is_current FROM core.provider_ids WHERE entity_type='match' AND entity_id=%s",
                (m_pa,),
            ).fetchall()
        }
        self.assertEqual(
            pids,
            {
                ("pitchapi", "m_2gA7Qk", True),
                ("pitchapi", "m_1krs8S", False),
                ("opta", "opta_mx_804754", True),
            },
        )
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM agg.match_forecast_log WHERE match_id=%s", (m_pa,)).fetchone()[0],
            1,
        )
        self.assertEqual(
            self.db.execute(
                "SELECT status::text, resolved_entity_id FROM ops.identity_review WHERE provider_key='opta_mx_804754'"
            ).fetchone(),
            ("linked", m_pa),
        )

        # 6) --allow-same-provider on two unplayed PitchAPI rows MUST NOT fabricate source='opta'!
        m_u1 = self.db.execute(
            """INSERT INTO core.matches(competition_season_id, season_id, match_date, home_team_id, away_team_id, status, source)
               VALUES (%s, 2026, '2026-12-10', %s, %s, 'not_started', 'pitchapi') RETURNING id""",
            (ed_id, t_h, t_a),
        ).fetchone()[0]
        m_u2 = self.db.execute(
            """INSERT INTO core.matches(competition_season_id, season_id, match_date, home_team_id, away_team_id, status, source)
               VALUES (%s, 2026, '2026-12-11', %s, %s, 'not_started', 'pitchapi') RETURNING id""",
            (ed_id, t_h, t_a),
        ).fetchone()[0]
        self.db.execute(
            """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES
                 ('match', 'pitchapi', 'm_same1', %s, true),
                 ('match', 'pitchapi', 'm_same2', %s, true)""",
            (m_u1, m_u2),
        )
        res_same = repair_match_pairs(self.db, pairs=[(m_u1, m_u2)], allow_same_provider=True, dry_run=False)
        self.assertEqual(res_same["status"], "ok")
        self.assertEqual(
            self.db.execute("SELECT source::text, match_date FROM core.matches WHERE id=%s", (m_u2,)).fetchone(),
            ("pitchapi", date(2026, 12, 11)),
        )

    def test_pn110_rotate_team_key_e2e_vicenza_pattern_and_role_separation(self):
        from vega.panna.identity_cli import rotate_team_key

        _cid, ed_id = self._seed_edition("Serie B Italia Test", "ITA", 2026)
        t_canon = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('LR Vicenza', 'ITA') RETURNING id").fetchone()[0]
        t_dup = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Vicenza', 'ITA') RETURNING id").fetchone()[0]
        t_opp1 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Palermo', 'ITA') RETURNING id").fetchone()[0]
        t_opp2 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Bari', 'ITA') RETURNING id").fetchone()[0]
        t_opp3 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Modena', 'ITA') RETURNING id").fetchone()[0]
        p_star = self.db.execute("INSERT INTO core.players(name) VALUES ('F. Ferrari') RETURNING id").fetchone()[0]
        self.db.execute(
            """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES
                 ('team', 'pitchapi', 't_3ve04n', %s, true),
                 ('team', 'transfermarkt', '2655', %s, true),
                 ('team', 'pitchapi', 't_0oRsTk', %s, true),
                 ('team', 'vega', 'archive:italie:vicenza calcio', %s, true)""",
            (t_canon, t_canon, t_dup, t_dup),
        )
        # Dated historical entity_name on dup + newer standings_official on dup + pending review!
        self.db.execute(
            """INSERT INTO core.entity_names(entity_type, entity_id, name, normalized, kind, valid_from, valid_to, source)
               VALUES ('team', %s, 'Lanerossi Vicenza', 'lanerossi vicenza', 'historical', '1953-01-01', '1990-06-30', 'other')""",
            (t_dup,),
        )
        self.db.execute(
            """INSERT INTO core.standings_official(competition_season_id, team_id, position, played, points, source, as_of)
               VALUES (%s, %s, 12, 11, 14, 'sportscore', '2026-11-10T12:00:00Z'),
                      (%s, %s, 8, 15, 24, 'sportscore', '2026-12-01T12:00:00Z')""",
            (ed_id, t_canon, ed_id, t_dup),
        )
        self.db.execute(
            """INSERT INTO ops.identity_review(
                 entity_type, provider, provider_key, provider_name, candidate_entity_ids, reason, status
               ) VALUES ('team', 'pitchapi', 't_0oRsTk', 'Vicenza', %s, 'SAME_PROVIDER_TEAM_SPLIT', 'pending')""",
            (sorted([t_canon, t_dup]),),
        )

        # Round 1 (played ONLY on canon)
        m_r1 = self.db.execute(
            """INSERT INTO core.matches(competition_season_id, season_id, match_date, home_team_id, away_team_id,
                                        home_score, away_score, status, source)
               VALUES (%s, 2026, '2026-08-22', %s, %s, 2, 0, 'finished', 'pitchapi') RETURNING id""",
            (ed_id, t_canon, t_opp1),
        ).fetchone()[0]
        # Round 12 overlapping: canon postponed ghost (WITH pre-match h2h + forecast lineup!) vs dup finished!
        m_r12_ghost = self.db.execute(
            """INSERT INTO core.matches(competition_season_id, season_id, match_date, home_team_id, away_team_id,
                                        status, source)
               VALUES (%s, 2026, '2026-11-22', %s, %s, 'postponed', 'pitchapi') RETURNING id""",
            (ed_id, t_canon, t_opp2),
        ).fetchone()[0]
        m_r12_live = self.db.execute(
            """INSERT INTO core.matches(competition_season_id, season_id, match_date, home_team_id, away_team_id,
                                        home_score, away_score, status, source)
               VALUES (%s, 2026, '2026-11-22', %s, %s, 1, 1, 'finished', 'pitchapi') RETURNING id""",
            (ed_id, t_dup, t_opp2),
        ).fetchone()[0]
        # Round 20 overlapping: both unplayed, 1-day shift (Jan 16 vs Jan 17), ghost has pre-match h2h!
        m_r20_ghost = self.db.execute(
            """INSERT INTO core.matches(competition_season_id, season_id, match_date, home_team_id, away_team_id,
                                        status, source)
               VALUES (%s, 2026, '2027-01-16', %s, %s, 'not_started', 'pitchapi') RETURNING id""",
            (ed_id, t_opp3, t_canon),
        ).fetchone()[0]
        m_r20_live = self.db.execute(
            """INSERT INTO core.matches(competition_season_id, season_id, match_date, home_team_id, away_team_id,
                                        status, source)
               VALUES (%s, 2026, '2027-01-17', %s, %s, 'not_started', 'pitchapi') RETURNING id""",
            (ed_id, t_opp3, t_dup),
        ).fetchone()[0]
        self.db.execute(
            """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES
                 ('match', 'pitchapi', 'm_vicR01', %s, true),
                 ('match', 'pitchapi', 'm_vicG12', %s, true),
                 ('match', 'pitchapi', 'm_vicL12', %s, true),
                 ('match', 'pitchapi', 'm_vicG20', %s, true),
                 ('match', 'pitchapi', 'm_vicL20', %s, true)""",
            (m_r1, m_r12_ghost, m_r12_live, m_r20_ghost, m_r20_live),
        )
        # Pre-match h2h & forecast lineup on the 813 ghost (Fable #4: must NOT block or misclassify ghost!)
        self.db.execute(
            """INSERT INTO core.match_h2h(season_id, match_id, home_wins, draws, away_wins)
               VALUES (2026, %s, 3, 2, 1), (2026, %s, 1, 1, 2)""",
            (m_r12_ghost, m_r20_ghost),
        )
        self.db.execute(
            """INSERT INTO core.lineups(season_id, match_id, team_id, side, formation)
               VALUES (2026, %s, %s, 'home', '3-5-2'), (2026, %s, %s, 'home', '4-3-3')""",
            (m_r12_ghost, t_canon, m_r12_live, t_dup),
        )
        self.db.execute(
            """INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter)
               VALUES (2026, %s, %s, %s, true), (2026, %s, %s, %s, true)""",
            (m_r12_ghost, t_canon, p_star, m_r12_live, t_dup, p_star),
        )
        # Seed agg.* rows on t_dup (using agg.power_runs FK!) including surviving-match player_match_grades!
        run_id = self.db.execute(
            "INSERT INTO agg.power_runs(kind, season_id, method_version) VALUES ('elo', 2026, 'gh418-test') RETURNING id"
        ).fetchone()[0]
        self.db.execute(
            """INSERT INTO agg.team_elo(match_id, team_id, season_id, elo_before, elo_after, expected, result, run_id)
               VALUES (%s, %s, 2026, 1450.0, 1455.0, 0.5, 0.5, %s)""",
            (m_r12_live, t_dup, run_id),
        )
        self.db.execute(
            """INSERT INTO agg.team_power(season_id, team_id, scope, elo, elo_change, matches, rank, run_id)
               VALUES (2026, %s, 'clubs', 1455.0, 5.0, 4, 15, %s)""",
            (t_dup, run_id),
        )
        self.db.execute(
            """INSERT INTO agg.lineup_usuals(season_id, team_id, lineups, total)
               VALUES (2026, %s, 4, 240.0)""",
            (t_dup,),
        )
        self.db.execute(
            """INSERT INTO agg.player_match_grades(
                 season_id, match_id, player_id, award_season, team_id, role, minutes, z, first_z, run_id
               ) VALUES (2026, %s, %s, 2026, %s, 'FW', 90, 1.80, 1.75, %s)""",
            (m_r12_live, p_star, t_dup, run_id),
        )

        # 1) Dry-run reports 2 overlapping fixtures & performs ZERO writes!
        dry = rotate_team_key(self.db, canon_id=t_canon, dup_id=t_dup, dry_run=True)
        self.assertEqual(dry["status"], "ok")
        self.assertTrue(dry["dry_run"])
        self.assertEqual(dry["overlapping_fixtures_found"], 2)
        self.assertEqual(dry["overlapping_fixtures_blocked"], 0)
        self.assertEqual(dry["promoted_key"], "pitchapi:t_0oRsTk")
        self.assertEqual(dry["retired_key"], "pitchapi:t_3ve04n")
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM core.matches WHERE competition_season_id=%s", (ed_id,)).fetchone()[0],
            5,
        )

        # 2) Apply under production role separation (vega_collect + vega_calc)!
        with psycopg.connect(DSN, autocommit=True) as calc_c:
            calc_c.execute("SET ROLE vega_calc")
            self.db.execute("SET ROLE vega_collect")
            try:
                res = rotate_team_key(self.db, canon_id=t_canon, dup_id=t_dup, calc_conn=calc_c, dry_run=False)
            finally:
                self.db.execute("RESET ROLE")
                calc_c.execute("RESET ROLE")
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["overlapping_fixtures_merged"], 2)
        self.assertEqual(res["agg_status"], "ok")
        self.assertEqual(res["residual_agg_tables"], [])
        self.assertEqual(res["reviews_closed"], 1)

        # 5 matches -> 3 matches, all on t_canon; ghosts deleted with redirects; live keys survived!
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM core.matches WHERE competition_season_id=%s", (ed_id,)).fetchone()[0],
            3,
        )
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM core.matches WHERE home_team_id=%s OR away_team_id=%s", (t_canon, t_canon)).fetchone()[0],
            3,
        )
        self.assertEqual(
            self.db.execute("SELECT merged_into FROM core.teams WHERE id=%s", (t_dup,)).fetchone()[0],
            t_canon,
        )
        # Team provider_ids: t_0oRsTk is current, t_3ve04n kept as historical alias (is_current=false), TM & archive preserved!
        tpids = {
            (r[0], r[1], r[2])
            for r in self.db.execute(
                "SELECT provider::text, provider_key, is_current FROM core.provider_ids WHERE entity_type='team' AND entity_id=%s",
                (t_canon,),
            ).fetchall()
        }
        self.assertEqual(
            tpids,
            {
                ("pitchapi", "t_0oRsTk", True),
                ("pitchapi", "t_3ve04n", False),
                ("transfermarkt", "2655", True),
                ("vega", "archive:italie:vicenza calcio", True),
            },
        )
        # Historical name valid_from/valid_to & newer standings_official preserved, review closed!
        self.assertEqual(
            self.db.execute(
                "SELECT valid_from, valid_to FROM core.entity_names WHERE entity_type='team' AND entity_id=%s AND normalized='lanerossi vicenza'",
                (t_canon,),
            ).fetchone(),
            (date(1953, 1, 1), date(1990, 6, 30)),
        )
        self.assertEqual(
            self.db.execute(
                "SELECT position, played, points FROM core.standings_official WHERE competition_season_id=%s AND team_id=%s",
                (ed_id, t_canon),
            ).fetchone(),
            (8, 15, 24),
        )
        self.assertEqual(
            self.db.execute(
                "SELECT status::text, resolved_entity_id FROM ops.identity_review WHERE provider_key='t_0oRsTk'"
            ).fetchone(),
            ("linked", t_canon),
        )
        # Redirects created for both retired ghost matches!
        self.assertEqual(
            self.db.execute("SELECT match_id FROM core.match_redirects WHERE old_match_id=%s", (m_r12_ghost,)).fetchone()[0],
            m_r12_live,
        )
        self.assertEqual(
            self.db.execute("SELECT match_id FROM core.match_redirects WHERE old_match_id=%s", (m_r20_ghost,)).fetchone()[0],
            m_r20_live,
        )
        # Beat 3: surviving grade rekeyed onto t_canon with first_z=1.75 intact; rebuildable dup agg rows deleted!
        self.assertEqual(
            self.db.execute(
                "SELECT team_id, round(first_z::numeric, 2)::float8 FROM agg.player_match_grades WHERE season_id=2026 AND match_id=%s AND player_id=%s",
                (m_r12_live, p_star),
            ).fetchone(),
            (t_canon, 1.75),
        )
        self.assertEqual(self.db.execute("SELECT count(*) FROM agg.team_elo WHERE team_id=%s", (t_dup,)).fetchone()[0], 0)
        self.assertEqual(self.db.execute("SELECT count(*) FROM agg.team_power WHERE team_id=%s", (t_dup,)).fetchone()[0], 0)
        self.assertEqual(self.db.execute("SELECT count(*) FROM agg.lineup_usuals WHERE team_id=%s", (t_dup,)).fetchone()[0], 0)

    def test_pn109_and_pn110_prevention_review_guards_e2e(self):
        from vega.normalize import EntityRef, NormalizedFamily
        from vega.panna.reconcile import _flag_bound_opta_match_collisions
        from vega.store import Store

        # 1) PN-109 prevention: Opta bound collision + Store.save_matches() PitchAPI date-convergence collision!
        _cid, ed_id = self._seed_edition("MLS Prevention Test", "USA", 2026)
        t_h = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Inter Miami', 'USA') RETURNING id").fetchone()[0]
        t_a = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('LAFC', 'USA') RETURNING id").fetchone()[0]
        self.db.execute(
            """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES
                 ('team', 'pitchapi', 't_mia', %s, true),
                 ('team', 'pitchapi', 't_lafc', %s, true)""",
            (t_h, t_a),
        )
        m_op = self.db.execute(
            """INSERT INTO core.matches(competition_season_id, season_id, match_date, home_team_id, away_team_id, status, source)
               VALUES (%s, 2026, '2026-12-06', %s, %s, 'not_started', 'opta') RETURNING id""",
            (ed_id, t_h, t_a),
        ).fetchone()[0]
        m_pa = self.db.execute(
            """INSERT INTO core.matches(competition_season_id, season_id, match_date, home_team_id, away_team_id, status, source)
               VALUES (%s, 2026, '2026-12-15', %s, %s, 'not_started', 'pitchapi') RETURNING id""",
            (ed_id, t_h, t_a),
        ).fetchone()[0]
        self.db.execute(
            """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES
                 ('match', 'pitchapi', 'm_4K7s6d', %s, true),
                 ('match', 'opta', 'opta_mls_806003', %s, true)""",
            (m_pa, m_op),
        )

        # Drive real Store.save_matches() inside _tx_cache() moving m_pa from Dec 15 -> Dec 6!
        store = Store(self.db)
        store.save_matches(
            NormalizedFamily(
                rows={"core.matches": [{
                    "id": "m_4K7s6d",
                    "home_team_id": "t_mia",
                    "away_team_id": "t_lafc",
                    "match_date": date(2026, 12, 6),
                    "status": "not_started",
                }]},
                references=[
                    EntityRef("team", "t_mia", {"name": "Inter Miami"}),
                    EntityRef("team", "t_lafc", {"name": "LAFC"}),
                ],
            ),
            ed_id,
            family="summary",
        )
        rev_pa = self.db.execute(
            """SELECT reason, candidate_entity_ids FROM ops.identity_review
               WHERE entity_type='match' AND provider='pitchapi' AND provider_key='m_4K7s6d'"""
        ).fetchone()
        self.assertIsNotNone(rev_pa)
        self.assertEqual(rev_pa[0], "CROSS_PROVIDER_DUPLICATE_MATCH")
        self.assertEqual(set(rev_pa[1]), {m_pa, m_op})

        # And already-bound Opta collision helper queues CROSS_PROVIDER_DUPLICATE_MATCH cleanly!
        flagged = _flag_bound_opta_match_collisions(
            self.db,
            [("opta_mls_806003", m_op, ed_id, t_h, t_a, date(2026, 12, 6), None, None, "Inter Miami vs LAFC")],
        )
        self.assertEqual(flagged, 1)
        rev_op = self.db.execute(
            """SELECT reason, candidate_entity_ids FROM ops.identity_review
               WHERE entity_type='match' AND provider='opta' AND provider_key='opta_mls_806003'"""
        ).fetchone()
        self.assertEqual(rev_op[0], "CROSS_PROVIDER_DUPLICATE_MATCH")
        self.assertEqual(set(rev_op[1]), {m_pa, m_op})

        # 2) PN-110 prevention: incremental single-fixture Store.save_matches() catches split on fixture #2,
        #    while unrelated cross-conference clubs with finished matches months apart do NOT false-positive!
        _cid2, ed_b = self._seed_edition("Serie B Guard Test", "ITA", 2026)
        t1 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('LR Vicenza', 'ITA') RETURNING id").fetchone()[0]
        t2 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Vicenza', 'ITA') RETURNING id").fetchone()[0]
        t_other = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Spezia', 'ITA') RETURNING id").fetchone()[0]
        o1 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Opp1', 'ITA') RETURNING id").fetchone()[0]
        o2 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Opp2', 'ITA') RETURNING id").fetchone()[0]
        self.db.execute(
            """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES
                 ('team', 'pitchapi', 't_oldV01', %s, true),
                 ('team', 'pitchapi', 't_newV02', %s, true),
                 ('team', 'pitchapi', 't_spezia', %s, true),
                 ('team', 'pitchapi', 't_opp1', %s, true),
                 ('team', 'pitchapi', 't_opp2', %s, true)""",
            (t1, t2, t_other, o1, o2),
        )
        # Existing postponed ghosts on t1 (Nov 22 & Nov 29) + unrelated finished matches on t_other (Aug & Sep)!
        self.db.execute(
            """INSERT INTO core.matches(competition_season_id, season_id, match_date, home_team_id, away_team_id, status, source)
               VALUES (%s, 2026, '2026-11-22', %s, %s, 'postponed', 'pitchapi'),
                      (%s, 2026, '2026-11-29', %s, %s, 'postponed', 'pitchapi')""",
            (ed_b, t1, o1, ed_b, o2, t1),
        )
        self.db.execute(
            """INSERT INTO core.matches(competition_season_id, season_id, match_date, home_team_id, away_team_id, home_score, away_score, status, source)
               VALUES (%s, 2026, '2026-08-20', %s, %s, 1, 0, 'finished', 'pitchapi'),
                      (%s, 2026, '2026-09-15', %s, %s, 0, 2, 'finished', 'pitchapi')""",
            (ed_b, t_other, o1, ed_b, o2, t_other),
        )
        # Incremental arrival: 1st fixture for t2 (1 shared slot -> not flagged yet)
        store.save_matches(
            NormalizedFamily(
                rows={"core.matches": [{
                    "id": "m_split_f1",
                    "home_team_id": "t_newV02",
                    "away_team_id": "t_opp1",
                    "match_date": date(2026, 11, 22),
                    "home_score": 2,
                    "away_score": 1,
                    "status": "finished",
                }]},
                references=[
                    EntityRef("team", "t_newV02", {"name": "Vicenza"}),
                    EntityRef("team", "t_opp1", {"name": "Opp1"}),
                ],
            ),
            ed_b,
            family="summary",
        )
        self.assertIsNone(
            self.db.execute(
                "SELECT 1 FROM ops.identity_review WHERE entity_type='team' AND provider_key='t_newV02'"
            ).fetchone()
        )
        # 2nd fixture for t2 (team_seasons already exists, now 2 overlapping ghost slots -> MUST flag!)
        store.save_matches(
            NormalizedFamily(
                rows={"core.matches": [{
                    "id": "m_split_f2",
                    "home_team_id": "t_opp2",
                    "away_team_id": "t_newV02",
                    "match_date": date(2026, 11, 30),
                    "status": "not_started",
                }]},
                references=[
                    EntityRef("team", "t_opp2", {"name": "Opp2"}),
                    EntityRef("team", "t_newV02", {"name": "Vicenza"}),
                ],
            ),
            ed_b,
            family="summary",
        )
        trev = self.db.execute(
            """SELECT reason, candidate_entity_ids FROM ops.identity_review
               WHERE entity_type='team' AND provider='pitchapi' AND provider_key='t_newV02'"""
        ).fetchone()
        self.assertIsNotNone(trev)
        self.assertEqual(trev[0], "SAME_PROVIDER_TEAM_SPLIT")
        self.assertEqual(set(trev[1]), {t1, t2})
        # Negative control: unrelated club t_other (months apart, finished) MUST NOT be flagged!
        self.assertIsNone(
            self.db.execute(
                "SELECT 1 FROM ops.identity_review WHERE entity_type='team' AND provider_key='t_spezia'"
            ).fetchone()
        )


if __name__ == "__main__":
    unittest.main()
