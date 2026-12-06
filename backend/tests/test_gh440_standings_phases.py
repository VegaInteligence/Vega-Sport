"""Failing-first tests for GH #440 / VI-226 (Case 2 — Multi-Phase & Split League Standings):
- FM-PH-1: Veikkausliiga real widget fixture (regular + Title Play-offs + Relegation Play-offs via promo_name)
- FM-PH-2: Besta deild & 3-way split normalization + reset/halved split support
- FM-PH-3: Primera A Colombia chronological Apertura/Clausura + named Group 1 / Group 2 verification
- FM-PH-4: Mid-season transition from single-phase (stage IS NULL) to multi-phase (regular + playoffs)
- FM-PH-5: Unprovable / corrupted unnamed duplicate tables still refused with DUPLICATE_GROUP
- FM-PH-6: Rank-conflict withholding (159, 43b..43h) preserved & enforced per (stage, group_name)
- FM-PH-7: Multi-phase SportScore authority preserved against flat agg.standings
- FM-PH-8: Single-phase /api/standings byte-for-byte compatible (no stage key); multi-phase orders active phase first
Written strictly BEFORE implementation per AGENTS.md testing discipline.
"""

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from prerequisites import required
from vega import sources
from vega.sources import SourceError, sportscore

try:
    import psycopg
except ImportError:
    psycopg = None

DSN = os.environ.get("VEGA_V2_SOURCES_TEST_DSN")
FIXTURES = ROOT / "tests" / "fixtures" / "sportscore"
VEIKKAUS_WIDGET = json.loads((FIXTURES / "veikkausliiga-widget-2026-11-19.json").read_text(encoding="utf-8"))["answer"]
NODE_READY = bool(shutil.which("node")) and (ROOT / "api" / "node_modules" / "pg").is_dir()
NOW = datetime(2026, 12, 6, 12, 0, 0, tzinfo=timezone.utc)


