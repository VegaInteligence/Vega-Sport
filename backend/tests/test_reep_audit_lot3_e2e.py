"""End-to-end PostgreSQL 18.3 regression tests for Lot 3 Reep v1 Hardening PN-99..PN-103 (GH #385 / VI-203).

Written FIRST (RED before implementation) per AGENTS.md testing discipline:
  - PN-99 (P1-10): Stub-merge (`merge_reep_zero_fact_stubs`) & Pass 1 Reep adoption (`_adoption_reep_compatible`)
    write `ops.reep_links` + `ops.provider_links(rule='reep_bridge')` so `F08` precision audit excludes them,
    and enforce entity-level quarantine, `PN-57` non-circularity, multi-anchor dissent, and gender guards.
  - PN-100 (P1-11): `rebind_reep_links_on_merge()` supersedes survivor's demoted active Reep link FIRST instead of
    inverting active/superseded when loser's key becomes current; Pass 1 split/Mode C detach, orphan player deletes,
    and snapshot match deletes update/supersede `ops.reep_links`.
  - PN-101 (P1-12): `_build_reep_index_impl()` delta-cache sets `subset_hit` on overlapping key sets (never leaking
    unrequested cached keys) and uses copy-on-write (never mutating previously returned `ReepIndex` in-place).
  - PN-102 (P2): `run_sync` logs `sync_complete` with `status="degraded"` (never `"ok"`) & CLI returns exit 1 when
    Reep degrades; 12 FIFA/ISO-3 country mappings + `GBR`/`ENG` alignment; ascending `vega_tid` Stage 0 lock order.
  - PN-103 (P2): `transfermarkt.Reader` caches `_has_reep_links()`, avoids duplicate `player_of` lookups, mirrors
    `quarantine()` into `ops.reep_links`, clears stale quarantined club in `move_changes()`, and Mode C clears stale
    Transfermarkt `birth_date_source_url` & `preferred_foot` / `preferred_foot_source_url`.

Run against disposable PG 18.3:
  VEGA_V2_PANNADATA_E2E_DSN=postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_reep_lot3_test \\
    PYTHONPATH=backend:backend/tests python3 -m unittest -v test_reep_audit_lot3_e2e
"""

from contextlib import redirect_stdout
from datetime import date
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

try:
    import psycopg
    import pyarrow as pa
    import pyarrow.parquet as pq
except ImportError:
    psycopg = None
    pa = None
    pq = None

from template_base import fresh, is_disposable_local_dsn  # noqa: E402

DSN = os.environ.get("VEGA_V2_PANNADATA_E2E_DSN") or os.environ.get("VEGA_V2_PANNA_TEST_DSN")


def _write_reep_snapshot(base_dir: Path, *, entities: list[dict], bridges: list[dict], overlays: list[dict] | None = None):
    """Build a valid pinned Reep Parquet snapshot directory with manifest + SHA256."""
    base_dir.mkdir(parents=True, exist_ok=True)
    e_cols = {
        "reep_id": pa.array([r["reep_id"] for r in entities], type=pa.string()),
        "entity_type": pa.array([r["entity_type"] for r in entities], type=pa.string()),
        "canonical_name": pa.array([r.get("display_name", "Entity") for r in entities], type=pa.string()),
        "country": pa.array([r.get("country_code") for r in entities], type=pa.string()),
        "gender": pa.array([r.get("gender") for r in entities], type=pa.string()),
    }
    def _ns(r):
        if "namespace" in r:
            return r["namespace"]
        if r["provider"] == "transfermarkt":
            return "spieler" if r["entity_type"] == "player" else "verein"
        if r["provider"] == "opta" and r["entity_type"] == "player":
            return "person"
        return r["entity_type"]

    b_cols = {
        "reep_id": pa.array([r["reep_id"] for r in bridges], type=pa.string()),
        "entity_type": pa.array([r["entity_type"] for r in bridges], type=pa.string()),
        "provider": pa.array([r["provider"] for r in bridges], type=pa.string()),
        "namespace": pa.array([_ns(r) for r in bridges], type=pa.string()),
        "external_id": pa.array([r["external_id"] for r in bridges], type=pa.string()),
    }
    ov = overlays or []
    o_cols = {
        "reep_id": pa.array([r["reep_id"] for r in ov], type=pa.string()),
        "entity_type": pa.array([r["entity_type"] for r in ov], type=pa.string()),
        "qid": pa.array([r["qid"] for r in ov], type=pa.string()),
    }
    r_cols = {
        "from_id": pa.array([], type=pa.string()),
        "to_id": pa.array([], type=pa.string()),
    }
    pq.write_table(pa.table(e_cols), base_dir / "entities.parquet")
    pq.write_table(pa.table(b_cols), base_dir / "bridges.parquet")
    pq.write_table(pa.table(o_cols), base_dir / "overlay_links.parquet")
    pq.write_table(pa.table(r_cols), base_dir / "redirects.parquet")

    files_meta = {}
    file_paths = {}
    h_all = hashlib.sha256()
    for fname in ("entities.parquet", "bridges.parquet", "overlay_links.parquet", "redirects.parquet"):
        p = base_dir / fname
        raw = p.read_bytes()
        sha = hashlib.sha256(raw).hexdigest()
        files_meta[fname] = {"sha256": sha, "size": len(raw)}
        file_paths[fname] = p
        h_all.update(f"{fname}:{sha}\n".encode())
    manifest = {
        "stamp": "2026-12-04.1",
        "files": files_meta,
    }
    (base_dir / "release.json").write_text(json.dumps(manifest))
    from vega.panna.reep import ReepReleaseFiles

    return ReepReleaseFiles(
        directory=base_dir,
        stamp="2026-12-04.1",
        release_sha256=h_all.hexdigest(),
        is_ephemeral=False,
        verified_pin=True,
        latest_mode=False,
        files=file_paths,
    )


