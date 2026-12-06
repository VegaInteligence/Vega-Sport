"""GH #449 / Linear VI-231 — Strict TDD tests for Ballon d'Or award v2.2 trophy weighting.

Documented failure modes tested (RED before implementation):
  - AW22-1 (Flat confederation parity & UCL == PL):
      Euro, Copa America, AFCON, Asian Cup, and Gold Cup all shared prestige 1.20 (0.667),
      while UCL shared 0.500 with Premier League and UEL (0.267) sat below Ligue 1 (0.304).
      v2.2 enforces the locked canonical COMPETITION_VALUE hierarchy completely decoupled from
      power.PRESTIGE / power.CUP_PRESTIGE (Score Vega & nation Elo stay 100% untouched).
  - AW22-2 (Provider-dependent Club World Cup & silent DB numeric prestige override):
      Opta seeded Club_World_Cup at 1.15 (0.500) while open-cups gave 1.10 (0.333), and
      core.competition_prestige.prestige overrode Python constants.
      v2.2 resolves canonical family first (never numeric db_prestige) and separates the
      expanded 32-team Club World Cup (award year >= 2024, 0.36) from legacy 7-team CWC /
      annual Intercontinental Cup (0.12).
  - AW22-3 (Supercup leakage into domestic cups):
      Single-match supercups (UEFA Super Cup, Community Shield, Trophée des Champions,
      Supercopa, Supercoppa, DFL-Supercup, Recopa, Finalissima) must resolve to EXCLUDED_FAMILIES
      with honour value 0.0 and never enter the NATIONAL_CUP branch.
  - AW22-4 (Domestic league Elo curve & domestic cup top-flight fairness):
      Replace steep logistic 2/(1 + 10^(gap/400)) with smooth Gaussian exp(-((gap / 240)^2))
      reading historical season levels (agg.league_level_seasons), reduce CUP_VALUE to 0.10,
      and weight domestic cups by the country's top-flight league factor (not the winner's division).
  - AW22-5 (Cross-provider international deduplication):
      When both Opta and open-cups hold the same international family (e.g., Euro or Copa America)
      for a team in the same award year, it counts once (preferring richer source with player minutes).
  - AW22-6 (Saturation scale c=1.00 & real Ballon d'Or scenario benchmarks):
      Verify World Cup alone (63.2/100) >> Ligue 1 + Coupe de France (34.3/100), UCL (54.2/100),
      Euro + PL (71.3/100), UCL treble PSG (69.9/100), Libertadores + Brasileirao (< PL alone),
      and settings() persists the full calibrated table for staleness detection.
  - AW22-7 (Award-only v2.1 -> v2.2 reread upgrade & additive migration 214):
      reread() accepts compatible v2.1 runs (reusing stored individual VOR without full Score Vega
      recompute) while still refusing incompatible v2 runs; migration 214 is additive & reviewed.
"""

import math
import os
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from vega import award, level, open_matchday_restore, power  # noqa: E402

DSN = os.environ.get("VEGA_V2_MODELS_TEST_DSN")