def http(dsn, paths):
    payload = [{"path": p} if isinstance(p, str) else p for p in paths]
    out = subprocess.run(
        ["node", str(ROOT / "tests" / "read_http.mjs"), dsn, json.dumps(payload)],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(out.stdout)


class GH440PhaseResolutionUnitTests(unittest.TestCase):
    def test_fm_ph_1_veikkausliiga_widget_resolves_regular_and_playoff_groups(self):
        """Real captured Veikkausliiga widget must resolve into regular (12) + playoffs Title/Relegation (6+6)."""
        parsed = sportscore.parse(VEIKKAUS_WIDGET, "finnish-veikkausliiga")
        resolved = sportscore.resolve_phases(parsed)
        keys = [(stage, group, len(rows)) for stage, group, rows in resolved]
        self.assertEqual(
            keys,
            [
                ("regular", None, 12),
                ("playoffs", "Title Play-offs", 6),
                ("playoffs", "Relegation Play-offs", 6),
            ],
        )

    def test_fm_ph_2_besta_deild_spelling_and_three_way_split(self):
        """Besta deild ('Relegation Playoffs' spelling) and 3-way splits resolve deterministically from promo_name."""
        def make_row(pos, team, p, pts, promo=""):
            return {
                "pos": pos, "team": team, "p": p, "w": pts // 3, "d": pts % 3,
                "l": p - (pts // 3) - (pts % 3), "gf": p, "ga": p // 2, "pts": pts,
                "promo_name": promo,
            }

        payload = {
            "sport": "football",
            "competition_slug": "iceland-besta-deild-karla",
            "tables": [
                {
                    "group": "",
                    "rows": [
                        make_row(1, "Alpha", 22, 50, "Title Play-offs"),
                        make_row(2, "Beta", 22, 46, "Title Play-offs"),
                        make_row(3, "Gamma", 22, 40, "Europe Play-offs"),
                        make_row(4, "Delta", 22, 36, "Europe Play-offs"),
                        make_row(5, "Epsilon", 22, 24, "Relegation Playoffs"),
                        make_row(6, "Zeta", 22, 18, "Relegation Playoffs"),
                    ],
                },
                {
                    "group": "",
                    "rows": [
                        make_row(1, "Alpha", 27, 62, "UEFA qualifying"),
                        make_row(2, "Beta", 27, 55, "UEFA ECL"),
                    ],
                },
                {
                    "group": "",
                    "rows": [
                        make_row(1, "Gamma", 27, 48, "UEFA ECL play-offs"),
                        make_row(2, "Delta", 27, 44, ""),
                    ],
                },
                {
                    "group": "",
                    "rows": [
                        make_row(1, "Epsilon", 27, 30, ""),
                        make_row(2, "Zeta", 27, 22, "Relegation"),
                    ],
                },
            ],
        }
        resolved = sportscore.resolve_phases(sportscore.parse(payload, "iceland-besta-deild-karla"))
        self.assertEqual(
            [(stage, group, len(rows)) for stage, group, rows in resolved],
            [
                ("regular", None, 6),
                ("playoffs", "Title Play-offs", 2),
                ("playoffs", "Europe Play-offs", 2),
                ("playoffs", "Relegation Play-offs", 2),
            ],
        )

    def test_fm_ph_5_unprovable_unnamed_tables_still_refused_with_duplicate_group(self):
        """Unnamed multi-table payloads without valid promo_name partition MUST STILL fail with DUPLICATE_GROUP."""
        def row(pos, team, p, pts, promo=""):
            return {"pos": pos, "team": team, "p": p, "w": 1, "d": 0, "l": p - 1, "gf": 2, "ga": 1, "pts": pts, "promo_name": promo}

        # Case A: missing promo_name on table[0]
        no_promo = {
            "sport": "football",
            "competition_slug": "x",
            "tables": [
                {"group": "", "rows": [row(1, "A", 10, 20), row(2, "B", 10, 18), row(3, "C", 10, 12), row(4, "D", 10, 9)]},
                {"group": "", "rows": [row(1, "A", 14, 28), row(2, "B", 14, 24)]},
                {"group": "", "rows": [row(1, "C", 14, 18), row(2, "D", 14, 14)]},
            ],
        }
        with self.assertRaises(SourceError) as caught:
            sportscore.check(sportscore.resolve_phases(sportscore.parse(no_promo, "x")))
        self.assertEqual(caught.exception.code, "DUPLICATE_GROUP")

        # Case B: overlapping clubs between two split groups
        overlap = {
            "sport": "football",
            "competition_slug": "x",
            "tables": [
                {
                    "group": "",
                    "rows": [
                        row(1, "A", 10, 20, "Title Play-offs"),
                        row(2, "B", 10, 18, "Title Play-offs"),
                        row(3, "C", 10, 12, "Relegation Play-offs"),
                        row(4, "D", 10, 9, "Relegation Play-offs"),
                    ],
                },
                {"group": "", "rows": [row(1, "A", 14, 28), row(2, "B", 14, 24)]},
                {"group": "", "rows": [row(1, "B", 14, 20), row(2, "C", 14, 18)]},
            ],
        }
        with self.assertRaises(SourceError) as caught2:
            sportscore.check(sportscore.resolve_phases(sportscore.parse(overlap, "x")))
        self.assertEqual(caught2.exception.code, "DUPLICATE_GROUP")


@required(DSN and psycopg and NODE_READY, "requires VEGA_V2_SOURCES_TEST_DSN, psycopg, node and backend/api/node_modules")
class GH440StandingsPhasesDatabaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from template_base import fresh
        from vega.store import Store

        target = urlparse(DSN)
        if target.hostname not in ("localhost", "127.0.0.1", "::1") or target.path != "/vega_v2_sources_test":
            raise RuntimeError("dedicated local sources DB required")
        cls.db = fresh(DSN)
        with cls.db.transaction():
            Store(cls.db).season("2025/2026")
            Store(cls.db).season("2026/2027")

    @classmethod
    def tearDownClass(cls):
        cls.db.execute("DROP SCHEMA IF EXISTS api,ops,agg,core CASCADE")
        cls.db.close()

    def _cleanup_comp(self, comp_id, cs_ids, team_ids):
        with self.db.transaction():
            for cs in cs_ids:
                self.db.execute("DELETE FROM core.standings_official WHERE competition_season_id = %s", (cs,))
                self.db.execute("DELETE FROM agg.standings WHERE competition_season_id = %s", (cs,))
                self.db.execute("DELETE FROM core.matches WHERE competition_season_id = %s", (cs,))
                self.db.execute("DELETE FROM core.rounds WHERE competition_season_id = %s", (cs,))
                self.db.execute("DELETE FROM core.team_seasons WHERE competition_season_id = %s", (cs,))
                self.db.execute("DELETE FROM ops.resource_versions WHERE resource_id = %s", (cs,))
                self.db.execute("DELETE FROM core.competition_seasons WHERE id = %s", (cs,))
            self.db.execute("DELETE FROM ops.source_runs WHERE source = 'sportscore'")
            self.db.execute("DELETE FROM ops.parse_failures WHERE global_key LIKE 'standings:%%' OR competition_season_id = ANY(%s)", (cs_ids,))
            self.db.execute("DELETE FROM core.provider_ids WHERE entity_type = 'competition' AND entity_id = %s", (comp_id,))
            self.db.execute("DELETE FROM core.competitions WHERE id = %s", (comp_id,))
            for tid in team_ids:
                self.db.execute("DELETE FROM core.entity_names WHERE entity_type = 'team' AND entity_id = %s", (tid,))
                self.db.execute("DELETE FROM core.provider_ids WHERE entity_type = 'team' AND entity_id = %s", (tid,))
                self.db.execute("DELETE FROM core.teams WHERE id = %s", (tid,))

    def test_fm_ph_1_4_7_8_veikkausliiga_e2e_ingestion_transition_and_api(self):
        """E2E: Veikkausliiga transitions from stage IS NULL (22J) -> multi-phase split (regular + playoffs)
        and /api/standings serves playoffs first, then regular, staying authoritative over flat agg.standings."""
        from vega.store import connect_local

        comp_id, cs_id = 94401, 944010
        key = "l_3Ci5Cg"
        reg_rows = VEIKKAUS_WIDGET["tables"][0]["rows"]
        team_ids = [944100 + i for i in range(len(reg_rows))]
        self.addCleanup(self._cleanup_comp, comp_id, [cs_id], team_ids)

        with self.db.transaction():
            self.db.execute("INSERT INTO core.countries(code) VALUES ('FIN') ON CONFLICT DO NOTHING")
            self.db.execute("INSERT INTO core.competitions(id, name, kind, country_code) VALUES (%s, 'Veikkausliiga', 'league', 'FIN')", (comp_id,))
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('competition', 'pitchapi', %s, %s, true)", (key, comp_id))
            self.db.execute("INSERT INTO core.competition_seasons(id, competition_id, season_id, native_label, is_current) VALUES (%s, %s, 2026, '2026', true)", (cs_id, comp_id))
            for idx, (tid, row) in enumerate(zip(team_ids, reg_rows)):
                self.db.execute("INSERT INTO core.teams(id, name, country_code) VALUES (%s, %s, 'FIN')", (tid, row["team"]))
                self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('team', 'pitchapi', %s, %s, true)", (f"t_vk{idx:04d}", tid))
                self.db.execute("INSERT INTO core.team_seasons(competition_season_id, team_id) VALUES (%s, %s)", (cs_id, tid))
            # Seed finished regular matches (22 per club) + post-regular split matches so kicked_off >= 32/27.
            kickoff = datetime(2026, 4, 1, 15, 0, tzinfo=timezone.utc)
            mid = 9440000
            for rnd in range(1, 23):
                for i in range(0, 12, 2):
                    h, a = team_ids[(i + rnd) % 12], team_ids[(i + 1 + rnd) % 12]
                    mid += 1
                    self.db.execute(
                        """INSERT INTO core.matches(id, competition_season_id, season_id, match_date, kickoff_at, status,
                             home_team_id, away_team_id, home_score, away_score, source)
                           VALUES (%s, %s, 2026, %s, %s, 'finished', %s, %s, 1, 0, 'pitchapi')""",
                        (mid, cs_id, (kickoff + timedelta(days=rnd * 5)).date(), kickoff + timedelta(days=rnd * 5), h, a),
                    )
            # Top 6 play 10 more matches (total 32), bottom 6 play 5 more matches (total 27)
            for rnd in range(1, 11):
                for i in range(0, 6, 2):
                    h, a = team_ids[(i + rnd) % 6], team_ids[(i + 1 + rnd) % 6]
                    mid += 1
                    self.db.execute(
                        """INSERT INTO core.matches(id, competition_season_id, season_id, match_date, kickoff_at, status,
                             home_team_id, away_team_id, home_score, away_score, source)
                           VALUES (%s, %s, 2026, %s, %s, 'finished', %s, %s, 2, 1, 'pitchapi')""",
                        (mid, cs_id, (kickoff + timedelta(days=140 + rnd * 4)).date(), kickoff + timedelta(days=140 + rnd * 4), h, a),
                    )
            for rnd in range(1, 6):
                for i in range(0, 6, 2):
                    h, a = team_ids[6 + ((i + rnd) % 6)], team_ids[6 + ((i + 1 + rnd) % 6)]
                    mid += 1
                    self.db.execute(
                        """INSERT INTO core.matches(id, competition_season_id, season_id, match_date, kickoff_at, status,
                             home_team_id, away_team_id, home_score, away_score, source)
                           VALUES (%s, %s, 2026, %s, %s, 'finished', %s, %s, 1, 1, 'pitchapi')""",
                        (mid, cs_id, (kickoff + timedelta(days=140 + rnd * 4)).date(), kickoff + timedelta(days=140 + rnd * 4), h, a),
                    )
            # Seed flat agg.standings matching core.table_results (must NOT disqualify multi-phase SportScore!)
            self.db.execute(
                """INSERT INTO agg.standings(competition_season_id, stage, group_name, team_id, position,
                     played, won, drawn, lost, goals_for, goals_against, points, updated_at)
                   SELECT %s, NULL, NULL, r.team_id,
                          row_number() OVER (ORDER BY r.results[2]*3 + r.results[3] DESC, r.team_id),
                          r.results[1], r.results[2], r.results[3], r.results[4], r.results[5], r.results[6],
                          r.results[2]*3 + r.results[3], %s
                   FROM core.table_results(%s) r""",
                (cs_id, NOW, cs_id),
            )

        # Phase A: first collect single-phase regular table (stage IS NULL)
        regular_only = {
            "sport": "football",
            "competition": "Finnish Veikkausliiga",
            "competition_slug": "finnish-veikkausliiga",
            "tables": [VEIKKAUS_WIDGET["tables"][0]],
        }
        t0 = NOW - timedelta(hours=6)
        with connect_local(DSN) as collect:
            collect.execute("SET ROLE vega_collect")
            with patch.object(sportscore, "scopes", lambda _: {f"standings:{key}": sportscore.PERIOD}):
                outcome0 = sources.run_due(collect, lambda _: json.loads(json.dumps(regular_only)), t0, names={"sportscore"})[("sportscore", f"standings:{key}")]
        self.assertEqual(outcome0, "ok")

        # Single-phase API response must NOT emit 'stage' key (FM-PH-8 backwards compatibility!)
        [res0] = http(DSN, [f"/api/standings?competition={key}"])
        self.assertEqual(res0["status"], 200)
        self.assertEqual(res0["body"]["source"], "SportScore")
        self.assertNotIn("stage", res0["body"]["tables"][0])

        # Phase B: now SportScore emits the full 3-table split widget! Transition must succeed cleanly.
        with connect_local(DSN) as collect:
            collect.execute("SET ROLE vega_collect")
            with patch.object(sportscore, "scopes", lambda _: {f"standings:{key}": sportscore.PERIOD}):
                outcome1 = sources.run_due(collect, lambda _: json.loads(json.dumps(VEIKKAUS_WIDGET)), NOW, names={"sportscore"})[("sportscore", f"standings:{key}")]
        self.assertEqual(outcome1, "ok")

        # API must serve SportScore (NOT Vega flat agg!), ordered playoffs first, then regular!
        [res1] = http(DSN, [f"/api/standings?competition={key}"])
        self.assertEqual(res1["status"], 200, res1)
        self.assertEqual(res1["body"]["source"], "SportScore")
        tables = res1["body"]["tables"]
        self.assertEqual(
            [(t.get("stage"), t.get("name"), len(t["rows"])) for t in tables],
            [
                ("playoffs", "Title Play-offs", 6),
                ("playoffs", "Relegation Play-offs", 6),
                ("regular", "", 12),
            ],
        )
        # Rank conflicts view must report ZERO conflicts for this cleanly separated multi-phase edition
        conflicts = [r[0] for r in self.db.execute("SELECT competition_season_id FROM api.standings_rank_conflicts() WHERE competition_season_id = %s", (cs_id,))]
        self.assertEqual(conflicts, [])

    def test_fm_ph_3_primera_a_chronological_apertura_clausura_and_groups(self):
        """E2E: Primera A 4-table response (2 full unnamed half-season tables + Group 1 & Group 2) is proven
        chronologically against core.matches -> stage='apertura', 'clausura', 'playoffs' (ordered playoffs->clausura->apertura)."""
        from vega.store import connect_local

        comp_id, cs_id = 94402, 944020
        key = "l_1xXulJ"
        # 4-club synthetic Primera A (3 matches Apertura in H1, 3 matches Clausura in H2, 2-club Group 1 + 2-club Group 2)
        team_names = ["Atlético Nacional", "América de Cali", "Junior Barranquilla", "Millonarios"]
        team_ids = [944200 + i for i in range(4)]
        self.addCleanup(self._cleanup_comp, comp_id, [cs_id], team_ids)

        with self.db.transaction():
            self.db.execute("INSERT INTO core.countries(code) VALUES ('COL') ON CONFLICT DO NOTHING")
            self.db.execute("INSERT INTO core.competitions(id, name, kind, country_code) VALUES (%s, 'Primera A', 'league', 'COL')", (comp_id,))
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('competition', 'pitchapi', %s, %s, true)", (key, comp_id))
            self.db.execute("INSERT INTO core.competition_seasons(id, competition_id, season_id, native_label, is_current) VALUES (%s, %s, 2026, '2026', true)", (cs_id, comp_id))
            for idx, (tid, tname) in enumerate(zip(team_ids, team_names)):
                self.db.execute("INSERT INTO core.teams(id, name, country_code) VALUES (%s, %s, 'COL')", (tid, tname))
                self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('team', 'pitchapi', %s, %s, true)", (f"t_co{idx:04d}", tid))
                self.db.execute("INSERT INTO core.team_seasons(competition_season_id, team_id) VALUES (%s, %s)", (cs_id, tid))

            # H1 Apertura (Feb-Apr): Nacional beats everyone (9 pts), Junior 6 pts, América 3 pts, Millonarios 0 pts
            h1 = [
                (0, 1, 2, 0), (2, 3, 1, 0),
                (0, 2, 1, 0), (1, 3, 2, 1),
                (0, 3, 3, 0), (2, 1, 2, 1),
            ]
            # H2 Clausura (Aug-Oct): Millonarios beats everyone (9 pts), América 6 pts, Nacional 3 pts, Junior 0 pts
            h2 = [
                (3, 0, 2, 0), (1, 2, 2, 0),
                (3, 1, 1, 0), (0, 2, 1, 0),
                (3, 2, 3, 1), (1, 0, 2, 1),
            ]
            # Playoffs Cuadrangulares (Nov): 1 game per group
            po = [(3, 0, 1, 0), (1, 2, 2, 2)]
            mid = 9445000
            for idx, (h, a, sh, sa) in enumerate(h1):
                mid += 1
                dt = datetime(2026, 2, 1, 20, 0, tzinfo=timezone.utc) + timedelta(days=idx * 7)
                self.db.execute(
                    """INSERT INTO core.matches(id, competition_season_id, season_id, match_date, kickoff_at, status,
                         home_team_id, away_team_id, home_score, away_score, source)
                       VALUES (%s, %s, 2026, %s, %s, 'finished', %s, %s, %s, %s, 'pitchapi')""",
                    (mid, cs_id, dt.date(), dt, team_ids[h], team_ids[a], sh, sa),
                )
            for idx, (h, a, sh, sa) in enumerate(h2):
                mid += 1
                dt = datetime(2026, 8, 1, 20, 0, tzinfo=timezone.utc) + timedelta(days=idx * 7)
                self.db.execute(
                    """INSERT INTO core.matches(id, competition_season_id, season_id, match_date, kickoff_at, status,
                         home_team_id, away_team_id, home_score, away_score, source)
                       VALUES (%s, %s, 2026, %s, %s, 'finished', %s, %s, %s, %s, 'pitchapi')""",
                    (mid, cs_id, dt.date(), dt, team_ids[h], team_ids[a], sh, sa),
                )
            for idx, (h, a, sh, sa) in enumerate(po):
                mid += 1
                dt = datetime(2026, 11, 20, 20, 0, tzinfo=timezone.utc) + timedelta(days=idx)
                self.db.execute(
                    """INSERT INTO core.matches(id, competition_season_id, season_id, match_date, kickoff_at, status,
                         home_team_id, away_team_id, home_score, away_score, source)
                       VALUES (%s, %s, 2026, %s, %s, 'finished', %s, %s, %s, %s, 'pitchapi')""",
                    (mid, cs_id, dt.date(), dt, team_ids[h], team_ids[a], sh, sa),
                )

        # Notice we intentionally put Clausura FIRST and Apertura SECOND in payload to prove we match chronologically, NOT by array order!
        payload = {
            "sport": "football",
            "competition": "Primera A",
            "competition_slug": "categoria-primera-a",
            "tables": [
                {
                    "group": "",
                    "rows": [
                        {"pos": 1, "team": "Millonarios", "p": 3, "w": 3, "d": 0, "l": 0, "gf": 6, "ga": 1, "pts": 9, "promo_name": "Post season qualification"},
                        {"pos": 2, "team": "América de Cali", "p": 3, "w": 2, "d": 0, "l": 1, "gf": 4, "ga": 2, "pts": 6, "promo_name": "Post season qualification"},
                        {"pos": 3, "team": "Atlético Nacional", "p": 3, "w": 1, "d": 0, "l": 2, "gf": 2, "ga": 4, "pts": 3, "promo_name": "Post season qualification"},
                        {"pos": 4, "team": "Junior Barranquilla", "p": 3, "w": 0, "d": 0, "l": 3, "gf": 1, "ga": 6, "pts": 0, "promo_name": "Post season qualification"},
                    ],
                },
                {
                    "group": "",
                    "rows": [
                        {"pos": 1, "team": "Atlético Nacional", "p": 3, "w": 3, "d": 0, "l": 0, "gf": 6, "ga": 0, "pts": 9, "promo_name": "Post season qualification"},
                        {"pos": 2, "team": "Junior Barranquilla", "p": 3, "w": 2, "d": 0, "l": 1, "gf": 3, "ga": 2, "pts": 6, "promo_name": "Post season qualification"},
                        {"pos": 3, "team": "América de Cali", "p": 3, "w": 1, "d": 0, "l": 2, "gf": 3, "ga": 5, "pts": 3, "promo_name": "Post season qualification"},
                        {"pos": 4, "team": "Millonarios", "p": 3, "w": 0, "d": 0, "l": 3, "gf": 1, "ga": 6, "pts": 0, "promo_name": "Post season qualification"},
                    ],
                },
                {
                    "group": "Group 1",
                    "rows": [
                        {"pos": 1, "team": "Millonarios", "p": 1, "w": 1, "d": 0, "l": 0, "gf": 1, "ga": 0, "pts": 3, "promo_name": "Finals"},
                        {"pos": 2, "team": "Atlético Nacional", "p": 1, "w": 0, "d": 0, "l": 1, "gf": 0, "ga": 1, "pts": 0, "promo_name": ""},
                    ],
                },
                {
                    "group": "Group 2",
                    "rows": [
                        {"pos": 1, "team": "América de Cali", "p": 1, "w": 0, "d": 1, "l": 0, "gf": 2, "ga": 2, "pts": 1, "promo_name": "Finals"},
                        {"pos": 2, "team": "Junior Barranquilla", "p": 1, "w": 0, "d": 1, "l": 0, "gf": 2, "ga": 2, "pts": 1, "promo_name": ""},
                    ],
                },
            ],
        }
        # Codex P2 (PRRT_kwDOVectBM7ATngB): seed an existing single-phase Apertura (stage IS NULL)
        # observation first, then transition cleanly to multi-phase Apertura + Clausura + Playoffs.
        apertura_only = {
            "sport": "football",
            "competition": "Primera A",
            "competition_slug": "categoria-primera-a",
            "tables": [payload["tables"][1]],
        }
        with connect_local(DSN) as collect:
            collect.execute("SET ROLE vega_collect")
            with patch.object(sportscore, "scopes", lambda _: {f"standings:{key}": sportscore.PERIOD}):
                outcome0 = sources.run_due(collect, lambda _: json.loads(json.dumps(apertura_only)), NOW - timedelta(hours=6), names={"sportscore"})[("sportscore", f"standings:{key}")]
        self.assertEqual(outcome0, "ok")

        with connect_local(DSN) as collect:
            collect.execute("SET ROLE vega_collect")
            with patch.object(sportscore, "scopes", lambda _: {f"standings:{key}": sportscore.PERIOD}):
                outcome = sources.run_due(collect, lambda _: json.loads(json.dumps(payload)), NOW, names={"sportscore"})[("sportscore", f"standings:{key}")]
        self.assertEqual(outcome, "ok")

        [res] = http(DSN, [f"/api/standings?competition={key}"])
        self.assertEqual(res["status"], 200, res)
        self.assertEqual(res["body"]["source"], "SportScore")
        tables = res["body"]["tables"]
        self.assertEqual(
            [(t.get("stage"), t.get("name"), t["rows"][0]["name"]) for t in tables],
            [
                ("playoffs", "Group 1", "Millonarios"),
                ("playoffs", "Group 2", "América de Cali"),
                ("clausura", "", "Millonarios"),
                ("apertura", "", "Atlético Nacional"),
            ],
        )

    def test_fm_ph_6_rank_conflict_inside_stage_withheld(self):
        """A rank conflict inside ONE (stage, group_name) must still be withheld by api.standings_rank_conflicts()."""
        comp_id, cs_id = 94403, 944030
        key = "l_1TTHxD"
        team_ids = [944301, 944302]
        self.addCleanup(self._cleanup_comp, comp_id, [cs_id], team_ids)

        with self.db.transaction():
            self.db.execute("INSERT INTO core.countries(code) VALUES ('ISL') ON CONFLICT DO NOTHING")
            self.db.execute("INSERT INTO core.competitions(id, name, kind, country_code) VALUES (%s, 'Besta deild', 'league', 'ISL')", (comp_id,))
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('competition', 'pitchapi', %s, %s, true)", (key, comp_id))
            self.db.execute("INSERT INTO core.competition_seasons(id, competition_id, season_id, native_label, is_current) VALUES (%s, %s, 2026, '2026', true)", (cs_id, comp_id))
            for tid, name in [(944301, "Vikingur"), (944302, "Fram")]:
                self.db.execute("INSERT INTO core.teams(id, name, country_code) VALUES (%s, %s, 'ISL')", (tid, name))
            # Conflicting pos=1 with different points inside stage='playoffs', group='Title Play-offs'
            self.db.execute(
                """INSERT INTO core.standings_official(competition_season_id, stage, group_name, team_id, position,
                     played, won, drawn, lost, goals_for, goals_against, points, source, as_of)
                   VALUES (%s, 'playoffs', 'Title Play-offs', 944301, 1, 27, 19, 7, 1, 79, 28, 64, 'sportscore', %s),
                          (%s, 'playoffs', 'Title Play-offs', 944302, 1, 27, 15, 5, 7, 50, 30, 50, 'sportscore', %s)""",
                (cs_id, NOW, cs_id, NOW),
            )

        conflicts = [r[0] for r in self.db.execute("SELECT competition_season_id FROM api.standings_rank_conflicts() WHERE competition_season_id = %s", (cs_id,))]
        self.assertEqual(conflicts, [cs_id])
        [res] = http(DSN, [f"/api/standings?competition={key}"])
        self.assertEqual(res["status"], 404)

    def test_adv_3_and_6_clausura_verification_and_zero_played_support(self):
        """Adversarial #3 & #6: Path B rejects fabricated second unnamed full-roster table (DUPLICATE_GROUP),
        while accepting a valid pre-MD1 Clausura (all played == 0)."""
        from vega.store import connect_local

        comp_id, cs_id = 94404, 944040
        key = "l_1xXulJ"
        team_names = ["Club Alpha", "Club Beta", "Club Gamma", "Club Delta"]
        team_ids = [944400 + i for i in range(4)]
        self.addCleanup(self._cleanup_comp, comp_id, [cs_id], team_ids)

        with self.db.transaction():
            self.db.execute("INSERT INTO core.countries(code) VALUES ('COL') ON CONFLICT DO NOTHING")
            self.db.execute("INSERT INTO core.competitions(id, name, kind, country_code) VALUES (%s, 'Primera A', 'league', 'COL')", (comp_id,))
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('competition', 'pitchapi', %s, %s, true)", (key, comp_id))
            self.db.execute("INSERT INTO core.competition_seasons(id, competition_id, season_id, native_label, is_current) VALUES (%s, %s, 2026, '2026', true)", (cs_id, comp_id))
            for idx, (tid, tname) in enumerate(zip(team_ids, team_names)):
                self.db.execute("INSERT INTO core.teams(id, name, country_code) VALUES (%s, %s, 'COL')", (tid, tname))
                self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('team', 'pitchapi', %s, %s, true)", (f"t_ca{idx:04d}", tid))
                self.db.execute("INSERT INTO core.team_seasons(competition_season_id, team_id) VALUES (%s, %s)", (cs_id, tid))
            # Only Apertura H1 finished (3 games each): Alpha 9, Beta 6, Gamma 3, Delta 0
            h1 = [(0, 1, 2, 0), (2, 3, 1, 0), (0, 2, 1, 0), (1, 3, 2, 0), (0, 3, 3, 0), (1, 2, 2, 1)]
            mid = 9448000
            for idx, (h, a, sh, sa) in enumerate(h1):
                mid += 1
                dt = datetime(2026, 2, 1, 20, 0, tzinfo=timezone.utc) + timedelta(days=idx * 7)
                self.db.execute(
                    """INSERT INTO core.matches(id, competition_season_id, season_id, match_date, kickoff_at, status,
                         home_team_id, away_team_id, home_score, away_score, source)
                       VALUES (%s, %s, 2026, %s, %s, 'finished', %s, %s, %s, %s, 'pitchapi')""",
                    (mid, cs_id, dt.date(), dt, team_ids[h], team_ids[a], sh, sa),
                )

        ap_rows = [
            {"pos": 1, "team": "Club Alpha", "p": 3, "w": 3, "d": 0, "l": 0, "gf": 6, "ga": 0, "pts": 9},
            {"pos": 2, "team": "Club Beta", "p": 3, "w": 2, "d": 0, "l": 1, "gf": 4, "ga": 3, "pts": 6},
            {"pos": 3, "team": "Club Gamma", "p": 3, "w": 1, "d": 0, "l": 2, "gf": 2, "ga": 3, "pts": 3},
            {"pos": 4, "team": "Club Delta", "p": 3, "w": 0, "d": 0, "l": 3, "gf": 0, "ga": 6, "pts": 0},
        ]
        # Adversarial #3: fabricated second full-roster table (played=2, no H2 matches exist) MUST be refused!
        bogus_clausura = [
            {"pos": 1, "team": "Club Delta", "p": 2, "w": 2, "d": 0, "l": 0, "gf": 5, "ga": 0, "pts": 6},
            {"pos": 2, "team": "Club Gamma", "p": 2, "w": 1, "d": 0, "l": 1, "gf": 2, "ga": 2, "pts": 3},
            {"pos": 3, "team": "Club Beta", "p": 2, "w": 1, "d": 0, "l": 1, "gf": 2, "ga": 2, "pts": 3},
            {"pos": 4, "team": "Club Alpha", "p": 2, "w": 0, "d": 0, "l": 2, "gf": 0, "ga": 5, "pts": 0},
        ]
        bogus_payload = {
            "sport": "football",
            "competition": "Primera A",
            "competition_slug": "categoria-primera-a",
            "tables": [{"group": "", "rows": ap_rows}, {"group": "", "rows": bogus_clausura}],
        }
        with connect_local(DSN) as collect:
            collect.execute("SET ROLE vega_collect")
            with patch.object(sportscore, "scopes", lambda _: {f"standings:{key}": sportscore.PERIOD}):
                outcome_bad = sources.run_due(collect, lambda _: json.loads(json.dumps(bogus_payload)), NOW - timedelta(hours=6), names={"sportscore"})[("sportscore", f"standings:{key}")]
        self.assertEqual(outcome_bad, "DUPLICATE_GROUP")
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM core.standings_official WHERE competition_season_id = %s", (cs_id,)).fetchone()[0],
            0,
        )

        # Adversarial #6: valid pre-MD1 Clausura (all played == 0) MUST succeed!
        zero_clausura = [
            {"pos": i + 1, "team": name, "p": 0, "w": 0, "d": 0, "l": 0, "gf": 0, "ga": 0, "pts": 0}
            for i, name in enumerate(team_names)
        ]
        zero_payload = {
            "sport": "football",
            "competition": "Primera A",
            "competition_slug": "categoria-primera-a",
            "tables": [{"group": "", "rows": ap_rows}, {"group": "", "rows": zero_clausura}],
        }
        with connect_local(DSN) as collect:
            collect.execute("SET ROLE vega_collect")
            with patch.object(sportscore, "scopes", lambda _: {f"standings:{key}": sportscore.PERIOD}):
                outcome_ok = sources.run_due(collect, lambda _: json.loads(json.dumps(zero_payload)), NOW, names={"sportscore"})[("sportscore", f"standings:{key}")]
        self.assertEqual(outcome_ok, "ok")

    def test_adv_4_and_5_playoff_and_group_rounds_on_first_observation(self):
        """Adversarial #4 & #5: Split editions whose split matches live in core.rounds(stage='playoff' or 'group')
        must qualify and pass _first_observation without WRONG_EDITION or UNVERIFIED_TABLE."""
        from vega.store import connect_local

        comp_id, cs_id = 94405, 944050
        key = "l_3Ci5Cg"
        reg_rows = VEIKKAUS_WIDGET["tables"][0]["rows"]
        team_ids = [944500 + i for i in range(len(reg_rows))]
        self.addCleanup(self._cleanup_comp, comp_id, [cs_id], team_ids)

        with self.db.transaction():
            self.db.execute("INSERT INTO core.countries(code) VALUES ('FIN') ON CONFLICT DO NOTHING")
            self.db.execute("INSERT INTO core.competitions(id, name, kind, country_code) VALUES (%s, 'Veikkausliiga', 'league', 'FIN')", (comp_id,))
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('competition', 'pitchapi', %s, %s, true)", (key, comp_id))
            self.db.execute("INSERT INTO core.competition_seasons(id, competition_id, season_id, native_label, is_current) VALUES (%s, %s, 2026, '2026', true)", (cs_id, comp_id))
            self.db.execute("INSERT INTO core.rounds(id, competition_season_id, name, stage) VALUES (94451, %s, 'Regular', 'regular'), (94452, %s, 'Title', 'playoff'), (94453, %s, 'Relegation', 'group')", (cs_id, cs_id, cs_id))
            for idx, (tid, row) in enumerate(zip(team_ids, reg_rows)):
                self.db.execute("INSERT INTO core.teams(id, name, country_code) VALUES (%s, %s, 'FIN')", (tid, row["team"]))
                self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('team', 'pitchapi', %s, %s, true)", (f"t_v5{idx:04d}", tid))
                self.db.execute("INSERT INTO core.team_seasons(competition_season_id, team_id) VALUES (%s, %s)", (cs_id, tid))
            kickoff = datetime(2026, 4, 1, 15, 0, tzinfo=timezone.utc)
            mid = 9449000
            for rnd in range(1, 23):
                for i in range(0, 12, 2):
                    h, a = team_ids[(i + rnd) % 12], team_ids[(i + 1 + rnd) % 12]
                    mid += 1
                    self.db.execute(
                        """INSERT INTO core.matches(id, competition_season_id, season_id, round_id, match_date, kickoff_at, status,
                             home_team_id, away_team_id, home_score, away_score, source)
                           VALUES (%s, %s, 2026, 94451, %s, %s, 'finished', %s, %s, 1, 0, 'pitchapi')""",
                        (mid, cs_id, (kickoff + timedelta(days=rnd * 5)).date(), kickoff + timedelta(days=rnd * 5), h, a),
                    )
            for rnd in range(1, 11):
                for i in range(0, 6, 2):
                    h, a = team_ids[(i + rnd) % 6], team_ids[(i + 1 + rnd) % 6]
                    mid += 1
                    self.db.execute(
                        """INSERT INTO core.matches(id, competition_season_id, season_id, round_id, match_date, kickoff_at, status,
                             home_team_id, away_team_id, home_score, away_score, source)
                           VALUES (%s, %s, 2026, 94452, %s, %s, 'finished', %s, %s, 2, 1, 'pitchapi')""",
                        (mid, cs_id, (kickoff + timedelta(days=140 + rnd * 4)).date(), kickoff + timedelta(days=140 + rnd * 4), h, a),
                    )
            for rnd in range(1, 6):
                for i in range(0, 6, 2):
                    h, a = team_ids[6 + ((i + rnd) % 6)], team_ids[6 + ((i + 1 + rnd) % 6)]
                    mid += 1
                    self.db.execute(
                        """INSERT INTO core.matches(id, competition_season_id, season_id, round_id, match_date, kickoff_at, status,
                             home_team_id, away_team_id, home_score, away_score, source)
                           VALUES (%s, %s, 2026, 94453, %s, %s, 'finished', %s, %s, 1, 1, 'pitchapi')""",
                        (mid, cs_id, (kickoff + timedelta(days=140 + rnd * 4)).date(), kickoff + timedelta(days=140 + rnd * 4), h, a),
                    )

        with connect_local(DSN) as collect:
            collect.execute("SET ROLE vega_collect")
            with patch.object(sportscore, "scopes", lambda _: {f"standings:{key}": sportscore.PERIOD}):
                outcome = sources.run_due(collect, lambda _: json.loads(json.dumps(VEIKKAUS_WIDGET)), NOW, names={"sportscore"})[("sportscore", f"standings:{key}")]
        self.assertEqual(outcome, "ok")

    def test_adv_7_legacy_rank_conflict_self_heals_and_healthy_decrease_rejected(self):
        """Adversarial #7: Pre-159 corrupted rank-conflicted prod Veikkausliiga rows (stage IS NULL, mixed played=32/27/22)
        self-heal on multi-phase poll; a subsequent decrease on healthy regular rows is STILL refused with PLAYED_DECREASED."""
        from vega.store import connect_local

        comp_id, cs_id = 94406, 944060
        key = "l_3Ci5Cg"
        reg_rows = VEIKKAUS_WIDGET["tables"][0]["rows"]
        team_ids = [944600 + i for i in range(len(reg_rows))]
        self.addCleanup(self._cleanup_comp, comp_id, [cs_id], team_ids)

        with self.db.transaction():
            self.db.execute("INSERT INTO core.countries(code) VALUES ('FIN') ON CONFLICT DO NOTHING")
            self.db.execute("INSERT INTO core.competitions(id, name, kind, country_code) VALUES (%s, 'Veikkausliiga', 'league', 'FIN')", (comp_id,))
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('competition', 'pitchapi', %s, %s, true)", (key, comp_id))
            self.db.execute("INSERT INTO core.competition_seasons(id, competition_id, season_id, native_label, is_current) VALUES (%s, %s, 2026, '2026', true)", (cs_id, comp_id))
            for idx, (tid, row) in enumerate(zip(team_ids, reg_rows)):
                self.db.execute("INSERT INTO core.teams(id, name, country_code) VALUES (%s, %s, 'FIN')", (tid, row["team"]))
                self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('team', 'pitchapi', %s, %s, true)", (f"t_v6{idx:04d}", tid))
                self.db.execute("INSERT INTO core.team_seasons(competition_season_id, team_id) VALUES (%s, %s)", (cs_id, tid))
            kickoff = datetime(2026, 4, 1, 15, 0, tzinfo=timezone.utc)
            mid = 9449500
            for rnd in range(1, 23):
                for i in range(0, 12, 2):
                    h, a = team_ids[(i + rnd) % 12], team_ids[(i + 1 + rnd) % 12]
                    mid += 1
                    self.db.execute(
                        """INSERT INTO core.matches(id, competition_season_id, season_id, match_date, kickoff_at, status,
                             home_team_id, away_team_id, home_score, away_score, source)
                           VALUES (%s, %s, 2026, %s, %s, 'finished', %s, %s, 1, 0, 'pitchapi')""",
                        (mid, cs_id, (kickoff + timedelta(days=rnd * 5)).date(), kickoff + timedelta(days=rnd * 5), h, a),
                    )
            for rnd in range(1, 11):
                for i in range(0, 6, 2):
                    h, a = team_ids[(i + rnd) % 6], team_ids[(i + 1 + rnd) % 6]
                    mid += 1
                    self.db.execute(
                        """INSERT INTO core.matches(id, competition_season_id, season_id, match_date, kickoff_at, status,
                             home_team_id, away_team_id, home_score, away_score, source)
                           VALUES (%s, %s, 2026, %s, %s, 'finished', %s, %s, 2, 1, 'pitchapi')""",
                        (mid, cs_id, (kickoff + timedelta(days=140 + rnd * 4)).date(), kickoff + timedelta(days=140 + rnd * 4), h, a),
                    )
            for rnd in range(1, 6):
                for i in range(0, 6, 2):
                    h, a = team_ids[6 + ((i + rnd) % 6)], team_ids[6 + ((i + 1 + rnd) % 6)]
                    mid += 1
                    self.db.execute(
                        """INSERT INTO core.matches(id, competition_season_id, season_id, match_date, kickoff_at, status,
                             home_team_id, away_team_id, home_score, away_score, source)
                           VALUES (%s, %s, 2026, %s, %s, 'finished', %s, %s, 1, 1, 'pitchapi')""",
                        (mid, cs_id, (kickoff + timedelta(days=140 + rnd * 4)).date(), kickoff + timedelta(days=140 + rnd * 4), h, a),
                    )
            # Seed legacy pre-159 rank-conflicted prod rows under stage IS NULL (played=32 for top 6, played=27 for bottom 6, duplicate position=1!)
            for idx, tid in enumerate(team_ids):
                pos = (idx % 6) + 1
                played = 32 if idx < 6 else 27
                pts = 60 - idx * 3
                self.db.execute(
                    """INSERT INTO core.standings_official(competition_season_id, stage, group_name, team_id, position,
                         played, won, drawn, lost, goals_for, goals_against, points, source, as_of)
                       VALUES (%s, NULL, NULL, %s, %s, %s, 10, 5, 5, 30, 20, %s, 'sportscore', %s)""",
                    (cs_id, tid, pos, played, pts, NOW - timedelta(days=1)),
                )

        # Poll 1: self-heals legacy corrupted rows cleanly!
        with connect_local(DSN) as collect:
            collect.execute("SET ROLE vega_collect")
            with patch.object(sportscore, "scopes", lambda _: {f"standings:{key}": sportscore.PERIOD}):
                outcome_heal = sources.run_due(collect, lambda _: json.loads(json.dumps(VEIKKAUS_WIDGET)), NOW - timedelta(hours=4), names={"sportscore"})[("sportscore", f"standings:{key}")]
        self.assertEqual(outcome_heal, "ok")

        # Poll 2: a regressed played count (22 -> 20) on healthy stored regular rows MUST still fail with PLAYED_DECREASED!
        regressed = json.loads(json.dumps(VEIKKAUS_WIDGET))
        regressed["tables"][0]["rows"][0]["p"] = 20
        regressed["tables"][0]["rows"][0]["l"] = max(0, regressed["tables"][0]["rows"][0]["l"] - 2)
        with connect_local(DSN) as collect:
            collect.execute("SET ROLE vega_collect")
            with patch.object(sportscore, "scopes", lambda _: {f"standings:{key}": sportscore.PERIOD}):
                outcome_reg = sources.run_due(collect, lambda _: regressed, NOW, names={"sportscore"})[("sportscore", f"standings:{key}")]
        self.assertEqual(outcome_reg, "PLAYED_DECREASED")
        # Healthy stored regular row for the 1st club must still have played=22 (untouched!)
        stored_p = self.db.execute(
            "SELECT played FROM core.standings_official WHERE competition_season_id = %s AND stage = 'regular' AND position = 1",
            (cs_id,),
        ).fetchone()[0]
        self.assertEqual(stored_p, 22)


if __name__ == "__main__":
    unittest.main()
