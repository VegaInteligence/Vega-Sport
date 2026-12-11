"""End-to-end PostgreSQL 18.3 & contract tests for PN-104..PN-107 (GH #393 / VI-206).

Written FIRST (RED before implementation) per AGENTS.md testing discipline:
  - PN-104: Enriched `ops.identity_review` listing/filtering (`--mode review`) and atomic manual
    adjudication (`--mode resolve-item`: link/create/ignore, merged_into root resolution,
    historical name recording, retire-old-key + Reep supersession, dry-run zero-write guard).
  - PN-105: Club/player historical names, renames, retired old_ids, verified anchor replacement
    (`--mode entity-alias`), quarantine mirroring (`ops.provider_links -> ops.reep_links`),
    and `reconcile_teams()` recognizing non-quarantined retired Opta `old_id`s.
  - PN-106: Removal of hardcoded `CURATED_LINK_TEAM_KEYS` / `CURATED_CREATE_TEAM_KEYS` from
    `reconcile.py` in favor of deterministic competition-tier / continental / gender rules.
  - PN-107: Grand ménage consolidating legacy hardcoded club & nation alias dicts into
    `backend/vega/sources/data/team_aliases_seed.json`, DB-first historical/alias resolution,
    and AST contract guard against inline hardcoded club dicts in Python modules.

Run against disposable PG 18.3:
  VEGA_V2_PANNADATA_E2E_DSN=postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_idcli_test \\
    PYTHONPATH=backend:backend/tests python3 -m unittest -v test_panna_identity_cli_e2e
"""

import ast
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, datetime, timezone
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

try:
    import psycopg
except ImportError:
    psycopg = None
try:
    import pyarrow as pa
    import pyarrow.parquet as pq
except ImportError:
    pa = None
    pq = None

from template_base import fresh, is_disposable_local_dsn  # noqa: E402

DSN = os.environ.get("VEGA_V2_PANNADATA_E2E_DSN") or os.environ.get("VEGA_V2_PANNA_TEST_DSN")


class DeHardcodeContractTest(unittest.TestCase):
    """Pure contract & AST tests for PN-106 & PN-107 (no DB required)."""

    def test_pn106_no_hardcoded_curated_team_key_sets_in_reconcile(self):
        reconcile_path = ROOT / "vega/panna/reconcile.py"
        src = reconcile_path.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(reconcile_path))
        assigned_names = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                for t in node.targets:
                    if isinstance(t, ast.Name):
                        assigned_names.add(t.id)
        self.assertNotIn("CURATED_LINK_TEAM_KEYS", assigned_names)
        self.assertNotIn("CURATED_CREATE_TEAM_KEYS", assigned_names)

    def test_pn107_seed_json_and_zero_inline_club_dicts_in_python(self):
        seed_path = ROOT / "vega/sources/data/team_aliases_seed.json"
        self.assertTrue(seed_path.is_file(), f"Missing unified seed JSON: {seed_path}")
        seed = json.loads(seed_path.read_text(encoding="utf-8"))
        expected_sections = {
            "club_aliases",
            "club_alias_countries",
            "opta_pitchapi_aliases",
            "world_club_spellings",
            "world_club_keys",
            "archive_spellings",
            "nation_spellings",
            "nation_twins",
        }
        self.assertTrue(expected_sections <= set(seed.keys()), f"Missing seed sections: {expected_sections - set(seed.keys())}")
        self.assertGreaterEqual(len(seed["club_aliases"]), 250)
        self.assertGreaterEqual(len(seed["world_club_spellings"]), 100)
        self.assertGreaterEqual(len(seed["opta_pitchapi_aliases"]), 20)

        # Backward-compatible module-level exports must load from the JSON seed
        from vega.sources import curated, identity
        self.assertEqual(curated.CLUB_ALIASES["PSG"], "Paris Saint-Germain")
        self.assertEqual(curated.CLUB_ALIAS_COUNTRIES["Barcelona"], "ESP")
        self.assertEqual(identity.WORLD_CLUB_SPELLINGS["Chelsea FC (ENG)"], "Chelsea")
        self.assertIn("Al Hilal (KSA)", identity.WORLD_CLUB_KEYS)
        self.assertEqual(identity.ARCHIVE_SPELLINGS["Porto"], "FC Porto")
        self.assertEqual(identity.NATION_SPELLINGS["Allemagne"], "Germany")
        self.assertEqual(identity.NATION_TWINS["Italie"], "Italy")

        # AST guard: zero large inline club/team alias dicts or hardcoded Opta key sets in Python modules
        forbidden_var_names = {
            "CLUB_ALIASES",
            "WORLD_CLUB_SPELLINGS",
            "WORLD_CLUB_KEYS",
            "ARCHIVE_SPELLINGS",
            "NATION_SPELLINGS",
            "NATION_TWINS",
            "CURATED_LINK_TEAM_KEYS",
            "CURATED_CREATE_TEAM_KEYS",
        }
        for rel in ("vega/sources/curated.py", "vega/sources/identity.py", "vega/panna/reconcile.py"):
            path = ROOT / rel
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in tree.body:
                if isinstance(node, ast.Assign):
                    targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
                    val = node.value
                    # Unwrap frozenset({...}) / tuple(...) / dict(...)
                    inner = val.args[0] if isinstance(val, ast.Call) and val.args else val
                    is_literal_collection = isinstance(inner, (ast.Dict, ast.Set, ast.List, ast.Tuple))
                    if is_literal_collection:
                        for name in targets:
                            self.assertNotIn(
                                name,
                                forbidden_var_names,
                                f"{rel}:{node.lineno} must load {name} from team_aliases_seed.json instead of hardcoding inline",
                            )
                # Also forbid hardcoded Opta alias tuple loops in reconcile.py top-level
                if rel.endswith("reconcile.py") and isinstance(node, ast.For):
                    if isinstance(node.iter, ast.Tuple) and len(node.iter.elts) >= 10:
                        self.fail(f"{rel}:{node.lineno} contains a large inline tuple loop; move aliases to team_aliases_seed.json")

        # Ensure worker Dockerfile.dockerignore includes backend/vega/** (bundling the seed JSON)
        dockerignore = (ROOT / "Dockerfile.dockerignore").read_text(encoding="utf-8")
        self.assertIn("!backend/vega/**", dockerignore)