class AwardV22TrophyWeightingTest(unittest.TestCase):
    def test_aw22_1_locked_competition_value_hierarchy_and_power_decoupling(self):
        self.assertEqual(award.AWARD_VERSION, "vega-award-v3")
        self.assertEqual(award.COLLECTIVE_SCALE_C, 1.00)
        self.assertEqual(award.LEAGUE_VALUE, 0.50)
        self.assertEqual(award.CUP_VALUE, 0.10)
        self.assertEqual(award.LEAGUE_SCALE, 240.0)

        expected = {
            "world_cup": 1.00,
            "champions_league": 0.78,
            "euro": 0.75,
            "copa_america": 0.55,
            "europa_league": 0.42,
            "club_world_cup": 0.36,
            "afcon": 0.35,
            "copa_libertadores": 0.32,
            "asian_cup": 0.22,
            "gold_cup": 0.20,
            "conference_league": 0.20,
            "caf_champions_league": 0.16,
            "afc_champions_league": 0.16,
            "nations_league": 0.15,
            "copa_sudamericana": 0.14,
            "concacaf_champions": 0.12,
            "club_world_cup_legacy": 0.12,
        }
        for fam, val in expected.items():
            self.assertAlmostEqual(award.COMPETITION_VALUE[fam], val, places=6, msg=fam)

        # Strict owner ordering invariants
        cv = award.COMPETITION_VALUE
        self.assertGreater(cv["world_cup"], cv["champions_league"])
        self.assertGreater(cv["champions_league"], award.LEAGUE_VALUE)
        self.assertGreater(cv["euro"], cv["copa_america"])
        self.assertGreater(cv["copa_america"], cv["afcon"])
        self.assertGreater(cv["afcon"], cv["asian_cup"])
        self.assertGreaterEqual(cv["asian_cup"], cv["gold_cup"])
        self.assertGreater(award.LEAGUE_VALUE, cv["europa_league"])
        self.assertGreater(cv["europa_league"], award.LEAGUE_VALUE * award.league_factor(1682.3, 1825.8))

        # power.PRESTIGE and power.CUP_PRESTIGE remain completely untouched (Score Vega decoupled)
        self.assertEqual(power.PRESTIGE["l_1XLtP0"], 1.30)
        self.assertEqual(power.PRESTIGE["l_0bfbkO"], 1.15)
        self.assertEqual(power.PRESTIGE["l_38d9HA"], 1.08)
        self.assertEqual(power.PRESTIGE["l_2WZ2tt"], 1.04)
        self.assertEqual(power.CUP_PRESTIGE["euro"], 1.20)
        self.assertEqual(power.CUP_PRESTIGE["afcon"], 1.20)

    def test_aw22_2_canonical_family_resolution_and_cwc_format_split(self):
        # PitchAPI, Opta, open-cups, and open-matchday all resolve to identical canonical families
        self.assertEqual(award.family_of(provider_key="l_1XLtP0"), "world_cup")
        self.assertEqual(award.family_of(opta_key="World_Cup"), "world_cup")
        self.assertEqual(award.family_of(cup_key="open-cups:world-cup-history:2022"), "world_cup")

        self.assertEqual(award.family_of(provider_key="l_0bfbkO"), "champions_league")
        self.assertEqual(award.family_of(opta_key="UCL"), "champions_league")
        self.assertEqual(award.family_of(cup_key="open-matchday:UEFA_1_champions-league:2024/2025"), "champions_league")

        self.assertEqual(award.family_of(opta_key="UEFA_Euros"), "euro")
        self.assertEqual(award.family_of(cup_key="open-cups:euro:2024"), "euro")
        self.assertEqual(award.family_of(opta_key="AFCON"), "afcon")
        self.assertEqual(award.family_of(opta_key="CAF_CL"), "caf_champions_league")
        self.assertEqual(award.family_of(opta_key="AFC_Champions_League_Elite"), "afc_champions_league")
        self.assertEqual(award.family_of(opta_key="Concacaf_Champions_Cup"), "concacaf_champions")

        # Club World Cup format split: 2025 expanded 32-team (award season 2024+) vs pre-2025 7-team legacy
        self.assertEqual(award.family_of(opta_key="Club_World_Cup", season=2024), "club_world_cup")
        self.assertEqual(award.family_of(cup_key="open-cups:club-world-cup:2025", season=2024), "club_world_cup")
        self.assertEqual(award.family_of(opta_key="Club_World_Cup", season=2023), "club_world_cup_legacy")
        self.assertEqual(award.family_of(cup_key="open-cups:club-world-cup:2023", season=2022), "club_world_cup_legacy")
        self.assertEqual(award.family_of(opta_key="Intercontinental_Cup", season=2024), "club_world_cup_legacy")
        self.assertEqual(award.family_of(name="FIFA Intercontinental Cup", season=2024), "club_world_cup_legacy")

        # Numeric db_prestige is ignored when db_family resolves canonical weight
        self.assertAlmostEqual(
            award.honour_value(award.INTERNATIONAL, reached="winner", family="afcon", prestige=1.20),
            0.35,
            places=6,
        )
        self.assertAlmostEqual(
            award.honour_value(award.INTERNATIONAL, reached="final", family="champions_league", prestige=1.15),
            0.78 * 0.6,
            places=6,
        )

    def test_aw22_3_supercups_and_qualifiers_are_explicitly_excluded(self):
        for kwargs in (
            {"opta_key": "UEFA_Super_Cup"},
            {"name": "UEFA Super Cup"},
            {"name": "Community Shield"},
            {"name": "Trophée des Champions"},
            {"name": "Supercopa de España"},
            {"name": "Supercoppa Italiana"},
            {"name": "DFL-Supercup"},
            {"name": "Johan Cruijff Schaal"},
            {"name": "Supertaça Cândido de Oliveira"},
            {"name": "TFF Süper Kupa"},
            {"name": "Trofeo de Campeones"},
            {"name": "Recopa Sudamericana"},
            {"name": "Finalissima"},
            {"opta_key": "UEFA_WC_Qualifiers"},
            {"opta_key": "Intl_Friendlies"},
        ):
            fam = award.family_of(**kwargs)
            self.assertIn(fam, award.EXCLUDED_FAMILIES, f"Expected excluded family for {kwargs}, got {fam}")
            self.assertEqual(award.honour_value(award.INTERNATIONAL, reached="winner", family=fam), 0.0)
            self.assertEqual(award.honour_value(award.NATIONAL_CUP, reached="winner", factor=1.0, family=fam), 0.0)

        # Süper Lig is a domestic top-flight league and must NOT match supercup exclusion
        self.assertIsNone(award.family_of(name="Süper Lig"))

    def test_aw22_4_gaussian_domestic_elo_curve_and_country_top_flight_cup_weight(self):
        strongest = 1825.8
        # Live production Elo checks
        self.assertAlmostEqual(award.league_factor(1825.8, strongest), 1.000, places=3)
        self.assertAlmostEqual(award.league_factor(1713.0, strongest), 0.802, places=3)  # Bundesliga
        self.assertAlmostEqual(award.league_factor(1711.6, strongest), 0.797, places=3)  # Serie A
        self.assertAlmostEqual(award.league_factor(1704.2, strongest), 0.774, places=3)  # LaLiga
        self.assertAlmostEqual(award.league_factor(1682.3, strongest), 0.699, places=3)  # Ligue 1
        self.assertAlmostEqual(award.league_factor(1579.0, strongest), 0.347, places=3)  # Brasileirao
        self.assertAlmostEqual(award.league_factor(1554.4, strongest), 0.278, places=3)  # Eredivisie
        self.assertAlmostEqual(award.league_factor(1550.1, strongest), 0.267, places=3)  # Saudi Pro League
        self.assertAlmostEqual(award.league_factor(1548.8, strongest), 0.264, places=3)  # Liga Portugal

        # Domestic cup uses country top-flight factor regardless of whether a D1 or D2 club won it
        inputs = {
            "editions": {10: (award.NATIONAL_CUP, None, None, "open-cups:france-cup:2024/2025", None, "FRA")},
            "teams": {(10, 1): {"played": 6, "matches": 6, "national": False}},
            "progress": {},
            "ranks": {},
            "strongest": strongest,
            "country_leagues": {"FRA": 1682.3},
            "club_leagues": {1: 1450.0},  # Ligue 2 underdog winning Coupe de France!
            "minutes": {(10, 1): {101: 540.0}},
            "honoured": {(10, 1): ("winner", None)},
            "windows": {},
            "seen": set(),
        }
        honours = award.honours_of(inputs, {101})
        self.assertEqual(len(honours), 1)
        expected_factor = award.league_factor(1682.3, strongest)
        self.assertAlmostEqual(honours[0]["factor"], expected_factor, places=4)
        self.assertAlmostEqual(
            award.honour_value(award.NATIONAL_CUP, reached="winner", factor=honours[0]["factor"]),
            0.10 * expected_factor,
            places=4,
        )

    def test_aw22_5_cross_provider_international_family_deduplication(self):
        from datetime import date

        # Two editions for the exact same team & international family (Opta UEFA_Euros vs open-cups euro)
        # must deduplicate to a single honour (preferring Opta over open-cups).
        comp_opta = award._international_key("euro", provider_key=None, opta_key="UEFA_Euros", cup_key=None)
        comp_open = award._international_key("euro", provider_key=None, opta_key=None, cup_key="open-cups:euro:2024")
        self.assertEqual(comp_opta[0], comp_open[0])
        self.assertLess(comp_opta[1], comp_open[1])

        teams = {
            (101, 50): {"played": 7, "matches": 7, "national": True},
            (102, 50): {"played": 7, "matches": 7, "national": True},
        }
        deduped = award.one_per_competition(teams, {101: comp_opta, 102: comp_open})
        self.assertEqual(list(deduped.keys()), [(101, 50)])

        # Tie-breaking: two Opta editions at identical priority order must collapse to strictly ONE edition
        tied = {
            (101, 50): {"played": 7, "matches": 7, "national": True},
            (103, 50): {"played": 7, "matches": 7, "national": True},
        }
        deduped_tied = award.one_per_competition(tied, {101: comp_opta, 103: comp_opta})
        self.assertEqual(len(deduped_tied), 1)
        self.assertEqual(list(deduped_tied.keys()), [(101, 50)])

        # Unfinished/fixture-only preferred shell (even with scheduled fixtures) must NOT suppress a completed lower-priority copy
        fixture_shell = {
            (101, 50): {"played": 0, "matches": 7, "national": True},
            (102, 50): {"played": 7, "matches": 7, "national": True},
        }
        deduped_shell = award.one_per_competition(
            fixture_shell,
            {101: comp_opta, 102: comp_open},
            honoured={(101, 50): ("round_of_16", None), (102, 50): ("winner", None)},
            minutes={},
        )
        self.assertEqual(list(deduped_shell.keys()), [(102, 50)])

        # Verify _reached_finished distinguishes a finished SF + scheduled final from a completed final/winner
        eds = {
            301: (award.INTERNATIONAL, None, 1.225, None, "euro", None),
            302: (award.INTERNATIONAL, None, 1.225, "open-cups:euro:2024", "euro", None),
        }
        ko_rows = [
            (301, date(2024, 7, 10), 50, 52, True, 2, 1, None, None, None, None, "knockout", "Semi-finals"),
            (301, date(2024, 7, 14), 50, 51, False, None, None, None, None, None, None, "knockout", "Final"),
            (302, date(2024, 7, 14), 50, 51, True, 2, 1, None, None, None, None, None, "Final"),
        ]
        hon = award._reached(eds, ko_rows)
        fin = award._reached_finished(eds, ko_rows, hon)
        self.assertEqual(hon[(301, 50)], ("final", None))
        self.assertEqual(fin[(301, 50)], award.ROUNDS.index("semi_final"))
        self.assertEqual(hon[(302, 50)], ("winner", None))
        self.assertEqual(fin[(302, 50)], award.ROUNDS.index("winner"))

        # Codex P2 (two-legged final): leg 1 finished + leg 2 still scheduled must NOT mark the final as finished
        two_leg_eds = {
            401: (award.INTERNATIONAL, None, 1.048, None, "caf_champions_league", None),
            402: (award.INTERNATIONAL, None, 1.048, "open-cups:caf-champions-league:2024/2025", "caf_champions_league", None),
        }
        two_leg_ko = [
            (401, date(2025, 5, 10), 50, 52, True, 2, 0, None, None, None, None, "knockout", "Semi-finals"),
            (401, date(2025, 5, 24), 50, 51, True, 1, 0, None, None, None, None, "knockout", "Final"),
            (401, date(2025, 6, 1), 51, 50, False, None, None, None, None, None, None, "knockout", "Final"),
            (402, date(2025, 5, 24), 50, 51, True, 1, 0, None, None, None, None, None, "Final"),
            (402, date(2025, 6, 1), 51, 50, True, 0, 1, None, None, None, None, None, "Final"),
        ]
        hon2 = award._reached(two_leg_eds, two_leg_ko)
        fin2 = award._reached_finished(two_leg_eds, two_leg_ko, hon2)
        self.assertEqual(hon2[(401, 50)], ("final", None))
        self.assertEqual(fin2[(401, 50)], award.ROUNDS.index("semi_final"), "One finished leg of a two-legged final must not mark the final finished")
        self.assertEqual(hon2[(402, 50)], ("winner", None))
        self.assertEqual(fin2[(402, 50)], award.ROUNDS.index("winner"))
        comp_caf_opta = award._international_key("caf_champions_league", opta_key="CAF_CL")
        comp_caf_open = award._international_key("caf_champions_league", cup_key="open-cups:caf-champions-league:2024/2025")
        deduped_two_leg = award.one_per_competition(
            {(401, 50): {"played": 2, "matches": 3, "national": False}, (402, 50): {"played": 2, "matches": 2, "national": False}},
            {401: comp_caf_opta, 402: comp_caf_open},
            honoured=hon2,
            minutes={(401, 50): {1: 180.0}},
            finished_rounds=fin2,
        )
        self.assertEqual(list(deduped_two_leg.keys()), [(402, 50)])

        # Codex P2: higher-priority provider played earlier rounds (6 matches through SF) with a STALE scheduled final
        # must yield to a lower-priority provider that holds the finished final / winner (and NOT suppress the champion)
        stale_final_teams = {
            (301, 50): {"played": 6, "matches": 7, "national": True},
            (302, 50): {"played": 7, "matches": 7, "national": True},
        }
        deduped_stale_final = award.one_per_competition(
            stale_final_teams,
            {301: comp_opta, 302: comp_open},
            honoured={(301, 50): ("final", None), (302, 50): ("winner", None)},
            minutes={(301, 50): {1: 540.0}},
            finished_rounds={(301, 50): award.ROUNDS.index("semi_final"), (302, 50): award.ROUNDS.index("winner")},
        )
        self.assertEqual(list(deduped_stale_final.keys()), [(302, 50)])

        # Conversely, during an in-progress tournament where NEITHER source has played the final yet,
        # Opta (finished SF + scheduled final) must NOT be overridden by an open-cups copy that only knows SF
        in_progress_teams = {
            (301, 50): {"played": 6, "matches": 7, "national": True},
            (302, 50): {"played": 6, "matches": 6, "national": True},
        }
        deduped_in_progress = award.one_per_competition(
            in_progress_teams,
            {301: comp_opta, 302: comp_open},
            honoured={(301, 50): ("final", None), (302, 50): ("semi_final", None)},
            minutes={(301, 50): {1: 540.0}},
            finished_rounds={(301, 50): award.ROUNDS.index("semi_final"), (302, 50): award.ROUNDS.index("semi_final")},
        )
        self.assertEqual(list(deduped_in_progress.keys()), [(301, 50)])

        # Finished authoritative higher-priority edition is NOT overridden by a contradicting lower-priority copy
        comp_pitch = award._international_key("world_cup", provider_key="l_1XLtP0")
        comp_wc_open = award._international_key("world_cup", cup_key="open-cups:world-cup-history:2026")
        auth = {
            (201, 50): {"played": 7, "matches": 7, "national": True},
            (202, 50): {"played": 7, "matches": 7, "national": True},
        }
        deduped_auth = award.one_per_competition(
            auth,
            {201: comp_pitch, 202: comp_wc_open},
            honoured={(201, 50): ("final", "no_winner"), (202, 50): ("winner", None)},
            minutes={(201, 50): {1: 630.0}},
            finished_rounds={(201, 50): award.ROUNDS.index("final"), (202, 50): award.ROUNDS.index("winner")},
        )
        self.assertEqual(list(deduped_auth.keys()), [(201, 50)])

        # Cross-provider shootout lending: Opta UEFA_Euros final borrows kicks from open-cups:euro:2024
        finals = [(9001, 101, 50, 51, date(2024, 7, 14), 1, 1, 1, 1)]
        copies = [(9001, 102, "open-cups:euro:2024", None, date(2024, 7, 14), 50, 51, 1, 1, 1, 1, 4, 3)]
        lent = award.lent_shootouts(finals, copies, {101: ("UEFA_Euros", 0)})
        self.assertEqual(lent, {9001: (4, 3)})

    def test_aw22_8_worker_defers_failed_award_upgrade_without_full_recompute(self):
        from datetime import datetime, timezone
        from unittest.mock import patch
        from vega import worker as worker_mod

        now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
        w = object.__new__(worker_mod.Worker)
        w.calc_conn = object()
        w.conn = object()
        w.clock = lambda: now
        w._retry_at = {}
        w._persisted_retry_at = {}
        w._persist_daily_step = lambda *a, **kw: None
        w._retry_deadline = lambda step: w._retry_at.get(step)
        w._last_daily_errors = []

        # Helper isolated test of the award-upgrade deferral decision
        refreshed = []
        with patch.object(award, "upgradeable", return_value=[2024]), \
             patch.object(award, "reread", side_effect=RuntimeError("transient db lock")), \
             patch.object(power, "stale_rankings", side_effect=lambda conn, include_award=True: [2024, 2023] if include_award else [2023]), \
             patch.object(power, "refresh_players", side_effect=lambda conn, s: (refreshed.append(s) or 10)):
            deferred = worker_mod._run_award_upgrades(w, now, lambda: False)
            self.assertEqual(deferred, {2024})
            stale = worker_mod._filter_deferred_award_stale(w, now, [2024, 2023], deferred)
            self.assertEqual(stale, [2023], "Season 2024 must wait for award-upgrade retry instead of falling through to full Score Vega recompute")

    def test_aw22_6_real_ballon_dor_scenario_benchmarks_and_settings_versioning(self):
        strongest = 1825.8
        pl = award.honour_value(award.LEAGUE, league_rank=1, factor=award.league_factor(1825.8, strongest))
        laliga = award.honour_value(award.LEAGUE, league_rank=1, factor=award.league_factor(1704.2, strongest))
        ligue1 = award.honour_value(award.LEAGUE, league_rank=1, factor=award.league_factor(1682.3, strongest))
        brasileirao = award.honour_value(award.LEAGUE, league_rank=1, factor=award.league_factor(1579.0, strongest))
        fa_cup = award.honour_value(award.NATIONAL_CUP, reached="winner", factor=award.league_factor(1825.8, strongest))
        cdf = award.honour_value(award.NATIONAL_CUP, reached="winner", factor=award.league_factor(1682.3, strongest))

        wc = award.honour_value(award.INTERNATIONAL, reached="winner", family="world_cup")
        ucl = award.honour_value(award.INTERNATIONAL, reached="winner", family="champions_league")
        euro = award.honour_value(award.INTERNATIONAL, reached="winner", family="euro")
        copa = award.honour_value(award.INTERNATIONAL, reached="winner", family="copa_america")
        uel = award.honour_value(award.INTERNATIONAL, reached="winner", family="europa_league")
        afcon = award.honour_value(award.INTERNATIONAL, reached="winner", family="afcon")
        lib = award.honour_value(award.INTERNATIONAL, reached="winner", family="copa_libertadores")
        gold = award.honour_value(award.INTERNATIONAL, reached="winner", family="gold_cup")

        c_pct = lambda h: 100.0 * award.collective_score(h)
        # Key benchmarks
        self.assertAlmostEqual(c_pct(wc), 63.2, places=1)
        self.assertAlmostEqual(c_pct(ucl), 54.2, places=1)
        self.assertAlmostEqual(c_pct(euro + pl), 71.3, places=1)
        self.assertAlmostEqual(c_pct(ucl + ligue1 + cdf), 69.9, places=1)
        self.assertAlmostEqual(c_pct(ligue1 + cdf), 34.3, places=1)
        # Inequalities
        self.assertGreater(c_pct(wc), 1.8 * c_pct(ligue1 + cdf))
        self.assertGreater(c_pct(ucl), c_pct(ligue1 + cdf))
        self.assertGreater(c_pct(pl), c_pct(lib + brasileirao))
        self.assertGreater(c_pct(uel), c_pct(ligue1))
        self.assertGreater(c_pct(pl), c_pct(uel))
        self.assertGreater(c_pct(euro), c_pct(copa))
        self.assertGreater(c_pct(copa), c_pct(afcon))
        self.assertGreater(c_pct(afcon), c_pct(gold))

        # settings() records the calibrated table so any future change triggers staleness
        s = award.settings()
        self.assertEqual(s["collective_scale_c"], 1.00)
        self.assertEqual(s["league_scale"], 240.0)
        self.assertEqual(s["cup_value"], 0.10)
        self.assertEqual(s["competition_value"]["champions_league"], 0.78)
        self.assertEqual(s["competition_value"]["europa_league"], 0.42)

    def test_aw22_7_compatible_v21_upgrade_versions_and_migration_214(self):
        # Award v3 changed individual VOR (replacement_rate=0, league_translation, award_match_stakes):
        # only v3 itself is fast-reread compatible; all earlier versions require a full recompute.
        self.assertEqual(award.COMPATIBLE_INDIVIDUAL_VERSIONS, frozenset({"vega-award-v3"}))
        self.assertNotIn("vega-award-v2.2", award.COMPATIBLE_INDIVIDUAL_VERSIONS)
        self.assertNotIn("vega-award-v2.1", award.COMPATIBLE_INDIVIDUAL_VERSIONS)
        self.assertNotIn("vega-award-v2", award.COMPATIBLE_INDIVIDUAL_VERSIONS)
        self.assertNotIn("vega-award-v1", award.COMPATIBLE_INDIVIDUAL_VERSIONS)

        self.assertIn("214_award_v22_trophy_families.sql", open_matchday_restore.REVIEWED_SCHEMAS)
        sql = (ROOT / "sql" / "214_award_v22_trophy_families.sql").read_text(encoding="utf-8")
        self.assertIn("ADD COLUMN IF NOT EXISTS family text", sql)
        self.assertIn("api.award_honours", sql)
        self.assertIn("GRANT SELECT ON api.award_honours TO vega_read", sql)


