"""Red-first tests for Lot 0: additive v11 schema (migration 225) and League Levels v4.1 hotfix."""

from __future__ import annotations

import os
import sys
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "backend" / "ci"))

import db_guardrails  # noqa: E402
from vega import power  # noqa: E402
from vega.panna import catalog as panna_catalog  # noqa: E402

try:
    import psycopg
except ImportError:  # pragma: no cover
    psycopg = None

DSN = os.environ.get("VEGA_V2_MODELS_TEST_DSN") or os.environ.get("VEGA_V2_LOT0_TEST_DSN")


class Lot0LeagueLevelsV41Test(unittest.TestCase):
    """L0-1..L0-7 contracts for League Levels v4.1 and migration 225."""

    def test_l0_1_current_league_means_excludes_relegated_2021_cohort_and_includes_promoted(self):
        # Season 2021: A, B in PL (1); C, D in Championship (2).
        # Season 2025: B was relegated to Championship (2) and dropped to 1500 Elo;
        # C was promoted to PL (1) and rose to 1760 Elo; A stayed in PL at 1900 Elo; D in Champ at 1600.
        m = lambda mid, season, home, away, comp, cup=False, intl=False: (
            mid, season, None, home, away, 1, 0, False, None, comp, cup, intl, None, False
        )
        matches = [
            m(1, 2021, "A", "B", 1),
            m(2, 2021, "C", "D", 2),
            m(3, 2025, "A", "C", 1),
            m(4, 2025, "B", "D", 2),
        ]
        strengths = {"A": 1900.0, "B": 1500.0, "C": 1760.0, "D": 1600.0}

        # Legacy home_leagues drags PL down with relegated B: (1900 + 1500)/2 = 1700.
        legacy = power.league_means(strengths, power.home_leagues(matches))
        self.assertAlmostEqual(legacy[1][0], 1700.0)

        # v4.1 current_league_means reads current season members (A & C for PL, B & D for Champ).
        cur = power.current_league_means(strengths, matches)
        self.assertEqual(cur[1][1], 2)
        self.assertAlmostEqual(cur[1][0], (1900.0 + 1760.0) / 2.0)  # 1830.0, +130 Elo restored!
        self.assertEqual(cur[2][1], 2)
        self.assertAlmostEqual(cur[2][0], (1500.0 + 1600.0) / 2.0)  # 1550.0

    def test_l0_8_a_new_season_s_first_matches_do_not_stand_for_the_league(self):
        # L0-8: twenty clubs play 2025 (club c at 1700 + 10 c, promoted 21 and 22 lower); 2026 opens with club 20 v club 19.
        m = lambda mid, season, home, away, comp=1: (mid, season, None, home, away, 1, 0, False, None, comp, False, False, None, False)
        clubs = list(range(1, 21))
        played_2025 = [m(k, 2025, a, b) for k, (a, b) in enumerate(zip(clubs[::2], clubs[1::2]), 1)]
        strengths = {c: 1700.0 + 10.0 * c for c in range(1, 23)}
        strengths[21], strengths[22] = 1500.0, 1510.0
        whole = sum(strengths[c] for c in clubs) / 20
        opening = played_2025 + [m(100, 2026, 20, 19)]
        # a: one match of the new season, the league is still last season's twenty clubs (not the two that played).
        self.assertEqual(power.current_league_means(strengths, opening)[1], (whole, 20))
        # a: fourteen clubs of twenty seen (70 %): still last season's.
        partly = opening + [m(101 + k, 2026, a, b) for k, (a, b) in enumerate(((18, 17), (16, 15), (14, 13), (12, 11), (10, 9), (8, 7)))]
        self.assertEqual(power.current_league_means(strengths, partly)[1], (whole, 20))
        # b: sixteen seen (80 %), two of them promoted: the new season's clubs, as v4.1 reads them.
        wide = partly + [m(110, 2026, 21, 22)]
        new = [20, 19, 18, 17, 16, 15, 14, 13, 12, 11, 10, 9, 8, 7, 21, 22]
        mean, count = power.current_league_means(strengths, wide)[1]
        self.assertEqual(count, 16)
        self.assertAlmostEqual(mean, sum(strengths[c] for c in new) / 16)
        # c: a league with one season in the base keeps its clubs seen so far.
        self.assertEqual(power.current_league_means(strengths, [m(1, 2026, 1, 2)])[1], ((strengths[1] + strengths[2]) / 2, 2))
        # e: the previous season is the latest earlier one in the base, not the year before.
        skipped = [m(k, 2023, a, b) for k, (a, b) in enumerate(zip(clubs[::2], clubs[1::2]), 1)] + [m(100, 2026, 20, 19)]
        self.assertEqual(power.current_league_means(strengths, skipped)[1], (whole, 20))
        self.assertEqual(power.SEASON_OPEN_SHARE, 0.75)

    def test_l0_8d_a_latest_season_barely_begun_is_written_at_the_league_s_standing_level(self):
        m = lambda mid, season, home, away, comp=1: (mid, season, None, home, away, 1, 0, False, None, comp, False, False)
        clubs = list(range(1, 21))
        played = [m(k, 2024, a, b) for k, (a, b) in enumerate(zip(clubs[:10], clubs[10:]), 1)]            # 20 clubs
        played += [m(20 + k, 2025, a, b) for k, (a, b) in enumerate(zip(clubs[::2], clubs[1::2]), 1)]     # 20 clubs
        opening = played + [m(100, 2026, 20, 19)]
        rows = list(power.elo_updates(opening))
        seasons = power.league_seasons(rows, opening)
        self.assertEqual(seasons[(1, 2025)][1], 20)
        # d: 2026 is written at the league's level as it stands, last season's twenty clubs at their strengths now,
        # the number agg.league_levels gets (not the mean of the two clubs that played).
        strengths = {team: after for _, team, _, _, _, after, _, _ in rows}
        standing = power.current_league_means(strengths, opening)[1]
        self.assertEqual(standing[1], 20)
        self.assertEqual(seasons[(1, 2026)][1], 20)
        self.assertAlmostEqual(seasons[(1, 2026)][0], standing[0])
        self.assertNotAlmostEqual(seasons[(1, 2026)][0], (strengths[20] + strengths[19]) / 2, places=3)
        # g: no opening level for it yet; the seasons before keep theirs.
        openings = power.league_seasons_opening(rows, opening)
        self.assertNotIn((1, 2026), openings)
        self.assertEqual(openings[(1, 2025)][1], 20)
        # An earlier season is written whatever its size: 2024 cut down to two clubs stays.
        thin = [m(1, 2024, 1, 2)] + played[10:]
        self.assertEqual(power.league_seasons(list(power.elo_updates(thin)), thin)[(1, 2024)][1], 2)
        # Wide enough (sixteen of twenty), the latest season has its row.
        wide = opening + [m(101 + k, 2026, a, b) for k, (a, b) in enumerate(((18, 17), (16, 15), (14, 13), (12, 11), (10, 9), (8, 7), (6, 5)))]
        wide_rows = list(power.elo_updates(wide))
        self.assertEqual(power.league_seasons(wide_rows, wide)[(1, 2026)][1], 16)
        self.assertEqual(power.league_seasons_opening(wide_rows, wide)[(1, 2026)][1], 16)

    def test_l0_8f_a_league_cut_down_opens_on_its_matches_played(self):
        m = lambda mid, season, home, away, comp=1: (mid, season, None, home, away, 1, 0, False, None, comp, False, False)
        before = [m(k, 2025, a, b) for k, (a, b) in enumerate(zip(range(1, 19, 2), range(2, 19, 2)), 1)]  # 18 clubs
        kept = list(range(1, 13))                                                                         # 12 stay (67 %)
        rounds = lambda n: [m(100 + 10 * r + k, 2026, a, b)                                               # noqa: E731
                            for r in range(n) for k, (a, b) in enumerate(zip(kept[:6], kept[6:][r % 6:] + kept[6:][:r % 6]))]
        strengths = {c: 1500.0 + 10.0 * c for c in range(1, 19)}
        whole = sum(strengths.values()) / 18
        # Three rounds (12 clubs, 18 matches, three each): still last season's eighteen.
        self.assertEqual(power.current_league_means(strengths, before + rounds(3))[1], (whole, 18))
        # The fourth round (24 matches, four each): the twelve clubs the league now has.
        mean, count = power.current_league_means(strengths, before + rounds(4))[1]
        self.assertEqual(count, 12)
        self.assertAlmostEqual(mean, sum(strengths[c] for c in kept) / 12)
        played = before + rounds(4)
        self.assertEqual(power.league_seasons(list(power.elo_updates(played)), played)[(1, 2026)][1], 12)
        self.assertEqual(power.SEASON_OPEN_MATCHES, 4)

    def test_l0_2_is_non_league_competition_blocks_domestic_cups_when_kind_null_and_preserves_all_real_leagues(self):
        # Every known domestic cup, league cup, supercup, and international tournament MUST be excluded even with kind=None.
        must_exclude = [
            "FA Cup",
            "EFL Cup",
            "Carabao Cup",
            "League Cup",
            "Coupe de France",
            "Coupe de la Ligue",
            "Coppa Italia",
            "Copa del Rey",
            "Taça da Liga",
            "Taça de Portugal",
            "DFB-Pokal",
            "DFB Pokal",
            "KNVB Beker",
            "Supercopa de España",
            "Supercoppa Italiana",
            "Trophée des Champions",
            "FA Community Shield",
            "UEFA Super Cup",
            "UEFA Champions League",
            "UEFA Europa League",
            "UEFA Conference League",
            "FIFA Club World Cup",
            "Copa Libertadores",
            "Copa Sudamericana",
            "World Cup",
            "UEFA Euro",
            "Africa Cup of Nations",
            "UEFA Nations League",
            "Magyar Kupa",
            "Svenska Cupen",
            "Coupe des valeurs",
        ]
        for name in must_exclude:
            with self.subTest(excluded=name):
                self.assertTrue(
                    power.is_non_league_competition(name),
                    f"Expected {name!r} to be classified as non-league when kind is NULL",
                )

        # Every real domestic league in panna/catalog.py MUST remain a league (0 false positives!).
        for opta_key, entry in panna_catalog.COMPETITIONS.items():
            canonical_name, country, kind, _tier, _cal, _intl, aliases = entry
            if kind == "league":
                for nm in (canonical_name, *aliases):
                    with self.subTest(league=opta_key, name=nm):
                        self.assertFalse(
                            power.is_non_league_competition(nm, country_code=country),
                            f"False positive: real league {nm!r} ({opta_key}) flagged as non-league",
                        )
            elif kind in ("cup", "international"):
                with self.subTest(non_league=opta_key, name=canonical_name):
                    self.assertTrue(
                        power.is_non_league_competition(canonical_name, kind=None, country_code=country),
                        f"Missed non-league catalog competition {canonical_name!r} ({opta_key}) when kind is NULL",
                    )

        # Explicit kind='league' (non-international) is always respected.
        self.assertFalse(power.is_non_league_competition("Custom Cup League", kind="league"))
        # Explicit is_international=True is always non-league.
        self.assertTrue(power.is_non_league_competition("Premier League", kind="league", is_international=True))

    def test_l0_2b_domestic_cup_with_null_kind_excluded_from_home_leagues_current_means_and_seasons(self):
        # 15-tuple row (matching updated ELO_MATCHES where col 14 carries competition name when kind IS NULL)
        matches = [
            (1, 2025, None, "PSG", "OM", 2, 1, False, None, 10, False, False, None, False, "Ligue 1"),
            (2, 2025, None, "PSG", "OM", 3, 0, False, None, 99, False, False, None, False, "Coupe de France"),
            (3, 2025, None, "BEN", "POR", 1, 0, False, None, 20, False, False, None, False, "Primeira Liga"),
            (4, 2025, None, "BEN", "POR", 2, 2, False, None, 98, False, False, None, False, "Taça da Liga"),
        ]
        hl = power.home_leagues(matches)
        self.assertEqual(set(hl.values()), {10, 20})
        rows = list(power.elo_updates(matches))
        seasons = power.league_seasons(rows, matches)
        self.assertEqual({comp for comp, _ in seasons}, {10, 20})
        strengths = {team: after for _, team, _, _, _, after, _, _ in rows}
        cur = power.current_league_means(strengths, matches)
        self.assertEqual(set(cur), {10, 20})

    def test_l0_3_league_seasons_opening_captures_pre_season_elo_before_first_match(self):
        m = lambda mid, season, home, away, comp: (mid, season, None, home, away, 2, 0, False, None, comp, False, False)
        matches = [
            m(1, 2024, "A", "B", 1),
            m(2, 2025, "A", "B", 1),
            m(3, 2025, "B", "A", 1),
        ]
        rows = list(power.elo_updates(matches))
        opening = power.league_seasons_opening(rows, matches)
        # Season 2024 opens at initial 1500 for both A and B.
        self.assertAlmostEqual(opening[(1, 2024)][0], 1500.0)
        # Season 2025 opens at A and B's Elo BEFORE their first 2025 match (after match 1),
        # which differs from end-of-season 2025 if clubs also played inter-league matches.
        first_2025 = {}
        for _, team, season, _, before, _, _, _ in rows:
            if season == 2025:
                first_2025.setdefault(team, before)
        self.assertAlmostEqual(opening[(1, 2025)][0], (first_2025["A"] + first_2025["B"]) / 2.0)

    def test_l0_4_prior_only_league_without_links_or_movers_is_never_measured(self):
        self.assertFalse(power.is_measured_league(30.0, links=0, movers=0, was_measured=False))
        self.assertFalse(power.is_measured_league(30.0, links=0, movers=0, was_measured=True))
        self.assertTrue(power.is_measured_league(44.0, links=5, movers=0, was_measured=False))
        self.assertTrue(power.is_measured_league(44.0, links=0, movers=3, was_measured=False))
        self.assertFalse(power.is_measured_league(48.0, links=10, movers=2, was_measured=False))
        self.assertTrue(power.is_measured_league(48.0, links=10, movers=2, was_measured=True))
        self.assertFalse(power.is_measured_league(53.0, links=10, movers=2, was_measured=True))

    def test_l0_6_migration_225_exists_covers_required_columns_and_passes_db_guardrails(self):
        mig = ROOT / "backend/sql/225_vega_models_v11_schema.sql"
        self.assertTrue(mig.exists(), f"Missing Lot 0 migration: {mig}")
        sql = mig.read_text(encoding="utf-8")
        # Must pass all static DB guardrails M1..M5 (lock_timeout <= 3s, NOT -- vega:online with ALTER TABLE)
        violations = db_guardrails.check_migration_text(str(mig.relative_to(ROOT)), sql)
        self.assertEqual(violations, [], "\n".join(v.format() for v in violations))
        self.assertNotIn("-- vega:online", sql)
        self.assertIn("SET LOCAL lock_timeout = '3s';", sql)
        for required in (
            "is_international",
            "is_women",
            "gender",
            "tie_format",
            "tie_leg",
            "tie_key",
            "elo_own_pre",
            "elo_opp_pre",
            "ref_version",
            "engine_version",
            "cutoff_at",
            "opening_level",
            "api.round_season_race",
            "api.league_level_seasons",
        ):
            self.assertIn(required, sql, f"Missing {required} in migration 225")


