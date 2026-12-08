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
                conn.execute("DROP SCHEMA IF EXISTS api,ops,agg,core CASCADE")
            conn.close()


if __name__ == "__main__":
    unittest.main()