class Lot3StaticAndCacheTest(unittest.TestCase):
    """Non-DB contract checks for PN-101 (delta-cache) and PN-102 (12 FIFA/ISO-3 codes)."""

    def test_pn102_twelve_missing_fifa_iso3_codes_and_uk_alignment(self):
        from vega.panna import ownership, reep

        pairs = [
            ("XKX", "KOS"), ("KVX", "KOS"), ("ROM", "ROU"),
            ("NGR", "NGA"), ("INA", "IDN"), ("IRI", "IRN"),
            ("LAT", "LVA"), ("LBA", "LBY"), ("SUD", "SDN"), ("LIB", "LBN"),
            ("ESA", "SLV"), ("MAW", "MWI"), ("BUR", "BFA"), ("BAR", "BRB"),
            ("GBR", "ENG"), ("GBR", "SCO"), ("ENG", "WAL"),
        ]
        for a, b in pairs:
            self.assertTrue(reep.countries_compatible(a, b), f"PN-102: reep.countries_compatible({a!r}, {b!r}) must be True")
            self.assertTrue(
                ownership._countries_compatible_safe(a, b),
                f"PN-102: ownership._countries_compatible_safe({a!r}, {b!r}) must be True",
            )
        for a, b in (("FRA", "GER"), ("KVX", "FRA"), ("ROM", "FRA")):
            self.assertFalse(reep.countries_compatible(a, b), f"PN-102: {a!r} vs {b!r} must be False")
            self.assertFalse(ownership._countries_compatible_safe(a, b), f"PN-102: {a!r} vs {b!r} must be False")

    def test_pn100_all_reep_status_reasons_match_check_constraint(self):
        """Every reason= passed to Reep ledger hooks across backend/vega MUST satisfy ops.reep_links CHECK (^[a-z_]{1,40}$)."""
        import ast
        from vega.panna import reep

        fns = {
            "rebind_reep_link_key",
            "rebind_reep_links_on_merge",
            "_rebind_reep_links_safe",
            "supersede_reep_links_on_delete",
        }
        found = 0
        for pyf in (ROOT / "vega").rglob("*.py"):
            tree = ast.parse(pyf.read_text())
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    fname = node.func.id if isinstance(node.func, ast.Name) else (
                        node.func.attr if isinstance(node.func, ast.Attribute) else None
                    )
                    if fname in fns:
                        for kw in node.keywords:
                            if kw.arg == "reason" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                                found += 1
                                rsn = kw.value.value
                                self.assertIsNotNone(
                                    reep._RE_STATUS_REASON.fullmatch(rsn),
                                    f"Invalid ops.reep_links status_reason {rsn!r} in {pyf}",
                                )
        self.assertGreaterEqual(found, 15, f"Expected >= 15 Reep status_reason call sites, found {found}")

    @unittest.skipUnless(pa is not None and pq is not None, "pyarrow required")
    def test_pn101_delta_cache_subset_hit_and_copy_on_write_immutability(self):
        """PN-101: overlapping delta request {k2, k3} after {k1, k2} must NOT leak k1 and must NOT mutate call-1 index in-place."""
        from vega.panna import reep

        reep.clear_reep_index_cache()
        with tempfile.TemporaryDirectory() as td:
            rf = _write_reep_snapshot(
                Path(td) / "snap",
                entities=[
                    {"reep_id": "rp_1", "entity_type": "player", "display_name": "P One"},
                    {"reep_id": "rp_2", "entity_type": "player", "display_name": "P Two"},
                    {"reep_id": "rp_3", "entity_type": "player", "display_name": "P Three"},
                ],
                bridges=[
                    {"reep_id": "rp_1", "entity_type": "player", "provider": "opta", "external_id": "optap0000000000000000001"},
                    {"reep_id": "rp_1", "entity_type": "player", "provider": "transfermarkt", "external_id": "10001"},
                    {"reep_id": "rp_2", "entity_type": "player", "provider": "opta", "external_id": "optap0000000000000000002"},
                    {"reep_id": "rp_2", "entity_type": "player", "provider": "transfermarkt", "external_id": "10002"},
                    {"reep_id": "rp_3", "entity_type": "player", "provider": "opta", "external_id": "optap0000000000000000003"},
                    {"reep_id": "rp_3", "entity_type": "player", "provider": "transfermarkt", "external_id": "10003"},
                ],
            )
            idx1 = reep.build_reep_index(rf, candidate_keys={"player": {"opta": {"optap0000000000000000001", "optap0000000000000000002"}}})
            self.assertEqual(idx1.resolve_1to1("player", "opta", "optap0000000000000000001", "transfermarkt"), ("rp_1", "10001"))
            self.assertEqual(idx1.resolve_1to1("player", "opta", "optap0000000000000000002", "transfermarkt"), ("rp_2", "10002"))
            self.assertIsNone(idx1.resolve_1to1("player", "opta", "optap0000000000000000003", "transfermarkt"))

            # Overlapping delta request: asks ONLY for {op_2, op_3} (diff={op_3}, omitted={op_1})!
            idx2 = reep.build_reep_index(rf, candidate_keys={"player": {"opta": {"optap0000000000000000002", "optap0000000000000000003"}}})
            # 1) subset_hit MUST project away unrequested op_1!
            self.assertIsNone(
                idx2.resolve_1to1("player", "opta", "optap0000000000000000001", "transfermarkt"),
                "PN-101: overlapping delta request must project out unrequested cached key op_1",
            )
            self.assertEqual(idx2.resolve_1to1("player", "opta", "optap0000000000000000002", "transfermarkt"), ("rp_2", "10002"))
            self.assertEqual(idx2.resolve_1to1("player", "opta", "optap0000000000000000003", "transfermarkt"), ("rp_3", "10003"))
            # 2) Copy-on-write: idx1 returned to earlier caller MUST NOT have been mutated in-place with op_3!
            self.assertIsNone(
                idx1.resolve_1to1("player", "opta", "optap0000000000000000003", "transfermarkt"),
                "PN-101: earlier caller's ReepIndex must NOT be mutated in-place by subsequent delta refresh",
            )
            self.assertIsNot(idx1, idx2)
        reep.clear_reep_index_cache()