@unittest.skipUnless(DSN and psycopg is not None, "VEGA_V2_MODELS_TEST_DSN required for live PG E2E")
class Lot0LivePgE2ETest(unittest.TestCase):
    """End-to-end PostgreSQL verification of migration 225 + League Levels v4.1 refresh_elo."""

    def test_l0_e2e_refresh_elo_excludes_null_kind_cup_uses_current_members_and_exposes_api_views(self):
        with psycopg.connect(DSN, autocommit=True) as probe:
            has_schema = probe.execute("SELECT to_regclass('core.competitions') IS NOT NULL").fetchone()[0]
        if not has_schema:
            from template_base import fresh

            conn = fresh(DSN)
            own_fresh = True
        else:
            conn = psycopg.connect(DSN, autocommit=True)
            own_fresh = False
        try:
            # Isolated synthetic IDs well above normal test ranges, cleaned up in finally
            c_pl, c_ch, c_cup, c_wom = 98001, 98002, 98003, 98004
            t_a, t_b, t_c, t_d, t_w1, t_w2 = 98101, 98102, 98103, 98104, 98105, 98106
            cs_pl21, cs_ch21, cs_pl25, cs_ch25, cs_cup25, cs_w25 = 98201, 98202, 98203, 98204, 98205, 98206
            m_ids = list(range(98301, 98309))
            try:
                with conn.transaction():
                    conn.execute("INSERT INTO core.countries(code, name_fr) VALUES ('ENG', 'Angleterre'), ('FRA', 'France') ON CONFLICT DO NOTHING")
                    conn.execute("INSERT INTO core.seasons(id, label) VALUES (2021, '2021/2022'), (2025, '2025/2026') ON CONFLICT DO NOTHING")
                    conn.execute(
                        """INSERT INTO core.competitions(id, name, country_code, kind, is_international, is_women, gender) VALUES
                           (%s, 'Premier League', 'ENG', NULL, false, false, 'men'),
                           (%s, 'Championship', 'ENG', NULL, false, false, 'men'),
                           (%s, 'FA Cup', 'ENG', NULL, false, false, 'men'),
                           (%s, 'Women''s Super League', 'ENG', NULL, false, true, 'women')
                           ON CONFLICT (id) DO NOTHING""",
                        (c_pl, c_ch, c_cup, c_wom),
                    )
                    conn.execute(
                        """INSERT INTO core.teams(id, name, country_code, is_national, is_women, gender) VALUES
                           (%s, 'Club A', 'ENG', false, false, 'men'),
                           (%s, 'Club B', 'ENG', false, false, 'men'),
                           (%s, 'Club C', 'ENG', false, false, 'men'),
                           (%s, 'Club D', 'ENG', false, false, 'men'),
                           (%s, 'Women 1', 'ENG', false, true, 'women'),
                           (%s, 'Women 2', 'ENG', false, true, 'women')
                           ON CONFLICT (id) DO NOTHING""",
                        (t_a, t_b, t_c, t_d, t_w1, t_w2),
                    )
                    conn.execute(
                        """INSERT INTO core.competition_seasons(id, competition_id, season_id) VALUES
                           (%s, %s, 2021), (%s, %s, 2021),
                           (%s, %s, 2025), (%s, %s, 2025),
                           (%s, %s, 2025), (%s, %s, 2025)
                           ON CONFLICT (id) DO NOTHING""",
                        (cs_pl21, c_pl, cs_ch21, c_ch, cs_pl25, c_pl, cs_ch25, c_ch, cs_cup25, c_cup, cs_w25, c_wom),
                    )
                    # Matches:
                    # 2021: A beats B in PL; C beats D in Champ
                    # 2025: B relegated to Champ (loses twice to D), C promoted to PL (draws A),
                    #       FA Cup (kind IS NULL!) A beats D; WSL W1 beats W2.
                    fixtures = [
                        (98301, cs_pl21, 2021, date(2021, 1, 10), datetime(2021, 1, 10, 15, tzinfo=timezone.utc), t_a, t_b, 3, 0),
                        (98302, cs_ch21, 2021, date(2021, 1, 11), datetime(2021, 1, 11, 15, tzinfo=timezone.utc), t_c, t_d, 2, 0),
                        (98303, cs_pl25, 2025, date(2025, 1, 10), datetime(2025, 1, 10, 15, tzinfo=timezone.utc), t_a, t_c, 1, 1),
                        (98304, cs_ch25, 2025, date(2025, 1, 11), datetime(2025, 1, 11, 15, tzinfo=timezone.utc), t_d, t_b, 2, 0),
                        (98305, cs_ch25, 2025, date(2025, 1, 18), datetime(2025, 1, 18, 15, tzinfo=timezone.utc), t_b, t_d, 0, 2),
                        (98306, cs_cup25, 2025, date(2025, 1, 25), datetime(2025, 1, 25, 15, tzinfo=timezone.utc), t_a, t_d, 2, 1),
                        (98307, cs_w25, 2025, date(2025, 1, 20), datetime(2025, 1, 20, 15, tzinfo=timezone.utc), t_w1, t_w2, 1, 0),
                    ]
                    for mid, csid, sid, mdate, ko, h, a, hs, as_ in fixtures:
                        conn.execute(
                            """INSERT INTO core.matches(id, competition_season_id, season_id, match_date, kickoff_at, status,
                                 home_team_id, away_team_id, home_score, away_score, source)
                               VALUES (%s,%s,%s,%s,%s,'finished',%s,%s,%s,%s,'pitchapi')
                               ON CONFLICT (id) DO NOTHING""",
                            (mid, csid, sid, mdate, ko, h, a, hs, as_),
                        )
                    conn.execute(
                        """INSERT INTO core.match_ties(match_id, tie_format, tie_leg, tie_key)
                           VALUES (%s, 'single_leg', NULL, 'lot0-cup-tie')
                           ON CONFLICT (match_id) DO NOTHING""",
                        (98306,),
                    )

                # Execute full refresh_elo against PostgreSQL!
                power.refresh_elo(conn)

                levels = {
                    r[0]: (r[1], r[2], r[3])
                    for r in conn.execute(
                        "SELECT competition_id, level, teams, universe FROM agg.league_levels WHERE competition_id = ANY(%s)",
                        ([c_pl, c_ch, c_cup, c_wom],),
                    ).fetchall()
                }
                # 1. FA Cup (kind IS NULL) MUST NOT appear in agg.league_levels!
                self.assertNotIn(c_cup, levels)
                # 2. Women's Super League (via core.competitions.is_women=true, NOT hardcoded WOMEN!) MUST be universe='women'
                self.assertIn(c_wom, levels)
                self.assertEqual(levels[c_wom][2], "women")
                # 3. PL level MUST equal mean(current Elo of A & C), NOT A & relegated B!
                team_elo = {
                    r[0]: r[1]
                    for r in conn.execute(
                        "SELECT DISTINCT ON (team_id) team_id, elo_after FROM agg.team_elo WHERE team_id = ANY(%s) ORDER BY team_id, kickoff_at DESC, match_id DESC",
                        ([t_a, t_b, t_c, t_d],),
                    ).fetchall()
                }
                expected_pl = (team_elo[t_a] + team_elo[t_c]) / 2.0
                stale_pl = (team_elo[t_a] + team_elo[t_b]) / 2.0
                self.assertGreater(expected_pl, stale_pl + 10.0)
                self.assertAlmostEqual(levels[c_pl][0], expected_pl, places=3)

                # 4. api.league_level_seasons exposes opening_level and api.round_season_race exposes v11 columns!
                season_row = conn.execute(
                    "SELECT level, opening_level FROM api.league_level_seasons WHERE competition_key = %s AND season_id = 2025",
                    (c_pl,),
                ).fetchone()
                self.assertIsNotNone(season_row)
                self.assertIsNotNone(season_row[1])
                cols = [d.name for d in conn.execute("SELECT * FROM api.round_season_race LIMIT 0").description]
                for col in ("level", "score", "role", "engine_version", "ref_version", "cutoff_at"):
                    self.assertIn(col, cols)
            finally:
                with conn.transaction():
                    conn.execute("DELETE FROM agg.league_level_seasons WHERE competition_id = ANY(%s)", ([c_pl, c_ch, c_cup, c_wom],))
                    conn.execute("DELETE FROM agg.league_levels WHERE competition_id = ANY(%s)", ([c_pl, c_ch, c_cup, c_wom],))
                    conn.execute("DELETE FROM agg.team_power WHERE team_id = ANY(%s)", ([t_a, t_b, t_c, t_d, t_w1, t_w2],))
                    conn.execute("DELETE FROM agg.team_elo WHERE match_id = ANY(%s)", (m_ids,))
                    conn.execute("DELETE FROM core.matches WHERE id = ANY(%s)", (m_ids,))
                    conn.execute("DELETE FROM core.competition_seasons WHERE id = ANY(%s)", ([cs_pl21, cs_ch21, cs_pl25, cs_ch25, cs_cup25, cs_w25],))
                    conn.execute("DELETE FROM core.teams WHERE id = ANY(%s)", ([t_a, t_b, t_c, t_d, t_w1, t_w2],))
                    conn.execute("DELETE FROM core.competitions WHERE id = ANY(%s)", ([c_pl, c_ch, c_cup, c_wom],))
        finally:
            if own_fresh:
                conn.execute("DROP SCHEMA IF EXISTS ml_shadow,api,ops,agg,core CASCADE")
            conn.close()

    def test_l0_8_e2e_a_season_barely_begun_is_read_on_the_league_s_clubs(self):
        """L0-8 through refresh_elo and the API views: four clubs play the league's 2021 season, two of them its only
        2025 match so far. The league stays read on its four clubs; the 2025 row says the same and has no opening level."""
        with psycopg.connect(DSN, autocommit=True) as probe:
            has_schema = probe.execute("SELECT to_regclass('core.competitions') IS NOT NULL").fetchone()[0]
        if not has_schema:
            from template_base import fresh

            conn = fresh(DSN)
            own_fresh = True
        else:
            conn = psycopg.connect(DSN, autocommit=True)
            own_fresh = False
        league, clubs, editions, games = 98501, [98511, 98512, 98513, 98514], [98521, 98522], [98531, 98532, 98533]
        try:
            try:
                with conn.transaction():
                    conn.execute("INSERT INTO core.countries(code, name_fr) VALUES ('ENG', 'Angleterre') ON CONFLICT DO NOTHING")
                    conn.execute("INSERT INTO core.seasons(id, label) VALUES (2021, '2021/2022'), (2025, '2025/2026') ON CONFLICT DO NOTHING")
                    conn.execute(
                        "INSERT INTO core.competitions(id, name, country_code, kind, is_international, is_women, gender) "
                        "VALUES (%s, 'League Two', 'ENG', NULL, false, false, 'men')", (league,))
                    for club in clubs:
                        conn.execute(
                            "INSERT INTO core.teams(id, name, country_code, is_national, is_women, gender) VALUES (%s, %s, 'ENG', false, false, 'men')",
                            (club, f"Club {club}"))
                    conn.execute("INSERT INTO core.competition_seasons(id, competition_id, season_id) VALUES (%s, %s, 2021), (%s, %s, 2025)",
                                 (editions[0], league, editions[1], league))
                    fixtures = [
                        (games[0], editions[0], 2021, datetime(2021, 9, 10, 15, tzinfo=timezone.utc), clubs[0], clubs[2], 3, 0),
                        (games[1], editions[0], 2021, datetime(2021, 9, 11, 15, tzinfo=timezone.utc), clubs[1], clubs[3], 2, 0),
                        (games[2], editions[1], 2025, datetime(2025, 8, 8, 19, tzinfo=timezone.utc), clubs[0], clubs[1], 1, 0),
                    ]
                    for mid, edition, season, kickoff, home, away, hs, as_ in fixtures:
                        conn.execute(
                            """INSERT INTO core.matches(id, competition_season_id, season_id, match_date, kickoff_at, status,
                                 home_team_id, away_team_id, home_score, away_score, source)
                               VALUES (%s,%s,%s,%s,%s,'finished',%s,%s,%s,%s,'pitchapi')""",
                            (mid, edition, season, kickoff.date(), kickoff, home, away, hs, as_))

                power.refresh_elo(conn)

                elo = dict(conn.execute(
                    "SELECT DISTINCT ON (team_id) team_id, elo_after FROM agg.team_elo WHERE team_id = ANY(%s) ORDER BY team_id, kickoff_at DESC, match_id DESC",
                    (clubs,)).fetchall())
                self.assertEqual(set(elo), set(clubs))
                four = sum(elo.values()) / 4
                two = (elo[clubs[0]] + elo[clubs[1]]) / 2
                self.assertGreater(two, four + 5.0)  # the two that played 2025 are the two that won in 2021 (+9.3 Elo here)
                level, teams = conn.execute("SELECT level, teams FROM agg.league_levels WHERE competition_id = %s", (league,)).fetchone()
                self.assertEqual(teams, 4)
                self.assertAlmostEqual(level, four, places=3)
                rows = {season: (lvl, opening) for season, lvl, opening in conn.execute(
                    "SELECT season_id, level, opening_level FROM api.league_level_seasons WHERE competition_key = %s", (league,)).fetchall()}
                self.assertEqual(set(rows), {2021, 2025})
                self.assertAlmostEqual(rows[2025][0], level, places=3)   # the season's row and the league's level agree
                self.assertIsNone(rows[2025][1])                         # no opening level of two clubs
                self.assertIsNotNone(rows[2021][1])
                self.assertEqual(conn.execute(
                    "SELECT teams FROM agg.league_level_seasons WHERE competition_id = %s AND season_id = 2025", (league,)).fetchone()[0], 4)
            finally:
                with conn.transaction():
                    conn.execute("DELETE FROM agg.league_level_seasons WHERE competition_id = %s", (league,))
                    conn.execute("DELETE FROM agg.league_levels WHERE competition_id = %s", (league,))
                    conn.execute("DELETE FROM agg.team_power WHERE team_id = ANY(%s)", (clubs,))
                    conn.execute("DELETE FROM agg.team_elo WHERE match_id = ANY(%s)", (games,))
                    conn.execute("DELETE FROM core.matches WHERE id = ANY(%s)", (games,))
                    conn.execute("DELETE FROM core.competition_seasons WHERE id = ANY(%s)", (editions,))
                    conn.execute("DELETE FROM core.teams WHERE id = ANY(%s)", (clubs,))
                    conn.execute("DELETE FROM core.competitions WHERE id = %s", (league,))
        finally:
            if own_fresh:
                conn.execute("DROP SCHEMA IF EXISTS ml_shadow,api,ops,agg,core CASCADE")
            conn.close()


if __name__ == "__main__":
    unittest.main()