@unittest.skipUnless(psycopg is not None and DSN and is_disposable_local_dsn(DSN), "Requires disposable local PG 18.3 DSN")
class IdentityCliAndDeHardcodeE2ETest(unittest.TestCase):
    """Full PostgreSQL 18.3 E2E tests for PN-104..PN-107."""

    @classmethod
    def setUpClass(cls):
        cls.db = fresh(DSN)
        cls.db.autocommit = True

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "db", None):
            cls.db.close()

    def _reset(self):
        self.db.execute("RESET ROLE")
        self.db.execute(
            """TRUNCATE
                 ops.identity_review, ops.reep_links, ops.provider_links, ops.provider_link_conflicts,
                 ops.resource_versions, ops.dirty_scopes,
                 core.player_native_aliases, core.entity_names, core.provider_ids,
                 core.matches, core.competition_seasons, core.competitions,
                 core.players, core.teams, core.seasons
               RESTART IDENTITY CASCADE"""
        )
        self.db.execute(
            "INSERT INTO core.countries(code) VALUES ('BEL'), ('ARG'), ('TUR'), ('ENG'), ('FRA'), ('SVN'), ('NED'), ('GER') ON CONFLICT DO NOTHING"
        )
        self.db.execute("INSERT INTO core.seasons(id, label) VALUES (2025, '2025/2026'), (2026, '2026/2027') ON CONFLICT DO NOTHING")

    def _run_cli(self, argv: list[str]) -> tuple[int, str, str]:
        from vega.panna.__main__ import main

        out_buf, err_buf = io.StringIO(), io.StringIO()
        with redirect_stdout(out_buf), redirect_stderr(err_buf):
            rc = main(["--database-url", DSN, *argv])
        return rc, out_buf.getvalue(), err_buf.getvalue()

    def test_pn104_hardening_vega_collect_native_aliases_loser_keys_and_force_ignore(self):
        """Audit R1 regression tests for P0-2, P1-2, P1-3, P2-2, P2-3, P2-8 under vega_collect role."""
        self._reset()
        from vega.panna.identity_cli import list_identity_reviews, manage_entity_alias, resolve_identity_review
        from vega.sources import curated

        # 1) Native-only player root + merged loser holding a stranded Opta key + Reep link
        p_root = self.db.execute(
            "INSERT INTO core.players(name, birth_date, country_code) VALUES ('Native Star', '2001-03-04', 'FRA') RETURNING id"
        ).fetchone()[0]
        p_loser = self.db.execute(
            "INSERT INTO core.players(name, merged_into) VALUES ('Native Loser', %s) RETURNING id",
            (p_root,),
        ).fetchone()[0]
        self.db.execute(
            "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('player', 'opta', 'opta_p_stranded', %s, true)",
            (p_loser,),
        )
        self.db.execute(
            "INSERT INTO ops.provider_links(entity_type, provider, provider_key, entity_id, rule, evidence) VALUES ('player', 'opta', 'opta_p_stranded', %s, 'reep_bridge', 1)",
            (p_loser,),
        )
        self.db.execute(
            """INSERT INTO ops.reep_links(
                 entity_type, target_provider, target_key, entity_id, reep_id,
                 release_stamp, release_sha256, direction, anchor_tier, anchor_provider, anchor_key, status)
               VALUES ('player', 'opta', 'opta_p_stranded', %s, 'rp_str_01',
                       '2026-11-23.1', %s, 'forward', 'tier0a', 'transfermarkt', '55555', 'active')""",
            (p_loser, "c" * 64),
        )
        native_handle = f"p_v{p_root:07d}"
        self.assertEqual(self.db.execute("SELECT api.internal_id('player', %s)", (native_handle,)).fetchone()[0], p_root)

        r_pitch = self.db.execute(
            """INSERT INTO ops.identity_review(entity_type, provider, provider_key, provider_name, candidate_entity_ids, reason, status)
               VALUES ('player', 'pitchapi', 'p_prom01', 'Native Star', %s, 'AMBIGUOUS_PLAYER_DOB', 'pending') RETURNING id""",
            ([p_root],),
        ).fetchone()[0]
        r_stranded = self.db.execute(
            """INSERT INTO ops.identity_review(entity_type, provider, provider_key, provider_name, candidate_entity_ids, reason, status)
               VALUES ('player', 'opta', 'opta_p_stranded', 'Native Star', %s, 'AMBIGUOUS_PLAYER_LINEUP', 'pending') RETURNING id""",
            ([p_root],),
        ).fetchone()[0]
        r_retired_alias = self.db.execute(
            """INSERT INTO ops.identity_review(entity_type, provider, provider_key, provider_name, candidate_entity_ids, reason, status)
               VALUES ('player', 'opta', 'opta_p_second', 'Native Star Old', %s, 'AMBIGUOUS_PLAYER_LINEUP', 'pending') RETURNING id""",
            ([p_root],),
        ).fetchone()[0]

        # Run ALL operator functions directly under production role `vega_collect`!
        self.db.execute("SET ROLE vega_collect")
        try:
            # Review listing works under vega_collect
            rev = list_identity_reviews(self.db, entity_type="player")
            self.assertEqual(rev["returned"], 3)

            # Promote PitchAPI key via merged loser -> MUST still preserve p_v* native handle (P1-2)!
            res_p = resolve_identity_review(self.db, review_id=r_pitch, action="link", target_id=p_loser, resolved_by="hugo")
            self.assertEqual(res_p["resolved_entity_id"], p_root)
            self.assertEqual(res_p["key_mode"], "linked_current")

            # Stranded key on merged loser -> MUST repoint core.provider_ids, ops.provider_links, and ops.reep_links to p_root (P1-3)!
            res_s = resolve_identity_review(self.db, review_id=r_stranded, action="link", target_id=p_root, resolved_by="hugo")
            self.assertEqual(res_s["key_mode"], "promoted_current")

            # Second Opta key without --retire-old-key -> key_mode="retired_alias" (is_current=false)
            res_r = resolve_identity_review(self.db, review_id=r_retired_alias, action="link", target_id=p_root, resolved_by="hugo")
            self.assertEqual(res_r["key_mode"], "retired_alias")

            # --force override with action='ignore' MUST clear resolved_entity_id = NULL (P2-2)
            res_fi = resolve_identity_review(self.db, review_id=r_retired_alias, action="ignore", force=True, resolved_by="hugo")
            self.assertIsNone(res_fi["resolved_entity_id"])

            # Player --add-name --name-kind alias MUST survive daily curated.run("player_aliases") (P0-2)!
            al_res = manage_entity_alias(
                self.db, entity_type="player", target_id=p_root, add_names=("El Fenomeno",), name_kind="alias"
            )
            self.assertEqual(len(al_res["names_added"]), 1)
            with self.db.transaction():
                curated.run(self.db, None, "player_aliases", datetime(2026, 12, 5, tzinfo=timezone.utc))

            # Player --reset-wikidata must fail closed
            with self.assertRaises(ValueError):
                manage_entity_alias(self.db, entity_type="player", target_id=p_root, reset_wikidata=True)

            # Player --set-provider-id pitchapi:... on a SECOND native-only player preserves p_v* (P1-2)!
            p_native2 = self.db.execute(
                "INSERT INTO core.players(name) VALUES ('Second Native') RETURNING id"
            ).fetchone()[0]
            manage_entity_alias(
                self.db, entity_type="player", target_id=p_native2, set_provider_ids=("pitchapi:p_prom02",)
            )
        finally:
            self.db.execute("RESET ROLE")

        # Verify p_v* handles STILL resolve via api.internal_id after PitchAPI promotion!
        self.assertEqual(self.db.execute("SELECT api.internal_id('player', %s)", (native_handle,)).fetchone()[0], p_root)
        self.assertEqual(self.db.execute("SELECT api.internal_id('player', %s)", (f"p_v{p_native2:07d}",)).fetchone()[0], p_native2)
        # Verify stranded key repointed across core.provider_ids, ops.provider_links, and ops.reep_links
        self.assertEqual(
            self.db.execute("SELECT entity_id, is_current FROM core.provider_ids WHERE provider_key='opta_p_stranded'").fetchone(),
            (p_root, True),
        )
        self.assertEqual(
            self.db.execute("SELECT entity_id FROM ops.provider_links WHERE provider_key='opta_p_stranded'").fetchone()[0],
            p_root,
        )
        self.assertEqual(
            self.db.execute("SELECT entity_id, status FROM ops.reep_links WHERE target_key='opta_p_stranded'").fetchone(),
            (p_root, "active"),
        )
        self.assertEqual(
            self.db.execute("SELECT entity_id, is_current FROM core.provider_ids WHERE provider_key='opta_p_second'").fetchone(),
            (p_root, False),
        )
        self.assertEqual(
            self.db.execute("SELECT status, resolved_entity_id FROM ops.identity_review WHERE id=%s", (r_retired_alias,)).fetchone(),
            ("ignored", None),
        )
        # Verify player alias survived curated.run('player_aliases')!
        self.assertEqual(
            self.db.execute(
                "SELECT name, source::text FROM core.entity_names WHERE entity_type='player' AND entity_id=%s AND kind='alias'",
                (p_root,),
            ).fetchone(),
            ("El Fenomeno", "other"),
        )

    def test_pn105_hardening_quarantine_guards_date_conflicts_and_reconcile_edge_cases(self):
        """Audit R1 regression tests for P0-1, P1-4, P1-5, P2-1, P2-4, and reconcile_teams retired/quarantined keys."""
        self._reset()
        from vega.panna.identity_cli import manage_entity_alias
        from vega.panna.reconcile import reconcile_teams

        t_a = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('KSC Lokeren-Temse', 'BEL') RETURNING id").fetchone()[0]
        t_b = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Club Brugge', 'BEL') RETURNING id").fetchone()[0]
        self.db.execute(
            """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES
                 ('team', 'wikidata', 'Q221940', %s, true),
                 ('team', 'transfermarkt', '7773', %s, true),
                 ('team', 'transfermarkt', '2282', %s, true),
                 ('team', 'opta', 'opta_b_cur', %s, true)""",
            (t_a, t_a, t_b, t_b),
        )
        # Seed active ops.reep_links on wikidata:Q221940 to verify --replace-wrong-key supersedes it!
        self.db.execute(
            """INSERT INTO ops.reep_links(
                 entity_type, target_provider, target_key, entity_id, reep_id,
                 release_stamp, release_sha256, direction, anchor_tier, anchor_provider, anchor_key, status)
               VALUES ('team', 'wikidata', 'Q221940', %s, 'rt_wd_wrong',
                       '2026-11-23.1', %s, 'reverse', 'tier0b', 'opta', 'opta_a_cur', 'active')""",
            (t_a, "d" * 64),
        )

        self.db.execute("SET ROLE vega_collect")
        try:
            # P0-1a: Cross-entity quarantine hijack MUST fail closed!
            with self.assertRaises(ValueError):
                manage_entity_alias(
                    self.db, entity_type="team", target_id=t_a,
                    quarantine_links=("transfermarkt:2282",), quarantine_reason="wrong_club_anchor",
                )
            # P0-1b: Nonexistent/typo key quarantine MUST fail closed (never fabricate entity-level quarantine)!
            with self.assertRaises(ValueError):
                manage_entity_alias(
                    self.db, entity_type="team", target_id=t_a,
                    quarantine_links=("transfermarkt:9999999",), quarantine_reason="typo_key",
                )
            # P0-1c: Combining --set-provider-id + --quarantine-link on SAME provider MUST fail closed!
            with self.assertRaises(ValueError):
                manage_entity_alias(
                    self.db, entity_type="team", target_id=t_a,
                    set_provider_ids=("transfermarkt:8888",),
                    quarantine_links=("transfermarkt:7773",), quarantine_reason="wrong_club_anchor",
                )
            # P2-1: Contradictory flag combos MUST fail closed!
            with self.assertRaises(ValueError):
                manage_entity_alias(
                    self.db, entity_type="team", target_id=t_a,
                    replace_wrong_keys=("wikidata:Q221940",), set_provider_ids=("wikidata:Q221940",),
                )
            with self.assertRaises(ValueError):
                manage_entity_alias(
                    self.db, entity_type="team", target_id=t_a,
                    replace_wrong_keys=("wikidata:Q221940",), add_old_ids=("wikidata:Q221940",),
                )
            # P1-3: --add-old-id on an already is_current=true key on target MUST fail closed!
            with self.assertRaises(ValueError):
                manage_entity_alias(
                    self.db, entity_type="team", target_id=t_a, add_old_ids=("transfermarkt:7773",),
                )

            # P1-5: --rename-to preserves BOTH valid_from AND valid_to! And --replace-wrong-key supersedes ops.reep_links!
            res = manage_entity_alias(
                self.db, entity_type="team", target_id=t_a,
                rename_to="KSC Lokeren", valid_from="2020-04-22", valid_to="2025-06-30",
                replace_wrong_keys=("wikidata:Q221940",), set_provider_ids=("wikidata:Q95183770",),
            )
            self.assertEqual(res["reep_links_superseded"], 1)

            # P1-4: Intersecting ON CONFLICT date range (existing valid_from=2020-04-22, new valid_to=2019-01-01)
            # MUST fail closed with ValueError in BOTH dry_run and live!
            for dr in (True, False):
                with self.assertRaises(ValueError):
                    manage_entity_alias(
                        self.db, entity_type="team", target_id=t_a,
                        add_names=("KSC Lokeren-Temse",), name_kind="historical",
                        valid_to="2019-01-01", dry_run=dr,
                    )

            # P2-4: Same-normalized rename ("KSC Lokeren" -> "K.S.C. Lokeren") must NOT overwrite historical key
            res_punct = manage_entity_alias(self.db, entity_type="team", target_id=t_a, rename_to="K.S.C. Lokeren")
            self.assertEqual(res_punct["names_added"], [])

            # P2-8: reconcile_teams() skips quarantined is_current=false Opta key AND allows a club holding
            # ONLY a retired is_current=false Opta key to link its new current Opta key (used_vega_ids check)!
            manage_entity_alias(self.db, entity_type="team", target_id=t_a, add_old_ids=("opta:opta_a_old_only", "opta:opta_a_quar_old"))
            manage_entity_alias(
                self.db, entity_type="team", target_id=t_a,
                quarantine_links=("opta:opta_a_quar_old",), quarantine_reason="bad_old_opta",
            )
            lmap, _ = reconcile_teams(
                self.db,
                [
                    {
                        "competition": "Belgian_Pro_League", "match_date": date(2025, 10, 1),
                        "home_score": 1, "away_score": 0,
                        "home_team_id": "opta_a_quar_old", "away_team_id": "opta_b_cur",
                        "home_team": "KSC Lokeren", "away_team": "Club Brugge",
                    },
                    {
                        "competition": "Belgian_Pro_League", "match_date": date(2025, 10, 8),
                        "home_score": 2, "away_score": 1,
                        "home_team_id": "opta_a_brand_new", "away_team_id": "opta_b_cur",
                        "home_team": "KSC Lokeren", "away_team": "Club Brugge",
                    },
                ],
                {"BEL"},
            )
            self.assertNotIn("opta_a_quar_old", lmap)
            self.assertEqual(lmap["opta_a_old_only"], t_a)
            self.assertEqual(lmap["opta_a_brand_new"], t_a)
        finally:
            self.db.execute("RESET ROLE")

        # Verify P1-5 valid_from & valid_to BOTH persisted, and Q221940 ops.reep_links superseded!
        self.assertEqual(
            self.db.execute(
                "SELECT valid_from, valid_to FROM core.entity_names WHERE entity_type='team' AND entity_id=%s AND normalized='ksclokerentemse'",
                (t_a,),
            ).fetchone(),
            (date(2020, 4, 22), date(2025, 6, 30)),
        )
        self.assertEqual(
            self.db.execute("SELECT status, status_reason FROM ops.reep_links WHERE target_key='Q221940'").fetchone(),
            ("superseded", "manual_wrong_key_removed"),
        )

    def test_pn104_review_enrichment_filters_and_resolve_item_e2e(self):
        self._reset()
        # Seed active club, merged loser pointing to active club, competing club, and two players
        t_root = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('KSC Lokeren', 'BEL') RETURNING id").fetchone()[0]
        t_loser = self.db.execute(
            "INSERT INTO core.teams(name, country_code, merged_into) VALUES ('Lokeren Old', 'BEL', %s) RETURNING id",
            (t_root,),
        ).fetchone()[0]
        t_other = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Club Brugge', 'BEL') RETURNING id").fetchone()[0]
        p_main = self.db.execute(
            "INSERT INTO core.players(name, birth_date, country_code) VALUES ('Jean Dupont', '1999-05-10', 'FRA') RETURNING id"
        ).fetchone()[0]

        self.db.execute(
            """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES
                 ('team', 'pitchapi', 't_lok01', %s, true),
                 ('team', 'opta', 'opta_t_lok_cur', %s, true),
                 ('team', 'opta', 'opta_t_other', %s, true),
                 ('player', 'pitchapi', 'p_jd01', %s, true)""",
            (t_root, t_root, t_other, p_main),
        )
        # Active Reep link on opta_t_lok_cur to verify supersession when --retire-old-key is used
        self.db.execute(
            """INSERT INTO ops.reep_links(
                 entity_type, target_provider, target_key, entity_id, reep_id,
                 release_stamp, release_sha256, direction, anchor_tier, anchor_provider, anchor_key, status)
               VALUES ('team', 'opta', 'opta_t_lok_cur', %s, 'rt_lok_01',
                       '2026-11-23.1', %s, 'forward', 'tier0a', 'transfermarkt', '7773', 'active')""",
            (t_root, "a" * 64),
        )
        self.db.execute(
            """INSERT INTO core.entity_names(entity_type, entity_id, name, normalized, kind, source)
               VALUES ('team', %s, 'Lokeren-Temse', 'lokerentemse', 'alias', 'vega')""",
            (t_root,),
        )

        # Insert 4 reviews covering team/player/ignored/conflict
        r_team_link = self.db.execute(
            """INSERT INTO ops.identity_review(entity_type, provider, provider_key, provider_name, candidate_entity_ids, reason, context, status)
               VALUES ('team', 'opta', 'opta_t_lok_new', 'KSC Lokeren-Temse', %s, 'AMBIGUOUS_TEAM_CANDIDATES', 'comps=Belgian_First_Division_B; country=BEL', 'pending')
               RETURNING id""",
            ([t_root, t_other],),
        ).fetchone()[0]
        r_team_create = self.db.execute(
            """INSERT INTO ops.identity_review(entity_type, provider, provider_key, provider_name, candidate_entity_ids, reason, context, status)
               VALUES ('team', 'opta', 'opta_t_newclub', 'FC Nouveau', %s, 'AMBIGUOUS_TEAM_CANDIDATES', 'comps=Ligue_2; country=FRA', 'pending')
               RETURNING id""",
            ([t_other],),
        ).fetchone()[0]
        r_team_ignore = self.db.execute(
            """INSERT INTO ops.identity_review(entity_type, provider, provider_key, provider_name, candidate_entity_ids, reason, context, status)
               VALUES ('team', 'opta', 'opta_t_amateur', 'AS Village', '{}', 'AMBIGUOUS_TEAM_CANDIDATES', 'comps=Coupe_de_France; country=FRA', 'pending')
               RETURNING id""",
        ).fetchone()[0]
        r_player = self.db.execute(
            """INSERT INTO ops.identity_review(entity_type, provider, provider_key, provider_name, candidate_entity_ids, reason, context, status)
               VALUES ('player', 'opta', 'opta_p_jd', 'J. Dupont', %s, 'AMBIGUOUS_PLAYER_LINEUP', 'team=PSG', 'pending')
               RETURNING id""",
            ([p_main],),
        ).fetchone()[0]

        # 1) Upgraded --mode review with filters & candidate enrichment
        rc, out, err = self._run_cli(["--mode", "review", "--entity-type", "team", "--reason", "AMBIGUOUS_*", "--limit", "10"])
        self.assertEqual(rc, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["returned"], 3)
        self.assertEqual(payload["total_matching"], 3)
        first = next(item for item in payload["reviews"] if item["id"] == r_team_link)
        self.assertEqual(len(first["candidate_details"]), 2)
        cand_root = next(c for c in first["candidate_details"] if c["id"] == t_root)
        self.assertEqual(cand_root["name"], "KSC Lokeren")
        self.assertEqual(cand_root["country_code"], "BEL")
        self.assertIn("pitchapi:t_lok01", cand_root["provider_ids"])
        self.assertIn("Lokeren-Temse", cand_root["entity_names"])

        # Player enrichment includes birth_date
        rc_p, out_p, err_p = self._run_cli(["--mode", "review", "--entity-type", "player"])
        self.assertEqual(rc_p, 0, err_p)
        p_payload = json.loads(out_p)
        self.assertEqual(p_payload["returned"], 1)
        self.assertEqual(p_payload["reviews"][0]["candidate_details"][0]["birth_date"], "1999-05-10")

        # 2) --mode resolve-item --dry-run MUST NOT mutate DB
        rc_dr, out_dr, err_dr = self._run_cli([
            "--mode", "resolve-item",
            "--review-id", str(r_team_link),
            "--action", "link",
            "--target-id", str(t_loser),  # merged loser -> must plan active root t_root!
            "--retire-old-key",
            "--record-historical-name",
            "--valid-from", "2020-04-22",
            "--valid-to", "2025-06-30",
            "--dry-run",
        ])
        self.assertEqual(rc_dr, 0, err_dr)
        dr = json.loads(out_dr)
        self.assertTrue(dr["dry_run"])
        self.assertEqual(dr["resolved_entity_id"], t_root)
        self.assertEqual(dr["key_mode"], "promoted_current")
        self.assertEqual(
            self.db.execute("SELECT status FROM ops.identity_review WHERE id=%s", (r_team_link,)).fetchone()[0],
            "pending",
        )
        self.assertIsNone(
            self.db.execute("SELECT entity_id FROM core.provider_ids WHERE provider_key='opta_t_lok_new'").fetchone()
        )

        # 3) Live --mode resolve-item (link via merged loser + retire old key + record historical name)
        rc_lk, out_lk, err_lk = self._run_cli([
            "--mode", "resolve-item",
            "--review-id", str(r_team_link),
            "--action", "link",
            "--target-id", str(t_loser),
            "--retire-old-key",
            "--record-historical-name",
            "--valid-from", "2020-04-22",
            "--valid-to", "2025-06-30",
            "--resolved-by", "hugo",
        ])
        self.assertEqual(rc_lk, 0, err_lk)
        lk = json.loads(out_lk)
        self.assertEqual(lk["status"], "ok")
        self.assertEqual(lk["resolved_entity_id"], t_root)
        # New key is current, old key retired (is_current=false), old Reep link superseded!
        keys = dict(self.db.execute(
            "SELECT provider_key, is_current FROM core.provider_ids WHERE entity_type='team' AND provider='opta' AND entity_id=%s",
            (t_root,),
        ).fetchall())
        self.assertEqual(keys, {"opta_t_lok_new": True, "opta_t_lok_cur": False})
        reep_st = self.db.execute(
            "SELECT status FROM ops.reep_links WHERE entity_type='team' AND target_provider='opta' AND target_key='opta_t_lok_cur'"
        ).fetchone()[0]
        self.assertEqual(reep_st, "superseded")
        hist = self.db.execute(
            "SELECT name, kind::text, valid_from, valid_to FROM core.entity_names WHERE entity_type='team' AND entity_id=%s AND kind='historical'",
            (t_root,),
        ).fetchone()
        self.assertEqual(hist, ("KSC Lokeren-Temse", "historical", date(2020, 4, 22), date(2025, 6, 30)))

        # 4) Re-resolving already-resolved item without --force must fail closed (rc != 0)
        rc_dup, _, _ = self._run_cli([
            "--mode", "resolve-item", "--review-id", str(r_team_link), "--action", "ignore",
        ])
        self.assertNotEqual(rc_dup, 0)

        # 5) Fail closed on key already owned by another entity
        r_hijack = self.db.execute(
            """INSERT INTO ops.identity_review(entity_type, provider, provider_key, provider_name, reason, status)
               VALUES ('team', 'opta', 'opta_t_other', 'Hijack Test', 'AMBIGUOUS_TEAM_CANDIDATES', 'pending') RETURNING id"""
        ).fetchone()[0]
        rc_hj, _, _ = self._run_cli([
            "--mode", "resolve-item", "--review-id", str(r_hijack), "--action", "link", "--target-id", str(t_root),
        ])
        self.assertNotEqual(rc_hj, 0)
        # Ownership of opta_t_other stays untouched on t_other
        self.assertEqual(
            self.db.execute("SELECT entity_id FROM core.provider_ids WHERE provider_key='opta_t_other'").fetchone()[0],
            t_other,
        )

        # 6) --action create materializes new team with country from context + binds provider_key
        rc_cr, out_cr, err_cr = self._run_cli([
            "--mode", "resolve-item", "--review-id", str(r_team_create), "--action", "create", "--resolved-by", "hugo",
        ])
        self.assertEqual(rc_cr, 0, err_cr)
        cr = json.loads(out_cr)
        new_tid = cr["resolved_entity_id"]
        self.assertIsNotNone(new_tid)
        self.assertEqual(
            self.db.execute("SELECT name, country_code FROM core.teams WHERE id=%s", (new_tid,)).fetchone(),
            ("FC Nouveau", "FRA"),
        )
        self.assertEqual(
            self.db.execute("SELECT entity_id FROM core.provider_ids WHERE provider_key='opta_t_newclub'").fetchone()[0],
            new_tid,
        )

        # 7) --action ignore marks ignored with 0 core.* rows created
        rc_ig, _, err_ig = self._run_cli([
            "--mode", "resolve-item", "--review-id", str(r_team_ignore), "--action", "ignore",
        ])
        self.assertEqual(rc_ig, 0, err_ig)
        self.assertIsNone(self.db.execute("SELECT entity_id FROM core.provider_ids WHERE provider_key='opta_t_amateur'").fetchone())
        self.assertEqual(
            self.db.execute("SELECT status FROM ops.identity_review WHERE id=%s", (r_team_ignore,)).fetchone()[0],
            "ignored",
        )

        # 8) Player review resolved via natural key (--entity-type/--provider/--provider-key)
        rc_pl, out_pl, err_pl = self._run_cli([
            "--mode", "resolve-item",
            "--entity-type", "player", "--provider", "opta", "--provider-key", "opta_p_jd",
            "--action", "link", "--target-id", str(p_main),
        ])
        self.assertEqual(rc_pl, 0, err_pl)
        self.assertEqual(
            self.db.execute("SELECT entity_id FROM core.provider_ids WHERE entity_type='player' AND provider_key='opta_p_jd'").fetchone()[0],
            p_main,
        )
        self.assertEqual(
            self.db.execute("SELECT status FROM ops.identity_review WHERE id=%s", (r_player,)).fetchone()[0],
            "linked",
        )

    def test_pn105_entity_alias_rename_old_id_replace_wikidata_and_reconcile_e2e(self):
        self._reset()
        # Simulate prod team 739 (KSC Lokeren-Temse -> KSC Lokeren) with wrong defunct Wikidata Q221940
        t_lok = self.db.execute(
            "INSERT INTO core.teams(name, country_code, founded_year, wikidata_fetched_at) VALUES ('KSC Lokeren-Temse', 'BEL', 1923, now()) RETURNING id"
        ).fetchone()[0]
        t_other = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('RSCA', 'BEL') RETURNING id").fetchone()[0]
        self.db.execute(
            """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES
                 ('team', 'opta', 'opta_lok_cur', %s, true),
                 ('team', 'wikidata', 'Q221940', %s, true),
                 ('team', 'transfermarkt', '7773', %s, true),
                 ('team', 'wikidata', 'Q_TAKEN', %s, true),
                 ('team', 'opta', 'opta_rsca', %s, true)""",
            (t_lok, t_lok, t_lok, t_other, t_other),
        )
        self.db.execute(
            """INSERT INTO ops.provider_links(entity_type, provider, provider_key, entity_id, rule, evidence)
               VALUES ('team', 'transfermarkt', '7773', %s, 'reep_bridge', 1)""",
            (t_lok,),
        )
        self.db.execute(
            """INSERT INTO ops.reep_links(
                 entity_type, target_provider, target_key, entity_id, reep_id,
                 release_stamp, release_sha256, direction, anchor_tier, anchor_provider, anchor_key, status)
               VALUES ('team', 'transfermarkt', '7773', %s, 'rt_lok_tm',
                       '2026-11-23.1', %s, 'reverse', 'tier0a', 'opta', 'opta_lok_cur', 'active')""",
            (t_lok, "b" * 64),
        )

        # 1) --dry-run performs zero writes
        rc_dr, out_dr, err_dr = self._run_cli([
            "--mode", "entity-alias",
            "--entity-type", "team", "--target-id", str(t_lok),
            "--rename-to", "KSC Lokeren",
            "--valid-to", "2025-06-30",
            "--set-provider-id", "wikidata:Q95183770",
            "--replace-wrong-key", "wikidata:Q221940",
            "--reset-wikidata",
            "--add-old-id", "opta:opta_lok_old_id",
            "--dry-run",
        ])
        self.assertEqual(rc_dr, 0, err_dr)
        self.assertTrue(json.loads(out_dr)["dry_run"])
        self.assertEqual(self.db.execute("SELECT name, founded_year FROM core.teams WHERE id=%s", (t_lok,)).fetchone(), ("KSC Lokeren-Temse", 1923))
        self.assertEqual(
            self.db.execute("SELECT provider_key FROM core.provider_ids WHERE entity_id=%s AND provider='wikidata'", (t_lok,)).fetchone()[0],
            "Q221940",
        )

        # 2) Fail closed when trying to set a provider key already owned by another team
        rc_conf, _, _ = self._run_cli([
            "--mode", "entity-alias",
            "--entity-type", "team", "--target-id", str(t_lok),
            "--set-provider-id", "wikidata:Q_TAKEN",
        ])
        self.assertNotEqual(rc_conf, 0)

        # 3) Live apply: rename + archive former name as historical + replace wrong Wikidata QID + reset wikidata + add retired Opta old_id
        rc_ok, out_ok, err_ok = self._run_cli([
            "--mode", "entity-alias",
            "--entity-type", "team", "--target-id", str(t_lok),
            "--rename-to", "KSC Lokeren",
            "--valid-to", "2025-06-30",
            "--add-name", "Sporting Lokeren Temse",
            "--name-kind", "alias",
            "--set-provider-id", "wikidata:Q95183770",
            "--replace-wrong-key", "wikidata:Q221940",
            "--reset-wikidata",
            "--add-old-id", "opta:opta_lok_old_id",
        ])
        self.assertEqual(rc_ok, 0, err_ok)
        res = json.loads(out_ok)
        self.assertEqual(res["status"], "ok")

        # Verify current name updated, founded_year & wikidata_fetched_at cleared
        row_t = self.db.execute("SELECT name, founded_year, wikidata_fetched_at FROM core.teams WHERE id=%s", (t_lok,)).fetchone()
        self.assertEqual(row_t, ("KSC Lokeren", None, None))
        # Verify wrong Q221940 deleted completely and Q95183770 is current
        wd_rows = self.db.execute(
            "SELECT provider_key, is_current FROM core.provider_ids WHERE entity_type='team' AND entity_id=%s AND provider='wikidata'",
            (t_lok,),
        ).fetchall()
        self.assertEqual(wd_rows, [("Q95183770", True)])
        # Verify historical former name & alias recorded in core.entity_names
        enames = {
            (r[0], r[1], r[2])
            for r in self.db.execute(
                "SELECT name, kind::text, valid_to FROM core.entity_names WHERE entity_type='team' AND entity_id=%s",
                (t_lok,),
            ).fetchall()
        }
        self.assertIn(("KSC Lokeren-Temse", "historical", date(2025, 6, 30)), enames)
        self.assertIn(("Sporting Lokeren Temse", "alias", None), enames)

        # 4) Verify reconcile_teams() resolves BOTH (a) retired Opta old_id AND (b) brand-new DB-only historical name without creating duplicates!
        t_ren = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('FC Nouveau Nom', 'FRA') RETURNING id").fetchone()[0]
        self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id) VALUES ('team','pitchapi','t_ren01',%s)", (t_ren,))
        rc_h, _, err_h = self._run_cli([
            "--mode", "entity-alias",
            "--entity-type", "team", "--target-id", str(t_ren),
            "--add-name", "Ancien Club Historique",
            "--name-kind", "historical",
            "--valid-from", "1950-01-01",
            "--valid-to", "2022-06-30",
        ])
        self.assertEqual(rc_h, 0, err_h)

        from vega.panna.reconcile import reconcile_teams
        self.db.execute("SET ROLE vega_collect")
        try:
            lmap, tstats = reconcile_teams(
                self.db,
                [
                    {
                        "competition": "Belgian_Pro_League", "match_date": date(2025, 9, 10),
                        "home_score": 1, "away_score": 0,
                        "home_team_id": "opta_lok_old_id", "away_team_id": "opta_rsca",
                        "home_team": "KSC Lokeren", "away_team": "RSCA",
                    },
                    {
                        "competition": "Ligue_1", "match_date": date(2025, 9, 11),
                        "home_score": 2, "away_score": 1,
                        "home_team_id": "opta_ancien_hist_01", "away_team_id": "opta_rsca",
                        "home_team": "Ancien Club Historique", "away_team": "RSCA",
                    },
                ],
                {"BEL", "FRA"},
            )
            self.assertEqual(lmap["opta_lok_old_id"], t_lok)
            self.assertEqual(lmap["opta_ancien_hist_01"], t_ren)
            self.assertEqual(tstats["auto_created"], 0)
        finally:
            self.db.execute("RESET ROLE")

        # 5) Quarantine link mirrors ops.provider_links -> ops.reep_links and validates snake_case reason
        rc_bad_q, _, _ = self._run_cli([
            "--mode", "entity-alias",
            "--entity-type", "team", "--target-id", str(t_lok),
            "--quarantine-link", "transfermarkt:7773",
            "--quarantine-reason", "Invalid-Reason-1",
        ])
        self.assertNotEqual(rc_bad_q, 0)

        rc_q, _, err_q = self._run_cli([
            "--mode", "entity-alias",
            "--entity-type", "team", "--target-id", str(t_lok),
            "--quarantine-link", "transfermarkt:7773",
            "--quarantine-reason", "wrong_club_anchor",
        ])
        self.assertEqual(rc_q, 0, err_q)
        pl_q = self.db.execute(
            "SELECT quarantined_at IS NOT NULL, quarantine_reason FROM ops.provider_links WHERE entity_type='team' AND provider='transfermarkt' AND provider_key='7773'"
        ).fetchone()
        rl_q = self.db.execute(
            "SELECT status, status_reason FROM ops.reep_links WHERE entity_type='team' AND target_provider='transfermarkt' AND target_key='7773'"
        ).fetchone()
        self.assertEqual(pl_q, (True, "wrong_club_anchor"))
        self.assertEqual(rl_q, ("quarantined", "wrong_club_anchor"))

    def test_pn106_rule_based_resolve_pending_team_reviews_without_hardcoded_keys(self):
        self._reset()
        from vega.panna.reconcile import resolve_pending_team_reviews

        t_d1_pitch = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Maribor', 'SVN') RETURNING id").fetchone()[0]
        t_d1_dup = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('NK Maribor', 'SVN') RETURNING id").fetchone()[0]
        t_ned = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('NEC Nijmegen', 'NED') RETURNING id").fetchone()[0]
        t_eve_men = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Everton', 'ENG') RETURNING id").fetchone()[0]
        t_ars_women = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Arsenal Women', 'ENG') RETURNING id").fetchone()[0]
        t_lyon = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Lyon', 'FRA') RETURNING id").fetchone()[0]
        t_halle_pitch = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Hallescher FC', 'GER') RETURNING id").fetchone()[0]
        t_fra_nat = self.db.execute("INSERT INTO core.teams(name, country_code, is_national) VALUES ('France', 'FRA', true) RETURNING id").fetchone()[0]
        self.db.execute(
            """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id) VALUES
                 ('team', 'pitchapi', 't_mar_p', %s),
                 ('team', 'pitchapi', 't_eve_p', %s),
                 ('team', 'pitchapi', 't_arsw_p', %s),
                 ('team', 'pitchapi', 't_lyo_p', %s),
                 ('team', 'pitchapi', 't_hal_p', %s),
                 ('team', 'pitchapi', 't_fra_p', %s)""",
            (t_d1_pitch, t_eve_men, t_ars_women, t_lyon, t_halle_pitch, t_fra_nat),
        )

        # Brand-new unseen Opta keys (ZERO hardcoded IDs!) covering all rule branches (PN-106, P1-6, P1-7, P2-5)
        cases = [
            ("opta_unseen_d1_club", "NK Maribor", [t_d1_pitch, t_d1_dup], "AMBIGUOUS_TEAM_CANDIDATES", "comps=Conference_League,Slovenian_Liga; country=SVN"),
            ("opta_unseen_caf_club", "NEC FC", [t_ned], "AMBIGUOUS_TEAM_CANDIDATES", "comps=CAF_Confederation_Cup; country=?"),
            ("opta_unseen_wsl_new", "Everton FC", [t_eve_men], "AMBIGUOUS_TEAM_CANDIDATES", "comps=WSL; country=ENG"),
            ("opta_unseen_wsl_existing", "Arsenal Women", [t_ars_women], "AMBIGUOUS_TEAM_CANDIDATES", "comps=WSL; country=ENG"),
            ("opta_unseen_u21_club", "Olympique Lyonnais U21", [t_lyon], "AMBIGUOUS_TEAM_CANDIDATES", "comps=Coupe_de_France; country=FRA"),
            ("opta_unseen_cup_d3_club", "Hallescher FC", [t_halle_pitch], "AMBIGUOUS_TEAM_CANDIDATES", "comps=DFB_Pokal; country=GER"),
            ("opta_unseen_nat_team", "France", [t_fra_nat], "AMBIGUOUS_TEAM_CANDIDATES", "comps=World_Cup; country=?"),
            ("opta_unseen_d7_club", "Little Village FC", [t_d1_dup], "AMBIGUOUS_TEAM_CANDIDATES", "comps=FA_Cup; country=ENG"),
            ("opta_unseen_tier4_club", "Lower League Two FC", [t_d1_dup], "AMBIGUOUS_TEAM_CANDIDATES", "comps=League_Two; country=ENG"),
            ("opta_unseen_reep_rev", "Pending Reep Club", [t_d1_dup], "REEP_ANCHOR_DISAGREEMENT", "comps=Ligue_1; country=FRA"),
        ]
        for pk, pn, cands, reason, ctx in cases:
            self.db.execute(
                """INSERT INTO ops.identity_review(entity_type, provider, provider_key, provider_name, candidate_entity_ids, reason, context, status)
                   VALUES ('team', 'opta', %s, %s, %s, %s, %s, 'pending')""",
                (pk, pn, cands, reason, ctx),
            )

        self.db.execute("SET ROLE vega_collect")
        try:
            summary = resolve_pending_team_reviews(self.db)
        finally:
            self.db.execute("RESET ROLE")

        self.assertEqual(summary["linked"], 4)
        self.assertEqual(summary["created"], 3)
        self.assertEqual(summary["ignored"], 2)

        # 1) D1/Continental club linked to PitchAPI candidate
        self.assertEqual(
            self.db.execute("SELECT entity_id FROM core.provider_ids WHERE provider_key='opta_unseen_d1_club'").fetchone()[0],
            t_d1_pitch,
        )
        # 2) CAF club created distinct from NED candidate
        caf_id = self.db.execute("SELECT entity_id FROM core.provider_ids WHERE provider_key='opta_unseen_caf_club'").fetchone()[0]
        self.assertNotEqual(caf_id, t_ned)
        # 3) WSL women's club without women's candidate created distinct from men's Everton
        wsl_id = self.db.execute("SELECT entity_id FROM core.provider_ids WHERE provider_key='opta_unseen_wsl_new'").fetchone()[0]
        self.assertNotEqual(wsl_id, t_eve_men)
        # 4) WSL women's club WITH existing women's PitchAPI candidate linked (no duplicate! P1-7)
        self.assertEqual(
            self.db.execute("SELECT entity_id FROM core.provider_ids WHERE provider_key='opta_unseen_wsl_existing'").fetchone()[0],
            t_ars_women,
        )
        # 5) Top-10 Euro U21 club created distinct from senior Lyon
        u21_id = self.db.execute("SELECT entity_id FROM core.provider_ids WHERE provider_key='opta_unseen_u21_club'").fetchone()[0]
        self.assertNotEqual(u21_id, t_lyon)
        # 6) Domestic-cup-only D3/PitchAPI club linked to its PitchAPI candidate (P1-6!)
        self.assertEqual(
            self.db.execute("SELECT entity_id FROM core.provider_ids WHERE provider_key='opta_unseen_cup_d3_club'").fetchone()[0],
            t_halle_pitch,
        )
        # 7) National team in World_Cup linked to national team (not duplicated as club! P1-7)
        self.assertEqual(
            self.db.execute("SELECT entity_id FROM core.provider_ids WHERE provider_key='opta_unseen_nat_team'").fetchone()[0],
            t_fra_nat,
        )
        # 8) Amateur domestic-cup-only club AND tier-4 League_Two club ignored (P2-5)
        for ig_key in ("opta_unseen_d7_club", "opta_unseen_tier4_club"):
            self.assertIsNone(self.db.execute("SELECT entity_id FROM core.provider_ids WHERE provider_key=%s", (ig_key,)).fetchone())
            self.assertEqual(
                self.db.execute("SELECT status FROM ops.identity_review WHERE provider_key=%s", (ig_key,)).fetchone()[0],
                "ignored",
            )
        # 9) REEP_% review left untouched in pending
        self.assertEqual(
            self.db.execute("SELECT status FROM ops.identity_review WHERE provider_key='opta_unseen_reep_rev'").fetchone()[0],
            "pending",
        )

    def test_r2_audit_mixed_name_kinds_quarantine_counts_and_nat_aliases(self):
        """Audit R2 regression tests for R2-P1-1, R2-P2-1, R2-P2-2, R2-P2-3 under vega_collect."""
        self._reset()
        from vega.panna.identity_cli import manage_entity_alias
        from vega.panna.reconcile import resolve_pending_team_reviews

        t_van = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Vanspor', 'TUR') RETURNING id").fetchone()[0]
        self.db.execute(
            """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current)
               VALUES ('team', 'wikidata', 'Q6080023', %s, true)""",
            (t_van,),
        )
        self.db.execute(
            """INSERT INTO ops.reep_links(
                 entity_type, target_provider, target_key, entity_id, reep_id,
                 release_stamp, release_sha256, direction, anchor_tier, anchor_provider, anchor_key, status)
               VALUES ('team', 'wikidata', 'Q6080023', %s, 'reep_van',
                       '2026-11-23.1', %s, 'reverse', 'tier0b', 'opta', 'opta_van', 'active')""",
            (t_van, "e" * 64),
        )

        # R2-P1-1: Production Command #4 mixed repeatable --add-name + --name-kind historical/alias with dates!
        rc_dr, out_dr, err_dr = self._run_cli([
            "--mode", "entity-alias", "--entity-type", "team", "--target-id", str(t_van),
            "--add-name", "Van Büyükşehir Belediyespor", "--name-kind", "historical",
            "--valid-from", "2014-07-01", "--valid-to", "2019-06-30",
            "--add-name", "Vanspor FK", "--name-kind", "alias",
            "--dry-run",
        ])
        self.assertEqual(rc_dr, 0, msg=err_dr)
        pl_dr = json.loads(out_dr)
        self.assertEqual(len(pl_dr["names_added"]), 2)
        self.assertEqual(pl_dr["names_added"][0], {
            "name": "Van Büyükşehir Belediyespor", "kind": "historical",
            "valid_from": "2014-07-01", "valid_to": "2019-06-30",
        })
        self.assertEqual(pl_dr["names_added"][1], {
            "name": "Vanspor FK", "kind": "alias",
            "valid_from": None, "valid_to": None,
        })

        # Apply live via CLI!
        rc_ap, out_ap, err_ap = self._run_cli([
            "--mode", "entity-alias", "--entity-type", "team", "--target-id", str(t_van),
            "--add-name", "Van Büyükşehir Belediyespor", "--name-kind", "historical",
            "--valid-from", "2014-07-01", "--valid-to", "2019-06-30",
            "--add-name", "Vanspor FK", "--name-kind", "alias",
        ])
        self.assertEqual(rc_ap, 0, msg=err_ap)
        names_db = {
            r[0]: (r[1], r[2], r[3], r[4])
            for r in self.db.execute(
                "SELECT name, kind::text, valid_from, valid_to, source::text FROM core.entity_names WHERE entity_type='team' AND entity_id=%s",
                (t_van,),
            ).fetchall()
        }
        self.assertEqual(
            names_db["Van Büyükşehir Belediyespor"],
            ("historical", date(2014, 7, 1), date(2019, 6, 30), "other"),
        )
        self.assertEqual(names_db["Vanspor FK"], ("alias", None, None, "other"))

        # R2-P1-1 fail-closed guards: mismatched --name-kind count, ambiguous multi-historical with dates, and --name-kind without --add-name
        rc_mis, _, _ = self._run_cli([
            "--mode", "entity-alias", "--entity-type", "team", "--target-id", str(t_van),
            "--add-name", "Name A", "--add-name", "Name B", "--add-name", "Name C",
            "--name-kind", "historical", "--name-kind", "alias",
        ])
        self.assertEqual(rc_mis, 1)
        rc_amb, _, _ = self._run_cli([
            "--mode", "entity-alias", "--entity-type", "team", "--target-id", str(t_van),
            "--add-name", "Hist A", "--name-kind", "historical",
            "--add-name", "Hist B", "--name-kind", "historical",
            "--valid-from", "2000-01-01", "--valid-to", "2005-01-01",
        ])
        self.assertEqual(rc_amb, 1)
        rc_orphan_k, _, _ = self._run_cli([
            "--mode", "entity-alias", "--entity-type", "team", "--target-id", str(t_van),
            "--rename-to", "Vanspor SK", "--name-kind", "alias",
        ])
        self.assertEqual(rc_orphan_k, 1)

        # R2-P2-2: Combining --replace-wrong-key + --quarantine-link on the SAME key MUST NOT double-count reep_links_superseded!
        self.db.execute("SET ROLE vega_collect")
        try:
            res_q = manage_entity_alias(
                self.db, entity_type="team", target_id=t_van,
                replace_wrong_keys=["wikidata:Q6080023"],
                quarantine_links=["wikidata:Q6080023"],
                quarantine_reason="defunct_club_qid",
            )
        finally:
            self.db.execute("RESET ROLE")
        self.assertEqual(res_q["reep_links_superseded"], 0)
        self.assertEqual(res_q["reep_links_quarantined"], 1)
        rl_row = self.db.execute(
            "SELECT status, status_reason FROM ops.reep_links WHERE entity_type='team' AND target_provider='wikidata' AND target_key='Q6080023'"
        ).fetchone()
        self.assertEqual(rl_row, ("quarantined", "defunct_club_qid"))

        # R2-P2-3: Uncatalogued national-team tournament alias (`Africa_Cup`) creates is_national=true;
        # and pre-existing core.provider_ids on a stale pending national review links instead of spawning an orphan team!
        t_sen_existing = self.db.execute(
            "INSERT INTO core.teams(name, is_national) VALUES ('Senegal', true) RETURNING id"
        ).fetchone()[0]
        self.db.execute(
            "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id) VALUES ('team', 'opta', 'opta_sen_bound', %s)",
            (t_sen_existing,),
        )
        self.db.execute(
            """INSERT INTO ops.identity_review(entity_type, provider, provider_key, provider_name, candidate_entity_ids, reason, context, status)
               VALUES
                 ('team', 'opta', 'opta_afcon_new', 'Comoros', '{}', 'NO_MATCH', 'comps=Africa_Cup; country=?', 'pending'),
                 ('team', 'opta', 'opta_sen_bound', 'Senegal', '{}', 'NO_MATCH', 'comps=Africa_Cup; country=?', 'pending')"""
        )
        teams_before = self.db.execute("SELECT count(*) FROM core.teams").fetchone()[0]
        self.db.execute("SET ROLE vega_collect")
        try:
            s_nat = resolve_pending_team_reviews(self.db)
        finally:
            self.db.execute("RESET ROLE")
        teams_after = self.db.execute("SELECT count(*) FROM core.teams").fetchone()[0]
        # Exactly 1 new team created (Comoros with is_national=true); Senegal linked to existing row without orphan!
        self.assertEqual(teams_after - teams_before, 1)
        self.assertEqual(s_nat["created"], 1)
        self.assertEqual(s_nat["linked"], 1)
        comoros_row = self.db.execute(
            """SELECT t.name, t.is_national FROM core.teams t
               JOIN core.provider_ids p ON p.entity_type='team' AND p.entity_id=t.id
               WHERE p.provider='opta' AND p.provider_key='opta_afcon_new'"""
        ).fetchone()
        self.assertEqual(comoros_row, ("Comoros", True))
        sen_rev = self.db.execute(
            "SELECT status, resolved_entity_id FROM ops.identity_review WHERE provider_key='opta_sen_bound'"
        ).fetchone()
        self.assertEqual(sen_rev, ("linked", t_sen_existing))

    def test_pn108_unhijack_team_cli_isolates_amateur_merges_dup_and_cleans_agg(self):
        """PN-108 (tests-first RED->GREEN): --mode unhijack-team mirrors Amiens SC/AC & FC/SV Schaffhausen under vega_collect + calc_conn."""
        self._reset()
        from vega.panna.identity_cli import unhijack_team

        self.db.execute("INSERT INTO core.seasons(id, label) VALUES (2021, '2021/2022') ON CONFLICT DO NOTHING")
        self.db.execute("INSERT INTO core.countries(code) VALUES ('SUI') ON CONFLICT DO NOTHING")

        # Setup faithful Amiens SC (hijacked by Amiens AC) + Amiens SC Opta dup + opponent clubs
        t_canon = self.db.execute(
            "INSERT INTO core.teams(name, country_code) VALUES ('Amiens AC', 'FRA') RETURNING id"
        ).fetchone()[0]
        t_dup = self.db.execute(
            "INSERT INTO core.teams(name, country_code) VALUES ('Amiens SC', 'FRA') RETURNING id"
        ).fetchone()[0]
        t_opp_l2 = self.db.execute(
            "INSERT INTO core.teams(name, country_code) VALUES ('SM Caen', 'FRA') RETURNING id"
        ).fetchone()[0]
        t_opp_am = self.db.execute(
            "INSERT INTO core.teams(name, country_code) VALUES ('FC Dutemple', 'FRA') RETURNING id"
        ).fetchone()[0]
        t_other_pa = self.db.execute(
            "INSERT INTO core.teams(name, country_code) VALUES ('Paris FC', 'FRA') RETURNING id"
        ).fetchone()[0]

        self.db.execute(
            """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES
                 ('team', 'pitchapi', 't_1yTLn3', %s, true),
                 ('team', 'transfermarkt', '1416', %s, true),
                 ('team', 'opta', 'opta_amiens_ac', %s, true),
                 ('team', 'fbref', '6917ef41', %s, true),
                 ('team', 'opta', 'opta_amiens_sc', %s, true),
                 ('team', 'fbref', '25622401', %s, true),
                 ('team', 'pitchapi', 't_pfc_pa', %s, true),
                 ('team', 'opta', 'opta_pfc', %s, true)""",
            (t_canon, t_canon, t_canon, t_canon, t_dup, t_dup, t_other_pa, t_other_pa),
        )
        self.db.execute(
            """INSERT INTO core.entity_names(entity_type, entity_id, name, normalized, kind, source) VALUES
                 ('team', %s, 'Amiens AC', 'amiens ac', 'source_spelling', 'vega'),
                 ('team', %s, 'Amiens SC', 'amiens sc', 'source_spelling', 'openfootball')""",
            (t_canon, t_canon),
        )
        self.db.execute(
            """INSERT INTO ops.reep_links(
                 entity_type, target_provider, target_key, entity_id, reep_id,
                 release_stamp, release_sha256, direction, anchor_tier, anchor_provider, anchor_key, status)
               VALUES
                 ('team', 'opta', 'opta_amiens_ac', %s, 'rt_ac', '2026-11-23.1', %s, 'forward', 'tier0a', 'transfermarkt', '99999', 'active'),
                 ('team', 'opta', 'opta_amiens_sc', %s, 'rt_sc', '2026-11-23.1', %s, 'forward', 'tier0a', 'transfermarkt', '1416', 'active')""",
            (t_canon, "a" * 64, t_dup, "b" * 64),
        )

        # Competitions & editions: Ligue 2 (PitchAPI, s2025) + Coupe de France (Opta, s2021 & s2025)
        c_l2 = self.db.execute(
            "INSERT INTO core.competitions(name, country_code, kind, tier) VALUES ('Ligue 2', 'FRA', 'league', 2) RETURNING id"
        ).fetchone()[0]
        c_cdf = self.db.execute(
            "INSERT INTO core.competitions(name, country_code, kind) VALUES ('Coupe de France', 'FRA', 'cup') RETURNING id"
        ).fetchone()[0]
        cs_l2 = self.db.execute(
            "INSERT INTO core.competition_seasons(competition_id, season_id) VALUES (%s, 2025) RETURNING id",
            (c_l2,),
        ).fetchone()[0]
        cs_cdf_21 = self.db.execute(
            "INSERT INTO core.competition_seasons(competition_id, season_id) VALUES (%s, 2021) RETURNING id",
            (c_cdf,),
        ).fetchone()[0]
        cs_cdf_25 = self.db.execute(
            "INSERT INTO core.competition_seasons(competition_id, season_id) VALUES (%s, 2025) RETURNING id",
            (c_cdf,),
        ).fetchone()[0]

        # Match 1: canon PitchAPI Ligue 2 match (MUST STAY on t_canon!)
        m_l2 = self.db.execute(
            """INSERT INTO core.matches(competition_season_id, season_id, match_date, home_team_id, away_team_id,
                                        home_score, away_score, status, source)
               VALUES (%s, 2025, '2025-09-10', %s, %s, 2, 1, 'finished', 'pitchapi') RETURNING id""",
            (cs_l2, t_canon, t_opp_l2),
        ).fetchone()[0]
        self.db.execute(
            "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id) VALUES ('match', 'pitchapi', 'm_l2_1', %s)",
            (m_l2,),
        )
        # Match 2: amateur Opta-only match on t_canon (MUST MOVE to newly isolated Amiens AC team!)
        m_am = self.db.execute(
            """INSERT INTO core.matches(competition_season_id, season_id, match_date, home_team_id, away_team_id,
                                        home_team_name, away_team_name, home_score, away_score, status, source)
               VALUES (%s, 2021, '2021-11-14', %s, %s, 'FC Dutemple', 'Amiens AC', 1, 2, 'finished', 'opta') RETURNING id""",
            (cs_cdf_21, t_opp_am, t_canon),
        ).fetchone()[0]
        # Match 3: real Amiens SC Opta Coupe de France match on t_dup (MUST MOVE to t_canon!)
        m_sc = self.db.execute(
            """INSERT INTO core.matches(competition_season_id, season_id, match_date, home_team_id, away_team_id,
                                        home_score, away_score, status, source)
               VALUES (%s, 2025, '2025-11-29', %s, %s, 0, 4, 'finished', 'opta') RETURNING id""",
            (cs_cdf_25, t_opp_am, t_dup),
        ).fetchone()[0]
        self.db.execute(
            "INSERT INTO core.team_seasons(team_id, competition_season_id) VALUES (%s, %s), (%s, %s), (%s, %s)",
            (t_canon, cs_l2, t_canon, cs_cdf_21, t_dup, cs_cdf_25),
        )
        # Seed agg.team_elo on m_am and m_sc to verify Beat-2 agg cleanup
        run_id = self.db.execute(
            """INSERT INTO agg.power_runs(
                 kind, season_id, method_version, elo_initial, elo_k, elo_home_advantage,
                 regularisation_minutes, eligibility_minutes, total_weight, rate_weight, min_reference_matches, status)
               VALUES ('elo', 2025, 'pn108', 1500, 20, 60, 450, 900, 0.5, 0.5, 10, 'published') RETURNING id"""
        ).fetchone()[0]
        self.db.execute(
            """INSERT INTO agg.team_elo(match_id, team_id, season_id, elo_before, elo_after, expected, result, run_id)
               VALUES (%s, %s, 2021, 1500.0, 1505.0, 0.5, 1.0, %s),
                      (%s, %s, 2025, 1500.0, 1510.0, 0.5, 1.0, %s)""",
            (m_am, t_canon, run_id, m_sc, t_dup, run_id),
        )

        # 1) Fail-closed guards: same ID, dup with PitchAPI key, dry-run zero writes
        with self.assertRaises(ValueError):
            unhijack_team(self.db, canon_id=t_canon, dup_id=t_canon)
        with self.assertRaises(ValueError):
            unhijack_team(self.db, canon_id=t_canon, dup_id=t_other_pa)

        teams_before = self.db.execute("SELECT count(*) FROM core.teams").fetchone()[0]
        rc_dr, out_dr, err_dr = self._run_cli([
            "--mode", "unhijack-team",
            "--canon-id", str(t_canon), "--dup-id", str(t_dup),
            "--dry-run",
        ])
        self.assertEqual(rc_dr, 0, msg=err_dr)
        pl_dr = json.loads(out_dr)
        self.assertTrue(pl_dr["dry_run"])
        self.assertEqual(pl_dr["canon_id"], t_canon)
        self.assertEqual(pl_dr["dup_id"], t_dup)
        self.assertEqual(pl_dr["restored_canon_name"], "Amiens SC")
        self.assertEqual(pl_dr["detached_amateur_name"], "Amiens AC")
        self.assertEqual(pl_dr["amateur_opta_matches_to_isolate"], 1)
        self.assertEqual(pl_dr["dup_matches_to_move"], 1)
        self.assertEqual(sorted(pl_dr["detached_providers"]), ["fbref", "opta"])
        self.assertEqual(self.db.execute("SELECT count(*) FROM core.teams").fetchone()[0], teams_before)

        # 2) Live apply via CLI with separate calc connection (just like Fargate vega_collect + vega_calc!)
        rc_ap, out_ap, err_ap = self._run_cli([
            "--mode", "unhijack-team",
            "--canon-id", str(t_canon), "--dup-id", str(t_dup),
            "--calc-database-url", DSN,
        ])
        self.assertEqual(rc_ap, 0, msg=err_ap)
        pl_ap = json.loads(out_ap)
        self.assertEqual(pl_ap["status"], "ok")
        self.assertFalse(pl_ap["dry_run"])
        amateur_tid = pl_ap["detached_team_id"]
        self.assertIsNotNone(amateur_tid)
        self.assertNotIn(amateur_tid, (t_canon, t_dup))

        # Verify core.teams names & merged_into
        self.assertEqual(
            self.db.execute("SELECT name, merged_into FROM core.teams WHERE id=%s", (t_canon,)).fetchone(),
            ("Amiens SC", None),
        )
        self.assertEqual(
            self.db.execute("SELECT name, merged_into FROM core.teams WHERE id=%s", (t_dup,)).fetchone(),
            ("Amiens SC", t_canon),
        )
        self.assertEqual(
            self.db.execute("SELECT name, country_code, merged_into FROM core.teams WHERE id=%s", (amateur_tid,)).fetchone(),
            ("Amiens AC", "FRA", None),
        )

        # Verify provider_ids: canon has PitchAPI + TM 1416 + opta_amiens_sc + fbref 25622401; amateur has opta_amiens_ac + fbref 6917ef41
        canon_pids = {
            (r[0], r[1])
            for r in self.db.execute(
                "SELECT provider::text, provider_key FROM core.provider_ids WHERE entity_type='team' AND entity_id=%s AND is_current",
                (t_canon,),
            ).fetchall()
        }
        am_pids = {
            (r[0], r[1])
            for r in self.db.execute(
                "SELECT provider::text, provider_key FROM core.provider_ids WHERE entity_type='team' AND entity_id=%s AND is_current",
                (amateur_tid,),
            ).fetchall()
        }
        self.assertEqual(
            canon_pids,
            {("pitchapi", "t_1yTLn3"), ("transfermarkt", "1416"), ("opta", "opta_amiens_sc"), ("fbref", "25622401")},
        )
        self.assertEqual(am_pids, {("opta", "opta_amiens_ac"), ("fbref", "6917ef41")})

        # Verify stale hijacker name removed from canon & matches moved accurately
        self.assertIsNone(
            self.db.execute(
                "SELECT 1 FROM core.entity_names WHERE entity_type='team' AND entity_id=%s AND normalized='amiens ac'",
                (t_canon,),
            ).fetchone()
        )
        self.assertEqual(self.db.execute("SELECT home_team_id FROM core.matches WHERE id=%s", (m_l2,)).fetchone()[0], t_canon)
        self.assertEqual(self.db.execute("SELECT away_team_id FROM core.matches WHERE id=%s", (m_am,)).fetchone()[0], amateur_tid)
        self.assertEqual(self.db.execute("SELECT away_team_id FROM core.matches WHERE id=%s", (m_sc,)).fetchone()[0], t_canon)

        # Verify ops.reep_links rebound cleanly
        rl_ac = self.db.execute(
            "SELECT entity_id, status FROM ops.reep_links WHERE entity_type='team' AND target_provider='opta' AND target_key='opta_amiens_ac'"
        ).fetchone()
        rl_sc = self.db.execute(
            "SELECT entity_id, status FROM ops.reep_links WHERE entity_type='team' AND target_provider='opta' AND target_key='opta_amiens_sc'"
        ).fetchone()
        self.assertEqual(rl_ac, (amateur_tid, "active"))
        self.assertEqual(rl_sc, (t_canon, "active"))

        # Verify Beat-2 agg.team_elo cleanup deleted stale dup & isolated amateur rows
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM agg.team_elo WHERE team_id=%s OR match_id=%s", (t_dup, m_am)).fetchone()[0],
            0,
        )

        # 3) Second run on already-merged dup_id MUST fail closed!
        rc_again, _, _ = self._run_cli([
            "--mode", "unhijack-team",
            "--canon-id", str(t_canon), "--dup-id", str(t_dup),
        ])
        self.assertEqual(rc_again, 1)

        # 4) Verify role-separated prod execution: vega_collect on main conn + vega_calc on calc_conn (Schaffhausen pattern, no FBref)
        t_sch_c = self.db.execute(
            "INSERT INTO core.teams(name, country_code) VALUES ('SV Schaffhausen', 'SUI') RETURNING id"
        ).fetchone()[0]
        t_sch_d = self.db.execute(
            "INSERT INTO core.teams(name, country_code) VALUES ('FC Schaffhausen', NULL) RETURNING id"
        ).fetchone()[0]
        self.db.execute(
            """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES
                 ('team', 'pitchapi', 't_1Rl6fZ', %s, true),
                 ('team', 'transfermarkt', '1277', %s, true),
                 ('team', 'opta', 'opta_sv_sch', %s, true),
                 ('team', 'opta', 'opta_fc_sch', %s, true)""",
            (t_sch_c, t_sch_c, t_sch_c, t_sch_d),
        )
        m_sch_am = self.db.execute(
            """INSERT INTO core.matches(competition_season_id, season_id, match_date, home_team_id, away_team_id,
                                        home_score, away_score, status, source)
               VALUES (%s, 2025, '2025-08-16', %s, %s, 0, 5, 'finished', 'opta') RETURNING id""",
            (cs_cdf_25, t_sch_c, t_opp_am),
        ).fetchone()[0]
        m_sch_fc = self.db.execute(
            """INSERT INTO core.matches(competition_season_id, season_id, match_date, home_team_id, away_team_id,
                                        home_score, away_score, status, source)
               VALUES (%s, 2025, '2025-08-17', %s, %s, 2, 1, 'finished', 'opta') RETURNING id""",
            (cs_cdf_25, t_sch_d, t_opp_l2),
        ).fetchone()[0]
        self.db.execute(
            """INSERT INTO agg.team_elo(match_id, team_id, season_id, elo_before, elo_after, expected, result, run_id)
               VALUES (%s, %s, 2025, 1400.0, 1390.0, 0.5, 0.0, %s)""",
            (m_sch_am, t_sch_c, run_id),
        )
        with psycopg.connect(DSN, autocommit=True) as calc_c:
            calc_c.execute("SET ROLE vega_calc")
            self.db.execute("SET ROLE vega_collect")
            try:
                res_sch = unhijack_team(
                    self.db, canon_id=t_sch_c, dup_id=t_sch_d, calc_conn=calc_c,
                )
            finally:
                self.db.execute("RESET ROLE")
                calc_c.execute("RESET ROLE")
        self.assertEqual(res_sch["status"], "ok")
        self.assertEqual(res_sch["agg_status"], "ok")
        self.assertEqual(res_sch["detached_providers"], ["opta"])
        self.assertEqual(
            self.db.execute("SELECT name, country_code FROM core.teams WHERE id=%s", (t_sch_c,)).fetchone(),
            ("FC Schaffhausen", "SUI"),
        )
        self.assertEqual(
            self.db.execute("SELECT home_team_id FROM core.matches WHERE id=%s", (m_sch_am,)).fetchone()[0],
            res_sch["detached_team_id"],
        )
        self.assertEqual(
            self.db.execute("SELECT home_team_id FROM core.matches WHERE id=%s", (m_sch_fc,)).fetchone()[0],
            t_sch_c,
        )
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM agg.team_elo WHERE match_id=%s", (m_sch_am,)).fetchone()[0],
            0,
        )

    def test_repair_false_dob_merges_split_roles_and_idempotent(self):
        """Split-role (vega_collect + vega_calc) E2E test for `--mode repair-false-dob-merges`."""
        if pa is None or pq is None:
            self.skipTest("pyarrow required for repair-false-dob-merges parquet fixture")
        self._reset()
        self.db.execute(
            "INSERT INTO core.countries(code) VALUES ('SEN'), ('MTN'), ('BRA') ON CONFLICT DO NOTHING"
        )
        from psycopg.conninfo import make_conninfo
        from vega.panna.__main__ import main as panna_main
        from vega.panna.ownership import repair_false_dob_merges
        from vega.store import Store

        sid = Store(self.db).season("2025/2026")
        comp_id = self.db.execute(
            "INSERT INTO core.competitions(name, country_code, kind, tier) VALUES ('Intl Cup', 'FRA', 'cup', 1) RETURNING id"
        ).fetchone()[0]
        ed = self.db.execute(
            "INSERT INTO core.competition_seasons(competition_id, season_id) VALUES (%s, %s) RETURNING id",
            (comp_id, sid),
        ).fetchone()[0]
        self.db.execute(
            "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('competition','opta','Intl_Cup',%s,true)",
            (comp_id,),
        )

        def _mk_team(name, cc, okey, *, is_nat=False):
            tid = self.db.execute(
                "INSERT INTO core.teams(name, country_code, is_national) VALUES (%s,%s,%s) RETURNING id",
                (name, cc, is_nat),
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('team','opta',%s,%s,true)",
                (okey, tid),
            )
            return tid

        def _mk_player(name, dob, cc, *, pkey=None, okey=None, tmkey=None, merged_into=None):
            pid = self.db.execute(
                "INSERT INTO core.players(name, birth_date, country_code, merged_into) VALUES (%s,%s,%s,%s) RETURNING id",
                (name, dob, cc, merged_into),
            ).fetchone()[0]
            for prov, key in (("pitchapi", pkey), ("opta", okey), ("transfermarkt", tmkey)):
                if key:
                    self.db.execute(
                        "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('player',%s,%s,%s,true)",
                        (prov, key, pid),
                    )
            return pid

        def _mk_match(home_tid, away_tid, mdate, omid):
            mid = self.db.execute(
                """INSERT INTO core.matches(competition_season_id, season_id, home_team_id, away_team_id,
                                            match_date, status, home_score, away_score, source)
                   VALUES (%s,%s,%s,%s,%s,'finished',1,0,'opta') RETURNING id""",
                (ed, sid, home_tid, away_tid, mdate),
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta',%s,%s,true)",
                (omid, mid),
            )
            for fam in ("summary", "lineups", "player_stats", "events", "shots", "advanced_players", "player_halves"):
                self.db.execute(
                    "INSERT INTO ops.family_provenance(match_id, family, provider) VALUES (%s,%s,'opta') ON CONFLICT (match_id, family) DO UPDATE SET provider='opta'",
                    (mid, fam),
                )
            self.db.execute(
                "INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (%s,%s,%s,'home',true),(%s,%s,%s,'away',true) ON CONFLICT DO NOTHING",
                (sid, mid, home_tid, sid, mid, away_tid),
            )
            return mid

        t_mtn = _mk_team("Mauritania", "MTN", "ot_mtn", is_nat=True)
        t_sun = _mk_team("Sunderland AFC", "ENG", "ot_sun")
        t_opp = _mk_team("Opponent FC", "FRA", "ot_opp")
        t_bah = _mk_team("EC Bahia", "BRA", "ot_bah")

        # Genuine false merge (two distinct Opta players with >365d DOB gap)
        p_abdoullah = _mk_player("Abdoullah Ba", date(2003, 7, 31), "SEN", pkey="p_abdoullah", okey="op_abdoullah", tmkey="654412")
        p_adama = _mk_player("Adama Ba", date(1993, 8, 27), None, merged_into=p_abdoullah)
        # Single-player DOB-typo control (same Opta key -> MUST remain merged)
        p_luizao_s = _mk_player("Luizão", date(1987, 1, 3), "BRA", pkey="p_luizao", okey="op_luizao", tmkey="381032")
        p_luizao_l = _mk_player("Luizão", date(1998, 2, 20), "BRA", merged_into=p_luizao_s)

        m_sun = _mk_match(t_sun, t_opp, date(2025, 9, 10), "om_sun")
        m_mtn = _mk_match(t_mtn, t_opp, date(2025, 9, 15), "om_mtn")
        m_bah = _mk_match(t_bah, t_opp, date(2025, 9, 20), "om_bah")
        m_third = _mk_match(t_mtn, t_opp, date(2025, 9, 25), "om_third")

        for mid, tid, pid, okey_db, src_key in (
            (m_sun, t_sun, p_abdoullah, "op_abdoullah", "op_abdoullah"),
            (m_mtn, t_mtn, p_abdoullah, None, "op_adama"),
            (m_bah, t_bah, p_luizao_s, None, None),
            (m_third, t_mtn, p_abdoullah, "op_third_stamped", "op_third_stamped"),
        ):
            self.db.execute(
                "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (%s,%s,%s,%s,true,7)",
                (sid, mid, tid, pid),
            )
            self.db.execute(
                "INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, position, minutes_played, opta_player_key) VALUES (%s,%s,%s,%s,'Midfielder',80,%s)",
                (sid, mid, tid, pid, okey_db),
            )
            self.db.execute(
                "INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played, goals, total_shots) VALUES (%s,%s,%s,%s,80,1,2)",
                (sid, mid, tid, pid),
            )
            self.db.execute(
                "INSERT INTO core.match_events(season_id, match_id, team_id, seq, event_type, minute, player_id) VALUES (%s,%s,%s,1,'goal',42,%s)",
                (sid, mid, tid, pid),
            )
            self.db.execute(
                "INSERT INTO core.shots(season_id, match_id, team_id, shot_no, player_id, provider_shot_key, minute, x, y, outcome) VALUES (%s,%s,%s,1,%s,%s,42,95.0,34.0,'goal')",
                (sid, mid, tid, pid, f"900{mid}"),
            )
            self.db.execute(
                "INSERT INTO core.match_actions(season_id, match_id, ordinal, team_id, player_id, type_code, minute, event_id, source_player_key) VALUES (%s,%s,1,%s,%s,1,15,%s,%s)",
                (sid, mid, tid, pid, mid * 100 + 1, src_key),
            )

        run_id = self.db.execute(
            """INSERT INTO agg.power_runs(
                 kind, season_id, method_version, elo_initial, elo_k, elo_home_advantage,
                 regularisation_minutes, eligibility_minutes, total_weight, rate_weight, min_reference_matches, status)
               VALUES ('elo', %s, 'pn89_split', 1500, 20, 60, 450, 900, 0.5, 0.5, 10, 'published') RETURNING id""",
            (sid,),
        ).fetchone()[0]
        self.db.execute(
            "INSERT INTO agg.player_match_grades(season_id, match_id, player_id, award_season, team_id, role, minutes, z, first_z, run_id) VALUES (%s,%s,%s,%s,%s,'midfielder',80,0.5,0.5,%s)",
            (sid, m_mtn, p_abdoullah, sid, t_mtn, run_id),
        )

        with tempfile.TemporaryDirectory(prefix="pn89_split_") as td:
            td_p = Path(td)
            lu = {
                k: [] for k in (
                    "match_id", "team_id", "team_position", "player_id", "player_name",
                    "position", "shirt_number", "is_starter", "minutes_played",
                    "sub_on_minute", "sub_off_minute", "formation_place",
                )
            }
            for omid, htid, opid, pname in (
                ("om_sun", "ot_sun", "op_abdoullah", "Abdoullah Ba"),
                ("om_mtn", "ot_mtn", "op_adama", "Adama Ba"),
                ("om_bah", "ot_bah", "op_luizao", "Luizão"),
                ("om_third", "ot_mtn", "op_adama", "Adama Ba"),
            ):
                for side_label, tid_s, row_p in (("home", htid, (opid, pname)), ("away", "ot_opp", (f"op_a_{omid}", "Opp"))):
                    lu["match_id"].append(omid)
                    lu["team_id"].append(tid_s)
                    lu["team_position"].append(side_label)
                    lu["player_id"].append(row_p[0])
                    lu["player_name"].append(row_p[1])
                    lu["position"].append("Midfielder")
                    lu["shirt_number"].append(7.0)
                    lu["is_starter"].append(True)
                    lu["minutes_played"].append(80.0)
                    lu["sub_on_minute"].append(0.0)
                    lu["sub_off_minute"].append(None)
                    lu["formation_place"].append("1")
            lu_path = td_p / "opta_lineups.parquet"
            pl_path = td_p / "opta_players.parquet"
            pq.write_table(pa.table(lu), lu_path)
            pq.write_table(
                pa.table({
                    "player_id": ["op_abdoullah", "op_adama", "op_luizao"],
                    "player_name": ["A. Ba", "Adama Ba", "Luizão"],
                    "first_name": ["Abdoullah", "Adama", "Luiz"],
                    "last_name": ["Ba", "Ba", "Palhares"],
                    "dob": ["2003-07-31", "1993-08-27", "1998-02-20"],
                    "nationality": ["Senegal", "Mauritania", "Brazil"],
                }),
                pl_path,
            )

            collect_dsn = make_conninfo(DSN, options="-c role=vega_collect")
            calc_dsn = make_conninfo(DSN, options="-c role=vega_calc")
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = panna_main([
                    "--mode", "repair-false-dob-merges",
                    "--database-url", collect_dsn,
                    "--calc-database-url", calc_dsn,
                    "--opta-lineups", str(lu_path),
                    "--opta-players", str(pl_path),
                ])
            self.assertEqual(rc, 0, buf.getvalue())
            live = json.loads(buf.getvalue())
            self.assertEqual(live["pairs_unmerged"], 1, live)
            self.assertEqual(live["matches_moved"], 1, live)
            self.assertEqual(live["agg_rows_deleted"], 1, live)

            # Adama Ba unmerged; Luizão single-player typo stays merged.
            self.assertIsNone(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_adama,)).fetchone()[0])
            self.assertEqual(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_luizao_l,)).fetchone()[0], p_luizao_s)
            for tbl in ("lineup_players", "opta_lineup_details", "player_match_stats", "match_events", "shots", "match_actions"):
                self.assertEqual(self.db.execute(f"SELECT player_id FROM core.{tbl} WHERE match_id=%s", (m_mtn,)).fetchone()[0], p_adama, tbl)
                self.assertEqual(self.db.execute(f"SELECT player_id FROM core.{tbl} WHERE match_id=%s", (m_sun,)).fetchone()[0], p_abdoullah, tbl)
                self.assertEqual(self.db.execute(f"SELECT player_id FROM core.{tbl} WHERE match_id=%s", (m_bah,)).fetchone()[0], p_luizao_s, tbl)
                self.assertEqual(self.db.execute(f"SELECT player_id FROM core.{tbl} WHERE match_id=%s", (m_third,)).fetchone()[0], p_abdoullah, tbl)
            self.assertEqual(self.db.execute("SELECT count(*) FROM agg.player_match_grades WHERE match_id=%s AND player_id=%s", (m_mtn, p_abdoullah)).fetchone()[0], 0)
            self.assertEqual(self.db.execute("SELECT count(*) FROM ops.dirty_scopes WHERE scope_kind='competition_season'").fetchone()[0], 0)

            # Rerun is an idempotent no-op.
            rerun = repair_false_dob_merges(
                self.db, opta_lineups_path=lu_path, opta_players_path=pl_path, calc_conn=self.db, dry_run=False,
            )
            self.assertEqual((rerun["pairs_unmerged"], rerun["matches_moved"]), (0, 0), rerun)


if __name__ == "__main__":
    unittest.main()