@unittest.skipUnless(DSN, "VEGA_V2_MODELS_TEST_DSN not set")
class AwardV22PostgresTest(unittest.TestCase):
    """PostgreSQL 18 end-to-end tests for migration 214, historical league Elo, supercup exclusion,
    cross-provider deduplication, and fast v2.1 -> v2.2 award-only reread upgrade."""

    @classmethod
    def setUpClass(cls):
        from template_base import fresh

        cls.db = fresh(DSN)

    @classmethod
    def tearDownClass(cls):
        cls.db.close()

    def test_aw22_db_migration_214_read_inputs_and_v21_upgrade(self):
        x = self.db.execute
        # 1. Migration 214 grants & columns
        self.assertTrue(x("SELECT has_table_privilege('vega_read', 'api.award_honours', 'SELECT')").fetchone()[0])
        cols = {r[0] for r in x("SELECT column_name FROM information_schema.columns WHERE table_schema='api' AND table_name='award_honours'").fetchall()}
        self.assertIn("family", cols)

        # 2. Seed season 2024 (award year 2024-08-01..2025-07-31) with:
        #    - Premier League (historical 2024 Elo = 1800, current = 1900)
        #    - Ligue 1 (historical 2024 Elo = 1680, current = 1600)
        #    - Coupe de France (FRA cup) won by a lower-division club (Elo 1450)
        #    - Trophée des Champions (supercup — MUST be excluded!)
        #    - Two editions of Euro (Opta UEFA_Euros + open-cups euro) for same nation — MUST dedup to Opta!
        x("INSERT INTO core.seasons(id, label) VALUES (2024, '2024/2025'), (2025, '2025/2026') ON CONFLICT DO NOTHING")
        x("SELECT core.ensure_season_partitions(2024)")
        x("SELECT core.ensure_season_partitions(2025)")
        x("INSERT INTO core.countries(code, name_fr) VALUES ('ENG', 'Angleterre'), ('FRA', 'France'), ('ESP', 'Espagne'), ('NED', 'Pays-Bas') ON CONFLICT DO NOTHING")

        c_pl = x("INSERT INTO core.competitions(name, country_code, kind) VALUES ('PL Test', 'ENG', 'league') RETURNING id").fetchone()[0]
        c_l1 = x("INSERT INTO core.competitions(name, country_code, kind) VALUES ('L1 Test', 'FRA', 'league') RETURNING id").fetchone()[0]
        c_ned_unlinked = x("INSERT INTO core.competitions(name, country_code, kind) VALUES ('NED Unlinked Top', 'NED', 'league') RETURNING id").fetchone()[0]
        c_cdf = x("INSERT INTO core.competitions(name, country_code, kind) VALUES ('Coupe de France Test', 'FRA', 'cup') RETURNING id").fetchone()[0]
        c_tdc = x("INSERT INTO core.competitions(name, country_code, kind) VALUES ('Trophée des Champions', 'FRA', 'cup') RETURNING id").fetchone()[0]
        c_euro_opta = x("INSERT INTO core.competitions(name, kind) VALUES ('Euro Opta', 'international') RETURNING id").fetchone()[0]
        c_euro_open = x("INSERT INTO core.competitions(name, kind) VALUES ('Euro Open', 'international') RETURNING id").fetchone()[0]

        x("INSERT INTO core.provider_ids(entity_type, entity_id, provider, provider_key, is_current) VALUES ('competition', %s, 'opta', 'UEFA_Euros', true)", (c_euro_opta,))
        # Deliberately plant stale numeric prestige 1.20 on Euro — v2.2 must use canonical family weight (0.75)!
        x("INSERT INTO core.competition_prestige(competition_id, prestige, family, source) VALUES (%s, 1.20, 'euro', 'test') ON CONFLICT DO NOTHING", (c_euro_opta,))

        pr_elo = x("INSERT INTO agg.power_runs(kind, status, method_version) VALUES ('elo', 'published', %s) RETURNING id", (power.METHOD_VERSION,)).fetchone()[0]
        x(
            "INSERT INTO agg.league_levels(competition_id, universe, tier, entry_level, level, links, linked, teams, run_id) "
            "VALUES (%s, 'men', 1, 1900.0, 1900.0, 50, true, 20, %s), (%s, 'men', 1, 1600.0, 1600.0, 50, true, 18, %s), "
            "(%s, 'men', 1, 1750.0, 1750.0, 0, false, 18, %s)",
            (c_pl, pr_elo, c_l1, pr_elo, c_ned_unlinked, pr_elo),
        )
        x(
            "INSERT INTO agg.league_level_seasons(competition_id, season_id, level, teams, run_id) "
            "VALUES (%s, 2024, 1800.0, 20, %s), (%s, 2024, 1680.0, 18, %s), (%s, 2024, 1750.0, 18, %s)",
            (c_pl, pr_elo, c_l1, pr_elo, c_ned_unlinked, pr_elo),
        )

        cs_l1 = x("INSERT INTO core.competition_seasons(competition_id, season_id) VALUES (%s, 2024) RETURNING id", (c_l1,)).fetchone()[0]
        cs_cdf = x("INSERT INTO core.competition_seasons(competition_id, season_id, cup_key) VALUES (%s, 2024, 'open-cups:france-cup:2024/2025') RETURNING id", (c_cdf,)).fetchone()[0]
        cs_tdc = x("INSERT INTO core.competition_seasons(competition_id, season_id) VALUES (%s, 2024) RETURNING id", (c_tdc,)).fetchone()[0]
        cs_eo = x("INSERT INTO core.competition_seasons(competition_id, season_id) VALUES (%s, 2024) RETURNING id", (c_euro_opta,)).fetchone()[0]
        cs_ec = x("INSERT INTO core.competition_seasons(competition_id, season_id, cup_key) VALUES (%s, 2024, 'open-cups:euro:2024') RETURNING id", (c_euro_open,)).fetchone()[0]

        r_fin = x("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'Final', 'knockout') RETURNING id", (cs_cdf,)).fetchone()[0]
        r_tdc = x("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'Final', 'knockout') RETURNING id", (cs_tdc,)).fetchone()[0]
        r_eo = x("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'Final', 'knockout') RETURNING id", (cs_eo,)).fetchone()[0]
        r_ec = x("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'Final', 'knockout') RETURNING id", (cs_ec,)).fetchone()[0]

        t_fr1 = x("INSERT INTO core.teams(name, country_code) VALUES ('Paris Test', 'FRA') RETURNING id").fetchone()[0]
        t_fr2 = x("INSERT INTO core.teams(name, country_code) VALUES ('Lyon Test', 'FRA') RETURNING id").fetchone()[0]
        t_nat1 = x("INSERT INTO core.teams(name, country_code, is_national) VALUES ('France NT', 'FRA', true) RETURNING id").fetchone()[0]
        t_nat2 = x("INSERT INTO core.teams(name, country_code, is_national) VALUES ('Spain NT', 'ESP', true) RETURNING id").fetchone()[0]
        p1 = x("INSERT INTO core.players(name) VALUES ('Star Test') RETURNING id").fetchone()[0]

        # Tied Euro final in Opta (no shootout stored); open-cups copy holds the 4-3 shootout!
        m_cdf = x("INSERT INTO core.matches(competition_season_id, season_id, round_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2024, %s, '2025-05-24', 'finished', %s, %s, 2, 0, 'opta') RETURNING id", (cs_cdf, r_fin, t_fr1, t_fr2)).fetchone()[0]
        x("INSERT INTO core.matches(competition_season_id, season_id, round_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2024, %s, '2025-01-05', 'finished', %s, %s, 1, 0, 'opta')", (cs_tdc, r_tdc, t_fr1, t_fr2))
        m_eo = x("INSERT INTO core.matches(competition_season_id, season_id, round_id, match_date, status, home_team_id, away_team_id, home_score, away_score, home_score_et, away_score_et, source) VALUES (%s, 2024, %s, '2025-07-10', 'finished', %s, %s, 1, 1, 1, 1, 'opta') RETURNING id", (cs_eo, r_eo, t_nat1, t_nat2)).fetchone()[0]
        x("INSERT INTO core.matches(competition_season_id, season_id, round_id, match_date, status, home_team_id, away_team_id, home_score, away_score, home_score_et, away_score_et, home_penalty_score, away_penalty_score, source) VALUES (%s, 2024, %s, '2025-07-10', 'finished', %s, %s, 1, 1, 1, 1, 4, 3, 'openfootball')", (cs_ec, r_ec, t_nat1, t_nat2))

        x("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played) VALUES (2024, %s, %s, %s, 90), (2024, %s, %s, %s, 90)", (m_cdf, t_fr1, p1, m_eo, t_nat1, p1))

        # Verify read_inputs uses historical 2024 Elo (1800, 1680), ignores unlinked NED top flight,
        # excludes supercup, dedups Euro to Opta, AND lends the 4-3 shootout across providers!
        inputs = award.read_inputs(self.db, 2024)
        self.assertAlmostEqual(inputs["strongest"], 1800.0, places=3)
        self.assertAlmostEqual(inputs["country_leagues"]["FRA"], 1680.0, places=3)
        self.assertNotIn("NED", inputs["country_leagues"], "Unlinked (linked=false) top flight must be excluded from COUNTRY_LEAGUES")
        self.assertNotIn(cs_tdc, inputs["editions"], "Trophée des Champions supercup must be excluded")
        self.assertIn((cs_eo, t_nat1), inputs["teams"])
        self.assertNotIn((cs_ec, t_nat1), inputs["teams"], "Duplicate open-cups Euro must be deduplicated in favour of Opta")
        self.assertEqual(inputs["honoured"][(cs_eo, t_nat1)], ("winner", None), "Cross-provider shootout must resolve Euro winner (0.75, not no_winner 0.45)")

        # 3. Verify fast v2.1 -> v2.2 award-only reread upgrade, settings guard, and mixed-version reference_spreads
        from psycopg.types.json import Jsonb

        v21_settings = {
            **award.settings(),
            "collective_scale_c": 0.85,
            "cup_value": 0.15,
            "national_cups_mode": "auto_league_factor",
        }
        v21_spreads = {
            "individual": [0.0, 10.0],
            "collective": [0.0, 0.2],
            "fair_play": {"winger": [0.0, 1.0, 0.0]},
            "collective_scale": {"mode": "concave_bounded", "c": 0.85, "source": "fixed"},
        }
        lr = x("INSERT INTO agg.level_runs(season_id, version, status, players, settings) VALUES (2024, %s, 'published', 1, '{}'::jsonb) RETURNING id", (level.LEVEL_VERSION,)).fetchone()[0]
        x("INSERT INTO agg.power_runs(season_id, kind, status, method_version, players) VALUES (2024, 'players', 'published', %s, 1)", (power.METHOD_VERSION,))
        ar = x(
            "INSERT INTO agg.award_runs(season_id, version, status, level_run_id, reference_season, players, settings, spreads) "
            "VALUES (2024, %s, 'published', %s, 2024, 1, %s, %s) RETURNING id",
            (award.AWARD_VERSION, lr, Jsonb(v21_settings), Jsonb(v21_spreads)),
        ).fetchone()[0]
        x("""INSERT INTO agg.player_award(season_id, player_id, team_id, position, universe, eligible, linked, top_division, measured,
               individual, collective, card_points, fair_play_minutes, fair_play, z_individual, z_collective, z_fair_play, level, score, rank, run_id)
             VALUES (2024, %s, %s, 'winger', 'men', true, true, true, true, 15.0, 0.0, 0, 90.0, 0.0, 1.5, 0.0, 0.0, 15.0, 50.0, 1, %s)""",
          (p1, t_fr1, ar))

        # 3a. Mixed-settings dependent season 2025 (referencing 2024 while 2024 still holds older collective settings)
        lr25 = x("INSERT INTO agg.level_runs(season_id, version, status, players, settings) VALUES (2025, %s, 'published', 1, '{}'::jsonb) RETURNING id", (level.LEVEL_VERSION,)).fetchone()[0]
        x("INSERT INTO agg.power_runs(season_id, kind, status, method_version, players) VALUES (2025, 'players', 'published', %s, 1)", (power.METHOD_VERSION,))
        ar25 = x(
            "INSERT INTO agg.award_runs(season_id, version, status, level_run_id, reference_season, players, settings, spreads) "
            "VALUES (2025, %s, 'published', %s, 2024, 1, %s, %s) RETURNING id",
            (award.AWARD_VERSION, lr25, Jsonb(v21_settings), Jsonb(v21_spreads)),
        ).fetchone()[0]
        x("""INSERT INTO agg.player_award(season_id, player_id, team_id, position, universe, eligible, linked, top_division, measured,
               individual, collective, card_points, fair_play_minutes, fair_play, z_individual, z_collective, z_fair_play, level, score, rank, run_id)
             VALUES (2025, %s, %s, 'winger', 'men', true, true, true, true, 15.0, 0.0, 0, 90.0, 0.0, 1.5, 0.0, 0.0, 15.0, 50.0, 1, %s)""",
          (p1, t_fr1, ar25))

        # Upgrading 2025 BEFORE 2024 must reuse compatible v2.1 reference spreads -> z_individual stays 1.5 (NOT 0.0)!
        self.assertEqual(award.reread(self.db, 2025), 1)
        zi_25 = float(x("SELECT z_individual FROM agg.player_award WHERE season_id=2025 AND player_id=%s", (p1,)).fetchone()[0])
        self.assertAlmostEqual(zi_25, 1.5, places=4, msg="Mixed-version upgrade must reuse compatible v2.1 reference spreads")

        # 3b. Incompatible individual settings on v2.1 must be rejected by upgradeable() & reread()
        bad_settings = {**v21_settings, "replacement_rate": -12.0}
        x("UPDATE agg.award_runs SET settings = %s WHERE id = %s", (Jsonb(bad_settings), ar))
        self.assertEqual(award.upgradeable(self.db), [])
        self.assertEqual(award.reread(self.db, 2024), 0)
        x("UPDATE agg.award_runs SET settings = %s WHERE id = %s", (Jsonb(v21_settings), ar))

        # 3c. Now upgrade 2024 cleanly and verify v2.2 honours (Euro 0.75 via shootout + Coupe de France)
        self.assertEqual(award.upgradeable(self.db), [2024])
        upgraded = award.reread(self.db, 2024)
        self.assertEqual(upgraded, 1)
        self.assertEqual(award.upgradeable(self.db), [])
        ver = x("SELECT version FROM agg.award_runs WHERE season_id=2024 AND status='published'").fetchone()[0]
        self.assertEqual(ver, award.AWARD_VERSION)
        fams = {r[0]: float(r[1]) for r in x("SELECT coalesce(family, kind), value FROM agg.player_award_honours WHERE season_id=2024 AND player_id=%s", (p1,)).fetchall()}
        self.assertAlmostEqual(fams["euro"], 0.75, places=4)
        self.assertAlmostEqual(fams["national_cup"], 0.10 * award.league_factor(1680.0, 1800.0), places=4)

        # 3d. Dependent run missing its reference marks reference_used=False -> stale() & upgradeable() schedule reread once reference publishes
        x("UPDATE agg.award_runs SET status = 'superseded' WHERE season_id = 2024 AND status = 'published'")
        self.assertEqual(award.reread(self.db, 2025), 1)
        sp_missing = x("SELECT spreads FROM agg.award_runs WHERE season_id=2025 AND status='published'").fetchone()[0]
        self.assertIs(sp_missing.get("reference_used"), False)
        self.assertEqual(award.stale(self.db), [2024])  # 2025 does NOT loop while 2024 is unpublished
        # Restore 2024's upgraded run -> 2025 immediately becomes stale & upgradeable!
        x("UPDATE agg.award_runs SET status = 'published' WHERE id = (SELECT max(id) FROM agg.award_runs WHERE season_id = 2024 AND version = %s)", (award.AWARD_VERSION,))
        self.assertEqual(award.stale(self.db), [2025])
        self.assertEqual(award.upgradeable(self.db), [2025])
        self.assertEqual(award.reread(self.db, 2025), 1)
        self.assertEqual(award.stale(self.db), [])
        self.assertEqual(award.upgradeable(self.db), [])


if __name__ == "__main__":
    unittest.main()
