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
from datetime import date, datetime, timezone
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


def _build_attested_opta_lineups_parquet(path: Path, match_rows: list[tuple[str, str, str, list[tuple[str, str, int, int]]]]):
    """Write an opta_lineups.parquet where each match has >= 11 distinct players on both home & away teams.

    match_rows: list of (opta_match_id, home_opta_tid, away_opta_tid, [(team_opta_id, player_opta_id, shirt, mins), ...])
    """
    mids, tids, pids, shirts, mins, pos = [], [], [], [], [], []
    for omid, htid, atid, explicit in match_rows:
        seen_by_t: dict[str, set[str]] = {htid: set(), atid: set()}
        for tid, pid, sh, mn in explicit:
            mids.append(omid)
            tids.append(tid)
            pids.append(pid)
            shirts.append(sh)
            mins.append(mn)
            pos.append("Midfielder")
            seen_by_t.setdefault(tid, set()).add(pid)
        for side_idx, tid in enumerate((htid, atid)):
            k = 1
            while len(seen_by_t[tid]) < 11:
                pad_pid = f"optapad{side_idx}{k:017d}"
                if pad_pid not in seen_by_t[tid]:
                    mids.append(omid)
                    tids.append(tid)
                    pids.append(pad_pid)
                    shirts.append(40 + k)
                    mins.append(90)
                    pos.append("Defender")
                    seen_by_t[tid].add(pad_pid)
                k += 1
    pq.write_table(
        pa.table({
            "match_id": mids,
            "team_id": tids,
            "player_id": pids,
            "shirt_number": shirts,
            "is_starter": [True] * len(mids),
            "minutes_played": mins,
            "position": pos,
        }),
        path,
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

    def test_pn99_r1_pass1_adoption_provider_links_abort_gender_and_opta_dissent(self):
        """R1 P1-1, P1-2, P1-3, P2-1: atomic record_reep_derived_link (updates ops.provider_links.entity_id, rolls back savepoint, supersedes stale active), kh_mids & uncorroborated women gender guard, o_pid wikidata dissent, and non-crashing Pass 1 abort."""
        from vega.panna import ownership, reep

        self._reset()
        cid = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('Ligue 1', 'FRA', 'league') RETURNING id").fetchone()[0]
        ed = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id, is_current) VALUES (%s, 2025, true) RETURNING id", (cid,)).fetchone()[0]
        t1 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Paris SG', 'FRA') RETURNING id").fetchone()[0]
        t2 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Marseille', 'FRA') RETURNING id").fetchone()[0]
        self.db.execute(
            "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('team','opta','optat0000000000000000001',%s,true),('team','opta','optat0000000000000000002',%s,true)",
            (t1, t2),
        )
        m1 = self.db.execute(
            "INSERT INTO core.matches(competition_season_id, season_id, home_team_id, away_team_id, match_date, status, source) VALUES (%s, 2025, %s, %s, %s, 'finished', 'opta') RETURNING id",
            (ed, t1, t2, date(2025, 10, 5)),
        ).fetchone()[0]
        m2 = self.db.execute(
            "INSERT INTO core.matches(competition_season_id, season_id, home_team_id, away_team_id, match_date, status, source) VALUES (%s, 2025, %s, %s, %s, 'finished', 'opta') RETURNING id",
            (ed, t1, t2, date(2025, 10, 12)),
        ).fetchone()[0]
        m3 = self.db.execute(
            "INSERT INTO core.matches(competition_season_id, season_id, home_team_id, away_team_id, match_date, status, source) VALUES (%s, 2025, %s, %s, %s, 'finished', 'opta') RETURNING id",
            (ed, t1, t2, date(2025, 10, 19)),
        ).fetchone()[0]
        m4 = self.db.execute(
            "INSERT INTO core.matches(competition_season_id, season_id, home_team_id, away_team_id, match_date, status, source) VALUES (%s, 2025, %s, %s, %s, 'finished', 'opta') RETURNING id",
            (ed, t1, t2, date(2025, 10, 26)),
        ).fetchone()[0]
        self.db.execute(
            "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta','optam0000000000000000001',%s,true),('match','opta','optam0000000000000000002',%s,true),('match','opta','optam0000000000000000003',%s,true),('match','opta','optam0000000000000000004',%s,true)",
            (m1, m2, m3, m4),
        )

        # --- P1-2: record_reep_derived_link atomicity + ops.provider_links entity_id update + stale active supersession ---
        p_vic = self._mk_player("Victim C")
        p_h = self._mk_player("Hijacker H", okey="optap1200000000000000001")
        # Seed pre-existing Stage-0 ops.provider_links pointing to victim c_pid & a stale active retired key on p_h
        self.db.execute(
            "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('player','opta','optap1200000000000000099',%s,false)",
            (p_h,),
        )
        self.db.execute(
            """INSERT INTO ops.reep_links(entity_type, target_provider, target_key, entity_id, reep_id,
                                          release_stamp, release_sha256, direction, anchor_tier, anchor_provider, anchor_key, status)
               VALUES ('player', 'opta', 'optap1200000000000000099', %s, 'rp_stale', '2026-12-04.1', %s, 'forward', 'tier0a', 'transfermarkt', '30099', 'active')""",
            (p_h, "e" * 64),
        )
        self.db.execute(
            """INSERT INTO ops.provider_links(entity_type, provider, provider_key, entity_id, rule, evidence)
               VALUES ('player', 'opta', 'optap1200000000000000001', %s, 'reep_bridge', 1)""",
            (p_vic,),
        )
        ok_rec = reep.record_reep_derived_link(
            self.db, entity_type="player", target_provider="opta", target_key="optap1200000000000000001",
            entity_id=p_h, reep_id="rp_p12", release_stamp="2026-12-04.1", release_sha256="e" * 64,
            anchor_key="30001",
        )
        self.assertTrue(ok_rec)
        # ops.provider_links.entity_id MUST be updated from p_vic -> p_h (no stale victim reference!)
        self.assertEqual(
            self.db.execute(
                "SELECT entity_id, rule FROM ops.provider_links WHERE entity_type='player' AND provider='opta' AND provider_key='optap1200000000000000001'"
            ).fetchone(),
            (p_h, "reep_bridge"),
            "P1-2: record_reep_derived_link must update pre-existing ops.provider_links.entity_id to new owner",
        )
        # Stale retired active ops.reep_links on p_h MUST be superseded
        self.assertEqual(
            self.db.execute(
                "SELECT status FROM ops.reep_links WHERE entity_type='player' AND target_provider='opta' AND target_key='optap1200000000000000099'"
            ).fetchone()[0],
            "superseded",
            "P1-2: record_reep_derived_link must supersede pre-existing stale retired active ops.reep_links",
        )

        # Savepoint rollback on quarantined ops.reep_links -> ZERO orphan ops.provider_links row!
        self.db.execute(
            """INSERT INTO ops.reep_links(entity_type, target_provider, target_key, entity_id, reep_id,
                                          release_stamp, release_sha256, direction, anchor_tier, anchor_provider, anchor_key, status, status_reason)
               VALUES ('player', 'opta', 'optap1200000000000000002', %s, 'rp_q2', '2026-12-04.1', %s, 'forward', 'tier0a', 'transfermarkt', '30002', 'quarantined', 'manual_quarantine')""",
            (p_vic, "e" * 64),
        )
        ok_q = reep.record_reep_derived_link(
            self.db, entity_type="player", target_provider="opta", target_key="optap1200000000000000002",
            entity_id=p_h, reep_id="rp_q2", release_stamp="2026-12-04.1", release_sha256="e" * 64,
            anchor_key="30002",
        )
        self.assertFalse(ok_q)
        self.assertEqual(
            self.db.execute(
                "SELECT count(*) FROM ops.provider_links WHERE entity_type='player' AND provider='opta' AND provider_key='optap1200000000000000002'"
            ).fetchone()[0],
            0,
            "P1-2: savepoint rollback must leave 0 orphan ops.provider_links rows when ops.reep_links is quarantined",
        )

        # Savepoint rollback on quarantined ops.provider_links -> ZERO ops.reep_links row!
        self.db.execute(
            """INSERT INTO ops.provider_links(entity_type, provider, provider_key, entity_id, rule, quarantined_at, quarantine_reason)
               VALUES ('player', 'opta', 'optap1200000000000000003', %s, 'reep_bridge', now(), 'shirt_conflict')""",
            (p_vic,),
        )
        ok_plq = reep.record_reep_derived_link(
            self.db, entity_type="player", target_provider="opta", target_key="optap1200000000000000003",
            entity_id=p_h, reep_id="rp_q3", release_stamp="2026-12-04.1", release_sha256="e" * 64,
            anchor_key="30003",
        )
        self.assertFalse(ok_plq)
        self.assertEqual(
            self.db.execute(
                "SELECT count(*) FROM ops.reep_links WHERE entity_type='player' AND target_provider='opta' AND target_key='optap1200000000000000003'"
            ).fetchone()[0],
            0,
            "P1-2: savepoint rollback must leave 0 ops.reep_links rows when ops.provider_links is quarantined",
        )

        # --- P1-3 & P2-1(a): kh_mids gender guard, uncorroborated women stub, & dissenting wikidata on o_pid ---
        with tempfile.TemporaryDirectory() as td:
            rf = _write_reep_snapshot(
                Path(td) / "reep_r1",
                entities=[
                    {"reep_id": "rp_w_ad", "entity_type": "player", "display_name": "Sam Kerr", "gender": "women"},
                    {"reep_id": "rp_w_uncorr", "entity_type": "player", "display_name": "Ada Hegerberg", "gender": "women"},
                    {"reep_id": "rp_odis", "entity_type": "player", "display_name": "Opta Dissent", "gender": "men"},
                    {"reep_id": "rp_odis_other", "entity_type": "player", "display_name": "Other Opta", "gender": "men"},
                    {"reep_id": "rp_p1_a", "entity_type": "player", "display_name": "Hijack Adopt A", "gender": "men"},
                    {"reep_id": "rp_p1_b", "entity_type": "player", "display_name": "Hijack Adopt B", "gender": "men"},
                ],
                bridges=[
                    {"reep_id": "rp_w_ad", "entity_type": "player", "provider": "opta", "external_id": "optap1300000000000000001"},
                    {"reep_id": "rp_w_ad", "entity_type": "player", "provider": "transfermarkt", "external_id": "40001"},
                    {"reep_id": "rp_w_uncorr", "entity_type": "player", "provider": "opta", "external_id": "optap1300000000000000002"},
                    {"reep_id": "rp_w_uncorr", "entity_type": "player", "provider": "transfermarkt", "external_id": "40002"},
                    {"reep_id": "rp_odis", "entity_type": "player", "provider": "opta", "external_id": "optap1300000000000000003"},
                    {"reep_id": "rp_odis", "entity_type": "player", "provider": "transfermarkt", "external_id": "40003"},
                    {"reep_id": "rp_p1_a", "entity_type": "player", "provider": "opta", "external_id": "optap1100000000000000001"},
                    {"reep_id": "rp_p1_a", "entity_type": "player", "provider": "transfermarkt", "external_id": "41001"},
                    {"reep_id": "rp_p1_b", "entity_type": "player", "provider": "opta", "external_id": "optap1100000000000000002"},
                    {"reep_id": "rp_p1_b", "entity_type": "player", "provider": "transfermarkt", "external_id": "41002"},
                ],
                overlays=[
                    {"reep_id": "rp_odis_other", "entity_type": "player", "qid": "Q88888"},
                ],
            )
            idx = reep.build_reep_index(rf)

            # P1-3(a): _adoption_reep_compatible MUST check kh_mids gender (m1 is men's Ligue 1 vs reep_gender='women' -> False!)
            p_ad_w = self._mk_player("Sam Kerr", pitch_key="p_ad_w", tm_key="40001", dob=None)
            self.assertFalse(
                ownership._adoption_reep_compatible(
                    self.db, p_ad_w, "optap1300000000000000001", {"player_name": "Sam Kerr", "full_name": "Sam Kerr", "dob": None}, idx, kh_mids=[m1],
                ),
                "P1-3: _adoption_reep_compatible must block women Reep entity when kh_mids are men's Ligue 1 matches",
            )

            # P1-3(b): Uncorroborated reep_gender='women' (0 matches on both sides, no matching DOB) MUST NOT merge!
            _p_o_wu = self._mk_player("Ada Hegerberg", okey="optap1300000000000000002", dob=None)
            _p_s_wu = self._mk_player("Ada Hegerberg", pitch_key="p_wu", tm_key="40002", dob=None)

            # P2-1(a): Dissenting wikidata Q88888 on o_pid MUST block merge_reep_zero_fact_stubs!
            _p_o_od = self._mk_player("Opta Dissent", okey="optap1300000000000000003", wd_key="Q88888")
            _p_s_od = self._mk_player("Opta Dissent", pitch_key="p_od", tm_key="40003")

            res_st = ownership.merge_reep_zero_fact_stubs(self.db, reep_index=idx, calc_conn=self.calc_db, dry_run=False)
            self.assertEqual(res_st["merged"], 0, f"P1-3 + P2-1(a): uncorroborated women & o_pid wikidata dissent must block stub merge: {res_st}")

            # --- P1-1: Pass 1 adoption E2E — concurrent quarantine aborts ONLY failing pair, NOT entire repair_player_ownership! ---
            # Seed 2 hijacked victims (c_a, c_b) + 2 Opta-only victims (d_a, d_b) + 2 adoption targets (ad_a, ad_b)
            def _seed_pass1_hijack(tag: str, okey_h: str, okey_v: str, tm_ad: str, match_id: int, shirt: int):
                c_pid = self._mk_player(f"Victim {tag}", pitch_key=f"p_v_{tag}", okey=okey_h, dob=date(1996, 3, 1))
                self.db.execute(
                    "INSERT INTO core.entity_names(entity_type, entity_id, name, normalized, kind, source) VALUES ('player', %s, %s, %s, 'official', 'pitchapi')",
                    (c_pid, f"Victim {tag}", f"victim {tag.lower()}"),
                )
                d_pid = self._mk_player(f"Victim {tag}", okey=okey_v, dob=date(1996, 3, 1))
                ad_pid = self._mk_player(f"Hijack Adopt {tag}", pitch_key=f"p_ad_{tag}", tm_key=tm_ad, dob=date(2000, 7, 7))
                # >=3 shared matches (m1, m2, m3) where d_pid & c_pid have same team & shirt (victim identity)
                for m_sh in (m1, m2, m3):
                    self.db.execute(
                        "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025, %s, %s, %s, true, %s), (2025, %s, %s, %s, true, %s)",
                        (m_sh, t1, c_pid, shirt, m_sh, t1, d_pid, shirt),
                    )
                    self.db.execute(
                        "INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, opta_player_key, minutes_played) VALUES (2025, %s, %s, %s, %s, 90)",
                        (m_sh, t1, d_pid, okey_v),
                    )
                # Hijacker match on c_pid (distinct team t2, attested to okey_h)
                self.db.execute(
                    "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025, %s, %s, %s, true, %s)",
                    (match_id, t2, c_pid, shirt + 10),
                )
                self.db.execute(
                    "INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, opta_player_key, minutes_played) VALUES (2025, %s, %s, %s, %s, 90)",
                    (match_id, t2, c_pid, okey_h),
                )
                self.db.execute(
                    "INSERT INTO ops.provider_links(entity_type, provider, provider_key, entity_id, rule, evidence) VALUES ('player', 'opta', %s, %s, 'reep_bridge', 1)",
                    (okey_h, c_pid),
                )
                return c_pid, d_pid, ad_pid

            c_a, _d_a, ad_a = _seed_pass1_hijack("A", "optap1100000000000000001", "optav1100000000000000001", "41001", m4, 5)
            c_b, _d_b, ad_b = _seed_pass1_hijack("B", "optap1100000000000000002", "optav1100000000000000002", "41002", m4, 6)

            bio_p = Path(td) / "opta_players.parquet"
            lu_p = Path(td) / "opta_lineups.parquet"
            pq.write_table(
                pa.table({
                    "player_id": [
                        "optap1100000000000000001", "optav1100000000000000001",
                        "optap1100000000000000002", "optav1100000000000000002",
                    ],
                    "player_name": ["Hijack Adopt A", "Victim A", "Hijack Adopt B", "Victim B"],
                    "full_name": ["Hijack Adopt A", "Victim A", "Hijack Adopt B", "Victim B"],
                    "dob": [None, "1996-03-01", None, "1996-03-01"],
                    "nationality": ["FRA", "FRA", "FRA", "FRA"],
                }),
                bio_p,
            )
            _build_attested_opta_lineups_parquet(
                lu_p,
                [
                    ("optam0000000000000000001", "optat0000000000000000001", "optat0000000000000000002", [
                        ("optat0000000000000000001", "optav1100000000000000001", 5, 90),
                        ("optat0000000000000000001", "optav1100000000000000002", 6, 90),
                    ]),
                    ("optam0000000000000000002", "optat0000000000000000001", "optat0000000000000000002", [
                        ("optat0000000000000000001", "optav1100000000000000001", 5, 90),
                        ("optat0000000000000000001", "optav1100000000000000002", 6, 90),
                    ]),
                    ("optam0000000000000000003", "optat0000000000000000001", "optat0000000000000000002", [
                        ("optat0000000000000000001", "optav1100000000000000001", 5, 90),
                        ("optat0000000000000000001", "optav1100000000000000002", 6, 90),
                    ]),
                    ("optam0000000000000000004", "optat0000000000000000001", "optat0000000000000000002", [
                        ("optat0000000000000000002", "optap1100000000000000001", 15, 90),
                        ("optat0000000000000000002", "optap1100000000000000002", 16, 90),
                    ]),
                ],
            )
            orig_record = reep.record_reep_derived_link

            def _flaky_record(conn, **kw):
                # Simulate concurrent quarantine ONLY on pair B's opta key!
                if kw.get("target_key") == "optap1100000000000000002":
                    return False
                return orig_record(conn, **kw)

            with patch.object(reep, "record_reep_derived_link", side_effect=_flaky_record):
                rep = ownership.repair_player_ownership(
                    self.db,
                    opta_lineups_path=lu_p,
                    opta_players_path=bio_p,
                    reep_index=idx,
                    calc_conn=self.calc_db,
                    dry_run=False,
                )
            self.assertEqual(rep["hijacks_repaired"], 1, f"P1-1: pair A must repair while pair B cleanly aborts: {rep}")
            self.assertGreaterEqual(rep["pairs_skipped_on_error"], 1, rep)
            # Pair A: ops.provider_links AND ops.reep_links MUST point to ad_a (NOT c_a)!
            self.assertEqual(
                self.db.execute(
                    "SELECT entity_id, status FROM ops.reep_links WHERE entity_type='player' AND target_provider='opta' AND target_key='optap1100000000000000001'"
                ).fetchone(),
                (ad_a, "active"),
            )
            self.assertEqual(
                self.db.execute(
                    "SELECT entity_id FROM ops.provider_links WHERE entity_type='player' AND provider='opta' AND provider_key='optap1100000000000000001'"
                ).fetchone()[0],
                ad_a,
            )
            # Pair B: rolled back cleanly, c_b still owns optap1100000000000000002, ad_b untouched!
            self.assertEqual(
                self.db.execute(
                    "SELECT entity_id FROM core.provider_ids WHERE entity_type='player' AND provider='opta' AND provider_key='optap1100000000000000002'"
                ).fetchone()[0],
                c_b,
            )
            self.assertEqual(
                self.db.execute(
                    "SELECT count(*) FROM core.provider_ids WHERE entity_type='player' AND provider='opta' AND entity_id=%s",
                    (ad_b,),
                ).fetchone()[0],
                0,
            )

    def test_pn100_r1_rebind_key_stale_active_and_split_unmerge_hooks(self):
        """R1 P1-4 & P2-2: rebind_reep_link_key supersedes stale retired active row on new_entity_id, supports key deletes (new_entity_id=None), and unmerge/split sites update ops.reep_links."""
        from vega.panna import ownership, reconcile, reep

        self._reset()
        # --- P2-2: rebind_reep_link_key must supersede stale retired active row on target entity ---
        p_t = self._mk_player("Target P", okey="op_newly_current")
        self.db.execute(
            "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('player','opta','op_retired_old',%s,false)",
            (p_t,),
        )
        p_src = self._mk_player("Source P")
        self.db.execute(
            """INSERT INTO ops.reep_links(entity_type, target_provider, target_key, entity_id, reep_id,
                                          release_stamp, release_sha256, direction, anchor_tier, anchor_provider, anchor_key, status)
               VALUES
                 ('player','opta','op_retired_old',%s,'rp_old','2026-12-04.1',%s,'forward','tier0a','transfermarkt','50001','active'),
                 ('player','opta','op_newly_current',%s,'rp_new','2026-12-04.1',%s,'forward','tier0a','transfermarkt','50002','active')""",
            (p_t, "f" * 64, p_src, "f" * 64),
        )
        reep.rebind_reep_link_key(self.db, "player", "opta", "op_newly_current", p_t, is_current=True, reason="player_split")
        st_map = {
            r[0]: (int(r[1]), r[2])
            for r in self.db.execute("SELECT target_key, entity_id, status FROM ops.reep_links WHERE entity_type='player' AND target_provider='opta'").fetchall()
        }
        self.assertEqual(st_map["op_retired_old"], (p_t, "superseded"), f"P2-2: retired active key must be superseded: {st_map}")
        self.assertEqual(st_map["op_newly_current"], (p_t, "active"), f"P2-2: newly-current key must stay active: {st_map}")

        # --- Key delete (new_entity_id=None) supersedes active row without touching entity_id or quarantined rows ---
        reep.rebind_reep_link_key(self.db, "player", "opta", "op_newly_current", None, is_current=False, reason="unhijack_ext_key_deleted")
        self.assertEqual(
            self.db.execute("SELECT entity_id, status, status_reason FROM ops.reep_links WHERE target_key='op_newly_current'").fetchone(),
            (p_t, "superseded", "unhijack_ext_key_deleted"),
        )

        # --- P1-4 #4: repair_false_dob_merges rebinds ops.reep_links & ops.provider_links from survivor -> unmerged loser ---
        cid = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('Ligue 1', 'FRA', 'league') RETURNING id").fetchone()[0]
        ed = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id, is_current) VALUES (%s, 2025, true) RETURNING id", (cid,)).fetchone()[0]
        t1 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Lens', 'FRA') RETURNING id").fetchone()[0]
        t2 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Lille', 'FRA') RETURNING id").fetchone()[0]
        m_fd = self.db.execute(
            "INSERT INTO core.matches(competition_season_id, season_id, home_team_id, away_team_id, match_date, status, source) VALUES (%s, 2025, %s, %s, %s, 'finished', 'opta') RETURNING id",
            (ed, t1, t2, date(2025, 11, 2)),
        ).fetchone()[0]
        self.db.execute(
            "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta','optamfd00000000000000001',%s,true),('team','opta','optatfd00000000000000001',%s,true)",
            (m_fd, t1),
        )
        p_surv = self._mk_player("Abdoullah Ba", pitch_key="p_fd_s", okey="optapfds0000000000000001", dob=date(2003, 7, 30))
        p_los = self._mk_player("Adama Ba", dob=date(1993, 8, 27))
        self.db.execute("UPDATE core.players SET merged_into = %s WHERE id = %s", (p_surv, p_los))
        self.db.execute(
            "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('player','opta','optapfdl0000000000000001',%s,false)",
            (p_surv,),
        )
        self.db.execute(
            """INSERT INTO ops.reep_links(entity_type, target_provider, target_key, entity_id, reep_id,
                                          release_stamp, release_sha256, direction, anchor_tier, anchor_provider, anchor_key, status)
               VALUES ('player','opta','optapfdl0000000000000001',%s,'rp_fdl','2026-12-04.1',%s,'forward','tier0a','transfermarkt','51001','active')""",
            (p_surv, "f" * 64),
        )
        self.db.execute(
            "INSERT INTO ops.provider_links(entity_type, provider, provider_key, entity_id, rule, evidence) VALUES ('player','opta','optapfdl0000000000000001',%s,'reep_bridge',1)",
            (p_surv,),
        )
        self.db.execute(
            "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025, %s, %s, %s, true, 10)",
            (m_fd, t1, p_surv),
        )
        self.db.execute(
            "INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, opta_player_key, minutes_played) VALUES (2025, %s, %s, %s, NULL, 90)",
            (m_fd, t1, p_surv),
        )
        with tempfile.TemporaryDirectory() as td:
            lp_p = Path(td) / "opta_lineups.parquet"
            pl_p = Path(td) / "opta_players.parquet"
            pq.write_table(
                pa.table({
                    "match_id": ["optamfd00000000000000001"],
                    "team_id": ["optatfd00000000000000001"],
                    "player_id": ["optapfdl0000000000000001"],
                }),
                lp_p,
            )
            pq.write_table(
                pa.table({
                    "player_id": ["optapfdl0000000000000001"],
                    "player_name": ["Adama Ba"],
                    "full_name": ["Adama Ba"],
                    "dob": ["1993-08-27"],
                }),
                pl_p,
            )
            fd_rep = ownership.repair_false_dob_merges(self.db, opta_lineups_path=lp_p, opta_players_path=pl_p, calc_conn=self.calc_db, dry_run=False)
        self.assertEqual(fd_rep["pairs_unmerged"], 1, fd_rep)
        self.assertEqual(
            self.db.execute("SELECT entity_id, status FROM ops.reep_links WHERE target_key='optapfdl0000000000000001'").fetchone(),
            (p_los, "active"),
            "P1-4 #4: repair_false_dob_merges must rebind ops.reep_links to unmerged loser",
        )
        self.assertEqual(
            self.db.execute("SELECT entity_id FROM ops.provider_links WHERE provider_key='optapfdl0000000000000001'").fetchone()[0],
            p_los,
            "P1-4 #4: repair_false_dob_merges must rebind ops.provider_links to unmerged loser",
        )

        # --- P1-4 #1, #2, #3: verify reconcile.py split/delete hooks call rebind_reep_link_key ---
        rec_src = (ROOT / "vega" / "panna" / "reconcile.py").read_text()
        self.assertIn("player_unhijacked", rec_src)
        self.assertIn("unhijack_ext_key_deleted", rec_src)
        self.assertIn("incompatible_merge_detached", rec_src)
        self.assertIn("team_unhijacked", rec_src)
        self.assertIn("team_unhijack_deleted", rec_src)
        # Also verify unmerge_incompatible_merges supersedes ops.reep_links E2E!
        p_cp = self._mk_player("Canon Player", okey="optapinc0000000000000001", dob=date(1992, 1, 15))
        p_dp = self._mk_player("Dup Different", dob=date(2002, 8, 20))
        self.db.execute("UPDATE core.players SET merged_into = %s WHERE id = %s", (p_cp, p_dp))
        self.db.execute(
            """INSERT INTO ops.reep_links(entity_type, target_provider, target_key, entity_id, reep_id,
                                          release_stamp, release_sha256, direction, anchor_tier, anchor_provider, anchor_key, status)
               VALUES ('player','opta','optapinc0000000000000001',%s,'rp_inc','2026-12-04.1',%s,'forward','tier0a','transfermarkt','52001','active')""",
            (p_cp, "f" * 64),
        )
        with tempfile.TemporaryDirectory() as td:
            pl_inc = Path(td) / "opta_players.parquet"
            pq.write_table(
                pa.table({
                    "player_id": ["optapinc0000000000000001"],
                    "player_name": ["Dup Different"],
                    "full_name": ["Dup Different"],
                    "dob": ["2002-08-20"],
                }),
                pl_inc,
            )
            inc_rep = reconcile.unmerge_incompatible_merges(self.db, opta_players_path=pl_inc, dry_run=False)
        self.assertEqual(inc_rep["opta_links_reset"], 1, inc_rep)
        self.assertEqual(
            self.db.execute("SELECT status, status_reason FROM ops.reep_links WHERE target_key='optapinc0000000000000001'").fetchone(),
            ("superseded", "incompatible_merge_detached"),
            "P1-4 #3: unmerge_incompatible_merges must supersede detached Opta ops.reep_links",
        )

    def test_pn102_r1_use_reep_env_or_dir_and_unwrapped_stage0_error_and_gbr_eng(self):
        """R1 P1-5 & P2-3: run_sync(reep_dir=bad_dir) without with_reep=True still degrades; unwrapped Stage-0 error never clobbered to ok by CLI; ownership.py uses _countries_compatible_safe everywhere."""
        from vega.panna import __main__ as panna_main
        from vega.panna import reep
        from vega.panna import sync as panna_sync

        self._reset()
        with tempfile.TemporaryDirectory() as td:
            bad_dir = Path(td) / "bad_reep_dir"
            bad_dir.mkdir()
            (bad_dir / "bridges.parquet").write_bytes(b"corrupt")
            logs: list[dict] = []
            orig_log = panna_sync._log

            def _cap_log(event, **fields):
                logs.append({"event": event, **fields})
                return orig_log(event, **fields)

            # Call run_sync with ONLY reep_dir (with_reep=False default!) -> use_reep=True -> MUST degrade!
            with patch.object(panna_sync, "_log", side_effect=_cap_log):
                res = panna_sync.run_sync(self.db, assets=[], reep_dir=bad_dir)
            sc = [e for e in logs if e["event"] == "sync_complete"]
            self.assertEqual(len(sc), 1, logs)
            self.assertEqual(sc[0]["status"], "degraded", f"P1-5: run_sync(reep_dir=...) must log degraded: {sc[0]}")
            self.assertEqual(sc[0]["reep_status"], "degraded", sc[0])
            self.assertEqual(res["status"], "degraded")
            self.assertEqual(res["reep_status"], "degraded")

            # Unwrapped Stage-0 exception AFTER verify_and_prepare_reep_dir set load_state='ok' -> CLI MUST NOT overwrite reep_status='ok'!
            rf = _write_reep_snapshot(
                Path(td) / "ok_snap",
                entities=[{"reep_id": "rp_1", "entity_type": "player", "display_name": "Ok P", "gender": "men"}],
                bridges=[
                    {"reep_id": "rp_1", "entity_type": "player", "provider": "opta", "external_id": "optap1500000000000000001"},
                    {"reep_id": "rp_1", "entity_type": "player", "provider": "transfermarkt", "external_id": "60001"},
                ],
            )
            orig_run_sync = panna_main.run_sync

            def _fake_verify(**_kw):
                reep._record_reep_load_state("ok", stamp=rf.stamp)
                return rf

            out_buf = io.StringIO()
            with patch.object(panna_sync, "verify_and_prepare_reep_dir", side_effect=_fake_verify), \
                 patch.object(panna_sync, "build_reep_index", side_effect=OSError("simulated_unwrapped_boom")), \
                 patch.object(panna_main, "run_sync", side_effect=lambda conn, **kw: orig_run_sync(conn, assets=[], **kw)), \
                 redirect_stdout(out_buf):
                rc = panna_main.main(["--mode", "sync", "--with-reep", "--reep-dir", str(rf.directory), "--database-url", DSN])
            self.assertEqual(rc, 1)
            payload = json.loads(out_buf.getvalue().strip().splitlines()[-1])
            self.assertEqual(payload["status"], "degraded", payload)
            self.assertEqual(payload["reep_status"], "degraded", f"P1-5: CLI must not clobber reep_status back to ok: {payload}")

        # P2-3: Ensure no raw _canonical_country_code_safe inequality remains in Pass 3 or repair_pitchapi_lineup_duplicates
        own_src = (ROOT / "vega" / "panna" / "ownership.py").read_text()
        self.assertNotIn('_canonical_country_code_safe(ra["cc"]) != _canonical_country_code_safe(rb["cc"])', own_src)
        self.assertNotIn('cc1 = _canonical_country_code_safe(i1["cc"])', own_src)

    def test_pn103_r1_preexisting_quarantine_mirror_dynamic_has_reep_and_mode_c_e2e(self):
        """R1 P1-6 & P2-4: quarantine() mirrors pre-existing quarantined ops.provider_links into ops.reep_links; _has_reep_links() does not cache False permanently; Mode C clears TM birth_date_source_url/preferred_foot E2E."""
        from vega import transfermarkt as tm_mod
        from vega.panna import ownership

        self._reset()
        # --- P1-6: pre-existing quarantined ops.provider_links while ops.reep_links is still active ---
        p1 = self._mk_player("PreQuar Player", tm_key="91001", dob=date(1998, 5, 10))
        self.db.execute(
            "INSERT INTO core.provider_players(provider, provider_key, name, birth_date, read_on) VALUES ('transfermarkt', '91001', 'PreQuar Player', %s, %s)",
            (date(1994, 2, 2), date(2025, 12, 1)),
        )
        self.db.execute(
            """INSERT INTO ops.provider_links(entity_type, provider, provider_key, entity_id, rule, quarantined_at, quarantine_reason)
               VALUES ('player', 'transfermarkt', '91001', %s, 'unknown', now(), 'birth_date_differs')""",
            (p1,),
        )
        self.db.execute(
            """INSERT INTO ops.reep_links(entity_type, target_provider, target_key, entity_id, reep_id,
                                          release_stamp, release_sha256, direction, anchor_tier, anchor_provider, anchor_key, status)
               VALUES ('player', 'transfermarkt', '91001', %s, 'rp_preq', '2026-12-04.1', %s, 'reverse', 'tier0a', 'opta', 'op_preq', 'active')""",
            (p1, "d" * 64),
        )
        reader = tm_mod.Reader(self.db, fetch=lambda *a, **kw: (200, {}, []))
        q_cnt = reader.quarantine()
        self.assertEqual(q_cnt, 0)
        self.assertEqual(
            self.db.execute("SELECT status, status_reason FROM ops.reep_links WHERE target_key='91001'").fetchone(),
            ("quarantined", "birth_date_differs"),
            "P1-6: quarantine() must mirror pre-existing quarantined ops.provider_links into ops.reep_links even when q_rows is empty",
        )

        # --- P2-4(a): _has_reep_links() MUST NOT permanently cache False ---
        toggle = {"present": False, "calls": 0}

        class ToggleConn:
            def execute(self, q, *a, **kw):
                toggle["calls"] += 1
                class _R:
                    def fetchone(self_r):
                        return (toggle["present"],)
                return _R()

        r_tog = tm_mod.Reader(ToggleConn(), fetch=lambda *a, **kw: (200, {}, []))
        self.assertFalse(r_tog._has_reep_links())
        toggle["present"] = True
        self.assertTrue(r_tog._has_reep_links(), "P2-4: _has_reep_links() must re-check after False so online migrations are detected")
        calls_after_true = toggle["calls"]
        self.assertTrue(r_tog._has_reep_links())
        self.assertEqual(toggle["calls"], calls_after_true, "P2-4: _has_reep_links() must cache True once present")

        # --- P2-4(b): Mode C wrong_tm_homonym E2E clears TM birth_date_source_url & preferred_foot/source_url + moves ops.reep_links ---
        cid = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('La Liga', 'FRA', 'league') RETURNING id").fetchone()[0]
        ed = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id, is_current) VALUES (%s, 2025, true) RETURNING id", (cid,)).fetchone()[0]
        t1 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Real Madrid', 'FRA') RETURNING id").fetchone()[0]
        t2 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Sevilla', 'FRA') RETURNING id").fetchone()[0]
        self.db.execute(
            "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('team','opta','optatmct1000000000000001',%s,true),('team','opta','optatmct2000000000000002',%s,true)",
            (t1, t2),
        )
        mc_v_mids = []
        mc_lu_specs = []
        for idx_m in range(10):
            mv_i = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, home_team_id, away_team_id, match_date, status, source) VALUES (%s, 2025, %s, %s, %s, 'finished', 'opta') RETURNING id",
                (ed, t1, t2, date(2025, 9, 1 + idx_m)),
            ).fetchone()[0]
            omid_v = f"optamcmv0000000000000{idx_m:03d}"
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta',%s,%s,true),('match','pitchapi',%s,%s,true)",
                (omid_v, mv_i, f"m_mc_v_{idx_m}", mv_i),
            )
            mc_v_mids.append(mv_i)
            mc_lu_specs.append((omid_v, "optatmct1000000000000001", "optatmct2000000000000002", [
                ("optatmct1000000000000001", "optamcv00000000000000001", 30, 90),
            ]))
        m_h = self.db.execute(
            "INSERT INTO core.matches(competition_season_id, season_id, home_team_id, away_team_id, match_date, status, source) VALUES (%s, 2025, %s, %s, %s, 'finished', 'opta') RETURNING id",
            (ed, t1, t2, date(2025, 10, 8)),
        ).fetchone()[0]
        self.db.execute(
            "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta','optamcmh0000000000000099',%s,true)",
            (m_h,),
        )
        mc_lu_specs.append(("optamcmh0000000000000099", "optatmct1000000000000001", "optatmct2000000000000002", [
            ("optatmct2000000000000002", "optamch00000000000000001", 9, 90),
        ]))
        c_mc = self._mk_player("Gonzalo Garcia", pitch_key="p_mc_v", okey="optamch00000000000000001", tm_key="77001", dob=date(1983, 10, 13))
        self.db.execute(
            "INSERT INTO core.entity_names(entity_type, entity_id, name, normalized, kind, source) VALUES ('player', %s, 'Gonzalo Garcia', 'gonzalo garcia', 'official', 'pitchapi')",
            (c_mc,),
        )
        self.db.execute(
            """UPDATE core.players
               SET birth_date_source_url = 'https://www.transfermarkt.com/gonzalo-garcia/profil/spieler/77001',
                   preferred_foot = 'left',
                   preferred_foot_source_url = 'https://www.transfermarkt.com/gonzalo-garcia/profil/spieler/77001'
               WHERE id = %s""",
            (c_mc,),
        )
        self.db.execute(
            "INSERT INTO core.provider_players(provider, provider_key, name, birth_date, read_on) VALUES ('transfermarkt', '77001', 'Gonzalo Garcia', %s, %s)",
            (date(1983, 10, 13), date(2025, 12, 1)),
        )
        self.db.execute(
            """INSERT INTO ops.reep_links(entity_type, target_provider, target_key, entity_id, reep_id,
                                          release_stamp, release_sha256, direction, anchor_tier, anchor_provider, anchor_key, status)
               VALUES ('player', 'transfermarkt', '77001', %s, 'rp_mc_tm', '2026-12-04.1', %s, 'reverse', 'tier0a', 'opta', 'optamch00000000000000001', 'active')""",
            (c_mc, "d" * 64),
        )
        d_mc = self._mk_player("Gonzalo Garcia", okey="optamcv00000000000000001", dob=date(2004, 3, 24))
        for mv_i in mc_v_mids:
            self.db.execute(
                "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025, %s, %s, %s, true, 30), (2025, %s, %s, %s, true, 30)",
                (mv_i, t1, c_mc, mv_i, t1, d_mc),
            )
            self.db.execute(
                "INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, opta_player_key, minutes_played) VALUES (2025, %s, %s, %s, 'optamcv00000000000000001', 90)",
                (mv_i, t1, d_mc),
            )
        self.db.execute(
            "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025, %s, %s, %s, true, 9)",
            (m_h, t2, c_mc),
        )
        self.db.execute(
            "INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, opta_player_key, minutes_played) VALUES (2025, %s, %s, %s, 'optamch00000000000000001', 90)",
            (m_h, t2, c_mc),
        )
        with tempfile.TemporaryDirectory() as td:
            bio_mc = Path(td) / "opta_players.parquet"
            lu_mc = Path(td) / "opta_lineups.parquet"
            pq.write_table(
                pa.table({
                    "player_id": ["optamch00000000000000001", "optamcv00000000000000001"],
                    "player_name": ["Gonzalo Garcia", "Gonzalo Garcia"],
                    "full_name": ["Gonzalo Garcia", "Gonzalo Garcia"],
                    "dob": ["1983-10-13", "2004-03-24"],
                    "nationality": ["FRA", "FRA"],
                }),
                bio_mc,
            )
            _build_attested_opta_lineups_parquet(lu_mc, mc_lu_specs)
            mc_rep = ownership.repair_player_ownership(
                self.db, opta_lineups_path=lu_mc, opta_players_path=bio_mc, calc_conn=self.calc_db, dry_run=False,
            )
        self.assertEqual(mc_rep["hijacks_repaired"], 1, mc_rep)
        bd, bd_url, pf, pf_url = self.db.execute(
            "SELECT birth_date, birth_date_source_url, preferred_foot, preferred_foot_source_url FROM core.players WHERE id = %s",
            (c_mc,),
        ).fetchone()
        self.assertEqual(bd, date(2004, 3, 24))
        self.assertIsNone(bd_url, "P2-4: Mode C must clear stale TM birth_date_source_url")
        self.assertIsNone(pf, "P2-4: Mode C must clear stale TM preferred_foot")
        self.assertIsNone(pf_url, "P2-4: Mode C must clear stale TM preferred_foot_source_url")
        # Detached TM ops.reep_links row moved onto new hijacker h_pid (NOT left on c_mc)!
        rl_mc = self.db.execute(
            "SELECT entity_id, status FROM ops.reep_links WHERE entity_type='player' AND target_provider='transfermarkt' AND target_key='77001'"
        ).fetchone()
        self.assertIsNotNone(rl_mc)
        self.assertNotEqual(rl_mc[0], c_mc, f"P2-4: Mode C must move TM ops.reep_links off victim c_mc: {rl_mc}")

    def test_r2_audit_opta_anchor_unpack_unknown_reep_gender_ghost_active_and_lock_order(self):
        """R2-P1-1, R2-P1-2, R2-P2-1, R2-P2-2: resolve_reep_id tuple unpack on opta_entity_id (agreeing/unmapped pass; dissenting/multi block), reep_gender=None with agreeing DB genders passes, deleted ghost active rows superseded, universal provider_links->reep_links lock order."""
        from vega.panna import ownership, reep

        self._reset()
        cid_m = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('Ligue 1', 'FRA', 'league') RETURNING id").fetchone()[0]
        ed_m = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id, is_current) VALUES (%s, 2025, true) RETURNING id", (cid_m,)).fetchone()[0]
        cid_w = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('Division 1 Féminine', 'FRA', 'league') RETURNING id").fetchone()[0]
        ed_w = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id, is_current) VALUES (%s, 2025, true) RETURNING id", (cid_w,)).fetchone()[0]
        t_m1 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Paris SG', 'FRA') RETURNING id").fetchone()[0]
        t_m2 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Lyon', 'FRA') RETURNING id").fetchone()[0]
        t_w1 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('OL Féminin', 'FRA') RETURNING id").fetchone()[0]
        t_w2 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('PSG Féminin', 'FRA') RETURNING id").fetchone()[0]
        m_men = self.db.execute(
            "INSERT INTO core.matches(competition_season_id, season_id, home_team_id, away_team_id, match_date, status, source) VALUES (%s, 2025, %s, %s, %s, 'finished', 'opta') RETURNING id",
            (ed_m, t_m1, t_m2, date(2025, 10, 5)),
        ).fetchone()[0]
        m_men2 = self.db.execute(
            "INSERT INTO core.matches(competition_season_id, season_id, home_team_id, away_team_id, match_date, status, source) VALUES (%s, 2025, %s, %s, %s, 'finished', 'opta') RETURNING id",
            (ed_m, t_m1, t_m2, date(2025, 10, 12)),
        ).fetchone()[0]
        m_wom = self.db.execute(
            "INSERT INTO core.matches(competition_season_id, season_id, home_team_id, away_team_id, match_date, status, source) VALUES (%s, 2025, %s, %s, %s, 'finished', 'opta') RETURNING id",
            (ed_w, t_w1, t_w2, date(2025, 10, 6)),
        ).fetchone()[0]

        with tempfile.TemporaryDirectory() as td:
            rf = _write_reep_snapshot(
                Path(td) / "reep_r2",
                entities=[
                    {"reep_id": "rp_agree", "entity_type": "player", "display_name": "Agree QID", "gender": "men"},
                    {"reep_id": "rp_unmap", "entity_type": "player", "display_name": "Unmapped QID", "gender": "men"},
                    {"reep_id": "rp_multi1", "entity_type": "player", "display_name": "Multi One", "gender": "men"},
                    {"reep_id": "rp_multi2", "entity_type": "player", "display_name": "Multi Two", "gender": "men"},
                    {"reep_id": "rp_unk_ok", "entity_type": "player", "display_name": "Unknown Gender OK", "gender": None},
                    {"reep_id": "rp_unk_bad", "entity_type": "player", "display_name": "Unknown Gender Bad", "gender": None},
                ],
                bridges=[
                    {"reep_id": "rp_agree", "entity_type": "player", "provider": "opta", "external_id": "optar2000000000000000001"},
                    {"reep_id": "rp_agree", "entity_type": "player", "provider": "transfermarkt", "external_id": "81001"},
                    {"reep_id": "rp_unmap", "entity_type": "player", "provider": "opta", "external_id": "optar2000000000000000002"},
                    {"reep_id": "rp_unmap", "entity_type": "player", "provider": "transfermarkt", "external_id": "81002"},
                    {"reep_id": "rp_multi1", "entity_type": "player", "provider": "opta", "external_id": "optar2000000000000000003"},
                    {"reep_id": "rp_multi1", "entity_type": "player", "provider": "transfermarkt", "external_id": "81003"},
                    {"reep_id": "rp_unk_ok", "entity_type": "player", "provider": "opta", "external_id": "optar2000000000000000004"},
                    {"reep_id": "rp_unk_ok", "entity_type": "player", "provider": "transfermarkt", "external_id": "81004"},
                    {"reep_id": "rp_unk_bad", "entity_type": "player", "provider": "opta", "external_id": "optar2000000000000000005"},
                    {"reep_id": "rp_unk_bad", "entity_type": "player", "provider": "transfermarkt", "external_id": "81005"},
                ],
                overlays=[
                    {"reep_id": "rp_agree", "entity_type": "player", "qid": "Q11111"},
                    {"reep_id": "rp_multi1", "entity_type": "player", "qid": "Q22222"},
                    {"reep_id": "rp_multi2", "entity_type": "player", "qid": "Q22222"},
                ],
            )
            idx = reep.build_reep_index(rf)

            # --- R2-P1-1: Agreeing QID (Q11111) AND unmapped QID (Q999999) on o_pid MUST PASS; cardinality_skip Q22222 MUST BLOCK! ---
            p_o_ag = self._mk_player("Agree QID", okey="optar2000000000000000001", wd_key="Q11111")
            p_s_ag = self._mk_player("Agree QID", pitch_key="p_ag", tm_key="81001")
            ok_ag, rid_ag, rsn_ag = reep.verify_reep_player_pair_guards(
                self.db, idx, opta_key="optar2000000000000000001", entity_id=p_s_ag, tm_key="81001", opta_entity_id=p_o_ag,
            )
            self.assertTrue(ok_ag, f"R2-P1-1: agreeing QID on opta_entity_id must NOT be blocked: {(ok_ag, rid_ag, rsn_ag)}")

            p_o_un = self._mk_player("Unmapped QID", okey="optar2000000000000000002", wd_key="Q999999")
            p_s_un = self._mk_player("Unmapped QID", pitch_key="p_un", tm_key="81002")
            ok_un, rid_un, rsn_un = reep.verify_reep_player_pair_guards(
                self.db, idx, opta_key="optar2000000000000000002", entity_id=p_s_un, tm_key="81002", opta_entity_id=p_o_un,
            )
            self.assertTrue(ok_un, f"R2-P1-1: unmapped QID on opta_entity_id must NOT be blocked: {(ok_un, rid_un, rsn_un)}")

            p_o_mu = self._mk_player("Multi One", okey="optar2000000000000000003", wd_key="Q22222")
            p_s_mu = self._mk_player("Multi One", pitch_key="p_mu", tm_key="81003")
            ok_mu, _rid_mu, rsn_mu = reep.verify_reep_player_pair_guards(
                self.db, idx, opta_key="optar2000000000000000003", entity_id=p_s_mu, tm_key="81003", opta_entity_id=p_o_mu,
            )
            self.assertFalse(ok_mu, "R2-P1-1: cardinality_skip QID on opta_entity_id must block")
            self.assertEqual(rsn_mu, "opta_anchor_dissent")

            # --- R2-P1-2: reep_gender=None with confirmed same-gender DB signals (men & men) MUST PASS even with corroborated=False; men vs women MUST BLOCK! ---
            p_ad_ok = self._mk_player("Unknown Gender OK", pitch_key="p_ug_ok", tm_key="81004", dob=None)
            self.db.execute(
                "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter) VALUES (2025, %s, %s, %s, true)",
                (m_men, t_m1, p_ad_ok),
            )
            self.assertTrue(
                ownership._adoption_reep_compatible(
                    self.db, p_ad_ok, "optar2000000000000000004", {"player_name": "Unknown Gender OK", "full_name": "Unknown Gender OK", "dob": None}, idx, kh_mids=[m_men2],
                ),
                "R2-P1-2: reep_gender=None + agreeing men/men DB genders must pass Pass 1 adoption",
            )
            p_ad_bad = self._mk_player("Unknown Gender Bad", pitch_key="p_ug_bad", tm_key="81005", dob=None)
            self.db.execute(
                "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter) VALUES (2025, %s, %s, %s, true)",
                (m_wom, t_w1, p_ad_bad),
            )
            self.assertFalse(
                ownership._adoption_reep_compatible(
                    self.db, p_ad_bad, "optar2000000000000000005", {"player_name": "Unknown Gender Bad", "full_name": "Unknown Gender Bad", "dob": None}, idx, kh_mids=[m_men],
                ),
                "R2-P1-2: reep_gender=None + contradicting men/women DB genders must block",
            )

        # --- R2-P2-1: Deleted ghost active ops.reep_links row (no core.provider_ids row) MUST be superseded when new key is current ---
        p_ghost_t = self._mk_player("Ghost Target", okey="optar2g00000000000000002")
        p_ghost_src = self._mk_player("Ghost Src")
        # Ghost key has NO core.provider_ids row at all (deleted), yet ops.reep_links has status='active'!
        self.db.execute(
            """INSERT INTO ops.reep_links(entity_type, target_provider, target_key, entity_id, reep_id,
                                          release_stamp, release_sha256, direction, anchor_tier, anchor_provider, anchor_key, status)
               VALUES
                 ('player','opta','optar2g00000000000000001',%s,'rp_gh_old','2026-12-04.1',%s,'forward','tier0a','transfermarkt','82001','active'),
                 ('player','opta','optar2g00000000000000002',%s,'rp_gh_new','2026-12-04.1',%s,'forward','tier0a','transfermarkt','82002','active')""",
            (p_ghost_t, "a" * 64, p_ghost_src, "a" * 64),
        )
        reep.rebind_reep_link_key(self.db, "player", "opta", "optar2g00000000000000002", p_ghost_t, is_current=True, reason="player_split")
        self.assertEqual(
            self.db.execute("SELECT status FROM ops.reep_links WHERE target_key='optar2g00000000000000001'").fetchone()[0],
            "superseded",
            "R2-P2-1: deleted ghost active ops.reep_links row must be superseded by rebind_reep_link_key",
        )
        self.assertEqual(
            self.db.execute("SELECT entity_id, status FROM ops.reep_links WHERE target_key='optar2g00000000000000002'").fetchone(),
            (p_ghost_t, "active"),
            "R2-P2-1: newly-current key must stay active after superseding deleted ghost",
        )

        # Also check record_reep_derived_link supersedes deleted ghost active row!
        p_ghost_d = self._mk_player("Ghost Derived", okey="optar2g00000000000000004")
        self.db.execute(
            """INSERT INTO ops.reep_links(entity_type, target_provider, target_key, entity_id, reep_id,
                                          release_stamp, release_sha256, direction, anchor_tier, anchor_provider, anchor_key, status)
               VALUES ('player','opta','optar2g00000000000000003',%s,'rp_gh_d1','2026-12-04.1',%s,'forward','tier0a','transfermarkt','82003','active')""",
            (p_ghost_d, "a" * 64),
        )
        self.assertTrue(
            reep.record_reep_derived_link(
                self.db, entity_type="player", target_provider="opta", target_key="optar2g00000000000000004",
                entity_id=p_ghost_d, reep_id="rp_gh_d2", release_stamp="2026-12-04.1", release_sha256="a" * 64,
                anchor_key="82004",
            )
        )
        self.assertEqual(
            self.db.execute("SELECT status FROM ops.reep_links WHERE target_key='optar2g00000000000000003'").fetchone()[0],
            "superseded",
            "R2-P2-1: record_reep_derived_link must supersede deleted ghost active ops.reep_links row",
        )

        # --- R2-P2-2: Verify universal ops.provider_links -> ops.reep_links lock order across reep.py ---
        reep_src = (ROOT / "vega" / "panna" / "reep.py").read_text()
        for fn_name in ("def rebind_reep_links_on_merge(", "def rebind_reep_link_key(", "def record_reep_derived_link("):
            s = reep_src.index(fn_name)
            e = reep_src.index("\ndef ", s + 10)
            body = reep_src[s:e]
            pl_pos = body.index("ops.provider_links")
            rl_pos = body.index("FROM ops.reep_links") if "FROM ops.reep_links" in body else body.index("INTO ops.reep_links")
            self.assertLess(pl_pos, rl_pos, f"R2-P2-2: {fn_name} must lock/write ops.provider_links BEFORE ops.reep_links")


if __name__ == "__main__":
    unittest.main()