@unittest.skipUnless(
    DSN and psycopg is not None and pa is not None,
    "Set VEGA_V2_PANNADATA_E2E_DSN with psycopg+pyarrow installed to run Lot 3 PG 18.3 E2E",
)
class Lot3ReepPostgresE2ETest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not is_disposable_local_dsn(DSN):
            raise RuntimeError(f"Refusing non-disposable DSN: {DSN}")
        cls.db = fresh(DSN)
        cls.calc_db = psycopg.connect(DSN, autocommit=True)
        cls.calc_db.execute("SET ROLE vega_calc")

    @classmethod
    def tearDownClass(cls):
        for c in (cls.calc_db, cls.db):
            try:
                c.close()
            except Exception:
                pass

    def _reset(self):
        self.db.execute("RESET ROLE")
        self.db.execute(
            """TRUNCATE
                 core.match_events, core.shots, core.match_actions,
                 core.lineup_players, core.opta_lineup_details,
                 core.player_match_stats, core.player_transfers, core.player_contracts,
                 core.provider_players, core.provider_clubs,
                 core.matches, core.competition_seasons, core.competitions,
                 core.teams, core.players, core.provider_ids, core.entity_names,
                 ops.reep_links, ops.provider_links, ops.provider_link_conflicts,
                 ops.identity_review, ops.panna_sync_state, ops.transfermarkt_reads,
                 ops.family_provenance, ops.dirty_scopes, ops.resource_versions
               RESTART IDENTITY CASCADE"""
        )
        self.db.execute("INSERT INTO core.countries(code) VALUES ('FRA'), ('ENG'), ('GBR'), ('KOS'), ('XKX') ON CONFLICT DO NOTHING")
        self.db.execute("INSERT INTO core.seasons(id, label) VALUES (2025, '2025/2026') ON CONFLICT DO NOTHING")
        self.db.execute("SELECT core.ensure_season_partitions(2025)")

    def _mk_player(self, name, *, okey=None, pitch_key=None, tm_key=None, wd_key=None, dob=date(1998, 5, 10), country="FRA"):
        pid = self.db.execute(
            "INSERT INTO core.players(name, birth_date, country_code) VALUES (%s, %s, %s) RETURNING id",
            (name, dob, country),
        ).fetchone()[0]
        for prov, key in (("opta", okey), ("pitchapi", pitch_key), ("transfermarkt", tm_key), ("wikidata", wd_key)):
            if key:
                self.db.execute(
                    "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('player',%s,%s,%s,true)",
                    (prov, key, pid),
                )
        return pid

    def test_pn99_stub_merge_ledger_f08_exclusion_and_entity_circularity_dissent_gender_guards(self):
        """PN-99: merge_reep_zero_fact_stubs writes ops.reep_links (excluded by F08 audit), and blocks entity-quarantine, PN-57 circularity, multi-anchor dissent, and gender mismatch."""
        from vega.panna import ownership, reep

        self._reset()
        with tempfile.TemporaryDirectory() as td:
            rf = _write_reep_snapshot(
                Path(td) / "reep99",
                entities=[
                    {"reep_id": "rp_ok", "entity_type": "player", "display_name": "Clean Stub", "gender": "men"},
                    {"reep_id": "rp_q", "entity_type": "player", "display_name": "Quar Stub", "gender": "men"},
                    {"reep_id": "rp_circ", "entity_type": "player", "display_name": "Circ Stub", "gender": "men"},
                    {"reep_id": "rp_dis", "entity_type": "player", "display_name": "Dissent Stub", "gender": "men"},
                    {"reep_id": "rp_dis_other", "entity_type": "player", "display_name": "Other Dissent", "gender": "men"},
                    {"reep_id": "rp_gen", "entity_type": "player", "display_name": "Alex Morgan", "gender": "women"},
                ],
                bridges=[
                    {"reep_id": "rp_ok", "entity_type": "player", "provider": "opta", "external_id": "optap9900000000000000001"},
                    {"reep_id": "rp_ok", "entity_type": "player", "provider": "transfermarkt", "external_id": "20001"},
                    {"reep_id": "rp_q", "entity_type": "player", "provider": "opta", "external_id": "optap9900000000000000002"},
                    {"reep_id": "rp_q", "entity_type": "player", "provider": "transfermarkt", "external_id": "20002"},
                    {"reep_id": "rp_circ", "entity_type": "player", "provider": "opta", "external_id": "optap9900000000000000003"},
                    {"reep_id": "rp_circ", "entity_type": "player", "provider": "transfermarkt", "external_id": "20003"},
                    {"reep_id": "rp_dis", "entity_type": "player", "provider": "opta", "external_id": "optap9900000000000000004"},
                    {"reep_id": "rp_dis", "entity_type": "player", "provider": "transfermarkt", "external_id": "20004"},
                    {"reep_id": "rp_gen", "entity_type": "player", "provider": "opta", "external_id": "optap9900000000000000005"},
                    {"reep_id": "rp_gen", "entity_type": "player", "provider": "transfermarkt", "external_id": "20005"},
                ],
                overlays=[
                    {"reep_id": "rp_dis_other", "entity_type": "player", "qid": "Q99999"},
                ],
            )
            idx = reep.build_reep_index(rf)

            # 1) Clean pair -> MUST merge & write ops.reep_links + ops.provider_links(rule='reep_bridge')!
            _p_o_ok = self._mk_player("Clean Stub", okey="optap9900000000000000001", country="XKX")
            p_s_ok = self._mk_player("Clean Stub", pitch_key="p_ok", tm_key="20001", country="KOS")

            # 2) Entity-level quarantine (another key on stub_pid is quarantined, NOT 20002 itself) -> MUST block!
            _p_o_q = self._mk_player("Quar Stub", okey="optap9900000000000000002")
            p_s_q = self._mk_player("Quar Stub", pitch_key="p_q", tm_key="20002")
            self.db.execute(
                """INSERT INTO ops.provider_links(entity_type, provider, provider_key, entity_id, rule, quarantined_at, quarantine_reason)
                   VALUES ('player', 'transfermarkt', '29999', %s, 'unknown', now(), 'birth_date_differs')""",
                (p_s_q,),
            )

            # 3) PN-57 circularity: 20003 on stub_pid was ITSELF created by Reep -> MUST block!
            _p_o_circ = self._mk_player("Circ Stub", okey="optap9900000000000000003")
            p_s_circ = self._mk_player("Circ Stub", pitch_key="p_circ", tm_key="20003")
            self.db.execute(
                """INSERT INTO ops.reep_links(entity_type, target_provider, target_key, entity_id, reep_id,
                                              release_stamp, release_sha256, direction, anchor_tier, anchor_provider, anchor_key, status)
                   VALUES ('player', 'transfermarkt', '20003', %s, 'rp_circ', '2026-12-04.1', %s, 'reverse', 'tier0a', 'opta', 'optap9900000000000000099', 'active')""",
                (p_s_circ, "a" * 64),
            )

            # 4) Multi-anchor dissent: stub_pid holds 20004 (rp_dis) AND wikidata Q99999 (rp_dis_other) -> MUST block!
            _p_o_dis = self._mk_player("Dissent Stub", okey="optap9900000000000000004")
            _p_s_dis = self._mk_player("Dissent Stub", pitch_key="p_dis", tm_key="20004", wd_key="Q99999")

            # 5) Gender mismatch: o_pid played in a women's competition while Reep entity is gender='men' (or men's comp vs gender='women') -> MUST block!
            cid_m = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('Ligue 1', 'FRA', 'league') RETURNING id").fetchone()[0]
            ed_m = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id, is_current) VALUES (%s, 2025, true) RETURNING id", (cid_m,)).fetchone()[0]
            t1 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Paris SG', 'FRA') RETURNING id").fetchone()[0]
            t2 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Lyon', 'FRA') RETURNING id").fetchone()[0]
            mid_m = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, home_team_id, away_team_id, match_date, status, source) VALUES (%s, 2025, %s, %s, %s, 'finished', 'opta') RETURNING id",
                (ed_m, t1, t2, date(2025, 11, 1)),
            ).fetchone()[0]
            p_o_gen = self._mk_player("Alex Morgan", okey="optap9900000000000000005")
            _p_s_gen = self._mk_player("Alex Morgan", pitch_key="p_gen", tm_key="20005")
            self.db.execute(
                "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter) VALUES (2025, %s, %s, %s, true)",
                (mid_m, t1, p_o_gen),
            )

            res = ownership.merge_reep_zero_fact_stubs(self.db, reep_index=idx, calc_conn=self.calc_db, dry_run=False)
            self.assertEqual(res["merged"], 1, f"Only the 1 clean pair should merge; blocked 4 guarded pairs: {res}")

            # Verify ops.reep_links & ops.provider_links recorded for (player, opta, optap9900000000000000001) -> p_s_ok!
            rl = self.db.execute(
                "SELECT entity_id, status, reep_id FROM ops.reep_links WHERE entity_type='player' AND target_provider='opta' AND target_key='optap9900000000000000001'"
            ).fetchone()
            self.assertEqual(rl, (p_s_ok, "active", "rp_ok"), f"PN-99: stub merge must record ops.reep_links row: {rl}")

            # Verify F08 precision audit EXCLUDES this Reep stub-merged pair (checked == 0, excluded_reep_created_count == 1)!
            audit = reep.run_reep_audit(self.db, idx)
            p_tier0a = audit["precision"]["player"]["tier0a"]
            self.assertEqual(p_tier0a["checked"], 0, f"F08: stub-merged pair must NEVER self-agree in precision audit: {p_tier0a}")
            self.assertEqual(p_tier0a["excluded_reep_created_count"], 1, p_tier0a)

    def test_pn100_rebind_survivor_demotion_inversion_and_delete_hooks(self):
        """PN-100: rebind_reep_links_on_merge supersedes demoted survivor Reep link instead of inverting; snapshot & orphan player deletes supersede ops.reep_links."""
        from vega.panna import reep
        from vega.sources import snapshot as snap_mod

        self._reset()
        p_surv = self._mk_player("Surv Player", okey="op_old_demoted")
        p_loser = self._mk_player("Loser Player", okey="op_new_promoted")
        # Both have active ops.reep_links rows
        for eid, key, rid in ((p_surv, "op_old_demoted", "rp_old"), (p_loser, "op_new_promoted", "rp_new")):
            self.db.execute(
                """INSERT INTO ops.reep_links(entity_type, target_provider, target_key, entity_id, reep_id,
                                              release_stamp, release_sha256, direction, anchor_tier, anchor_provider, anchor_key, status)
                   VALUES ('player', 'opta', %s, %s, %s, '2026-12-04.1', %s, 'forward', 'tier0a', 'transfermarkt', 'tm_x', 'active')""",
                (key, eid, rid, "b" * 64),
            )
        # Simulate reclaim_opta / promote_opta_alias merge: demote survivor's old key, move loser's key as is_current=true onto survivor!
        with self.db.transaction():
            self.db.execute(
                "UPDATE core.provider_ids SET is_current = false WHERE entity_type='player' AND provider='opta' AND provider_key='op_old_demoted'"
            )
            self.db.execute(
                "UPDATE core.provider_ids SET entity_id = %s, is_current = true WHERE entity_type='player' AND provider='opta' AND provider_key='op_new_promoted'",
                (p_surv,),
            )
            reep.rebind_reep_links_on_merge(self.db, "player", p_loser, p_surv, reason="player_merged")

        rows = {
            r[0]: (int(r[1]), r[2])
            for r in self.db.execute(
                "SELECT target_key, entity_id, status FROM ops.reep_links WHERE entity_type='player' AND target_provider='opta'"
            ).fetchall()
        }
        self.assertEqual(
            rows["op_old_demoted"],
            (p_surv, "superseded"),
            f"PN-100: demoted survivor Reep link MUST become superseded: {rows}",
        )
        self.assertEqual(
            rows["op_new_promoted"],
            (p_surv, "active"),
            f"PN-100: promoted loser Reep link MUST stay active on survivor: {rows}",
        )

        # Snapshot match delete MUST supersede active ops.reep_links on deleted match!
        cid = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('Cup', 'FRA', 'cup') RETURNING id").fetchone()[0]
        ed = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id, is_current) VALUES (%s, 2025, true) RETURNING id", (cid,)).fetchone()[0]
        t1 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('H', 'FRA') RETURNING id").fetchone()[0]
        t2 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('A', 'FRA') RETURNING id").fetchone()[0]
        mid = self.db.execute(
            "INSERT INTO core.matches(competition_season_id, season_id, home_team_id, away_team_id, match_date, status, source) VALUES (%s, 2025, %s, %s, %s, 'not_started', 'uefa') RETURNING id",
            (ed, t1, t2, date(2025, 11, 15)),
        ).fetchone()[0]
        self.db.execute(
            "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match', 'uefa', 'uefa_1', %s, true)",
            (mid,),
        )
        self.db.execute(
            """INSERT INTO ops.reep_links(entity_type, target_provider, target_key, entity_id, reep_id,
                                          release_stamp, release_sha256, direction, anchor_tier, anchor_provider, anchor_key, status)
               VALUES ('match', 'opta', 'om_snap1', %s, 'rm_1', '2026-12-04.1', %s, 'forward', 'tier0a', 'pitchapi', 'm_1', 'active')""",
            (mid, "c" * 64),
        )
        rv = self.db.execute("SELECT xmin::text FROM core.matches WHERE id=%s", (mid,)).fetchone()[0]
        before = {"uefa_1": {"id": mid, "season_id": 2025, "source": "uefa", "row_version": rv, "keys": [("uefa", "uefa_1", True)], "status": "not_started", "home_score": None, "away_score": None}}
        held: dict = {}
        with self.db.transaction():
            removed = snap_mod.remove(self.db, "uefa", before, keep=set(), held=held)
        # Active ops.reep_links row protects match from snapshot deletion via MATCH_HAS_DEPENDENTS!
        self.assertEqual(removed, 0)
        self.assertIn("uefa_1", held)
        self.assertEqual(held["uefa_1"][0], "MATCH_HAS_DEPENDENTS")
        # Direct delete-hook & split-hook verification:
        s_res = reep.supersede_reep_links_on_delete(self.db, "match", mid, reason="snapshot_match_deleted")
        self.assertEqual(s_res["superseded"], 1)
        m_rl = self.db.execute("SELECT status, status_reason FROM ops.reep_links WHERE entity_type='match' AND target_key='om_snap1'").fetchone()
        self.assertEqual(m_rl, ("superseded", "snapshot_match_deleted"), f"PN-100: supersede_reep_links_on_delete must supersede ops.reep_links: {m_rl}")

        # Split/detach key hook (rebind_reep_link_key): moving key updates entity_id; detaching (is_current=False) supersedes!
        p_h = self._mk_player("Hijacker Split", okey="op_split_h")
        reep.rebind_reep_link_key(self.db, "player", "opta", "op_new_promoted", p_h, is_current=True, reason="player_split")
        self.assertEqual(
            self.db.execute("SELECT entity_id, status FROM ops.reep_links WHERE entity_type='player' AND target_key='op_new_promoted'").fetchone(),
            (p_h, "active"),
        )
        reep.rebind_reep_link_key(self.db, "player", "opta", "op_new_promoted", p_h, is_current=False, reason="wrong_homonym_tm_detached")
        self.assertEqual(
            self.db.execute("SELECT entity_id, status, status_reason FROM ops.reep_links WHERE entity_type='player' AND target_key='op_new_promoted'").fetchone(),
            (p_h, "superseded", "wrong_homonym_tm_detached"),
        )

    def test_pn102_degraded_reep_sync_logs_degraded_and_returns_nonzero(self):
        """PN-102: run_sync(..., with_reep=True) logs sync_complete status='degraded' (never 'ok') and CLI returns exit code 1."""
        from vega.panna import __main__ as panna_main
        from vega.panna import sync as panna_sync

        self._reset()
        with tempfile.TemporaryDirectory() as td:
            bad_dir = Path(td) / "bad_reep"
            bad_dir.mkdir()
            (bad_dir / "bridges.parquet").write_bytes(b"corrupt")
            logs: list[dict] = []
            orig_log = panna_sync._log

            def _cap_log(event, **fields):
                logs.append({"event": event, **fields})
                return orig_log(event, **fields)

            with patch.object(panna_sync, "_log", side_effect=_cap_log):
                res = panna_sync.run_sync(self.db, assets=[], with_reep=True, reep_dir=bad_dir)
            sc = [e for e in logs if e["event"] == "sync_complete"]
            self.assertEqual(len(sc), 1, logs)
            self.assertEqual(sc[0]["status"], "degraded", f"PN-102: sync_complete MUST log degraded, not ok: {sc[0]}")
            self.assertEqual(sc[0]["reep_status"], "degraded", sc[0])
            self.assertEqual(res["status"], "degraded")

            out_buf = io.StringIO()
            with patch.object(panna_main, "run_sync", return_value=res), redirect_stdout(out_buf):
                rc = panna_main.main(["--mode", "sync", "--with-reep", "--reep-dir", str(bad_dir), "--database-url", DSN])
            self.assertEqual(rc, 1, "PN-102: CLI --mode sync --with-reep must exit non-zero on degraded Reep")

    def test_pn103_transfermarkt_cache_single_player_of_quarantine_mirror_and_move_changes(self):
        """PN-103: Reader caches _has_reep_links(), avoids duplicate player_of, mirrors quarantine() to ops.reep_links, and clears stale quarantined club in move_changes()."""
        from vega import transfermarkt as tm_mod

        self._reset()
        p1 = self._mk_player("TM Test Player", tm_key="90001", dob=date(1998, 5, 10))
        self.db.execute(
            "INSERT INTO core.provider_players(provider, provider_key, name, birth_date, read_on) VALUES ('transfermarkt', '90001', 'TM Test Player', %s, %s)",
            (date(1995, 1, 1), date(2025, 12, 1)),
        )
        self.db.execute(
            """INSERT INTO ops.reep_links(entity_type, target_provider, target_key, entity_id, reep_id,
                                          release_stamp, release_sha256, direction, anchor_tier, anchor_provider, anchor_key, status)
               VALUES ('player', 'transfermarkt', '90001', %s, 'rp_tm1', '2026-12-04.1', %s, 'reverse', 'tier0a', 'opta', 'op_tm1', 'active')""",
            (p1, "d" * 64),
        )

        regclass_calls = []

        class CountingConn:
            def __init__(self, inner):
                self._inner = inner

            def execute(self, q, *a, **kw):
                if "to_regclass('ops.reep_links')" in str(q):
                    regclass_calls.append(str(q))
                return self._inner.execute(q, *a, **kw)

            def __getattr__(self, name):
                return getattr(self._inner, name)

        reader = tm_mod.Reader(CountingConn(self.db), fetch=lambda *a, **kw: (200, {}, []))
        # 1) _has_reep_links cached after 1st call
        self.assertTrue(reader._has_reep_links())
        self.assertTrue(reader._has_reep_links())
        self.assertEqual(len(regclass_calls), 1, f"PN-103: _has_reep_links must cache to_regclass result: {regclass_calls}")

        # 2) quarantine() mirrors birth_date_differs into ops.reep_links
        q_cnt = reader.quarantine()
        self.assertEqual(q_cnt, 1)
        rl_q = self.db.execute(
            "SELECT status, status_reason FROM ops.reep_links WHERE entity_type='player' AND target_provider='transfermarkt' AND target_key='90001'"
        ).fetchone()
        self.assertEqual(rl_q, ("quarantined", "birth_date_differs"), f"PN-103: quarantine() must mirror into ops.reep_links: {rl_q}")

        # 3) write_profile calls player_of at most ONCE per key (no duplicate lookup in observe)
        pof_calls = []
        orig_pof = reader.player_of
        with patch.object(reader, "player_of", side_effect=lambda k: (pof_calls.append(k), orig_pof(k))[1]):
            reader.write_profile(
                [("90001", 1)],
                [{"id": "90001", "name": "TM Test Player", "dateOfBirth": "1998-05-10", "position": "Attack", "foot": "right", "height": 180}],
            )
        self.assertEqual(pof_calls.count("90001"), 1, f"PN-103: write_profile must call player_of once per key, got {pof_calls}")

        # 4) move_changes clears stale team_id when club is quarantined
        t_old = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Old Club', 'FRA') RETURNING id").fetchone()[0]
        self.db.execute(
            """INSERT INTO ops.provider_links(entity_type, provider, provider_key, entity_id, rule, quarantined_at, quarantine_reason)
               VALUES ('team', 'transfermarkt', 'tm_c_quar', %s, 'unknown', now(), 'manual_quarantine')""",
            (t_old,),
        )
        row = {
            "pending": False, "transfer_date": date(2025, 11, 1), "season_label": "25/26",
            "kind": "transfer", "fee_eur": 1000, "market_value_eur": None, "contract_until": None,
            "from_provider_club": "tm_c_quar", "from_team_id": t_old,
            "to_provider_club": None, "to_team_id": None,
            "absent_since": None, "as_of": date(2025, 1, 1),
        }
        move = {
            "pending": False, "date": date(2025, 11, 1), "season": "25/26",
            "kind": "transfer", "fee": 1000, "value": None, "contract_until": None,
            "from": "tm_c_quar", "to": None,
        }
        changes = reader.move_changes(row, move, date(2025, 12, 1))
        self.assertIn("from_team_id", changes, f"PN-103: move_changes must clear stale team_id for quarantined club: {changes}")
        self.assertIsNone(changes["from_team_id"])


if __name__ == "__main__":
    unittest.main()
