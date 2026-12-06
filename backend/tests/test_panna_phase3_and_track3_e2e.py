"""End-to-end PostgreSQL 18.3 regression tests for Track B Data Integrity & Phase 3 Cleanup (PN-73..PN-83).

Written FIRST (before implementing production code) per AGENTS.md testing discipline.
Covers all 11 Track B items (`OP-02..OP-05`, `P1-11`, and Residuals #1..#6):
  1. PN-79 / OP-02 + F17: Opta [0..100] -> 105x68m pitch & goalmouth coordinate transform,
     (0,0) sentinel nulling, xg.py (0,0) exclusion, unknown type_id -> None, NULL/ET period
     inference, and idempotent Parquet-sourced `repair_shot_coords` (zero double-scaling).
  2. PN-80 / OP-03: Shot replacement bumps `core.matches.revision`, queues `ops.dirty_scopes`,
     purges stale `agg.shot_xg` in PK-ordered chunks, and `xg.refresh` prunes cross-season orphans.
  3. PN-81 / OP-04: Dual-covered unplayed lifecycle vs Opta summary authority (`reconcile_matches`,
     `Store.save_matches` forward transitions + post-ET preservation + PN-56j non-regression),
     strict `advanced_players` provenance & lineup formation preservation, and `unfreeze_unplayed_dual_matches`.
  4. PN-82 / OP-05: `load_xmetrics` None-vs-0.0 tracking & PitchAPI `team_match_stats` preservation
     guard, plus `repair_zeroed_team_xmetrics`.
  5. PN-83 / P1-11 + F06/F07/F17: Verified SHA-256/size download (`PannaIntegrityError` + `.part`
     cleanup), PitchAPI rollback fingerprint trap fix, deterministic `_copy_upsert` `_stage_ord DESC`,
     crash-resumable `1D_DOB_kv` via `_ownership_agg_pending`, and deadlock-retryable `_drain_fixture_agg_pending`.
  6. PN-73 & PN-74 (Residuals #1 & #2): All 9 Migration-188 `team_id` tables in `identity.py` &
     `reconcile._sweep_merged_team_mig188_refs`; `_merge_player_full` `core.entity_names` delete &
     sweep; Mode C wrong-homonym TM history cleanup & `repair_stranded_merged_pfo` (`99545->13713`).
  7. PN-75 (Residual #3): Reep 1:1 NULL-DOB Pass 1 adoption & 6-guard `merge_reep_zero_fact_stubs`
     (`213035->26322` Salah Mohsen, 0% FP); preventive `_move_match_scoped_player_facts` `kh_mins=0`
     guard; raw-attested `purge_phantom_pms` preserving real played matches (`minsPlayed > 0`).
  8. PN-76 (Residual #4): 6-guard Pass 2 sub-contamination (preserving `PN-56o` starters-only &
     action-bearing rows), Pass 2 Jan-1 DOB + `pm_kh>=3 & pm_kv==0` wrong-TM override, Pass 1
     non-abbreviated `bio_disp` (`Al Musrati`/`Beni Mukendi`/`Paulinho`, blocking `'M. Sangaré'`)
     + `Alex<->Alexander` prefix + Mode C `bv_dob IS NULL`, Pass 3 `Matías Moreno`/`Tchanturishvili`/
     `Aziz Mohammed` fixes, and `load_lineups` + `repair_opta_over11_starters` starter normalization.
  9. PN-77 & PN-78 (Residuals #5 & #6): Deadlock-resilient PK-ordered `purge_merged_team_agg`
     across all 5 `agg.*` team tables with survivor standings rebuild; global orphan
     `agg.match_forecasts` + dead `agg.forecast_models` purge in `forecast.refresh` and cleanup.

Run against disposable local PostgreSQL 18.3 (`vega_v2_tb_*`, dropped cleanly in finally):
  VEGA_V2_PANNADATA_E2E_DSN=postgresql://postgres@127.0.0.1:55483/vega_v2_tb_e2e \\
    PYTHONPATH=backend:backend/tests python3 -m unittest -v test_panna_phase3_and_track3_e2e
"""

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
from urllib.parse import urlparse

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

import test_pannadata_native_e2e as _native_mod
from test_panna_phase2c_e2e import _emit_lineup_match_both

def _write_parquet(path: Path, columns: dict[str, list]):
    pq.write_table(pa.table(columns), path)

DSN = os.environ.get("VEGA_V2_PANNADATA_E2E_DSN")


def _make_real_reep_index(
    pairs: dict[tuple[str, str, str, str], str],
    *,
    stamp: str = "2026-11-23.1",
):
    """Build a genuine `ReepIndex` (exact 3-tuple `resolve_1to1_detailed` contract from `reep.py:305`)."""
    from vega.panna.reep import ReepEntityMeta, ReepEntitySlice, ReepIndex

    slices: dict[str, ReepEntitySlice] = {}
    entities: dict[str, ReepEntityMeta] = {}
    for idx, ((etype, src_p, src_k, dst_p), dst_k) in enumerate(pairs.items(), start=1):
        sl = slices.setdefault(etype, ReepEntitySlice(entity_type=etype))
        rid = f"reep:{etype}:{idx}"
        sl.ext_to_rid[src_p][src_k] = rid
        sl.rid_to_ext[src_p][rid] = src_k
        sl.ext_to_rid[dst_p][dst_k] = rid
        sl.rid_to_ext[dst_p][rid] = dst_k
        entities[rid] = ReepEntityMeta(
            reep_id=rid,
            entity_type=etype,
            canonical_name=f"Entity {idx}",
            gender="men",
            country=None,
        )
    return ReepIndex(
        stamp=stamp,
        release_sha256="0" * 64,
        verified_pin=True,
        latest_mode=False,
        slices=slices,
        entities=entities,
    )


class _FakeHTTPResponse:
    def __init__(self, payload: bytes):
        self._buf = io.BytesIO(payload)

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


@unittest.skipUnless(
    DSN and psycopg is not None and pa is not None and pq is not None,
    "Set VEGA_V2_PANNADATA_E2E_DSN with psycopg+pyarrow installed to run Track B Phase 3 PG 18.3 E2E",
)
class PannaPhase3AndTrack3E2ETest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        target = urlparse(DSN)
        if target.hostname not in ("localhost", "127.0.0.1", "::1") or not target.path.startswith("/vega_v2_"):
            raise RuntimeError("Disposable local vega_v2_* database required")
        cls.db = psycopg.connect(DSN, autocommit=True)
        for sch in ("api", "ops", "agg", "core"):
            cls.db.execute(f"DROP SCHEMA IF EXISTS {sch} CASCADE")
        from vega.store import migrate
        migrate(cls.db)

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "db"):
            cls.db.execute("RESET ROLE")
            for sch in ("api", "ops", "agg", "core"):
                cls.db.execute(f"DROP SCHEMA IF EXISTS {sch} CASCADE")
            cls.db.close()

    def _reset_data(self):
        self.db.execute("RESET ROLE")
        for sch in ("api", "ops", "agg", "core"):
            self.db.execute(f"DROP SCHEMA IF EXISTS {sch} CASCADE")
        from vega.store import migrate
        migrate(self.db)

    def _seed_pitchapi_world(self):
        seed = _native_mod.PannaDataNativeE2ETest._seed_pitchapi_world(self)
        for code in ("GRE", "EGY", "POL", "HUN", "AZE", "ARG", "GEO", "SUI", "GER", "ESP"):
            self.db.execute("INSERT INTO core.countries(code) VALUES (%s) ON CONFLICT DO NOTHING", (code,))
        c_epl = self.db.execute("SELECT competition_id FROM core.competition_seasons WHERE id = %s", (seed["ed_epl"],)).fetchone()[0]
        seed["cs_ligue1"] = seed["ed_epl"]
        seed["c_ligue1"] = c_epl
        seed["t_om"] = seed["t_roma"]
        seed["p_greenwood"] = seed["p_dybala"]
        seed["m_psg_om"] = seed["m_psg_roma"]
        return seed

    def _seed_xg_model(self) -> int:
        from vega import xg

        return self.db.execute(
            """INSERT INTO agg.xg_models(version, shots, goals, penalty, intercept, angle, distance, distance_sq,
                 angle_distance, header, other_body, from_corner, set_piece, fast_break, free_kick, throw_in,
                 individual_play, header_distance)
               VALUES (%s, 25000, 2500, 0.7788, -1.2, 1.1, -0.12, 0.0, 0.0, -0.35, -0.2, 0.0, 0.0, 0.1, -0.2, 0.0, 0.0, 0.0)
               RETURNING id""",
            (xg.MODEL_VERSION,),
        ).fetchone()[0]

    def _empty_lu(self) -> dict[str, list]:
        return {
            "match_id": [], "team_id": [], "player_id": [], "player_name": [],
            "shirt_number": [], "is_starter": [], "minutes_played": [], "formation_place": [],
        }

    # ------------------------------------------------------------------
    # 1. PN-79 / OP-02 + F17: Shot coords, xg (0,0) guard, outcome/period, idempotent repair
    # ------------------------------------------------------------------
    def test_pn79_op02_shot_coords_transform_and_idempotent_repair(self):
        self._reset_data()
        seed = self._seed_pitchapi_world()
        from vega import xg
        from vega.panna import catalog, ingest

        # Unit checks on normalize_opta_shot_coords (xg.opta_to_meters piecewise box-landmark calibration: 88.5 -> 94.0m)
        self.assertEqual(catalog.normalize_opta_shot_coords(88.5, 50.0, 45.2, 0.6), (94.0, 34.0, 30.34, 0.0379))
        self.assertEqual(catalog.normalize_opta_shot_coords(90.0, 50.0, 54.8, 38.0), (95.4474, 34.0, 37.66, 2.4021))
        self.assertEqual(catalog.normalize_opta_shot_coords(90.0, 50.0, 50.0, 38.6), (95.4474, 34.0, 34.0, 2.44))
        self.assertEqual(catalog.normalize_opta_shot_coords(0.0, 0.0, 0.0, 0.0, thin_feed=True), (None, None, None, None))

        # Bind Opta keys to two matches (m_reg regular, m_et extra-time) + one PitchAPI-only match m_pa
        cs_id = seed["cs_ligue1"]
        t_h, t_a = seed["t_psg"], seed["t_om"]
        p_h = seed["p_dembele"]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('team','opta','ot_h',%s),('team','opta','ot_a',%s),('player','opta','op_h',%s)", (t_h, t_a, p_h))

        m_reg = self.db.execute(
            "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-10-01','finished',%s,%s,2,1,'opta') RETURNING id",
            (cs_id, t_h, t_a),
        ).fetchone()[0]
        m_et = self.db.execute(
            "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,home_score_et,away_score_et,source) VALUES (%s,2025,'2025-10-08','finished',%s,%s,2,1,2,1,'opta') RETURNING id",
            (cs_id, t_h, t_a),
        ).fetchone()[0]
        m_pa = seed["m_psg_om"]
        for mid in (m_reg, m_et):
            self.db.execute("INSERT INTO core.match_coverage(season_id,match_id) VALUES (2025,%s) ON CONFLICT DO NOTHING", (mid,))
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('match','opta','om_reg',%s),('match','opta','om_et',%s)", (m_reg, m_et))
        # Existing calibrated PitchAPI shot on m_pa (must stay untouched by repair!)
        self.db.execute(
            """INSERT INTO core.shots(season_id,match_id,team_id,shot_no,provider_shot_key,period,minute,player_id,x,y,goal_crossed_y,goal_crossed_z,outcome,situation,body_part,is_own_goal)
               VALUES (2025,%s,%s,1,'s_ABC123','first_half',12,%s,92.93,34.0,30.50,0.80,'goal','penalty','right_foot',false)""",
            (m_pa, t_h, p_h),
        )

        with tempfile.TemporaryDirectory() as td:
            p_sh = Path(td) / "opta_shot_events.parquet"
            _write_parquet(p_sh, {
                "match_id": ["om_reg", "om_reg", "om_reg", "om_reg", "om_reg", "om_et"],
                "team_id": ["ot_h"] * 6,
                "player_id": ["op_h"] * 6,
                "event_id": ["1001", "1002", "1003", "1004", "1005", "2001"],
                "minute": [10, 44, 94, 55, None, 108],
                "second": [5, 12, 30, 0, 0, 15],
                "x": [88.5, 90.0, 86.0, 0.0, 91.0, 92.0],
                "y": [50.0, 50.0, 75.0, 0.0, 50.0, 48.0],
                "xg": [0.78, 0.25, 0.10, None, 0.15, 0.30],
                "xgot": [0.85, 0.40, None, None, None, 0.50],
                "goalmouth_y": [45.2, 54.8, 50.0, 0.0, 50.0, 48.0],
                "goalmouth_z": [0.6, 38.0, 38.6, 0.0, 10.0, 12.0],
                "is_goal": [True, True, False, True, False, True],
                "type_id": [16, 16, 14, 16, 99, 16],
                "body_part": ["RightFoot", "LeftFoot", "Header", "RightFoot", "RightFoot", "LeftFoot"],
                "situation": ["Penalty", "OpenPlay", "OpenPlay", "OpenPlay", "OpenPlay", "OpenPlay"],
                "is_own_goal": [False] * 6,
                "is_blocked": [False] * 6,
            })

            proc, writ = ingest.load_shot_events(self.db, p_sh)
            self.assertEqual((proc, writ), (6, 6))

            by_key = {
                r[0]: r[1:]
                for r in self.db.execute(
                    "SELECT provider_shot_key, x, y, goal_crossed_y, goal_crossed_z, outcome::text, period::text FROM core.shots WHERE match_id IN (%s, %s)",
                    (m_reg, m_et),
                ).fetchall()
            }
            # Exact piecewise-calibrated coords (single-precision real tolerance 1e-3)
            self.assertAlmostEqual(by_key["1001"][0], 94.0, places=3)
            self.assertAlmostEqual(by_key["1001"][1], 34.0, places=3)
            self.assertAlmostEqual(by_key["1001"][2], 30.34, places=3)
            self.assertAlmostEqual(by_key["1001"][3], 0.0379, places=3)
            self.assertEqual(by_key["1001"][4], "goal")
            self.assertEqual(by_key["1001"][5], "first_half")

            self.assertAlmostEqual(by_key["1002"][2], 37.66, places=3)
            self.assertAlmostEqual(by_key["1002"][3], 2.4021, places=3)

            # 2H stoppage time minute 94 on regular match stays second_half; crossbar gz=38.6 -> 2.44
            self.assertAlmostEqual(by_key["1003"][1], 51.4275, places=3)  # opta_to_meters(86.0, 75.0)[1] (<= 68!)
            self.assertAlmostEqual(by_key["1003"][3], 2.44, places=3)
            self.assertEqual(by_key["1003"][4], "post")
            self.assertEqual(by_key["1003"][5], "second_half")

            # (0,0) sentinel -> NULL pitch & goalmouth coords
            self.assertEqual(by_key["1004"][:4], (None, None, None, None))

            # Unknown type_id=99 -> outcome=None; NULL minute -> period=None
            self.assertIsNone(by_key["1005"][4])
            self.assertIsNone(by_key["1005"][5])

            # ET match minute 108 -> extra_time
            self.assertEqual(by_key["2001"][5], "extra_time")

            # Verify xg.py excludes explicit (0,0) sentinel even if forced into core.shots!
            self._seed_xg_model()
            self.db.execute("UPDATE core.shots SET x = 0.0, y = 0.0 WHERE provider_shot_key = '1004'")
            xg.refresh(self.db, 2025)
            scored_keys = {
                r[0]
                for r in self.db.execute(
                    """SELECT s.provider_shot_key
                       FROM agg.shot_xg v
                       JOIN core.shots s ON s.season_id=v.season_id AND s.match_id=v.match_id AND s.shot_no=v.shot_no"""
                ).fetchall()
            }
            self.assertNotIn("1004", scored_keys, "xg.py MUST NOT score (0,0) sentinel shots")
            self.assertIn("1001", scored_keys)
            self.assertIn("s_ABC123", scored_keys)

            # Corrupt m_reg shots back to raw unscaled 0..100 values & rescore stale xG (simulating prod!) to test idempotent repair_shot_coords!
            self.db.execute("UPDATE core.shots SET x = 88.5, y = 50.0, goal_crossed_y = 45.2, goal_crossed_z = 0.6 WHERE provider_shot_key = '1001'")
            self.db.execute("UPDATE core.shots SET x = 86.0, y = 75.0, goal_crossed_y = 50.0, goal_crossed_z = 38.6 WHERE provider_shot_key = '1003'")
            xg.refresh(self.db, 2025)
            rev_before = self.db.execute("SELECT revision FROM core.matches WHERE id = %s", (m_reg,)).fetchone()[0]

            rep1 = ingest.repair_shot_coords(self.db, p_sh, calc_conn=self.db)
            self.assertGreaterEqual(rep1["rows_updated"], 3)
            self.assertEqual(rep1["matches_updated"], 1)
            rev_after1 = self.db.execute("SELECT revision FROM core.matches WHERE id = %s", (m_reg,)).fetchone()[0]
            self.assertEqual(rev_after1, rev_before + 1)
            # Stale agg.shot_xg for m_reg must be purged by repair_shot_coords
            self.assertEqual(self.db.execute("SELECT count(*) FROM agg.shot_xg WHERE match_id = %s", (m_reg,)).fetchone()[0], 0)
            # PitchAPI s_ABC123 shot must be untouched!
            pa_xy = self.db.execute("SELECT x, y FROM core.shots WHERE provider_shot_key = 's_ABC123'").fetchone()
            self.assertAlmostEqual(pa_xy[0], 92.93, places=2)
            self.assertAlmostEqual(pa_xy[1], 34.0, places=2)

            snap1 = self.db.execute(
                "SELECT provider_shot_key, x, y, goal_crossed_y, goal_crossed_z FROM core.shots WHERE match_id IN (%s, %s) ORDER BY provider_shot_key",
                (m_reg, m_et),
            ).fetchall()

            # Second run MUST be 100% idempotent: 0 rows updated, bit-identical coords, revision unchanged!
            rep2 = ingest.repair_shot_coords(self.db, p_sh, calc_conn=self.db)
            self.assertEqual(rep2["rows_updated"], 0, f"Second repair must never double-scale: {rep2}")
            self.assertEqual(rep2["matches_updated"], 0)
            self.assertEqual(self.db.execute("SELECT revision FROM core.matches WHERE id = %s", (m_reg,)).fetchone()[0], rev_after1)
            snap2 = self.db.execute(
                "SELECT provider_shot_key, x, y, goal_crossed_y, goal_crossed_z FROM core.shots WHERE match_id IN (%s, %s) ORDER BY provider_shot_key",
                (m_reg, m_et),
            ).fetchall()
            self.assertEqual(snap1, snap2)

    # ------------------------------------------------------------------
    # 2. PN-80 / OP-03: Shot replacement invalidates agg.shot_xg + bumps revision + orphan prune
    # ------------------------------------------------------------------
    def test_pn80_op03_shot_xg_invalidation_and_orphan_prune(self):
        self._reset_data()
        seed = self._seed_pitchapi_world()
        from vega import xg
        from vega.panna import ingest

        m_id = seed["m_psg_om"]
        t_h = seed["t_psg"]
        p_h = seed["p_dembele"]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('match','opta','om_sh',%s),('team','opta','ot_sh',%s),('player','opta','op_sh',%s)", (m_id, t_h, p_h))
        # Seed initial PitchAPI shots (shot_no 1, 2, 3) + agg.shot_xg + cross-season orphan (season 2024!)
        self.db.execute("INSERT INTO core.seasons(id, label) VALUES (2024, '2024/2025') ON CONFLICT DO NOTHING")
        self.db.execute("SELECT core.ensure_season_partitions(2024)")
        self.db.execute(
            """INSERT INTO core.shots(season_id,match_id,team_id,shot_no,provider_shot_key,period,minute,player_id,x,y,outcome,situation,body_part,is_own_goal)
               VALUES (2025,%s,%s,1,'s_1','first_half',10,%s,95,34,'goal','regular_play','right_foot',false),
                      (2025,%s,%s,2,'s_2','first_half',20,%s,90,34,'saved','regular_play','right_foot',false),
                      (2025,%s,%s,3,'s_3','second_half',60,%s,85,34,'miss','regular_play','right_foot',false)""",
            (m_id, t_h, p_h, m_id, t_h, p_h, m_id, t_h, p_h),
        )
        model_id = self._seed_xg_model()
        xg.refresh(self.db, 2025)
        self.assertEqual(self.db.execute("SELECT count(*) FROM agg.shot_xg WHERE match_id = %s", (m_id,)).fetchone()[0], 3)
        # Seed an orphan agg.shot_xg row in season 2024 (valid core.matches in 2024, no matching core.shots shot_no=99!)
        cs_2024 = self.db.execute(
            "INSERT INTO core.competition_seasons(competition_id, season_id) VALUES (%s, 2024) ON CONFLICT (competition_id, season_id) DO UPDATE SET season_id=2024 RETURNING id",
            (seed["c_ligue1"],),
        ).fetchone()[0]
        m_2024 = self.db.execute(
            "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2024,'2024-10-01','finished',%s,%s,1,0,'opta') RETURNING id",
            (cs_2024, t_h, seed["t_om"]),
        ).fetchone()[0]
        self.db.execute(
            "INSERT INTO agg.shot_xg(season_id,match_id,shot_no,xg,model_id) VALUES (2024, %s, 99, 0.25, %s)",
            (m_2024, model_id),
        )
        rev0 = self.db.execute("SELECT revision FROM core.matches WHERE id = %s", (m_id,)).fetchone()[0]
        self.db.execute("DELETE FROM ops.dirty_scopes")

        with tempfile.TemporaryDirectory() as td:
            p_sh = Path(td) / "opta_shot_events.parquet"
            # Replace with only 1 shot (shot_no 1, different geometry -> shot_no 2 & 3 become stale!)
            _write_parquet(p_sh, {
                "match_id": ["om_sh"],
                "team_id": ["ot_sh"],
                "player_id": ["op_sh"],
                "event_id": ["5001"],
                "minute": [30],
                "second": [0],
                "x": [88.5],
                "y": [50.0],
                "xg": [0.78],
                "xgot": [0.80],
                "goalmouth_y": [50.0],
                "goalmouth_z": [10.0],
                "is_goal": [True],
                "type_id": [16],
                "body_part": ["RightFoot"],
                "situation": ["Penalty"],
                "is_own_goal": [False],
                "is_blocked": [False],
            })
            ingest.load_shot_events(self.db, p_sh, calc_conn=self.db)

        rev1 = self.db.execute("SELECT revision FROM core.matches WHERE id = %s", (m_id,)).fetchone()[0]
        self.assertEqual(rev1, rev0 + 1, "load_shot_events must bump core.matches.revision")
        m_ed = self.db.execute("SELECT competition_season_id FROM core.matches WHERE id = %s", (m_id,)).fetchone()[0]
        self.assertGreater(self.db.execute("SELECT count(*) FROM ops.dirty_scopes WHERE competition_season_id = %s", (m_ed,)).fetchone()[0], 0)
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM agg.shot_xg WHERE match_id = %s", (m_id,)).fetchone()[0],
            0,
            "load_shot_events must invalidate stale agg.shot_xg rows for replaced match",
        )
        # xg.refresh(2025) rescores the 1 valid shot (season-scoped) and xg.prune_orphan_shot_xg prunes the 2024 orphan!
        xg.refresh(self.db, 2025)
        self.assertEqual(self.db.execute("SELECT count(*) FROM agg.shot_xg WHERE match_id = %s", (m_id,)).fetchone()[0], 1)
        self.assertEqual(xg.prune_orphan_shot_xg(self.db), 1)
        self.assertEqual(self.db.execute("SELECT count(*) FROM agg.shot_xg WHERE season_id = 2024 AND match_id = %s AND shot_no = 99", (m_2024,)).fetchone()[0], 0)

    # ------------------------------------------------------------------
    # 3. PN-81 / OP-04: Lifecycle vs authority, AET post-ET, advanced_players, formation, unfreeze
    # ------------------------------------------------------------------
    def test_pn81_op04_lifecycle_vs_authority_and_family_completeness(self):
        self._reset_data()
        seed = self._seed_pitchapi_world()
        from vega.normalize import NormalizedFamily
        from vega.panna import ingest, reconcile
        from vega.store import Store

        cs_id = seed["cs_ligue1"]
        t_h, t_a = seed["t_psg"], seed["t_om"]
        p_h = seed["p_dembele"]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('competition','opta','Ligue_1',%s),('team','opta','ot_psg',%s),('team','opta','ot_om',%s),('player','opta','op_dem',%s)", (seed["c_ligue1"], t_h, t_a, p_h))

        # 3a. Dual-covered unplayed match: reconcile_matches MUST keep source='pitchapi' and NOT set prov('summary')='opta'
        m_unp = self.db.execute(
            "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,source) VALUES (%s,2025,'2025-12-10','not_started',%s,%s,'pitchapi') RETURNING id",
            (cs_id, t_h, t_a),
        ).fetchone()[0]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('match','pitchapi','m_pa_unp',%s)", (m_unp,))

        with self.db.transaction():
            reconcile.reconcile_matches(
                self.db,
                [{
                    "match_id": "om_unp",
                    "competition": "Ligue_1",
                    "season_id": 2025,
                    "season_raw": "2025/2026",
                    "match_date": date(2025, 12, 10),
                    "match_status": "Fixture",
                    "home_team_id": "ot_psg",
                    "away_team_id": "ot_om",
                    "home_team": "PSG",
                    "away_team": "Roma",
                    "home_score": None,
                    "away_score": None,
                    "home_score_ht": None,
                    "away_score_ht": None,
                    "attendance": None,
                }],
                {"Ligue_1": seed["c_ligue1"]},
                {"ot_psg": t_h, "ot_om": t_a},
                {2025},
            )
        self.assertEqual(self.db.execute("SELECT source::text FROM core.matches WHERE id = %s", (m_unp,)).fetchone()[0], "pitchapi")
        self.assertIsNone(self.db.execute("SELECT provider::text FROM ops.family_provenance WHERE match_id=%s AND family='summary'", (m_unp,)).fetchone())

        # 3b. Even if already stamped source='opta' + prov('summary')='opta', Store.save_matches allows forward lifecycle & schedule updates
        self.db.execute("UPDATE core.matches SET source = 'opta' WHERE id = %s", (m_unp,))
        self.db.execute("INSERT INTO ops.family_provenance(match_id,family,provider) VALUES (%s,'summary','opta') ON CONFLICT (match_id,family) DO UPDATE SET provider='opta'", (m_unp,))
        store = Store(self.db)
        comp_key = self.db.execute("SELECT provider_key FROM core.provider_ids WHERE entity_type='competition' AND provider='pitchapi' AND entity_id=%s", (seed["c_ligue1"],)).fetchone()[0]
        h_key = self.db.execute("SELECT provider_key FROM core.provider_ids WHERE entity_type='team' AND provider='pitchapi' AND entity_id=%s", (t_h,)).fetchone()[0]
        a_key = self.db.execute("SELECT provider_key FROM core.provider_ids WHERE entity_type='team' AND provider='pitchapi' AND entity_id=%s", (t_a,)).fetchone()[0]

        def _pa_batch(key, day, status, hs=None, as_=None, het=None, aet=None, hpen=None, apen=None):
            d = {
                "id": key,
                "match_date": day,
                "kickoff_at": datetime(day.year, day.month, day.day, 19, 0, tzinfo=timezone.utc),
                "status": status,
                "home_team_id": h_key,
                "away_team_id": a_key,
                "home_score": hs,
                "away_score": as_,
            }
            if het is not None:
                d["home_score_et"] = het
                d["away_score_et"] = aet
            if hpen is not None:
                d["home_penalty_score"] = hpen
                d["away_penalty_score"] = apen
            return NormalizedFamily(rows={"core.matches": [d]}, coverage="ok")

        # Reschedule while not_started, then advance not_started -> in_play -> finished!
        store.save_matches(_pa_batch("m_pa_unp", date(2025, 12, 11), "not_started"), cs_id)
        self.assertEqual(self.db.execute("SELECT match_date FROM core.matches WHERE id=%s", (m_unp,)).fetchone()[0], date(2025, 12, 11))
        store.save_matches(_pa_batch("m_pa_unp", date(2025, 12, 11), "in_play", 1, 0), cs_id)
        self.assertEqual(self.db.execute("SELECT status::text FROM core.matches WHERE id=%s", (m_unp,)).fetchone()[0], "in_play")
        store.save_matches(_pa_batch("m_pa_unp", date(2025, 12, 11), "finished", 1, 1), cs_id)
        self.assertEqual(self.db.execute("SELECT status::text, home_score, away_score FROM core.matches WHERE id=%s", (m_unp,)).fetchone(), ("finished", 1, 1))

        # Finished match MUST NOT rewind to in_play
        store.save_matches(_pa_batch("m_pa_unp", date(2025, 12, 11), "in_play", 0, 0), cs_id)
        self.assertEqual(self.db.execute("SELECT status::text, home_score, away_score FROM core.matches WHERE id=%s", (m_unp,)).fetchone(), ("finished", 1, 1))

        # Post-ET update on finished Opta match: fills home_score_et/away_score_et, advances home_score/away_score, preserves 90-min in home_score_90/away_score_90!
        store.save_matches(_pa_batch("m_pa_unp", date(2025, 12, 11), "finished", 2, 1, het=2, aet=1), cs_id)
        self.assertEqual(
            self.db.execute("SELECT home_score, away_score, home_score_90, away_score_90, home_score_et, away_score_et FROM core.matches WHERE id=%s", (m_unp,)).fetchone(),
            (2, 1, 1, 1, 2, 1),
        )

        # PN-56j non-regression: postponed match with later date rejects earlier-dated finished rewind!
        m_post = self.db.execute(
            "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,source) VALUES (%s,2025,'2025-12-20','postponed',%s,%s,'opta') RETURNING id",
            (cs_id, t_h, t_a),
        ).fetchone()[0]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('match','pitchapi','m_pa_post',%s)", (m_post,))
        store.save_matches(_pa_batch("m_pa_post", date(2025, 12, 15), "finished", 1, 0), cs_id)
        self.assertEqual(self.db.execute("SELECT status::text FROM core.matches WHERE id=%s", (m_post,)).fetchone()[0], "postponed")

        # 3c. load_player_stats: empty advanced_players MUST NOT be stamped 'ok', PitchAPI formation MUST NOT be clobbered!
        m_empty_adv = seed["m_psg_om"]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('match','opta','om_empty_adv',%s)", (m_empty_adv,))
        self.db.execute("INSERT INTO core.lineups(season_id,match_id,team_id,side,formation,confirmed) VALUES (2025,%s,%s,'home','4-3-3',true) ON CONFLICT (season_id,match_id,team_id) DO UPDATE SET formation='4-3-3'", (m_empty_adv, t_h))
        self.db.execute("INSERT INTO ops.family_provenance(match_id,family,provider) VALUES (%s,'lineups','pitchapi') ON CONFLICT (match_id,family) DO UPDATE SET provider='pitchapi'", (m_empty_adv,))
        with tempfile.TemporaryDirectory() as td:
            p_ps = Path(td) / "opta_player_stats.parquet"
            _write_parquet(p_ps, {
                "match_id": ["om_empty_adv"],
                "team_id": ["ot_psg"],
                "player_id": ["op_dem"],
                "player_name": ["Ousmane Dembélé"],
                "position": ["Forward"],
                "minsPlayed": [90],
                "goals": [1],
                "touches": [45],
                "team_formation": ["4-4-2"],
                "totalPass": [None],
            })
            ingest.load_player_stats(self.db, p_ps, {}, {"FRA"})
        self.assertEqual(self.db.execute("SELECT player_stats::text, advanced_players::text FROM core.match_coverage WHERE match_id=%s", (m_empty_adv,)).fetchone(), ("ok", "pending"))
        self.assertIsNone(self.db.execute("SELECT provider::text FROM ops.family_provenance WHERE match_id=%s AND family='advanced_players'", (m_empty_adv,)).fetchone())
        self.assertEqual(self.db.execute("SELECT formation FROM core.lineups WHERE season_id=2025 AND match_id=%s AND team_id=%s", (m_empty_adv, t_h)).fetchone()[0], "4-3-3")

        # 3d. unfreeze_unplayed_dual_matches: unfreezes stuck scored dual match, clears fingerprint, queues summary fetch_job
        m_stuck = self.db.execute(
            "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-12-01','not_started',%s,%s,2,1,'opta') RETURNING id",
            (cs_id, t_h, t_a),
        ).fetchone()[0]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('match','pitchapi','m_pa_stuck',%s),('match','opta','om_stuck',%s)", (m_stuck, m_stuck))
        self.db.execute("INSERT INTO ops.family_provenance(match_id,family,provider) VALUES (%s,'summary','opta')", (m_stuck,))
        self.db.execute("INSERT INTO ops.family_state(match_id,family,fingerprint,status) VALUES (%s,'summary',decode(repeat('ab', 32),'hex'),'ok')", (m_stuck,))
        unf = reconcile.unfreeze_unplayed_dual_matches(self.db)
        self.assertGreaterEqual(unf["unfrozen"], 1)
        self.assertEqual(self.db.execute("SELECT source::text FROM core.matches WHERE id=%s", (m_stuck,)).fetchone()[0], "pitchapi")
        self.assertIsNone(self.db.execute("SELECT provider::text FROM ops.family_provenance WHERE match_id=%s AND family='summary'", (m_stuck,)).fetchone())
        self.assertIsNone(self.db.execute("SELECT fingerprint FROM ops.family_state WHERE match_id=%s AND family='summary'", (m_stuck,)).fetchone()[0])

    # ------------------------------------------------------------------
    # 4. PN-82 / OP-05: load_xmetrics None vs 0.0 & PitchAPI team_match_stats preservation
    # ------------------------------------------------------------------
    def test_pn82_op05_load_xmetrics_null_and_pitchapi_preservation(self):
        self._reset_data()
        seed = self._seed_pitchapi_world()
        from vega.panna import ingest, reconcile

        cs_id = seed["cs_ligue1"]
        t_h, t_a = seed["t_psg"], seed["t_om"]
        p_h, p_a = seed["p_dembele"], seed["p_greenwood"]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('team','opta','ot_h',%s),('team','opta','ot_a',%s),('player','opta','op_h',%s),('player','opta','op_a',%s)", (t_h, t_a, p_h, p_a))

        # Match A: Opta-only (players have xg/npxg, xgot=None; away team all NULL!)
        m_opta = self.db.execute(
            "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-10-05','finished',%s,%s,1,0,'opta') RETURNING id",
            (cs_id, t_h, t_a),
        ).fetchone()[0]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('match','opta','om_opta',%s)", (m_opta,))
        self.db.execute("INSERT INTO ops.family_provenance(match_id,family,provider) VALUES (%s,'team_stats','opta')", (m_opta,))

        # Match B: Dual-covered PitchAPI match with calibrated team_match_stats
        m_dual = seed["m_psg_om"]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('match','opta','om_dual',%s)", (m_dual,))
        self.db.execute(
            """INSERT INTO core.team_match_stats(season_id,match_id,team_id,period,xg,npxg,xgot)
               VALUES (2025,%s,%s,'all',1.42,1.42,0.95)
               ON CONFLICT (season_id,match_id,team_id,period) DO UPDATE SET xg=1.42, npxg=1.42, xgot=0.95""",
            (m_dual, t_h),
        )

        with tempfile.TemporaryDirectory() as td:
            p_xm = Path(td) / "opta_xmetrics_bymatch.parquet"
            _write_parquet(p_xm, {
                "match_id": ["om_opta", "om_opta", "om_dual"],
                "team_id": ["ot_h", "ot_a", "ot_h"],
                "player_id": ["op_h", "op_a", "op_h"],
                "minutes": [90.0, 90.0, 90.0],
                "xg": [0.65, None, 0.80],
                "npxg": [0.65, None, 0.80],
                "xgot": [None, None, 0.0],
                "xa": [0.10, None, 0.20],
            })
            ingest.load_xmetrics(self.db, p_xm)

        # Opta-only: xg=0.65, npxg=0.65, xgot IS NULL (NEVER 0.0!), away team skipped!
        h_vals = self.db.execute("SELECT xg, npxg, xgot FROM core.team_match_stats WHERE season_id=2025 AND match_id=%s AND team_id=%s AND period='all'", (m_opta, t_h)).fetchone()
        self.assertAlmostEqual(h_vals[0], 0.65, places=3)
        self.assertAlmostEqual(h_vals[1], 0.65, places=3)
        self.assertIsNone(h_vals[2], "All-NULL player xgot MUST produce team_match_stats.xgot IS NULL, never 0.0")
        self.assertIsNone(self.db.execute("SELECT 1 FROM core.team_match_stats WHERE season_id=2025 AND match_id=%s AND team_id=%s", (m_opta, t_a)).fetchone())

        # Dual PitchAPI match: calibrated PitchAPI team_match_stats(1.42, 1.42, 0.95) MUST be preserved!
        d_vals = self.db.execute("SELECT xg, npxg, xgot FROM core.team_match_stats WHERE season_id=2025 AND match_id=%s AND team_id=%s AND period='all'", (m_dual, t_h)).fetchone()
        self.assertAlmostEqual(d_vals[0], 1.42, places=2)
        self.assertAlmostEqual(d_vals[1], 1.42, places=2)
        self.assertAlmostEqual(d_vals[2], 0.95, places=2)

        # Surgical repair_zeroed_team_xmetrics: fixes legacy tms.xgot=0.0 when SUM(shots.xgot)=1.15!
        self.db.execute("UPDATE core.team_match_stats SET xgot = 0.0 WHERE season_id=2025 AND match_id=%s AND team_id=%s AND period='all'", (m_opta, t_h))
        self.db.execute(
            "INSERT INTO core.shots(season_id,match_id,team_id,shot_no,minute,player_id,xg,xgot,outcome) VALUES (2025,%s,%s,1,22,%s,0.65,1.15,'goal')",
            (m_opta, t_h, p_h),
        )
        rep = reconcile.repair_zeroed_team_xmetrics(self.db)
        self.assertEqual(rep["rows_repaired"], 1)
        fixed_xgot = self.db.execute("SELECT xgot FROM core.team_match_stats WHERE season_id=2025 AND match_id=%s AND team_id=%s AND period='all'", (m_opta, t_h)).fetchone()[0]
        self.assertAlmostEqual(fixed_xgot, 1.15, places=2)

    # ------------------------------------------------------------------
    # 5. PN-83 / P1-11 + F06/F07/F17: Download verify, rollback fingerprint, _copy_upsert, resumable 1D_DOB_kv, drain retry
    # ------------------------------------------------------------------
    def test_pn83_p111_download_verify_rollback_fingerprint_resumable_dob_and_drain(self):
        self._reset_data()
        seed = self._seed_pitchapi_world()
        from vega.normalize import NormalizedFamily
        from vega.panna import ingest, ownership, reconcile, sync as panna_sync
        from vega.store import Store

        # 5a. F06: Corrupted size / sha256 raises PannaIntegrityError & unlinks .part; valid returns 4-tuple
        payload = b"PAR1valid-parquet-bytes-1234567890"
        good_sha = hashlib.sha256(payload).hexdigest()
        with tempfile.TemporaryDirectory() as td:
            sc = Path(td)
            bad_size_asset = {"release_tag": "opta-latest", "name": "test.parquet", "url": "https://example.test/test.parquet", "size": len(payload) + 10, "sha256": good_sha}
            with patch("urllib.request.urlopen", return_value=_FakeHTTPResponse(payload)):
                with self.assertRaises(panna_sync.PannaIntegrityError):
                    panna_sync._materialize_ephemeral(bad_size_asset, sc)
            self.assertEqual(list(sc.iterdir()), [], ".part file must be unlinked on size mismatch")

            bad_sha_asset = {"release_tag": "opta-latest", "name": "test.parquet", "url": "https://example.test/test.parquet", "size": len(payload), "sha256": "0" * 64}
            with patch("urllib.request.urlopen", return_value=_FakeHTTPResponse(payload)):
                with self.assertRaises(panna_sync.PannaIntegrityError):
                    panna_sync._materialize_ephemeral(bad_sha_asset, sc)
            self.assertEqual(list(sc.iterdir()), [], ".part file must be unlinked on sha256 mismatch")

            good_asset = {"release_tag": "opta-latest", "name": "test.parquet", "url": "https://example.test/test.parquet", "size": len(payload), "sha256": good_sha}
            with patch("urllib.request.urlopen", return_value=_FakeHTTPResponse(payload)):
                out = panna_sync._materialize_ephemeral(good_asset, sc)
            self.assertEqual(len(out), 4)
            self.assertEqual(out[1], True)
            self.assertEqual(out[2], good_sha)
            self.assertEqual(out[3], len(payload))
            self.assertTrue(out[0].is_file())

        # 5b. PitchAPI rollback fingerprint trap
        m_rb = seed["m_psg_om"]
        h_key = self.db.execute("SELECT provider_key FROM core.provider_ids WHERE entity_type='team' AND provider='pitchapi' AND entity_id=%s", (seed["t_psg"],)).fetchone()[0]
        p_key = self.db.execute("SELECT provider_key FROM core.provider_ids WHERE entity_type='player' AND provider='pitchapi' AND entity_id=%s", (seed["p_dembele"],)).fetchone()[0]
        store = Store(self.db)
        pa_batch = NormalizedFamily(
            rows={"core.match_events": [{"seq": 1, "team_id": h_key, "event_type": "goal", "minute": 15, "period": "first_half", "player_id": p_key, "is_own_goal": False, "is_penalty": False}]},
            coverage="ok",
        )
        self.assertTrue(store.save_family(m_rb, "events", pa_batch))
        self.assertFalse(store.save_family(m_rb, "events", pa_batch), "identical pitchapi replay must stay no-op")
        orig_fp = self.db.execute("SELECT fingerprint FROM ops.family_state WHERE match_id=%s AND family='events'", (m_rb,)).fetchone()[0]
        self.assertIsNotNone(orig_fp)

        # Opta takeover sets prov='opta' AND clears ops.family_state.fingerprint!
        with self.db.transaction():
            ingest._mark_family_opta(self.db, {(m_rb, 2025)}, ("events",))
        self.assertIsNone(self.db.execute("SELECT fingerprint FROM ops.family_state WHERE match_id=%s AND family='events'", (m_rb,)).fetchone()[0])
        self.db.execute("UPDATE core.match_events SET minute = 99 WHERE season_id=2025 AND match_id=%s", (m_rb,))
        # While prov='opta', PN-52 guard blocks PitchAPI overwrite; once Opta prov is rolled back (deleted),
        # NULL fingerprint cleared by _mark_family_opta ensures PitchAPI rewrites Opta rows cleanly!
        self.assertFalse(store.save_family(m_rb, "events", pa_batch), "PN-52 guard keeps Opta-owned family protected")
        self.db.execute("DELETE FROM ops.family_provenance WHERE match_id=%s AND family='events'", (m_rb,))
        self.assertTrue(store.save_family(m_rb, "events", pa_batch), "PitchAPI rollback MUST rewrite Opta rows because _mark_family_opta cleared fingerprint")
        self.assertEqual(self.db.execute("SELECT minute FROM core.match_events WHERE season_id=2025 AND match_id=%s", (m_rb,)).fetchone()[0], 15)
        self.assertEqual(self.db.execute("SELECT provider::text FROM ops.family_provenance WHERE match_id=%s AND family='events'", (m_rb,)).fetchone()[0], "pitchapi")
        # Repeated 'unavailable' call on an unpopulated family must NOT thrash changed=True
        unavail = NormalizedFamily(rows={}, coverage="unavailable")
        self.assertTrue(store.save_family(m_rb, "momentum", unavail))
        self.assertFalse(store.save_family(m_rb, "momentum", unavail))

        # 5c. F17: _copy_upsert deterministically keeps LAST input row on duplicate PK
        with self.db.transaction():
            ingest._copy_upsert(
                self.db, "match_momentum",
                ["season_id", "match_id", "minute", "value"],
                [(2025, m_rb, 10, 11), (2025, m_rb, 10, 22), (2025, m_rb, 10, 77)],
                ["season_id", "match_id", "minute"],
            )
        self.assertEqual(self.db.execute("SELECT value FROM core.match_momentum WHERE season_id=2025 AND match_id=%s AND minute=10", (m_rb,)).fetchone()[0], 77)

        # 5d. Crash-resumable 1D_DOB_kv: Pass 5 reloads purged_witness_dobs from _ownership_agg_pending!
        p_1d = self.db.execute("INSERT INTO core.players(name, birth_date) VALUES ('Dejan Djokic', '1999-05-05') RETURNING id").fetchone()[0]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('player','opta','op_1d',%s),('player','transfermarkt','900101',%s)", (p_1d, p_1d))
        self.db.execute("INSERT INTO core.provider_players(provider,provider_key,name,birth_date,read_on) VALUES ('transfermarkt','900101','Dejan Djokic','2000-09-26',CURRENT_DATE)")
        # Seed pending journal row simulating crash AFTER Pass 2 committed and BEFORE Pass 5 ran
        with self.db.transaction():
            ownership._record_agg_pending_tx(
                self.db, "p2:crash_sim",
                pids={p_1d},
                purged_witness_dobs={p_1d: {date(1999, 5, 5)}},
            )
        with tempfile.TemporaryDirectory() as td:
            p_pl = Path(td) / "opta_players.parquet"
            p_lu = Path(td) / "opta_lineups.parquet"
            _write_parquet(p_pl, {
                "player_id": ["op_1d"], "player_name": ["D. Djokic"],
                "first_name": ["Dejan"], "last_name": ["Djokic"],
                "dob": [None], "nationality": ["SUI"], "height": [180],
            })
            _write_parquet(p_lu, self._empty_lu())
            res = ownership.repair_player_ownership(
                self.db, opta_players_path=p_pl, opta_lineups_path=p_lu, calc_conn=self.db, dry_run=False,
            )
        self.assertEqual(res["dobs_repaired"], 1, f"Resumable 1D_DOB_kv must restore DOB from pending journal: {res}")
        self.assertEqual(self.db.execute("SELECT birth_date FROM core.players WHERE id=%s", (p_1d,)).fetchone()[0], date(2000, 9, 26))

        # 5e. _drain_fixture_agg_pending survives DeadlockDetected retry on agg_target
        m_dup = self.db.execute(
            "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-10-12','finished',%s,%s,1,0,'opta') RETURNING id",
            (seed["cs_ligue1"], seed["t_psg"], seed["t_om"]),
        ).fetchone()[0]
        m_keep = seed["m_psg_om"]
        model_id = self._seed_xg_model()
        self.db.execute("INSERT INTO agg.shot_xg(season_id,match_id,shot_no,xg,model_id) VALUES (2025,%s,1,0.2,%s)", (m_dup, model_id))
        with self.db.transaction():
            reconcile._record_fixture_agg_pending_tx(self.db, "deadlock_sim", pairs=[(m_dup, m_keep, 2025)], canon_recent=[], eds=[seed["cs_ligue1"]])

        fail_once = [True]
        real_exec = self.db.execute

        class _FlakyAggConn:
            def __getattr__(self, name):
                return getattr(self._inner, name)

            def __init__(self, inner):
                self._inner = inner

            def execute(self, query, params=None):
                qstr = str(query)
                if fail_once[0] and "DELETE FROM" in qstr and "shot_xg" in qstr:
                    fail_once[0] = False
                    raise psycopg.errors.DeadlockDetected("simulated 40P01 in _drain_fixture_agg_pending")
                return real_exec(query, params) if params is not None else real_exec(query)

            def transaction(self):
                return self._inner.transaction()

        drain_summary = {"agg_rows_deleted": 0, "status": "ok"}
        drained = reconcile._drain_fixture_agg_pending(self.db, _FlakyAggConn(self.db), drain_summary)
        self.assertEqual(drained, 1)
        self.assertFalse(fail_once[0], "DeadlockDetected retry path must have been exercised")
        self.assertEqual(self.db.execute("SELECT count(*) FROM agg.shot_xg WHERE match_id=%s", (m_dup,)).fetchone()[0], 0)

    # ------------------------------------------------------------------
    # 6. PN-73 & PN-74 (Residuals #1 & #2): 9 Mig-188 team tables + entity_names + Mode C TM history + pfo
    # ------------------------------------------------------------------
    def test_pn73_pn74_residual1_and_residual2_team_mig188_pfo_entity_names(self):
        self._reset_data()
        seed = self._seed_pitchapi_world()
        from vega.panna import ownership, reconcile
        from vega.sources import identity

        cs_id = seed["cs_ligue1"]
        t_keep = seed["t_psg"]
        t_other = seed["t_om"]
        p1 = seed["p_dembele"]
        t_dup1 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Aris Dup 1', 'GRE') RETURNING id").fetchone()[0]
        t_dup2 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Aris Pre-Merged', 'GRE') RETURNING id").fetchone()[0]

        m1 = self.db.execute(
            "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-10-10','finished',%s,%s,1,0,'opta') RETURNING id",
            (cs_id, t_dup1, t_other),
        ).fetchone()[0]
        m2 = self.db.execute(
            "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-10-17','finished',%s,%s,2,0,'opta') RETURNING id",
            (cs_id, t_keep, t_other),
        ).fetchone()[0]

        # Seed ALL 9 Migration-188 tables with t_dup1 on m1
        self.db.execute("INSERT INTO core.match_actions(season_id,match_id,ordinal,team_id,player_id,type_code) VALUES (2025,%s,1,%s,%s,1)", (m1, t_dup1, p1))
        self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id) VALUES (2025,%s,%s,%s)", (m1, t_dup1, p1))
        self.db.execute("INSERT INTO core.opta_player_match_extra(season_id,match_id,team_id,player_id) VALUES (2025,%s,%s,%s)", (m1, t_dup1, p1))
        self.db.execute("INSERT INTO core.opta_player_xmetrics(season_id,match_id,team_id,player_id) VALUES (2025,%s,%s,%s)", (m1, t_dup1, p1))
        self.db.execute("INSERT INTO core.opta_shot_aggregates(season_id,match_id,team_id,player_id) VALUES (2025,%s,%s,%s)", (m1, t_dup1, p1))
        self.db.execute("INSERT INTO core.fbref_player_match_stats(season_id,match_id,team_id,player_id,fbref_match_key) VALUES (2025,%s,%s,%s,'fb_m1')", (m1, t_dup1, p1))
        self.db.execute("INSERT INTO core.fbref_shots(season_id,match_id,team_id,shot_no,player_id,fbref_match_key) VALUES (2025,%s,%s,1,%s,'fb_m1')", (m1, t_dup1, p1))
        self.db.execute("INSERT INTO core.understat_player_match_stats(season_id,match_id,team_id,player_id,understat_match_key) VALUES (2025,%s,%s,%s,'us_m1')", (m1, t_dup1, p1))
        self.db.execute("INSERT INTO core.understat_shots(season_id,match_id,team_id,shot_no,player_id) VALUES (2025,%s,%s,1,%s)", (m1, t_dup1, p1))
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('team','opta','ot_reep_lose',%s)", (t_dup1,))
        self.db.execute(
            """INSERT INTO ops.reep_links(
                 entity_type, target_provider, target_key, entity_id, reep_id, release_stamp,
                 release_sha256, direction, anchor_tier, anchor_provider, anchor_key, status
               ) VALUES ('team', 'opta', 'ot_reep_lose', %s, 'rt_lose_01', '2026-11-23.1',
                         repeat('a', 64), 'forward', 'tier0a', 'transfermarkt', '888777', 'active')""",
            (t_dup1,),
        )

        cols = identity.team_columns(self.db, [t_dup1])
        col_tables = {t for t, _c in cols}
        for tbl in ("match_actions", "opta_lineup_details", "opta_player_match_extra", "opta_player_xmetrics",
                    "opta_shot_aggregates", "fbref_player_match_stats", "fbref_shots", "understat_player_match_stats", "understat_shots"):
            self.assertIn(f"core.{tbl}", col_tables, f"identity.team_columns must discover core.{tbl}")
        with self.db.transaction():
            identity.merge_teams(self.db, [(t_dup1, t_keep, "opta", "Aris Dup 1")], cols)
        self.assertEqual(
            self.db.execute("SELECT entity_id, status FROM ops.reep_links WHERE entity_type='team' AND target_key='ot_reep_lose'").fetchone(),
            (t_keep, "active"),
            "F07: identity.merge_teams must rebind active ops.reep_links to survivor",
        )
        for tbl in ("match_actions", "opta_lineup_details", "opta_player_match_extra", "opta_player_xmetrics",
                    "opta_shot_aggregates", "fbref_player_match_stats", "fbref_shots", "understat_player_match_stats", "understat_shots"):
            self.assertEqual(self.db.execute(f"SELECT count(*) FROM core.{tbl} WHERE team_id = %s", (t_dup1,)).fetchone()[0], 0, tbl)
            self.assertEqual(self.db.execute(f"SELECT count(*) FROM core.{tbl} WHERE season_id=2025 AND match_id=%s AND team_id=%s", (m1, t_keep)).fetchone()[0], 1, tbl)

        # 6b. Pre-existing merged team (4066->5029 shape: core.matches already holds t_keep, Mig-188 holds t_dup2!)
        self.db.execute("UPDATE core.teams SET merged_into = %s WHERE id = %s", (t_keep, t_dup2))
        self.db.execute("INSERT INTO core.match_actions(season_id,match_id,ordinal,team_id,player_id,type_code) VALUES (2025,%s,1,%s,%s,1)", (m2, t_dup2, p1))
        self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id) VALUES (2025,%s,%s,%s)", (m2, t_dup2, p1))
        self.db.execute("INSERT INTO core.opta_player_match_extra(season_id,match_id,team_id,player_id) VALUES (2025,%s,%s,%s)", (m2, t_dup2, p1))
        sw = reconcile._sweep_merged_team_mig188_refs(self.db)
        self.assertGreaterEqual(sw["rows_repointed"], 3)
        self.assertEqual(self.db.execute("SELECT count(*) FROM core.match_actions WHERE season_id=2025 AND match_id=%s AND team_id=%s", (m2, t_dup2)).fetchone()[0], 0)
        self.assertEqual(self.db.execute("SELECT count(*) FROM core.match_actions WHERE season_id=2025 AND match_id=%s AND team_id=%s", (m2, t_keep)).fetchone()[0], 1)

        # 6c. PN-74 + F07: _merge_player_full deletes loser core.entity_names + rebinds ops.reep_links + _sweep_residual_unindexed_refs cleans pre-existing merged entity_names
        p_surv = self.db.execute("INSERT INTO core.players(name) VALUES ('Surv Player') RETURNING id").fetchone()[0]
        p_lose = self.db.execute("INSERT INTO core.players(name) VALUES ('Lose Player') RETURNING id").fetchone()[0]
        self.db.execute("INSERT INTO core.entity_names(entity_type,entity_id,name,normalized,kind,source) VALUES ('player',%s,'Lose Player','lose player','official','pitchapi')", (p_lose,))
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('player','opta','op_reep_lose',%s)", (p_lose,))
        self.db.execute(
            """INSERT INTO ops.reep_links(
                 entity_type, target_provider, target_key, entity_id, reep_id, release_stamp,
                 release_sha256, direction, anchor_tier, anchor_provider, anchor_key, status
               ) VALUES ('player', 'opta', 'op_reep_lose', %s, 'rp_lose_01', '2026-11-23.1',
                         repeat('a', 64), 'forward', 'tier0a', 'transfermarkt', '999888', 'active')""",
            (p_lose,),
        )
        with self.db.transaction():
            ownership._merge_player_full(self.db, p_lose, p_surv, [])
        self.assertEqual(self.db.execute("SELECT count(*) FROM core.entity_names WHERE entity_type='player' AND entity_id=%s", (p_lose,)).fetchone()[0], 0)
        self.assertEqual(self.db.execute("SELECT count(*) FROM core.entity_names WHERE entity_type='player' AND entity_id=%s", (p_surv,)).fetchone()[0], 1)
        self.assertEqual(
            self.db.execute("SELECT entity_id, status FROM ops.reep_links WHERE entity_type='player' AND target_key='op_reep_lose'").fetchone(),
            (p_surv, "active"),
            "F07: _merge_player_full must rebind active ops.reep_links to survivor",
        )
        # Verify CLI --mode repair-phase3-cleanup --dry-run and --mode repair-shot-coords --dry-run execute cleanly
        from vega.panna import __main__ as panna_cli
        self.assertEqual(panna_cli.main(["--database-url", DSN, "--mode", "repair-phase3-cleanup", "--dry-run"]), 0)
        with tempfile.TemporaryDirectory() as td_cli:
            p_empty_sh = Path(td_cli) / "opta_shot_events.parquet"
            _write_parquet(p_empty_sh, {"match_id": pa.array([], type=pa.string()), "event_id": pa.array([], type=pa.string()), "x": pa.array([], type=pa.float64()), "y": pa.array([], type=pa.float64()), "xg": pa.array([], type=pa.float64()), "goalmouth_y": pa.array([], type=pa.float64()), "goalmouth_z": pa.array([], type=pa.float64())})
            self.assertEqual(panna_cli.main(["--database-url", DSN, "--mode", "repair-shot-coords", "--opta-shot-events", str(p_empty_sh), "--dry-run"]), 0)

        # Pre-existing stranded entity_names on merged player with 0 match-fact residuals
        p_old_lose = self.db.execute("INSERT INTO core.players(name, merged_into) VALUES ('Old Merged', %s) RETURNING id", (p_surv,)).fetchone()[0]
        self.db.execute("INSERT INTO core.entity_names(entity_type,entity_id,name,normalized,kind,source) VALUES ('player',%s,'Old Merged','old merged','official','opta')", (p_old_lose,))
        ownership._sweep_residual_unindexed_refs(self.db, [])
        self.assertEqual(self.db.execute("SELECT count(*) FROM core.entity_names WHERE entity_type='player' AND entity_id=%s", (p_old_lose,)).fetchone()[0], 0)

        # 6d. PN-74: repair_stranded_merged_pfo (99545 -> 13713 Gonzalo García shape!)
        p_13713 = self.db.execute("INSERT INTO core.players(name, birth_date) VALUES ('Gonzalo García', '2004-03-24') RETURNING id").fetchone()[0]
        p_99545 = self.db.execute("INSERT INTO core.players(name, birth_date, merged_into) VALUES ('Gonzalo García', '2004-03-24', %s) RETURNING id", (p_13713,)).fetchone()[0]
        p_212916 = self.db.execute("INSERT INTO core.players(name, birth_date) VALUES ('Gonzalo García', '1983-10-13') RETURNING id").fetchone()[0]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('player','transfermarkt','935230',%s),('player','transfermarkt','33108',%s)", (p_13713, p_212916))
        self.db.execute(
            """INSERT INTO core.player_fact_observations(source,source_player_id,player_id,source_url,observed_on,birth_date,club_name)
               VALUES ('transfermarkt_snapshot','33108',%s,'https://tm/33108','2026-11-01','1983-10-13','Heracles Almelo'),
                      ('transfermarkt_snapshot','935230',%s,'https://tm/935230','2026-11-01','2004-03-24','Real Madrid')""",
            (p_13713, p_99545),
        )
        self.db.execute(
            """INSERT INTO ops.identity_review(entity_type,provider,provider_key,provider_name,candidate_entity_ids,reason,status)
               VALUES ('player','transfermarkt','pfo_conflict:99545','Gonzalo García',%s,'CONFLICTING_HISTORY_VALUE','pending')""",
            (sorted([p_13713, p_99545]),),
        )
        pfo_rep = ownership.repair_stranded_merged_pfo(self.db)
        self.assertEqual(pfo_rep["repaired"], 1)
        self.assertEqual(
            self.db.execute("SELECT source_player_id, club_name FROM core.player_fact_observations WHERE player_id=%s", (p_13713,)).fetchone(),
            ("935230", "Real Madrid"),
        )
        self.assertEqual(
            self.db.execute("SELECT source_player_id, club_name FROM core.player_fact_observations WHERE player_id=%s", (p_212916,)).fetchone(),
            ("33108", "Heracles Almelo"),
        )
        self.assertEqual(self.db.execute("SELECT count(*) FROM core.player_fact_observations WHERE player_id=%s", (p_99545,)).fetchone()[0], 0)
        self.assertEqual(self.db.execute("SELECT status FROM ops.identity_review WHERE provider_key='pfo_conflict:99545'").fetchone()[0], "linked")

    # ------------------------------------------------------------------
    # 7. PN-75 (Residual #3): Reep 0-fact stub merge + kh_mins=0 guard + raw-attested phantom PMS purge
    # ------------------------------------------------------------------
    def test_pn75_residual3_reep_zero_fact_stub_and_raw_attested_phantom_pms(self):
        self._reset_data()
        seed = self._seed_pitchapi_world()
        from vega.panna import ownership

        cs_id = seed["cs_ligue1"]
        t_h, t_a = seed["t_psg"], seed["t_om"]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('team','opta','ot_egy',%s),('team','opta','ot_opp',%s)", (t_h, t_a))

        # 7a. 0-fact stub merge (Salah Mohsen 213035 -> 26322) + negative rejection gates (non-0-fact, DOB mismatch, country mismatch)
        p_sm_opta = self.db.execute("INSERT INTO core.players(name, country_code) VALUES ('Salah Mohsen Mohamed Shalabi', 'EGY') RETURNING id").fetchone()[0]
        p_sm_stub = self.db.execute("INSERT INTO core.players(name, country_code) VALUES ('Salah Mohsen', 'EGY') RETURNING id").fetchone()[0]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('player','opta','op_sm',%s),('player','pitchapi','p_09AYV9',%s),('player','transfermarkt','470009',%s)", (p_sm_opta, p_sm_stub, p_sm_stub))
        self.db.execute("INSERT INTO core.provider_players(provider,provider_key,name,birth_date,read_on) VALUES ('transfermarkt','470009','Salah Mohsen','1998-09-01',CURRENT_DATE)")

        # Negative 1: non-0-fact target (has a lineup row -> MUST reject!)
        p_nf_opta = self.db.execute("INSERT INTO core.players(name, country_code) VALUES ('NonZero Opta', 'FRA') RETURNING id").fetchone()[0]
        p_nf_stub = self.db.execute("INSERT INTO core.players(name, country_code) VALUES ('NonZero Opta', 'FRA') RETURNING id").fetchone()[0]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('player','opta','op_nf',%s),('player','pitchapi','p_nf0001',%s),('player','transfermarkt','tm_nf',%s)", (p_nf_opta, p_nf_stub, p_nf_stub))
        self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,true,7)", (seed["m_psg_om"], t_h, p_nf_stub))

        # Negative 2: country contradiction (FRA vs GER -> MUST reject!)
        p_cc_opta = self.db.execute("INSERT INTO core.players(name, country_code) VALUES ('Paul Weber', 'FRA') RETURNING id").fetchone()[0]
        p_cc_stub = self.db.execute("INSERT INTO core.players(name, country_code) VALUES ('Paul Weber', 'GER') RETURNING id").fetchone()[0]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('player','opta','op_cc',%s),('player','pitchapi','p_cc0001',%s),('player','transfermarkt','tm_cc',%s)", (p_cc_opta, p_cc_stub, p_cc_stub))

        reep_idx = _make_real_reep_index({
            ("player", "opta", "op_sm", "transfermarkt"): "470009",
            ("player", "opta", "op_nf", "transfermarkt"): "tm_nf",
            ("player", "opta", "op_cc", "transfermarkt"): "tm_cc",
        })
        mres = ownership.merge_reep_zero_fact_stubs(self.db, reep_index=reep_idx, calc_conn=self.db)
        self.assertEqual(mres["merged"], 1, f"Only Salah Mohsen 0-fact stub must merge: {mres}")
        self.assertEqual(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_sm_opta,)).fetchone()[0], p_sm_stub)
        self.assertEqual(self.db.execute("SELECT birth_date FROM core.players WHERE id=%s", (p_sm_stub,)).fetchone()[0], date(1998, 9, 1))
        self.assertTrue(self.db.execute("SELECT EXISTS (SELECT 1 FROM core.player_native_aliases WHERE player_id=%s)", (p_sm_opta,)).fetchone()[0])
        self.assertIsNone(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_nf_opta,)).fetchone()[0])
        self.assertIsNone(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_cc_opta,)).fetchone()[0])

        # 7b. Preventive _move_match_scoped_player_facts: kh_mins=0 leaves pms/extra/advanced/xmetrics on victim!
        m_j = self.db.execute(
            "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-11-01','finished',%s,%s,2,0,'opta') RETURNING id",
            (cs_id, t_h, t_a),
        ).fetchone()[0]
        self.db.execute("INSERT INTO ops.family_provenance(match_id,family,provider) VALUES (%s,'lineups','opta'),(%s,'player_stats','opta'),(%s,'advanced_players','opta')", (m_j, m_j, m_j))
        p_vic = self.db.execute("INSERT INTO core.players(name) VALUES ('Mohamed Salah') RETURNING id").fetchone()[0]
        p_hij = self.db.execute("INSERT INTO core.players(name) VALUES ('Salah Mohsen New') RETURNING id").fetchone()[0]
        self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,false,9)", (m_j, t_h, p_vic))
        self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,0)", (m_j, t_h, p_vic))
        self.db.execute("INSERT INTO core.player_match_stats(season_id,match_id,team_id,player_id,minutes_played,goals) VALUES (2025,%s,%s,%s,90,1)", (m_j, t_h, p_vic))
        self.db.execute("INSERT INTO core.opta_player_match_extra(season_id,match_id,team_id,player_id) VALUES (2025,%s,%s,%s)", (m_j, t_h, p_vic))
        self.db.execute("INSERT INTO core.player_match_advanced(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,90)", (m_j, t_h, p_vic))
        self.db.execute("INSERT INTO core.opta_player_xmetrics(season_id,match_id,team_id,player_id,xg) VALUES (2025,%s,%s,%s,0.9)", (m_j, t_h, p_vic))

        with self.db.transaction():
            moved_pms, _moved_any = ownership._move_match_scoped_player_facts(
                self.db, p_vic, p_hij, [], [(2025, m_j)],
                opta_key="op_kh", joint_kh_shirts={m_j: (9, 10)},
                joint_kh_mins={m_j: 0}, joint_kv_mins={m_j: 90},
            )
        self.assertEqual(moved_pms, [], "Unused bench sub (kh_mins=0) MUST NOT migrate pms/grades!")
        # Lineup moved to p_hij, stats stayed on p_vic!
        self.assertEqual(self.db.execute("SELECT player_id FROM core.lineup_players WHERE season_id=2025 AND match_id=%s", (m_j,)).fetchone()[0], p_hij)
        self.assertEqual(self.db.execute("SELECT player_id FROM core.player_match_stats WHERE season_id=2025 AND match_id=%s", (m_j,)).fetchone()[0], p_vic)
        self.assertEqual(self.db.execute("SELECT player_id FROM core.opta_player_match_extra WHERE season_id=2025 AND match_id=%s", (m_j,)).fetchone()[0], p_vic)
        self.assertEqual(self.db.execute("SELECT player_id FROM core.player_match_advanced WHERE season_id=2025 AND match_id=%s", (m_j,)).fetchone()[0], p_vic)

        # 7c. purge_phantom_pms: deletes unattested phantom (Row 1), preserves real played match (Row 2) & actions-bearing row (Row 3)!
        m_ph1 = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,source) VALUES (%s,2025,'2025-11-05','finished',%s,%s,'opta') RETURNING id", (cs_id, t_h, t_a)).fetchone()[0]
        m_real = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,source) VALUES (%s,2025,'2025-11-08','finished',%s,%s,'opta') RETURNING id", (cs_id, t_h, t_a)).fetchone()[0]
        m_act = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,source) VALUES (%s,2025,'2025-11-11','finished',%s,%s,'opta') RETURNING id", (cs_id, t_h, t_a)).fetchone()[0]
        p_kwon = self.db.execute("INSERT INTO core.players(name) VALUES ('Kwon Kyung-Won') RETURNING id").fetchone()[0]
        self.db.execute(
            "INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('match','opta','om_ph1',%s),('match','opta','om_real',%s),('match','opta','om_act',%s),('player','opta','op_hij',%s),('player','opta','op_kwon',%s)",
            (m_ph1, m_real, m_act, p_hij, p_kwon),
        )
        for mid, pid in ((m_ph1, p_hij), (m_real, p_kwon), (m_act, p_hij)):
            self.db.execute("INSERT INTO ops.family_provenance(match_id,family,provider) VALUES (%s,'player_stats','opta')", (mid,))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,0)", (mid, t_h, pid))
            self.db.execute("INSERT INTO core.player_match_stats(season_id,match_id,team_id,player_id,minutes_played,goals) VALUES (2025,%s,%s,%s,32,1)", (mid, t_h, pid))
            self.db.execute("INSERT INTO core.opta_player_match_extra(season_id,match_id,team_id,player_id) VALUES (2025,%s,%s,%s)", (mid, t_h, pid))
            self.db.execute("INSERT INTO core.player_match_advanced(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,32)", (mid, t_h, pid))
        self.db.execute("INSERT INTO core.match_actions(season_id,match_id,ordinal,team_id,player_id,type_code) VALUES (2025,%s,1,%s,%s,1)", (m_act, t_h, p_hij))

        with tempfile.TemporaryDirectory() as td:
            p_ps = Path(td) / "opta_player_stats.parquet"
            _write_parquet(p_ps, {
                "match_id": ["om_ph1", "om_real", "om_act"],
                "player_id": ["op_other_player", "op_kwon", "op_other_player"],
                "minsPlayed": [90, 32, 90],
            })
            pres = ownership.purge_phantom_pms(self.db, p_ps, calc_conn=self.db)
        self.assertEqual(pres["purged"], 1, f"Only unattested action-free phantom must be purged: {pres}")
        self.assertEqual(pres["preserved_real_played"], 1)
        self.assertEqual(pres["deferred_has_actions"], 1)
        self.assertEqual(self.db.execute("SELECT count(*) FROM core.player_match_stats WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_ph1, p_hij)).fetchone()[0], 0)
        self.assertEqual(self.db.execute("SELECT count(*) FROM core.player_match_stats WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_real, p_kwon)).fetchone()[0], 1)
        self.assertEqual(self.db.execute("SELECT minutes_played FROM core.opta_lineup_details WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_real, p_kwon)).fetchone()[0], 32)
        self.assertEqual(self.db.execute("SELECT count(*) FROM core.player_match_stats WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_act, p_hij)).fetchone()[0], 1)
        self.assertGreater(self.db.execute("SELECT count(*) FROM ops.identity_review WHERE reason = 'PHANTOM_PMS_HAS_ACTIONS'").fetchone()[0], 0)

    # ------------------------------------------------------------------
    # 8. PN-76 (Residual #4): Pass 2 subs + ckh override + Pass 1 bio_disp/prefix/Mode C + Pass 3 + >11 starters
    # ------------------------------------------------------------------
    def test_pn76_residual4_pass2_subs_ckh_override_pass1_biodisp_pass3_and_lineup_starters(self):
        self._reset_data()
        seed = self._seed_pitchapi_world()
        from vega.panna import ingest, ownership, reconcile

        cs_id = seed["cs_ligue1"]
        t_h, t_a = seed["t_psg"], seed["t_om"]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('team','opta','ot_h',%s),('team','opta','ot_a',%s)", (t_h, t_a))

        # 8a. Helper checks: non-abbreviated bio_disp included (Al Musrati / Beni Mukendi / Paulinho), abbreviated M. Sangaré STILL blocked!
        bio_map = {
            "k_musrati": {"full_name": "Almoatasembellah Ali Mohamed Al Musrati", "player_name": "Al Musrati", "dob": date(1996, 4, 6)},
            "k_beni": {"full_name": "Benedito Mambuene Mukendi", "player_name": "Beni Mukendi", "dob": date(2002, 5, 21)},
            "k_sangare": {"full_name": "Mustapha Sangaré", "player_name": "M. Sangaré", "dob": date(1998, 12, 24)},
            "k_timossi": {"full_name": "Alexander Timossi Andersson", "player_name": "A. Timossi", "dob": date(2001, 1, 19)},
            "k_yegoian": {"full_name": "Irakli Yegoian", "player_name": "I. Yegoian", "dob": date(2004, 1, 1)},
        }
        rec_musrati = {"name": "Al Musrati", "dob": date(1996, 4, 6), "tm_name": "Al-Musrati", "tm_dob": date(1996, 4, 6), "pa_names": ["Al Musrati"], "pitch_keys": ["p_mus"]}
        rec_beni = {"name": "Beni Mukendi", "dob": date(2002, 5, 21), "tm_name": "Beni Mukendi", "tm_dob": date(2002, 5, 21), "pa_names": ["Beni Mukendi"], "pitch_keys": ["p_ben"]}
        rec_sangare = {"name": "Mamadou Sangaré", "dob": date(2002, 6, 26), "tm_name": "Mamadou Sangaré", "tm_dob": date(2002, 6, 26), "pa_names": ["Mamadou Sangaré"], "pitch_keys": ["p_san"]}
        rec_sangare_nodob = {"name": "Mamadou Sangaré", "dob": None, "tm_name": "Mamadou Sangaré", "tm_dob": None, "pa_names": ["Mamadou Sangaré"], "pitch_keys": ["p_san2"]}
        rec_timossi = {"name": "Alex Timossi Andersson", "dob": date(2001, 1, 19), "tm_name": "Alex Timossi Andersson", "tm_dob": date(2001, 1, 19), "pa_names": ["Alex Timossi Andersson"], "pitch_keys": ["p_tim"]}
        rec_yegoian = {"name": "Irakli Yegoian", "dob": date(2004, 7, 15), "tm_name": "Irakli Yegoian", "tm_dob": date(2004, 7, 15), "pa_names": ["Irakli Yegoian"], "pitch_keys": ["p_yeg"]}

        self.assertIs(ownership._anchor_bio_compat(rec_musrati, "k_musrati", bio_map), True)
        self.assertIs(ownership._anchor_bio_compat(rec_beni, "k_beni", bio_map), True)
        self.assertIs(ownership._anchor_bio_compat(rec_sangare, "k_sangare", bio_map), False)
        self.assertIs(ownership._anchor_bio_compat(rec_sangare_nodob, "k_sangare", bio_map), False, "Abbreviated 'M. Sangaré' MUST stay blocked!")
        self.assertIs(ownership._anchor_bio_compat(rec_timossi, "k_timossi", bio_map), True)
        self.assertIs(ownership._anchor_bio_compat(rec_yegoian, "k_yegoian", bio_map), True, "Jan-1 placeholder DOB with same year + strong name match must be compatible")

        # 8b. Pass 2 sub-contamination (Ozobic/Cəfərov) + PN-56o starters-only non-regression + Pass 2 wrong-TM override (Nikolić/Szendrei)
        p_oz = self.db.execute("INSERT INTO core.players(name, birth_date) VALUES ('Filip Ozobic', '1991-04-08') RETURNING id").fetchone()[0]
        p_ca = self.db.execute("INSERT INTO core.players(name, birth_date) VALUES ('Rauf Cəfərov', '2003-02-10') RETURNING id").fetchone()[0]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('player','pitchapi','p_oz0001',%s),('player','opta','op_oz',%s),('player','opta','op_ca',%s)", (p_oz, p_oz, p_ca))

        # Nikolić (wrong TM Szendrei stuck on him, but pm_kh=3, pm_kv=0!)
        p_nik = self.db.execute("INSERT INTO core.players(name, birth_date) VALUES ('Nemanja Nikolić', '1987-12-31') RETURNING id").fetchone()[0]
        p_sze = self.db.execute("INSERT INTO core.players(name, birth_date) VALUES ('Norbert Szendrei', '2000-03-27') RETURNING id").fetchone()[0]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('player','pitchapi','p_nik001',%s),('player','opta','op_nik',%s),('player','transfermarkt','900201',%s),('player','opta','op_sze',%s)", (p_nik, p_nik, p_nik, p_sze))
        self.db.execute("INSERT INTO core.provider_players(provider,provider_key,name,birth_date,read_on) VALUES ('transfermarkt','900201','Norbert Szendrei','2000-03-27',CURRENT_DATE)")
        self.db.execute("INSERT INTO core.entity_names(entity_type,entity_id,name,normalized,kind,source) VALUES ('player',%s,'Nemanja Nikolić','nemanja nikolic','official','pitchapi')", (p_nik,))

        pq_lu = self._empty_lu()
        sub_mids = []
        # 3 bench-covered matches where Cəfərov owns shirt #14 as is_starter=False and Ozobic is contaminated as is_starter=False
        for idx in range(3):
            mid = self.db.execute(
                "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,source) VALUES (%s,2025,%s,'finished',%s,%s,'opta') RETURNING id",
                (cs_id, date(2025, 9, 1 + idx), t_h, t_a),
            ).fetchone()[0]
            sub_mids.append(mid)
            omid = f"om_sub_{idx}"
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('match','opta',%s,%s)", (omid, mid))
            self.db.execute("INSERT INTO ops.family_provenance(match_id,family,provider) VALUES (%s,'lineups','opta')", (mid,))
            for pid in (p_oz, p_ca):
                self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,false,14)", (mid, t_h, pid))
                self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id) VALUES (2025,%s,%s,%s)", (mid, t_h, pid))
            # Emit 11 starters + sub Cəfərov (makes (mid, t_h) in mt_has_sub!)
            _emit_lineup_match_both(pq_lu, omid, "ot_h", "ot_a", [("op_ca", "R. Cəfərov", 14, False, 15)] + [(f"op_st_{idx}_{k}", f"St {k}", 20 + k, True, 90) for k in range(11)], [])

        # 1 starters-only match (NO subs in raw parquet -> PN-56o MUST NOT purge Ozobic!)
        m_stonly = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,source) VALUES (%s,2025,'2025-09-10','finished',%s,%s,'opta') RETURNING id", (cs_id, t_h, t_a)).fetchone()[0]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('match','opta','om_stonly',%s)", (m_stonly,))
        self.db.execute("INSERT INTO ops.family_provenance(match_id,family,provider) VALUES (%s,'lineups','opta')", (m_stonly,))
        for pid in (p_oz, p_ca):
            self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,false,14)", (m_stonly, t_h, pid))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id) VALUES (2025,%s,%s,%s)", (m_stonly, t_h, pid))
        _emit_lineup_match_both(pq_lu, "om_stonly", "ot_h", "ot_a", [], [])  # 11 starters only, 0 subs!

        # 3 PitchAPI matches attesting Nikolić owns op_nik (pm_kh=3, pm_kv=0) + 3 Opta matches where Szendrei owns #11 starter
        for idx in range(3):
            m_pm = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,source) VALUES (%s,2025,%s,'finished',%s,%s,'pitchapi') RETURNING id", (cs_id, date(2025, 8, 1 + idx), t_h, t_a)).fetchone()[0]
            om_pm = f"om_nik_pm_{idx}"
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('match','pitchapi',%s,%s),('match','opta',%s,%s)", (f"m_nik_pm{idx}", m_pm, om_pm, m_pm))
            self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,true,9)", (m_pm, t_h, p_nik))
            _emit_lineup_match_both(pq_lu, om_pm, "ot_h", "ot_a", [("op_nik", "N. Nikolić", 9, True, 90)], [])

        nik_contam_mids = []
        for idx in range(3):
            m_nc = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,source) VALUES (%s,2025,%s,'finished',%s,%s,'opta') RETURNING id", (cs_id, date(2025, 9, 15 + idx), t_h, t_a)).fetchone()[0]
            nik_contam_mids.append(m_nc)
            om_nc = f"om_nik_nc_{idx}"
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('match','opta',%s,%s)", (om_nc, m_nc))
            self.db.execute("INSERT INTO ops.family_provenance(match_id,family,provider) VALUES (%s,'lineups','opta')", (m_nc,))
            for pid in (p_nik, p_sze):
                self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,true,11)", (m_nc, t_h, pid))
                self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id) VALUES (2025,%s,%s,%s)", (m_nc, t_h, pid))
            _emit_lineup_match_both(pq_lu, om_nc, "ot_h", "ot_a", [("op_sze", "N. Szendrei", 11, True, 90)], [])

        # 8c. Pass 3 P+PO: Matías Moreno (stale PA alias 'Mariano Moreno' on PO) + Tchanturishvili (wrong TM on PO) + Aziz Mohammed subset
        p_mor_p = self.db.execute("INSERT INTO core.players(name, birth_date) VALUES ('Matías Moreno', '2003-09-24') RETURNING id").fetchone()[0]
        p_mor_po = self.db.execute("INSERT INTO core.players(name, birth_date) VALUES ('Matías Moreno', '2003-09-24') RETURNING id").fetchone()[0]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('player','pitchapi','p_mor001',%s),('player','pitchapi','p_mor002',%s),('player','opta','op_mor',%s)", (p_mor_p, p_mor_po, p_mor_po))
        self.db.execute("INSERT INTO core.entity_names(entity_type,entity_id,name,normalized,kind,source) VALUES ('player',%s,'Matías Moreno','matias moreno','official','pitchapi'),('player',%s,'Matías Moreno','matias moreno','official','pitchapi'),('player',%s,'Mariano Moreno','mariano moreno','source_spelling','pitchapi')", (p_mor_p, p_mor_po, p_mor_po))

        p_tch_p = self.db.execute("INSERT INTO core.players(name, birth_date) VALUES ('Vakhtang Tchanturishvili', '1993-08-05') RETURNING id").fetchone()[0]
        p_tch_po = self.db.execute("INSERT INTO core.players(name, birth_date) VALUES ('Vakhtang Tchanturishvili', '1993-08-05') RETURNING id").fetchone()[0]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('player','pitchapi','p_tch001',%s),('player','pitchapi','p_tch002',%s),('player','opta','op_tch',%s),('player','transfermarkt','900301',%s)", (p_tch_p, p_tch_po, p_tch_po, p_tch_po))
        self.db.execute("INSERT INTO core.provider_players(provider,provider_key,name,birth_date,read_on) VALUES ('transfermarkt','900301','Vaclav Prochazka','1984-05-08',CURRENT_DATE)")
        self.db.execute("INSERT INTO core.entity_names(entity_type,entity_id,name,normalized,kind,source) VALUES ('player',%s,'Vakhtang Tchanturishvili','vakhtang tchanturishvili','official','pitchapi'),('player',%s,'Vakhtang Tchanturishvili','vakhtang tchanturishvili','official','pitchapi')", (p_tch_p, p_tch_po))

        for idx in range(10):
            m_p3 = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,source) VALUES (%s,2025,%s,'finished',%s,%s,'pitchapi') RETURNING id", (cs_id, date(2025, 10, 1 + idx), t_h, t_a)).fetchone()[0]
            for pid, sh in ((p_mor_p, 4), (p_mor_po, 4), (p_tch_p, 7), (p_tch_po, 7)):
                self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,true,%s)", (m_p3, t_h, pid, sh))

        with tempfile.TemporaryDirectory() as td:
            p_pl = Path(td) / "opta_players.parquet"
            p_lu = Path(td) / "opta_lineups.parquet"
            _write_parquet(p_pl, {
                "player_id": ["op_oz", "op_ca", "op_nik", "op_sze", "op_mor", "op_tch"],
                "player_name": ["F. Ozobic", "R. Cəfərov", "N. Nikolić", "N. Szendrei", "M. Moreno", "V. Tchanturishvili"],
                "first_name": ["Filip", "Rauf", "Nemanja", "Norbert", "Matías", "Vakhtang"],
                "last_name": ["Ozobic", "Cəfərov", "Nikolić", "Szendrei", "Moreno", "Tchanturishvili"],
                "dob": ["1991-04-08", "2003-02-10", "1987-12-31", "2000-03-27", "2003-09-24", "1993-08-05"],
                "nationality": ["AZE", "AZE", "HUN", "HUN", "ARG", "GEO"],
                "height": [180] * 6,
            })
            _write_parquet(p_lu, pq_lu)
            res = ownership.repair_player_ownership(self.db, opta_players_path=p_pl, opta_lineups_path=p_lu, calc_conn=self.db, dry_run=False)

        # Verify Ozobic sub-contam purged on all 3 bench-covered matches, PRESERVED on starters-only match!
        self.assertEqual(self.db.execute("SELECT count(*) FROM core.lineup_players WHERE player_id=%s AND match_id = ANY(%s)", (p_oz, sub_mids)).fetchone()[0], 0, f"Pass 2 sub-contam must purge Ozobic: {res}")
        self.assertEqual(self.db.execute("SELECT count(*) FROM core.lineup_players WHERE player_id=%s AND match_id = %s", (p_oz, m_stonly)).fetchone()[0], 1, "PN-56o starters-only match MUST preserve sub")
        # Verify Nikolić wrong-TM override purged all 3 contaminated starter rows + emitted WRONG_CONTAM_TM_REVIEW
        self.assertEqual(self.db.execute("SELECT count(*) FROM core.lineup_players WHERE player_id=%s AND match_id = ANY(%s)", (p_nik, nik_contam_mids)).fetchone()[0], 0)
        self.assertGreater(self.db.execute("SELECT count(*) FROM ops.identity_review WHERE reason = 'WRONG_CONTAM_TM_REVIEW'").fetchone()[0], 0)
        # Verify Pass 3 merged Matías Moreno and Tchanturishvili (detaching wrong TM!)
        mor_merged = self.db.execute("SELECT count(*) FROM core.players WHERE id IN (%s,%s) AND merged_into IS NOT NULL", (p_mor_p, p_mor_po)).fetchone()[0]
        tch_merged = self.db.execute("SELECT count(*) FROM core.players WHERE id IN (%s,%s) AND merged_into IS NOT NULL", (p_tch_p, p_tch_po)).fetchone()[0]
        self.assertEqual(mor_merged, 1, f"Pass 3 must merge Matías Moreno despite single stale PA alias: {res}")
        self.assertEqual(tch_merged, 1, f"Pass 3 must merge Tchanturishvili & detach wrong TM: {res}")
        self.assertEqual(self.db.execute("SELECT count(*) FROM core.provider_ids WHERE entity_type='player' AND provider='transfermarkt' AND provider_key='900301' AND is_current").fetchone()[0], 0)

        # 8d. load_lineups starter normalization + repair_opta_over11_starters
        m_ov = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,source) VALUES (%s,2025,'2025-11-20','finished',%s,%s,'opta') RETURNING id", (cs_id, t_h, t_a)).fetchone()[0]
        self.db.execute("INSERT INTO core.match_coverage(season_id,match_id) VALUES (2025,%s)", (m_ov,))
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('match','opta','om_ov11',%s)", (m_ov,))
        with tempfile.TemporaryDirectory() as td:
            p_lu_ov = Path(td) / "opta_lineups_ov.parquet"
            _write_parquet(p_lu_ov, {
                "match_id": ["om_ov11"] * 13,
                "team_id": ["ot_h"] * 13,
                "team_position": ["home"] * 13,
                "player_id": [f"op_ov_{i}" for i in range(13)],
                "player_name": [f"Player {i}" for i in range(13)],
                "position": ["Midfielder"] * 11 + ["Substitute", "Midfielder"],
                "position_side": [None] * 13,
                "sub_position": [None] * 13,
                "formation_place": list(range(1, 12)) + [None, None],
                "shirt_number": list(range(1, 14)),
                "is_starter": [True] * 13,  # Upstream Opta wrongly stamps is_starter=True on all 13!
                "minutes_played": [90] * 11 + [11, 5],
                "sub_on_minute": [None] * 11 + [79, 85],
                "sub_off_minute": [None] * 13,
                "captain": [False] * 13,
                "team_average_age": [25.0] * 13,
                "team_official_json": [None] * 13,
            })
            ingest.load_lineups(self.db, p_lu_ov, {}, {"FRA"})
        starters_cnt = self.db.execute("SELECT count(*) FROM core.lineup_players WHERE season_id=2025 AND match_id=%s AND team_id=%s AND is_starter", (m_ov, t_h)).fetchone()[0]
        self.assertEqual(starters_cnt, 11, "load_lineups MUST flip Substitute / sub_on_minute>0 from is_starter=True -> False")

        # Also test SQL repair_opta_over11_starters on pre-existing corrupted rows
        self.db.execute("UPDATE core.lineup_players SET is_starter = true WHERE season_id=2025 AND match_id=%s AND team_id=%s", (m_ov, t_h))
        self.assertEqual(self.db.execute("SELECT count(*) FROM core.lineup_players WHERE season_id=2025 AND match_id=%s AND team_id=%s AND is_starter", (m_ov, t_h)).fetchone()[0], 13)
        ov_rep = reconcile.repair_opta_over11_starters(self.db)
        self.assertEqual(ov_rep["rows_flipped"], 2)
        self.assertEqual(self.db.execute("SELECT count(*) FROM core.lineup_players WHERE season_id=2025 AND match_id=%s AND team_id=%s AND is_starter", (m_ov, t_h)).fetchone()[0], 11)

    # ------------------------------------------------------------------
    # 9. PN-77 & PN-78 (Residuals #5 & #6): purge_merged_team_agg + orphan agg.match_forecasts
    # ------------------------------------------------------------------
    def test_pn77_pn78_residual5_and_residual6_agg_team_and_orphan_forecasts(self):
        self._reset_data()
        seed = self._seed_pitchapi_world()
        from vega import forecast
        from vega.panna import reconcile

        cs_id = seed["cs_ligue1"]
        t_surv = seed["t_psg"]
        t_other = seed["t_om"]
        t_merged = self.db.execute("INSERT INTO core.teams(name, country_code, merged_into) VALUES ('Termalica Old', 'POL', %s) RETURNING id", (t_surv,)).fetchone()[0]
        # Seed a finished match for survivor in cs_id + stale merged-team rows across ALL 5 agg.* team tables
        self.db.execute(
            "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-10-01','finished',%s,%s,2,0,'pitchapi')",
            (cs_id, t_surv, t_other),
        )
        run_id = self.db.execute(
            "INSERT INTO agg.calc_runs(kind, model_version, status) VALUES ('index', 'test-v1', 'published') RETURNING id"
        ).fetchone()[0]
        cohort_id = self.db.execute(
            "INSERT INTO agg.cohorts(key, entity_type, label, season_id, universe, calc_run_id) VALUES ('team:epl:2025', 'team', 'EPL 2025', 2025, 'league', %s) RETURNING id",
            (run_id,),
        ).fetchone()[0]
        self.db.execute("DELETE FROM agg.standings WHERE competition_season_id = %s AND team_id = %s", (cs_id, t_surv))
        self.db.execute("INSERT INTO agg.standings(competition_season_id,team_id,position,played,won,drawn,lost,goals_for,goals_against,points) VALUES (%s,%s,5,1,1,0,0,2,0,3)", (cs_id, t_merged))
        self.db.execute("INSERT INTO agg.team_season_stats(team_id,competition_season_id,season_id,matches,won,drawn,lost,goals_for,goals_against,points,clean_sheets) VALUES (%s,%s,2025,1,1,0,0,2,0,3,1)", (t_merged, cs_id))
        self.db.execute("INSERT INTO agg.team_index(team_id,cohort_id,vega_index,calc_run_id) VALUES (%s,%s,55,%s)", (t_merged, cohort_id, run_id))
        self.db.execute("INSERT INTO agg.team_percentiles(cohort_id,team_id,metric_key,value,percentile) VALUES (%s,%s,'goals_for',2.0,75)", (cohort_id, t_merged))
        self.db.execute("INSERT INTO agg.team_similar(team_id,cohort_id,rank,similar_team_id,similarity,calc_run_id) VALUES (%s,%s,1,%s,90,%s),(%s,%s,1,%s,90,%s)", (t_merged, cohort_id, t_other, run_id, t_other, cohort_id, t_merged, run_id))

        agg_rep = reconcile.purge_merged_team_agg(self.db, self.db, rebuild_historical=True)
        self.assertGreaterEqual(agg_rep["rows_deleted"], 6)
        for tbl, col in (
            ("standings", "team_id"),
            ("team_season_stats", "team_id"),
            ("team_index", "team_id"),
            ("team_percentiles", "team_id"),
            ("team_similar", "team_id"),
            ("team_similar", "similar_team_id"),
        ):
            self.assertEqual(self.db.execute(f"SELECT count(*) FROM agg.{tbl} WHERE {col} = %s", (t_merged,)).fetchone()[0], 0, f"agg.{tbl}.{col} must be purged")
        # Survivor MUST be rebuilt into agg.standings so it does not disappear from api.standings!
        self.assertGreater(self.db.execute("SELECT count(*) FROM agg.standings WHERE competition_season_id=%s AND team_id=%s", (cs_id, t_surv)).fetchone()[0], 0)

        # 9b. PN-78: Orphan season_id=2027 agg.match_forecasts + dead model_id=1 cleaned while preserving live 2025 forecast & forecast_log!
        self.db.execute("INSERT INTO core.seasons(id, label) VALUES (2027, '2027/2028') ON CONFLICT DO NOTHING")
        m_live = seed["m_psg_om"]
        dead_model = self.db.execute(
            "INSERT INTO agg.forecast_models(version,matches,home_base,home_slope,away_base,away_slope,rho,strength_spread,simulations,form_xg,form_luck,form_matches) VALUES ('forecast-v1',100,0.1,0.1,0.1,0.1,0.0,100.0,1000,0.0,0.0,10) RETURNING id"
        ).fetchone()[0]
        live_model = self.db.execute(
            "INSERT INTO agg.forecast_models(version,matches,home_base,home_slope,away_base,away_slope,rho,strength_spread,simulations,form_xg,form_luck,form_matches) VALUES ('forecast-v3',100,0.1,0.1,0.1,0.1,0.0,100.0,1000,0.0,0.0,10) RETURNING id"
        ).fetchone()[0]
        self.db.execute(
            "INSERT INTO agg.match_forecasts(match_id,season_id,home_win,draw,away_win,home_goals,away_goals,likely_home,likely_away,home_elo,away_elo,home_form,away_form,model_id) VALUES (999901,2027,0.4,0.3,0.3,1.2,1.0,1,1,1500,1500,0,0,%s),(%s,2025,0.5,0.25,0.25,1.5,1.0,2,1,1600,1500,0,0,%s)",
            (dead_model, m_live, live_model),
        )
        self.db.execute(
            """INSERT INTO agg.match_forecast_log(
                 match_id, season_id, home_win, draw, away_win, home_goals, away_goals, rho,
                 home_elo, away_elo, home_form, away_form, model_version, kickoff_at, first_computed_at, computed_at
               ) VALUES (%s, 2025, 0.5, 0.25, 0.25, 1.5, 1.0, 0.0, 1600, 1500, 0, 0, 'forecast-v3',
                         '2025-10-15T19:00:00Z', '2025-10-14T12:00:00Z', '2025-10-14T12:00:00Z')""",
            (m_live,),
        )

        # Test standalone purge_orphan_match_forecasts
        fc_rep = reconcile.purge_orphan_match_forecasts(self.db)
        self.assertEqual(fc_rep["orphans_deleted"], 1)
        self.assertEqual(fc_rep["dead_models_deleted"], 1)
        self.assertEqual(self.db.execute("SELECT count(*) FROM agg.match_forecasts WHERE match_id = 999901").fetchone()[0], 0)
        self.assertEqual(self.db.execute("SELECT count(*) FROM agg.forecast_models WHERE id = %s", (dead_model,)).fetchone()[0], 0)
        self.assertEqual(self.db.execute("SELECT count(*) FROM agg.match_forecasts WHERE match_id = %s", (m_live,)).fetchone()[0], 1)
        self.assertEqual(self.db.execute("SELECT count(*) FROM agg.match_forecast_log WHERE match_id = %s", (m_live,)).fetchone()[0], 1)

        # Also test preventive forecast.refresh(conn, 2025) sweeps cross-season 2027 orphans + dead models!
        dead_model2 = self.db.execute(
            "INSERT INTO agg.forecast_models(version,matches,home_base,home_slope,away_base,away_slope,rho,strength_spread,simulations,form_xg,form_luck,form_matches) VALUES ('forecast-v1',100,0.1,0.1,0.1,0.1,0.0,100.0,1000,0.0,0.0,10) RETURNING id"
        ).fetchone()[0]
        self.db.execute(
            "INSERT INTO agg.match_forecasts(match_id,season_id,home_win,draw,away_win,home_goals,away_goals,likely_home,likely_away,home_elo,away_elo,home_form,away_form,model_id) VALUES (999902,2027,0.4,0.3,0.3,1.2,1.0,1,1,1500,1500,0,0,%s)",
            (dead_model2,),
        )
        forecast.refresh(self.db, 2025)
        self.assertEqual(self.db.execute("SELECT count(*) FROM agg.match_forecasts WHERE match_id = 999902").fetchone()[0], 0)
        self.assertEqual(self.db.execute("SELECT count(*) FROM agg.forecast_models WHERE id = %s", (dead_model2,)).fetchone()[0], 0)

    # ------------------------------------------------------------------
    # 10. Round 2 P0-2, P0-3, P2-3: TM history triggers, source_key dedupe, PFO & entity_names guards
    # ------------------------------------------------------------------
    def test_r2_p0_2_and_p0_3_tm_history_triggers_dedupe_and_pfo_guards(self):
        self._reset_data()
        seed = self._seed_pitchapi_world()
        from vega.panna import ownership

        t_h, t_a = seed["t_psg"], seed["t_om"]
        # 10a. _cleanup_wrong_homonym_tm_history_tx under real PG 18.3 triggers + colliding source_key + non-TM PFO!
        p_from = self.db.execute("INSERT INTO core.players(name, birth_date) VALUES ('Gonzalo Garcia', '1983-10-13') RETURNING id").fetchone()[0]
        p_to = self.db.execute("INSERT INTO core.players(name, birth_date) VALUES ('Gonzalo Garcia Old', '1983-10-13') RETURNING id").fetchone()[0]
        # Non-TM observation sharing the EXACT numeric source_player_id + valid TM observation with DIFFERENT source_player_id
        self.db.execute(
            """INSERT INTO core.player_fact_observations(source, source_player_id, player_id, source_url, observed_on, birth_date)
               VALUES ('transfermarkt_snapshot', '111222', %s, 'https://tm/111222', '2026-01-01', '1983-10-13'),
                      ('transfermarkt_live', '999888', %s, 'https://tm/999888', '2026-01-01', '2004-03-24'),
                      ('wikidata_snapshot', '111222', %s, 'https://wd/111222', '2026-01-01', '2004-03-24')""",
            (p_from, p_from, p_from),
        )
        # Real Transfermarkt contract & transfers (including duplicate source_key with DIFFERENT transfer_date on p_to!)
        self.db.execute(
            "INSERT INTO core.player_contracts(player_id, team_id, start_date, end_date, source, as_of) VALUES (%s, %s, '2020-07-01', '2024-06-30', 'transfermarkt', '2026-01-01')",
            (p_from, t_h),
        )
        self.db.execute(
            """INSERT INTO core.player_transfers(player_id, transfer_date, from_team_id, to_team_id, kind, source, as_of, source_key)
               VALUES (%s, '2018-07-01', %s, %s, 'transfer', 'transfermarkt', '2026-01-01', 'tm_tr_shared'),
                      (%s, '2018-07-05', %s, %s, 'transfer', 'transfermarkt', '2026-01-01', 'tm_tr_shared'),
                      (%s, '2019-07-01', %s, %s, 'transfer', 'transfermarkt', '2026-01-01', 'tm_tr_only_from')""",
            (p_from, t_h, t_a, p_to, t_h, t_a, p_from, t_a, t_h),
        )
        with self.db.transaction():
            with self.db.cursor() as cur:
                ownership._cleanup_wrong_homonym_tm_history_tx(cur, p_from, p_to, ["111222"], move_to_target=True)
        # Must move tm_111222 observation ONLY, preserving wikidata_snapshot('111222') AND transfermarkt_live('999888')!
        self.assertEqual(
            self.db.execute("SELECT player_id FROM core.player_fact_observations WHERE source='transfermarkt_snapshot' AND source_player_id='111222'").fetchone()[0],
            p_to,
        )
        self.assertEqual(
            self.db.execute("SELECT player_id FROM core.player_fact_observations WHERE source='wikidata_snapshot' AND source_player_id='111222'").fetchone()[0],
            p_from,
            "Non-TM observation sharing numeric source_player_id MUST NOT be moved/deleted!",
        )
        self.assertEqual(
            self.db.execute("SELECT player_id FROM core.player_fact_observations WHERE source='transfermarkt_live' AND source_player_id='999888'").fetchone()[0],
            p_from,
            "TM observation with DIFFERENT source_player_id MUST NOT be moved/deleted!",
        )
        # Must NOT raise TRANSFERMARKT_HISTORY_KEPT or player_transfers_transfermarkt_key UniqueViolation!
        self.assertEqual(self.db.execute("SELECT count(*) FROM core.player_transfers WHERE player_id = %s", (p_from,)).fetchone()[0], 0)
        self.assertEqual(self.db.execute("SELECT count(*) FROM core.player_transfers WHERE player_id = %s", (p_to,)).fetchone()[0], 2)
        self.assertEqual(self.db.execute("SELECT count(*) FROM core.player_contracts WHERE player_id = %s", (p_to,)).fetchone()[0], 1)

        # 10b. repair_stranded_merged_pfo: real TM contract/transfer triggers, youth (<+14y vs <+10y) preservation,
        #      unrelated CONFLICTING_HISTORY_VALUE review preservation, and entity_names valid_from/valid_to copy!
        p_surv = self.db.execute("INSERT INTO core.players(name, birth_date) VALUES ('Young Striker', '2004-03-24') RETURNING id").fetchone()[0]
        p_dup = self.db.execute("INSERT INTO core.players(name, merged_into) VALUES ('Young Striker Dup', %s) RETURNING id", (p_surv,)).fetchone()[0]
        p_other = self.db.execute("INSERT INTO core.players(name, birth_date) VALUES ('Old Striker', '1983-10-13') RETURNING id").fetchone()[0]
        self.db.execute(
            "INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('player','transfermarkt','555001',%s,true),('player','transfermarkt','555002',%s,true)",
            (p_surv, p_other),
        )
        self.db.execute(
            """INSERT INTO core.player_fact_observations(source, source_player_id, player_id, source_url, observed_on, birth_date)
               VALUES ('transfermarkt_snapshot', '555002', %s, 'https://tm/555002', '2026-01-01', '1983-10-13'),
                      ('transfermarkt_snapshot', '555001', %s, 'https://tm/555001', '2026-01-01', '2004-03-24')""",
            (p_surv, p_dup),
        )
        # Transfer in 2010 (age 6 -> impossible pre-career, delete under GUC) vs 2017 (age 13 -> youth academy, KEEP!)
        self.db.execute(
            """INSERT INTO core.player_transfers(player_id, transfer_date, from_team_id, to_team_id, kind, source, as_of, source_key)
               VALUES (%s, '2010-07-01', %s, %s, 'transfer', 'transfermarkt', '2026-01-01', 'tm_precareer'),
                      (%s, '2017-07-01', %s, %s, 'transfer', 'transfermarkt', '2026-01-01', 'tm_youth_13')""",
            (p_surv, t_h, t_a, p_surv, t_h, t_a),
        )
        self.db.execute(
            """INSERT INTO core.player_contracts(player_id, team_id, start_date, end_date, source, as_of)
               VALUES (%s, %s, '2009-07-01', '2011-06-30', 'transfermarkt', '2026-01-01'),
                      (%s, %s, '2017-07-01', '2020-06-30', 'transfermarkt', '2026-01-01')""",
            (p_surv, t_h, p_surv, t_a),
        )
        # Seed BOTH a PFO review AND an unrelated CONFLICTING_HISTORY_VALUE review on [p_surv, p_dup]
        self.db.execute(
            """INSERT INTO ops.identity_review(entity_type,provider,provider_key,provider_name,candidate_entity_ids,reason,context,status)
               VALUES ('player','opta',%s,'Young Striker',%s,'CONFLICTING_HISTORY_VALUE','table=core.player_fact_observations','pending'),
                      ('player','transfermarkt','unrelated_hist:1','Young Striker',%s,'CONFLICTING_HISTORY_VALUE','table=core.player_market_values','pending')""",
            (f"pfo_conflict:{p_dup}", sorted([p_surv, p_dup]), sorted([p_surv, p_dup])),
        )
        rep_pfo = ownership.repair_stranded_merged_pfo(self.db, dry_run=False)
        self.assertEqual(rep_pfo["repaired"], 1)
        # Age-6 pre-career deleted cleanly; age-13 youth academy preserved!
        self.assertEqual(self.db.execute("SELECT source_key FROM core.player_transfers WHERE player_id = %s", (p_surv,)).fetchall(), [("tm_youth_13",)])
        self.assertEqual(self.db.execute("SELECT start_date FROM core.player_contracts WHERE player_id = %s", (p_surv,)).fetchall(), [(date(2017, 7, 1),)])
        # PFO review resolved, unrelated market-value review MUST stay pending!
        self.assertEqual(
            self.db.execute("SELECT status FROM ops.identity_review WHERE provider_key = %s", (f"pfo_conflict:{p_dup}",)).fetchone()[0],
            "linked",
        )
        self.assertEqual(
            self.db.execute("SELECT status FROM ops.identity_review WHERE provider_key = 'unrelated_hist:1'").fetchone()[0],
            "pending",
        )

        # P2-3: entity_names valid_from / valid_to preserved in _sweep_residual_unindexed_refs
        self.db.execute(
            """INSERT INTO core.entity_names(entity_type,entity_id,name,normalized,kind,valid_from,valid_to,source)
               VALUES ('player',%s,'Y. Striker Historical','y striker historical','alias','2021-01-01','2024-12-31','opta')""",
            (p_dup,),
        )
        ownership._sweep_residual_unindexed_refs(self.db, [])
        vf_vt = self.db.execute(
            "SELECT valid_from, valid_to FROM core.entity_names WHERE entity_type='player' AND entity_id=%s AND normalized='y striker historical'",
            (p_surv,),
        ).fetchone()
        self.assertEqual(vf_vt, (date(2021, 1, 1), date(2024, 12, 31)))

        # 10c. Pass 3 sub-case (ii) Tchanturishvili with REAL TM transfer + contract rows (P0-2 live reproducer!)
        cs_id = seed["cs_ligue1"]
        p_t_p = self.db.execute("INSERT INTO core.players(name, birth_date, country_code) VALUES ('Vakhtang Tchanturishvili', '1993-08-05', 'GEO') RETURNING id").fetchone()[0]
        p_t_po = self.db.execute("INSERT INTO core.players(name, birth_date, country_code) VALUES ('Vakhtang Tchanturishvili', '1993-08-05', 'GEO') RETURNING id").fetchone()[0]
        self.db.execute(
            "INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('player','pitchapi','p_tch_a',%s,true),('player','pitchapi','p_tch_b',%s,true),('player','opta','op_tch_r2',%s,true),('player','transfermarkt','777901',%s,true)",
            (p_t_p, p_t_po, p_t_po, p_t_po),
        )
        self.db.execute(
            "INSERT INTO core.provider_players(provider,provider_key,name,birth_date,read_on) VALUES ('transfermarkt','777901','Vaclav Prochazka','1984-05-08','2026-01-01')"
        )
        self.db.execute(
            "INSERT INTO core.player_contracts(player_id, team_id, start_date, end_date, source, as_of) VALUES (%s, %s, '2019-07-01', '2022-06-30', 'transfermarkt', '2026-01-01')",
            (p_t_po, t_h),
        )
        self.db.execute(
            "INSERT INTO core.player_transfers(player_id, transfer_date, from_team_id, to_team_id, kind, source, as_of, source_key) VALUES (%s, '2019-07-01', %s, %s, 'transfer', 'transfermarkt', '2026-01-01', 'tm_tch_bad')",
            (p_t_po, t_h, t_a),
        )
        for i in range(10):
            mid_t = self.db.execute(
                "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,%s,'finished',%s,%s,1,0,'opta') RETURNING id",
                (cs_id, date(2025, 8, 1 + i), t_h, t_a),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,true,22),(2025,%s,%s,%s,true,22)", (mid_t, t_h, p_t_p, mid_t, t_h, p_t_po))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,minutes_played,opta_player_key) VALUES (2025,%s,%s,%s,90,'op_tch_r2')", (mid_t, t_h, p_t_po))
        with tempfile.TemporaryDirectory() as td:
            p_pl = Path(td) / "opta_players.parquet"
            p_lu = Path(td) / "opta_lineups.parquet"
            _write_parquet(p_pl, {
                "player_id": ["op_tch_r2"], "player_name": ["V. Tchanturishvili"], "first_name": ["Vakhtang"],
                "last_name": ["Tchanturishvili"], "date_of_birth": ["1993-08-05"], "nationality": ["GEO"], "height": [178.0],
            })
            _write_parquet(p_lu, self._empty_lu())
            rep_t = ownership.repair_player_ownership(self.db, opta_players_path=p_pl, opta_lineups_path=p_lu, calc_conn=self.db, dry_run=False)
            self.assertEqual(rep_t["status"], "ok", f"Pass 3 Tchanturishvili must not crash on TRANSFERMARKT_HISTORY_KEPT: {rep_t}")
            self.assertEqual(rep_t["pairs_skipped_on_error"], 0)
            self.assertEqual(rep_t["dual_pitchapi_merged"], 1)
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.player_contracts WHERE player_id IN (%s, %s)", (p_t_p, p_t_po)).fetchone()[0], 0)
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.player_transfers WHERE player_id IN (%s, %s)", (p_t_p, p_t_po)).fetchone()[0], 0)

    # ------------------------------------------------------------------
    # 11. Round 2 P0-4, P1-1, P2-2: purge_phantom_pms fail-closed + family gates + merge_reep_zero_fact_stubs frozen rounds
    # ------------------------------------------------------------------
    def test_r2_p0_4_and_p1_1_phantom_pms_and_reep_stub_hardening(self):
        self._reset_data()
        seed = self._seed_pitchapi_world()
        from vega.panna import ownership

        cs_id = seed["cs_ligue1"]
        t_h, t_a = seed["t_psg"], seed["t_om"]
        # 11a. purge_phantom_pms: missing column fail-closed, retired omid non-attestation, per-family provenance gate!
        p_ph = self.db.execute("INSERT INTO core.players(name) VALUES ('Bench Split') RETURNING id").fetchone()[0]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('player','opta','op_ph_r2',%s)", (p_ph,))
        m_fam = self.db.execute(
            "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-10-05','finished',%s,%s,2,1,'pitchapi') RETURNING id",
            (cs_id, t_h, t_a),
        ).fetchone()[0]
        m_ret = self.db.execute(
            "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-10-06','finished',%s,%s,1,0,'opta') RETURNING id",
            (cs_id, t_h, t_a),
        ).fetchone()[0]
        self.db.execute(
            """INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current)
               VALUES ('match','pitchapi','pm_fam',%s,true),('match','opta','om_fam',%s,true),
                      ('match','opta','om_ret_only',%s,false)""",
            (m_fam, m_fam, m_ret),
        )
        # m_fam has Opta player_stats, but PitchAPI advanced_players & player_halves!
        self.db.execute(
            """INSERT INTO ops.family_provenance(match_id,family,provider)
               VALUES (%s,'player_stats','opta'),(%s,'advanced_players','pitchapi'),(%s,'player_halves','pitchapi')""",
            (m_fam, m_fam, m_fam),
        )
        for mid_x in (m_fam, m_ret):
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,0)", (mid_x, t_h, p_ph))
            self.db.execute("INSERT INTO core.player_match_stats(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,90)", (mid_x, t_h, p_ph))
        self.db.execute("INSERT INTO core.player_match_advanced(season_id,match_id,team_id,player_id,passes) VALUES (2025,%s,%s,%s,42)", (m_fam, t_h, p_ph))
        self.db.execute("INSERT INTO core.player_match_half_stats(season_id,match_id,team_id,player_id,period,touches) VALUES (2025,%s,%s,%s,'first_half',20)", (m_fam, t_h, p_ph))

        with tempfile.TemporaryDirectory() as td:
            # Missing minsPlayed column MUST fail closed and delete 0 rows!
            p_bad = Path(td) / "bad_stats.parquet"
            _write_parquet(p_bad, {"match_id": ["om_fam"], "player_id": ["op_ph_r2"]})
            with self.assertRaises(ValueError):
                ownership.purge_phantom_pms(self.db, p_bad, calc_conn=self.db, dry_run=False)
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.player_match_stats WHERE player_id = %s", (p_ph,)).fetchone()[0], 2)

            # Valid schema: m_fam (current omid) purged ONLY on player_stats (preserving PitchAPI advanced_players & player_halves!);
            # m_ret (retired omid ONLY) MUST NOT be attested or purged!
            p_ok = Path(td) / "ok_stats.parquet"
            _write_parquet(p_ok, {"match_id": ["om_fam", "om_ret_only"], "player_id": ["op_someone_else", "op_someone_else"], "minsPlayed": [90, 90]})
            rep_ph = ownership.purge_phantom_pms(self.db, p_ok, calc_conn=self.db, dry_run=False)
            self.assertEqual(rep_ph["purged"], 1)
            self.assertEqual(rep_ph["skipped_unattested"], 1)
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.player_match_stats WHERE match_id = %s AND player_id = %s", (m_fam, p_ph)).fetchone()[0], 0)
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.player_match_stats WHERE match_id = %s AND player_id = %s", (m_ret, p_ph)).fetchone()[0], 1)
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.player_match_advanced WHERE match_id = %s AND player_id = %s", (m_fam, p_ph)).fetchone()[0], 1, "PitchAPI advanced_players MUST be preserved!")
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.player_match_half_stats WHERE match_id = %s AND player_id = %s", (m_fam, p_ph)).fetchone()[0], 1, "PitchAPI player_halves MUST be preserved!")

        # 11b. merge_reep_zero_fact_stubs: real ReepIndex + agg.round_teams + agg.round_season_race + first_z preservation!
        p_o = self.db.execute("INSERT INTO core.players(name, birth_date, country_code) VALUES ('Karim Adel', '1999-04-10', 'EGY') RETURNING id").fetchone()[0]
        p_st = self.db.execute("INSERT INTO core.players(name, birth_date, country_code) VALUES ('Karim Adel', '1999-04-10', 'EGY') RETURNING id").fetchone()[0]
        self.db.execute(
            "INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('player','opta','op_ka',%s,true),('player','pitchapi','p_ka',%s,true),('player','transfermarkt','666101',%s,true)",
            (p_o, p_st, p_st),
        )
        m_ka = seed["m_psg_om"]
        self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,true,9)", (m_ka, t_h, p_o))
        self.db.execute(
            """INSERT INTO agg.league_rounds(competition_season_id, round_key, season_id, label, window_start, window_end, matches, played, excused, last_match_at, status)
               VALUES (%s, 'r1', 2025, 'Round 1', '2025-10-01T18:00:00Z', '2025-10-01T21:00:00Z', 1, 1, 0, '2025-10-01T21:00:00Z', 'closed') ON CONFLICT DO NOTHING""",
            (cs_id,),
        )
        self.db.execute(
            """INSERT INTO agg.round_teams(competition_season_id, round_key, slot, line, slot_role, formation, player_id, team_id, match_id, season_id, role, minutes, z)
               VALUES (%s, 'r1', 1, 3, 'ST', '4-3-3', %s, %s, %s, 2025, 'FW', 90, 1.85)""",
            (cs_id, p_o, t_h, m_ka),
        )
        self.db.execute(
            """INSERT INTO agg.round_season_race(competition_season_id, round_key, rank, player_id, team_id, z, matches, minutes)
               VALUES (%s, 'r1', 1, %s, %s, 1.85, 1, 90)""",
            (cs_id, p_o, t_h),
        )
        pwr_run_id = self.db.execute(
            "INSERT INTO agg.power_runs(kind, season_id, method_version, status) VALUES ('players', 2025, 'power-v1', 'published') RETURNING id"
        ).fetchone()[0]
        self.db.execute(
            """INSERT INTO agg.player_match_grades(season_id, match_id, player_id, award_season, team_id, role, minutes, z, first_z, run_id)
               VALUES (2025, %s, %s, 2025, %s, 'FW', 90, 1.85, 1.85, %s)""",
            (m_ka, p_o, t_h, pwr_run_id),
        )
        reep_idx = _make_real_reep_index({("player", "opta", "op_ka", "transfermarkt"): "666101"})
        rep_st = ownership.merge_reep_zero_fact_stubs(self.db, reep_index=reep_idx, calc_conn=self.db, dry_run=False)
        self.assertEqual(rep_st["merged"], 1)
        self.assertEqual(self.db.execute("SELECT count(*) FROM agg.round_teams WHERE player_id = %s", (p_o,)).fetchone()[0], 0)
        self.assertEqual(self.db.execute("SELECT count(*) FROM agg.round_teams WHERE player_id = %s", (p_st,)).fetchone()[0], 1)
        self.assertEqual(self.db.execute("SELECT count(*) FROM agg.round_season_race WHERE player_id = %s", (p_o,)).fetchone()[0], 0)
        self.assertEqual(self.db.execute("SELECT count(*) FROM agg.round_season_race WHERE player_id = %s", (p_st,)).fetchone()[0], 1)
        self.assertAlmostEqual(self.db.execute("SELECT first_z FROM agg.player_match_grades WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_ka, p_st)).fetchone()[0], 1.85, places=3)

    # ------------------------------------------------------------------
    # 12. Round 2 P0-5, P1-4, P1-5, P1-7, P1-8, P2-4, P2-5a: ingest/sync/xg hardening
    # ------------------------------------------------------------------
    def test_r2_p0_5_p1_4_p1_5_p1_7_p1_8_ingest_and_sync_hardening(self):
        self._reset_data()
        seed = self._seed_pitchapi_world()
        from vega import xg
        from vega.panna import ingest, reconcile, sync

        cs_id = seed["cs_ligue1"]
        t_h, t_a = seed["t_psg"], seed["t_om"]
        p_h = seed["p_dembele"]
        m_cur = seed["m_psg_om"]
        self.db.execute(
            """INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current)
               VALUES ('team','opta','ot_r2_h',%s,true),('team','opta','ot_r2_a',%s,true),
                      ('player','opta','op_r2_h',%s,true),
                      ('match','opta','om_r2_cur',%s,true),('match','opta','om_r2_ret',%s,false)""",
            (t_h, t_a, p_h, m_cur, m_cur),
        )
        with tempfile.TemporaryDirectory() as td:
            # P1-5: unknown type_id -> is_on_target IS NULL (not False!)
            p_sh = Path(td) / "opta_shot_events.parquet"
            _write_parquet(p_sh, {
                "match_id": ["om_r2_cur", "om_r2_cur"],
                "team_id": ["ot_r2_h", "ot_r2_h"],
                "player_id": ["op_r2_h", "op_r2_h"],
                "event_id": [1001.0, 1002.0],  # float-encoded integer event_ids!
                "minute": [20, 40], "second": [0, 0],
                "x": [88.5, 90.0], "y": [50.0, 50.0],
                "xg": [0.30, 0.20], "xgot": [0.40, None],
                "goalmouth_y": [50.0, 50.0], "goalmouth_z": [10.0, 10.0],
                "is_goal": [True, False], "type_id": [16, 99],
                "body_part": ["RightFoot", "RightFoot"], "situation": ["OpenPlay", "OpenPlay"],
                "is_own_goal": [False, False], "is_blocked": [False, False],
            })
            ingest.load_shot_events(self.db, p_sh, calc_conn=self.db)
            isot_99 = self.db.execute("SELECT is_on_target FROM core.shots WHERE match_id=%s AND provider_shot_key='1002'", (m_cur,)).fetchone()[0]
            self.assertIsNone(isot_99, "Unknown type_id MUST store is_on_target=NULL, not False!")

            # P0-5: missing required coord column MUST fail closed (not NULL-wipe!)
            p_missing = Path(td) / "missing_gy.parquet"
            _write_parquet(p_missing, {"match_id": ["om_r2_cur"], "event_id": ["1001"], "x": [88.5], "y": [50.0]})
            with self.assertRaises(ValueError):
                ingest.repair_shot_coords(self.db, p_missing, calc_conn=self.db)
            self.assertIsNotNone(self.db.execute("SELECT goal_crossed_y FROM core.shots WHERE match_id=%s AND provider_shot_key='1001'", (m_cur,)).fetchone()[0])

            # P0-5: retired key sharing event_id='1001' with wrong coords MUST NOT overwrite current match shot!
            self.db.execute("UPDATE core.shots SET x = 88.5, y = 50.0 WHERE match_id=%s AND provider_shot_key='1001'", (m_cur,))
            p_ret_col = Path(td) / "ret_col.parquet"
            _write_parquet(p_ret_col, {
                "match_id": ["om_r2_cur", "om_r2_ret"],
                "event_id": [1001.0, 1001.0],
                "x": [88.5, 10.0], "y": [50.0, 10.0],
                "xg": [0.30, 0.01], "goalmouth_y": [50.0, 50.0], "goalmouth_z": [10.0, 10.0],
            })
            rep_rc = ingest.repair_shot_coords(self.db, p_ret_col, calc_conn=self.db)
            self.assertEqual(rep_rc["rows_updated"], 1)
            self.assertAlmostEqual(self.db.execute("SELECT x FROM core.shots WHERE match_id=%s AND provider_shot_key='1001'", (m_cur,)).fetchone()[0], 92.925, places=3)

            # P2-4: goalmouth (0,0) fallback sweep + dry_run does not double-count in-file (0,0)
            self.db.execute("UPDATE core.shots SET goal_crossed_y = 0.0, goal_crossed_z = 0.0 WHERE match_id=%s AND provider_shot_key='1002'", (m_cur,))
            rep_gm0 = ingest.repair_shot_coords(self.db, p_ret_col, calc_conn=self.db)
            self.assertGreaterEqual(rep_gm0["sentinel_zeros_nulled"], 1)
            self.assertEqual(self.db.execute("SELECT goal_crossed_y, goal_crossed_z FROM core.shots WHERE match_id=%s AND provider_shot_key='1002'", (m_cur,)).fetchone(), (None, None))

            # P1-4: Delayed _drain_shots_agg_pending AFTER xg.refresh already rescored MUST NOT wipe fresh agg.shot_xg!
            model_id = self._seed_xg_model()
            xg.refresh(self.db, 2025)
            self.assertEqual(self.db.execute("SELECT count(*) FROM agg.shot_xg WHERE match_id = %s", (m_cur,)).fetchone()[0], 1)
            with self.db.transaction():
                with self.db.cursor() as cur:
                    ingest._record_shots_agg_pending_tx(cur, "delayed_drain_test", [(2025, m_cur)])
            # run_sync drains _shots_agg_pending at startup even with 0 assets to process!
            sync.run_sync(self.db, assets=[], calc_conn=self.db)
            self.assertEqual(self.db.execute("SELECT count(*) FROM agg.shot_xg WHERE match_id = %s", (m_cur,)).fetchone()[0], 1, "Delayed drain MUST preserve freshly rescored agg.shot_xg!")
            self.assertEqual(self.db.execute("SELECT count(*) FROM ops.panna_sync_state WHERE release_tag = '_shots_agg_pending'").fetchone()[0], 0)

            # P2-5a: single-season xg.refresh(2025) stays season-scoped; prune_orphan_shot_xg cleans cross-season 2024 orphan!
            self.db.execute("INSERT INTO core.seasons(id, label) VALUES (2024, '2024/2025') ON CONFLICT DO NOTHING")
            self.db.execute("SELECT core.ensure_season_partitions(2024)")
            cs_24 = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id) VALUES (%s, 2024) ON CONFLICT (competition_id, season_id) DO UPDATE SET season_id=2024 RETURNING id", (seed["c_ligue1"],)).fetchone()[0]
            m_24 = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2024,'2024-10-01','finished',%s,%s,1,0,'opta') RETURNING id", (cs_24, t_h, t_a)).fetchone()[0]
            self.db.execute("INSERT INTO agg.shot_xg(season_id,match_id,shot_no,xg,model_id) VALUES (2024,%s,88,0.15,%s)", (m_24, model_id))
            xg.refresh(self.db, 2025)
            self.assertEqual(self.db.execute("SELECT count(*) FROM agg.shot_xg WHERE season_id=2024 AND match_id=%s", (m_24,)).fetchone()[0], 1)
            pruned = xg.prune_orphan_shot_xg(self.db)
            self.assertEqual(pruned, 1)
            self.assertEqual(self.db.execute("SELECT count(*) FROM agg.shot_xg WHERE season_id=2024 AND match_id=%s", (m_24,)).fetchone()[0], 0)

            # P1-7: load_xmetrics duplicate player rows MUST NOT sum twice into team_xg!
            m_xm = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-10-09','finished',%s,%s,1,0,'opta') RETURNING id", (cs_id, t_h, t_a)).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('match','opta','om_xm_dup',%s)", (m_xm,))
            self.db.execute("INSERT INTO ops.family_provenance(match_id,family,provider) VALUES (%s,'team_stats','opta')", (m_xm,))
            p_xm = Path(td) / "opta_xmetrics_bymatch.parquet"
            _write_parquet(p_xm, {
                "match_id": ["om_xm_dup", "om_xm_dup"],
                "team_id": ["ot_r2_h", "ot_r2_h"],
                "player_id": ["op_r2_h", "op_r2_h"],
                "xg": [0.40, 0.55], "npxg": [0.40, 0.55], "xgot": [0.30, 0.50],
            })
            ingest.load_xmetrics(self.db, p_xm)
            tms_xm = self.db.execute("SELECT xg, xgot FROM core.team_match_stats WHERE season_id=2025 AND match_id=%s AND team_id=%s AND period='all'", (m_xm, t_h)).fetchone()
            self.assertAlmostEqual(tms_xm[0], 0.55, places=3, msg="Duplicate player row must use last value, not sum 0.40+0.55!")
            self.assertAlmostEqual(tms_xm[1], 0.50, places=3)

            # P1-8: load_lineups >11 with duplicate formation_place or sub holding formation_place=5 MUST NOT promote sub!
            m_lu = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-10-10','finished',%s,%s,1,0,'opta') RETURNING id", (cs_id, t_h, t_a)).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('match','opta','om_lu_dup_fp',%s)", (m_lu,))
            self.db.execute("INSERT INTO core.match_coverage(season_id,match_id) VALUES (2025,%s)", (m_lu,))
            lu_pids = [f"op_lu_{k}" for k in range(1, 14)]
            for k, opk in enumerate(lu_pids, start=1):
                pid_k = self.db.execute("INSERT INTO core.players(name) VALUES (%s) RETURNING id", (f"Lineup P{k}",)).fetchone()[0]
                self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('player','opta',%s,%s)", (opk, pid_k))
            p_lu = Path(td) / "opta_lineups.parquet"
            # 12 non-sub rows stamped is_starter=True + 1 Substitute row carrying formation_place=5 (duplicate 5!).
            # Sub MUST NEVER be promoted to is_starter=True!
            _write_parquet(p_lu, {
                "match_id": ["om_lu_dup_fp"] * 13,
                "team_id": ["ot_r2_h"] * 13,
                "player_id": lu_pids,
                "player_name": [f"Lineup P{k}" for k in range(1, 14)],
                "team_position": ["home"] * 13,
                "position": ["Midfielder"] * 12 + ["Substitute"],
                "shirt_number": list(range(1, 14)),
                "formation_place": [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, None, None, 5],
                "is_starter": [True] * 13,
                "minutes_played": [90] * 12 + [15],
                "sub_on_minute": [None] * 12 + [75],
            })
            ingest.load_lineups(self.db, p_lu, {}, {"FRA"})
            sub_is_st = self.db.execute(
                """SELECT lp.is_starter FROM core.lineup_players lp
                   JOIN core.provider_ids pi ON pi.entity_type='player' AND pi.provider='opta' AND pi.entity_id=lp.player_id
                   WHERE lp.match_id=%s AND pi.provider_key='op_lu_13'""",
                (m_lu,),
            ).fetchone()[0]
            self.assertFalse(sub_is_st, "Substitute row MUST NEVER be re-promoted by formation_place fallback!")

    # ------------------------------------------------------------------
    # 13. Round 2 P0-6, P0-7, P0-9, P1-6: lifecycle rewind guard, fetch_jobs revive, xmetrics cell-level, Store AET & legacy archive goals
    # ------------------------------------------------------------------
    def test_r2_p0_6_p0_7_p0_9_p1_6_lifecycle_xmetrics_and_store_hardening(self):
        self._reset_data()
        seed = self._seed_pitchapi_world()
        from vega import normalize
        from vega.panna import reconcile
        from vega.store import Store

        cs_id = seed["cs_ligue1"]
        c_id = seed["c_ligue1"]
        t_h, t_a = seed["t_psg"], seed["t_om"]
        # 13a. P0-6: Stale Opta Fixture (not_started) MUST NOT rewind finished PitchAPI dual match!
        m_fin = self.db.execute(
            "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-11-01','finished',%s,%s,3,1,'pitchapi') RETURNING id",
            (cs_id, t_h, t_a),
        ).fetchone()[0]
        self.db.execute(
            "INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','pitchapi','pm_fin_r2',%s,true),('match','opta','om_fin_r2',%s,true)",
            (m_fin, m_fin),
        )
        self.db.execute("INSERT INTO ops.family_provenance(match_id,family,provider) VALUES (%s,'summary','pitchapi')", (m_fin,))
        reconcile.reconcile_matches(
            self.db,
            [{
                "match_id": "om_fin_r2", "season_id": 2025, "competition": "EPL",
                "match_date": date(2025, 11, 1), "match_status": "Fixture",
                "home_team": "PSG", "away_team": "Roma", "home_team_id": "ot_h", "away_team_id": "ot_a",
                "home_score": None, "away_score": None, "home_score_ht": None, "away_score_ht": None,
                "venue_id": None, "venue_name": None, "venue_latitude": None, "venue_longitude": None,
                "venue_neutral": False, "referee_id": None, "referee_name": None, "attendance": None,
            }],
            {"EPL": c_id}, {"ot_h": t_h, "ot_a": t_a}, {2025},
        )
        st_fin = self.db.execute("SELECT status::text, home_score, away_score, source::text FROM core.matches WHERE id = %s", (m_fin,)).fetchone()
        self.assertEqual(st_fin, ("finished", 3, 1, "pitchapi"), "Stale Opta Fixture MUST NOT rewind finished PitchAPI match!")
        self.assertEqual(self.db.execute("SELECT provider::text FROM ops.family_provenance WHERE match_id=%s AND family='summary'", (m_fin,)).fetchone()[0], "pitchapi")

        # 13b. P0-6: unfreeze_unplayed_dual_matches revives 'failed' fetch_jobs (no 23505!) & cleans all-NULL advanced_players!
        m_stuck = self.db.execute(
            "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-11-02','not_started',%s,%s,2,0,'opta') RETURNING id",
            (cs_id, t_h, t_a),
        ).fetchone()[0]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','pitchapi','pm_st_r2',%s,true)", (m_stuck,))
        self.db.execute("INSERT INTO core.match_coverage(season_id,match_id,advanced_players) VALUES (2025,%s,'ok')", (m_stuck,))
        self.db.execute("INSERT INTO ops.family_provenance(match_id,family,provider) VALUES (%s,'summary','opta'),(%s,'advanced_players','opta')", (m_stuck, m_stuck))
        self.db.execute("INSERT INTO core.player_match_advanced(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,90)", (m_stuck, t_h, seed["p_dembele"]))
        self.db.execute("INSERT INTO ops.fetch_jobs(lane,family,entity_type,entity_id,state,last_error_code) VALUES ('score','summary','match',%s,'failed','HTTP_500')", (m_stuck,))
        rep_unf = reconcile.unfreeze_unplayed_dual_matches(self.db)
        self.assertEqual(rep_unf["unfrozen"], 1)
        self.assertEqual(rep_unf["empty_adv_prov_cleaned"], 1)
        self.assertEqual(self.db.execute("SELECT state::text FROM ops.fetch_jobs WHERE entity_type='match' AND entity_id=%s AND family='summary'", (m_stuck,)).fetchone()[0], "pending")
        self.assertEqual(self.db.execute("SELECT advanced_players::text FROM core.match_coverage WHERE season_id=2025 AND match_id=%s", (m_stuck,)).fetchone()[0], "pending")

        # 13c. P0-7: repair_zeroed_team_xmetrics: pm_xgot=0.0 MUST NOT mask sh_xgot=1.45, & non-zero xg=1.80 untouched!
        m_z = self.db.execute(
            "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-11-03','finished',%s,%s,2,0,'opta') RETURNING id",
            (cs_id, t_h, t_a),
        ).fetchone()[0]
        self.db.execute("INSERT INTO core.team_match_stats(season_id,match_id,team_id,period,xg,npxg,xgot) VALUES (2025,%s,%s,'all',1.80,1.50,0.0)", (m_z, t_h))
        self.db.execute("INSERT INTO core.opta_player_xmetrics(season_id,match_id,team_id,player_id,xg,npxg,xgot) VALUES (2025,%s,%s,%s,0.90,0.90,0.0)", (m_z, t_h, seed["p_dembele"]))
        self.db.execute("INSERT INTO core.player_match_stats(season_id,match_id,team_id,player_id,minutes_played,xg,npxg,xgot) VALUES (2025,%s,%s,%s,90,0.90,0.90,0.0)", (m_z, t_h, seed["p_dembele"]))
        self.db.execute("INSERT INTO core.shots(season_id,match_id,team_id,shot_no,provider_shot_key,period,minute,player_id,x,y,xg,xgot,outcome) VALUES (2025,%s,%s,1,'9001','first_half',10,%s,95,34,0.85,1.45,'goal')", (m_z, t_h, seed["p_dembele"]))
        rep_z = reconcile.repair_zeroed_team_xmetrics(self.db)
        self.assertEqual(rep_z["rows_repaired"], 1)
        xg_after, npxg_after, xgot_after = self.db.execute("SELECT xg, npxg, xgot FROM core.team_match_stats WHERE season_id=2025 AND match_id=%s AND team_id=%s AND period='all'", (m_z, t_h)).fetchone()
        self.assertAlmostEqual(xg_after, 1.80, places=3, msg="Non-zero xg MUST NOT be overwritten!")
        self.assertAlmostEqual(npxg_after, 1.50, places=3, msg="Non-zero npxg MUST NOT be overwritten!")
        self.assertAlmostEqual(xgot_after, 1.45, places=3, msg="pm_xgot=0.0 MUST fall back to sh_xgot=1.45!")

        # 13d. P1-6: Store.save_matches explicit None in home_score_90, not_started -> postponed, & equal 1-1 AET + penalties!
        store = Store(self.db)
        m_aet = self.db.execute(
            "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-11-04','finished',%s,%s,1,1,'opta') RETURNING id",
            (cs_id, t_h, t_a),
        ).fetchone()[0]
        m_pp = self.db.execute(
            "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,source) VALUES (%s,2025,'2025-11-05','not_started',%s,%s,'opta') RETURNING id",
            (cs_id, t_h, t_a),
        ).fetchone()[0]
        m_pen = self.db.execute(
            "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-11-06','finished',%s,%s,1,1,'opta') RETURNING id",
            (cs_id, t_h, t_a),
        ).fetchone()[0]
        self.db.execute(
            """INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current)
               VALUES ('match','pitchapi','pm_aet_r2',%s,true),('match','pitchapi','pm_pp_r2',%s,true),('match','pitchapi','pm_pen_r2',%s,true)""",
            (m_aet, m_pp, m_pen),
        )
        self.db.execute("INSERT INTO ops.family_provenance(match_id,family,provider) VALUES (%s,'summary','opta'),(%s,'summary','opta'),(%s,'summary','opta')", (m_aet, m_pp, m_pen))
        h_pa_k = self.db.execute("SELECT provider_key FROM core.provider_ids WHERE entity_type='team' AND provider='pitchapi' AND entity_id=%s", (t_h,)).fetchone()[0]
        a_pa_k = self.db.execute("SELECT provider_key FROM core.provider_ids WHERE entity_type='team' AND provider='pitchapi' AND entity_id=%s", (t_a,)).fetchone()[0]
        fam_aet = normalize.NormalizedFamily()
        fam_aet.add("matches", {
            "id": "pm_aet_r2", "match_date": date(2025, 11, 4), "status": "finished",
            "home_team_id": h_pa_k, "away_team_id": a_pa_k, "home_score": 2, "away_score": 1,
            "home_score_90": None, "away_score_90": None, "home_score_et": 2, "away_score_et": 1,
        })
        fam_aet.add("matches", {
            "id": "pm_pp_r2", "match_date": date(2025, 11, 5), "status": "postponed",
            "home_team_id": h_pa_k, "away_team_id": a_pa_k,
        })
        fam_aet.add("matches", {
            "id": "pm_pen_r2", "match_date": date(2025, 11, 6), "status": "finished",
            "home_team_id": h_pa_k, "away_team_id": a_pa_k, "home_score": 1, "away_score": 1,
            "home_penalty_score": 4, "away_penalty_score": 3,
        })
        store.save_matches(fam_aet, competition_season_id=cs_id)
        self.assertEqual(
            self.db.execute("SELECT home_score, away_score, home_score_90, away_score_90, home_score_et, away_score_et FROM core.matches WHERE id = %s", (m_aet,)).fetchone(),
            (2, 1, 1, 1, 2, 1),
            "Explicit None home_score_90 MUST STILL backfill 90-min Opta score (1, 1)!",
        )
        self.assertEqual(self.db.execute("SELECT status::text FROM core.matches WHERE id = %s", (m_pp,)).fetchone()[0], "postponed")
        self.assertEqual(
            self.db.execute("SELECT home_score_90, away_score_90, home_penalty_score, away_penalty_score FROM core.matches WHERE id = %s", (m_pen,)).fetchone(),
            (1, 1, 4, 3),
        )

        # 13e. P0-9: Store.save_family on legacy pre-Panna NULL-provenance match with protect_attested_archive_goals!
        self.db.execute("INSERT INTO core.seasons(id, label) VALUES (1964, '1964/1965') ON CONFLICT DO NOTHING")
        self.db.execute("SELECT core.ensure_season_partitions(1964)")
        cs_64 = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id) VALUES (%s, 1964) RETURNING id", (c_id,)).fetchone()[0]
        m_64 = self.db.execute(
            "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,archive_key,source) VALUES (%s,1964,'1964-10-01','finished',%s,%s,1,0,'r:test64','pitchapi') RETURNING id",
            (cs_64, t_h, t_a),
        ).fetchone()[0]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','pitchapi','pm_64',%s,true)", (m_64,))
        self.db.execute("INSERT INTO core.match_coverage(season_id,match_id) VALUES (1964,%s)", (m_64,))
        self.db.execute("INSERT INTO core.match_events(season_id,match_id,team_id,seq,event_type,minute,period,player_id) VALUES (1964,%s,%s,1,'goal',15,'first_half',%s)", (m_64, t_h, seed["p_dembele"]))
        self.db.execute(
            "INSERT INTO core.archive_match_attestations(season_id,match_id,canonical_key,former_key,canonical_date,authority_key,proof_sha256,proof) VALUES (1964,%s,'r:test64','g:old64','1964-10-01','auth:64',repeat('a',64),'{}'::jsonb)",
            (m_64,),
        )
        p_pa_k = self.db.execute("SELECT provider_key FROM core.provider_ids WHERE entity_type='player' AND provider='pitchapi' AND entity_id=%s", (seed["p_dembele"],)).fetchone()[0]
        ev_batch = normalize.NormalizedFamily(coverage="ok")
        ev_batch.add("match_events", {"team_id": h_pa_k, "seq": 1, "event_type": "goal", "minute": 15, "period": "first_half", "player_id": p_pa_k})
        from vega.store import digest
        self.db.execute(
            "INSERT INTO ops.family_state(match_id,family,fingerprint,status) VALUES (%s,'events',%s,'ok')",
            (m_64, digest(ev_batch)),
        )
        # No row in ops.family_provenance (legacy pre-Panna!): unchanged replay MUST NOT run DELETE & trigger protect_attested_archive_goals!
        changed_64 = store.save_family(m_64, "events", ev_batch)
        self.assertFalse(changed_64)
        self.assertEqual(self.db.execute("SELECT provider::text FROM ops.family_provenance WHERE match_id=%s AND family='events'", (m_64,)).fetchone()[0], "pitchapi")

    # ------------------------------------------------------------------
    # 14. Round 2 P0-8, P1-2, P1-9, P1-10, P1-11, P1-12d: split-tx rollback, archive standings, Reep rebind/error, forecast race
    # ------------------------------------------------------------------
    def test_r2_p0_8_p1_2_p1_9_p1_10_p1_11_team_agg_reep_and_forecast(self):
        self._reset_data()
        seed = self._seed_pitchapi_world()
        from vega import forecast
        from vega.panna import reconcile
        from vega.sources import identity

        cs_id = seed["cs_ligue1"]
        c_id = seed["c_ligue1"]
        t_surv, t_other = seed["t_psg"], seed["t_om"]
        # 14a. P0-8: identity.merge_teams(..., calc_conn=calc_conn) rolled back MUST NOT wipe active team's agg.standings!
        t_active = self.db.execute("INSERT INTO core.teams(name) VALUES ('Active Club Rollback') RETURNING id").fetchone()[0]
        self.db.execute("INSERT INTO agg.standings(competition_season_id,team_id,position,played,won,drawn,lost,goals_for,goals_against,points) VALUES (%s,%s,3,5,3,1,1,9,4,10)", (cs_id, t_active))
        with psycopg.connect(DSN, autocommit=True) as calc_conn:
            try:
                with self.db.transaction():
                    cols = identity.team_columns(self.db, [t_active])
                    identity.merge_teams(self.db, [(t_active, t_surv, "openfootball", "Active Club Rollback")], cols, calc_conn=calc_conn)
                    raise RuntimeError("FORCE_ROLLBACK")
            except RuntimeError:
                pass
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM agg.standings WHERE competition_season_id=%s AND team_id=%s", (cs_id, t_active)).fetchone()[0],
                1,
                "Rolled-back merge MUST NEVER permanently wipe active team's agg.standings via calc_conn!",
            )
            # Active team_id passed directly to purge_merged_team_agg MUST also be refused!
            rep_act = reconcile.purge_merged_team_agg(self.db, calc_conn, team_ids=[t_active], rebuild_historical=False)
            self.assertEqual(rep_act["rows_deleted"], 0)
            self.assertEqual(self.db.execute("SELECT count(*) FROM agg.standings WHERE competition_season_id=%s AND team_id=%s", (cs_id, t_active)).fetchone()[0], 1)

        # 14b. P0-8: <2021 archive edition with unaffected club lacking core.matches MUST NOT be wiped by STANDINGS_STALE_SQL!
        self.db.execute("INSERT INTO core.seasons(id, label) VALUES (2019, '2019/2020') ON CONFLICT DO NOTHING")
        self.db.execute("SELECT core.ensure_season_partitions(2019)")
        cs_19 = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id, archive_key) VALUES (%s, 2019, 'arch:2019') RETURNING id", (c_id,)).fetchone()[0]
        t_arch_dup = self.db.execute("INSERT INTO core.teams(name, merged_into) VALUES ('Arch Dup', %s) RETURNING id", (t_surv,)).fetchone()[0]
        t_arch_innocent = self.db.execute("INSERT INTO core.teams(name) VALUES ('Innocent Archive Club') RETURNING id").fetchone()[0]
        self.db.execute(
            """INSERT INTO agg.standings(competition_season_id,team_id,position,played,won,drawn,lost,goals_for,goals_against,points)
               VALUES (%s,%s,1,38,25,8,5,70,30,83),(%s,%s,2,38,24,7,7,68,35,79)""",
            (cs_19, t_arch_dup, cs_19, t_arch_innocent),
        )
        rep_19 = reconcile.purge_merged_team_agg(self.db, self.db, rebuild_historical=True)
        self.assertEqual(self.db.execute("SELECT count(*) FROM agg.standings WHERE competition_season_id=%s AND team_id=%s", (cs_19, t_arch_innocent)).fetchone()[0], 1, "Innocent <2021 archive club MUST NOT be wiped!")
        self.assertEqual(self.db.execute("SELECT count(*) FROM agg.standings WHERE competition_season_id=%s AND team_id=%s", (cs_19, t_arch_dup)).fetchone()[0], 0)
        self.assertEqual(self.db.execute("SELECT count(*) FROM agg.standings WHERE competition_season_id=%s AND team_id=%s", (cs_19, t_surv)).fetchone()[0], 1, "Survivor should inherit archive standing row!")

        # 14c. P1-2: _rebind_reep_links_safe MUST propagate DB errors (not swallow DeadlockDetected!)
        #      AND _execute_match_merges MUST rebind (not supersede) ops.reep_links onto c_mid!
        with patch("vega.panna.reep.rebind_reep_links_on_merge", side_effect=psycopg.errors.DeadlockDetected("boom")):
            with self.assertRaises(psycopg.errors.DeadlockDetected):
                reconcile._rebind_reep_links_safe(self.db, "team", 1, 2)

        m_canon = seed["m_psg_om"]
        c_ed, c_md, c_hs, c_as = self.db.execute("SELECT competition_season_id, match_date, home_score, away_score FROM core.matches WHERE id = %s", (m_canon,)).fetchone()
        m_dup = self.db.execute(
            "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,%s,'finished',%s,%s,%s,%s,'opta') RETURNING id",
            (c_ed, c_md, t_surv, t_other, c_hs, c_as),
        ).fetchone()[0]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','opta','om_dup_reep',%s,true)", (m_dup,))
        self.db.execute(
            """INSERT INTO ops.reep_links(entity_type, entity_id, target_provider, target_key, reep_id, direction, anchor_provider, anchor_key, anchor_tier, release_stamp, release_sha256, status)
               VALUES ('match', %s, 'opta', 'om_dup_reep', 'reep:match:99', 'forward', 'pitchapi', 'pm_dup_reep', 'tier0a', '2026-11-23.1', repeat('b', 64), 'active')""",
            (m_dup,),
        )
        reconcile.repair_duplicate_entities(self.db, calc_conn=self.db, dry_run=False)
        reep_m_row = self.db.execute("SELECT entity_id, status FROM ops.reep_links WHERE entity_type='match' AND target_key='om_dup_reep'").fetchone()
        self.assertEqual(reep_m_row, (m_canon, "active"), "Fixture merge MUST rebind ops.reep_links onto survivor c_mid as active!")

        # 14d. P1-9: identity.correct_sides still repairs Mig-188 children when core.matches side is already right!
        t_wrong = self.db.execute("INSERT INTO core.teams(name) VALUES ('Barcelona SC') RETURNING id").fetchone()[0]
        t_right = self.db.execute("INSERT INTO core.teams(name) VALUES ('FC Barcelona') RETURNING id").fetchone()[0]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('team','pitchapi','t_2fucJi',%s),('team','pitchapi','t_32jSEF',%s)", (t_wrong, t_right))
        t_opp = self.db.execute("INSERT INTO core.teams(id, name) VALUES (4710, 'Real Madrid') ON CONFLICT (id) DO UPDATE SET name='Real Madrid' RETURNING id").fetchone()[0]
        m_cdr = self.db.execute(
            "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_team_name,away_team_name,home_score,away_score,source) VALUES (%s,2025,'2025-04-26','finished',%s,%s,'FC Barcelona','Real Madrid',3,2,'openfootball') RETURNING id",
            (cs_id, t_right, t_opp),
        ).fetchone()[0]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('match','openfootball','copa-del-rey-archive:2024/2025:2025-04-26|FC Barcelona|Real Madrid|',%s)", (m_cdr,))
        self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,90)", (m_cdr, t_wrong, seed["p_dembele"]))
        identity.correct_sides(self.db)
        self.assertEqual(self.db.execute("SELECT team_id FROM core.opta_lineup_details WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_cdr, seed["p_dembele"])).fetchone()[0], t_right)

        # 14e. P1-9b: uefa.reconcile_teams MUST NOT corrupt Mig-188 children where target is NOT a match participant!
        from vega.sources import uefa
        t_uefa_only = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('PSG', 'FRA') RETURNING id").fetchone()[0]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('team','uefa','uefa_psg_r2',%s)", (t_uefa_only,))
        m_uefa_iso = self.db.execute(
            "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-11-12','finished',%s,%s,1,0,'opta') RETURNING id",
            (cs_id, t_uefa_only, t_other),
        ).fetchone()[0]
        self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,90)", (m_uefa_iso, t_uefa_only, seed["p_dembele"]))
        self.assertEqual(uefa.reconcile_teams(self.db, calc_conn=None), 1)
        # Match still has home_team_id=t_uefa_only (target t_surv is NOT a participant), so Mig-188 row MUST keep t_uefa_only!
        self.assertEqual(
            self.db.execute("SELECT team_id FROM core.opta_lineup_details WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_uefa_iso, seed["p_dembele"])).fetchone()[0],
            t_uefa_only,
            "uefa.reconcile_teams MUST NOT rewrite Mig-188 rows when target is not a match participant!",
        )

        # 14f. P1-11: forecast.refresh stages & JOINs core.matches inside publish tx so mid-run deleted fixture cannot resurrect!
        m_fc_keep = self.db.execute(
            "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,source) VALUES (%s,2025,'2026-05-01','not_started',%s,%s,'pitchapi') RETURNING id",
            (cs_id, t_surv, t_other),
        ).fetchone()[0]
        m_fc_del = self.db.execute(
            "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,source) VALUES (%s,2025,'2026-05-02','not_started',%s,%s,'pitchapi') RETURNING id",
            (cs_id, t_other, t_surv),
        ).fetchone()[0]
        elo_run = self.db.execute(
            "INSERT INTO agg.power_runs(kind, season_id, method_version, status) VALUES ('elo', 2025, 'elo-v1', 'published') RETURNING id"
        ).fetchone()[0]
        self.db.execute(
            """INSERT INTO agg.team_power(season_id, team_id, scope, elo, elo_change, matches, rank, run_id)
               VALUES (2025, %s, 'clubs', 1750.0, 0.0, 10, 1, %s), (2025, %s, 'clubs', 1650.0, 0.0, 10, 2, %s)
               ON CONFLICT (season_id, team_id) DO UPDATE SET elo=EXCLUDED.elo""",
            (t_surv, elo_run, t_other, elo_run),
        )
        def _fit_and_delete_fixture(_observed):
            # Simulate concurrent fixture merge/delete occurring between forecast read snapshot and publish tx!
            with psycopg.connect(DSN, autocommit=True) as other_conn:
                other_conn.execute("DELETE FROM core.matches WHERE id = %s", (m_fc_del,))
            return {"matches": 50, "home": (0.3, 0.8), "away": (0.0, 0.7), "rho": -0.05}
        with patch("vega.forecast.fit", side_effect=_fit_and_delete_fixture):
            forecast.refresh(self.db, 2025)
        self.assertEqual(self.db.execute("SELECT count(*) FROM agg.match_forecasts WHERE match_id = %s", (m_fc_keep,)).fetchone()[0], 1)
        self.assertEqual(self.db.execute("SELECT count(*) FROM agg.match_forecasts WHERE match_id = %s", (m_fc_del,)).fetchone()[0], 0, "Mid-run deleted fixture MUST NOT resurrect in agg.match_forecasts!")

        # 14g. P1-12d: repair_phase3_cleanup reports explicit 'skipped' when reep_index is None!
        rep_p3 = reconcile.repair_phase3_cleanup(self.db, calc_conn=self.db, dry_run=True)
        self.assertEqual(rep_p3.get("residual3a_reep_stubs", {}).get("status"), "skipped")

    # ------------------------------------------------------------------
    # 15. Round 2 P1-3, P2-1: Pass 2 circular overlap veto, Mode C NULL DOB clear, Pass 3 stale alias delete, Case 3 ordinal preservation
    # ------------------------------------------------------------------
    def test_r2_p1_3_p2_1_ownership_pass2_modec_pass3_case3(self):
        self._reset_data()
        seed = self._seed_pitchapi_world()
        from vega.panna import ownership

        cs_id = seed["cs_ligue1"]
        t_h, t_a = seed["t_psg"], seed["t_om"]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('team','opta','ot_r2_c3',%s)", (t_h,))
        # 15a. P1-3: Pass 3 Matias Moreno + stale 'Mariano Moreno' MUST delete stale entity_name before merging!
        p_mm_p = self.db.execute("INSERT INTO core.players(name, birth_date, country_code) VALUES ('Matías Moreno', '2003-09-24', 'ARG') RETURNING id").fetchone()[0]
        p_mm_po = self.db.execute("INSERT INTO core.players(name, birth_date, country_code) VALUES ('Matías Moreno', '2003-09-24', 'ARG') RETURNING id").fetchone()[0]
        self.db.execute(
            "INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('player','pitchapi','p_mm_r2_a',%s,true),('player','pitchapi','p_mm_r2_b',%s,true),('player','opta','op_mm_r2',%s,true)",
            (p_mm_p, p_mm_po, p_mm_po),
        )
        self.db.execute(
            "INSERT INTO core.entity_names(entity_type,entity_id,name,normalized,kind,source) VALUES ('player',%s,'Matías Moreno','matias moreno','source_spelling','pitchapi'),('player',%s,'Mariano Moreno','mariano moreno','source_spelling','pitchapi')",
            (p_mm_po, p_mm_po),
        )
        for i in range(10):
            mid_mm = self.db.execute(
                "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,%s,'finished',%s,%s,1,0,'opta') RETURNING id",
                (cs_id, date(2025, 9, 1 + i), t_h, t_a),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,true,4),(2025,%s,%s,%s,true,4)", (mid_mm, t_h, p_mm_p, mid_mm, t_h, p_mm_po))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,minutes_played,opta_player_key) VALUES (2025,%s,%s,%s,90,'op_mm_r2')", (mid_mm, t_h, p_mm_po))

        # 15b. P1-3: Pass 2 circular overlap veto — wrong TM on cand with ONLY Opta-owned lineups MUST NOT self-corroborate!
        p_circ_c = self.db.execute("INSERT INTO core.players(name, birth_date) VALUES ('Lucas Silva', '1999-05-05') RETURNING id").fetchone()[0]
        p_circ_w = self.db.execute("INSERT INTO core.players(name, birth_date) VALUES ('Diego Costa', '1995-03-03') RETURNING id").fetchone()[0]
        self.db.execute(
            "INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('player','pitchapi','p_circ_c',%s,true),('player','opta','op_circ_c',%s,true),('player','transfermarkt','888001',%s,true),('player','opta','op_circ_w',%s,true)",
            (p_circ_c, p_circ_c, p_circ_c, p_circ_w),
        )
        self.db.execute("INSERT INTO core.provider_players(provider,provider_key,name,birth_date,read_on) VALUES ('transfermarkt','888001','Wrong Homonym','1980-01-01','2026-01-01')")
        lu_rows = self._empty_lu()
        # 3 matches where cand appears ONLY in Opta-owned lineups (circular!), plus 1 contaminated match with witness
        for i in range(3):
            mid_co = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,%s,'finished',%s,%s,1,0,'opta') RETURNING id", (cs_id, date(2025, 10, 1 + i), t_h, t_a)).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','pitchapi',%s,%s,true),('match','opta',%s,%s,true)", (f"pm_co_{i}", mid_co, f"om_co_{i}", mid_co))
            self.db.execute("INSERT INTO ops.family_provenance(match_id,family,provider) VALUES (%s,'lineups','opta')", (mid_co,))
            self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,true,8)", (mid_co, t_h, p_circ_c))
            for k in range(11):
                lu_rows["match_id"].append(f"om_co_{i}")
                lu_rows["team_id"].append("ot_r2_c3")
                lu_rows["player_id"].append("op_circ_c" if k == 0 else f"op_co_f_{k}")
                lu_rows["player_name"].append("Lucas Silva" if k == 0 else f"Fill {k}")
                lu_rows["shirt_number"].append(8 if k == 0 else 30 + k)
                lu_rows["is_starter"].append(True)
                lu_rows["minutes_played"].append(90)
                lu_rows["formation_place"].append(k + 1)
        mid_cont = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-10-15','finished',%s,%s,1,0,'opta') RETURNING id", (cs_id, t_h, t_a)).fetchone()[0]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','opta','om_cont_circ',%s,true)", (mid_cont,))
        self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,true,8),(2025,%s,%s,%s,true,8)", (mid_cont, t_h, p_circ_c, mid_cont, t_h, p_circ_w))
        self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,90),(2025,%s,%s,%s,90)", (mid_cont, t_h, p_circ_c, mid_cont, t_h, p_circ_w))
        for k in range(11):
            lu_rows["match_id"].append("om_cont_circ")
            lu_rows["team_id"].append("ot_r2_c3")
            lu_rows["player_id"].append("op_circ_w" if k == 0 else f"op_cw_f_{k}")
            lu_rows["player_name"].append("Diego Costa" if k == 0 else f"Fill {k}")
            lu_rows["shirt_number"].append(8 if k == 0 else 30 + k)
            lu_rows["is_starter"].append(True)
            lu_rows["minutes_played"].append(90)
            lu_rows["formation_place"].append(k + 1)

        with tempfile.TemporaryDirectory() as td:
            p_pl = Path(td) / "opta_players.parquet"
            p_lu = Path(td) / "opta_lineups.parquet"
            _write_parquet(p_pl, {
                "player_id": ["op_mm_r2", "op_circ_c", "op_circ_w"],
                "player_name": ["M. Moreno", "L. Silva", "D. Costa"],
                "first_name": ["Matías", "Lucas", "Diego"],
                "last_name": ["Moreno", "Silva", "Costa"],
                "date_of_birth": ["2003-09-24", "1999-05-05", "1995-03-03"],
                "nationality": ["ARG", "BRA", "ESP"],
                "height": [185.0, 180.0, 182.0],
            })
            _write_parquet(p_lu, lu_rows)
            rep_o = ownership.repair_player_ownership(self.db, opta_players_path=p_pl, opta_lineups_path=p_lu, calc_conn=self.db, dry_run=False)
            self.assertEqual(rep_o["dual_pitchapi_merged"], 1)
            # Stale 'Mariano Moreno' MUST NOT survive on merged survivor!
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM core.entity_names WHERE entity_type='player' AND normalized='mariano moreno'").fetchone()[0],
                0,
                "Stale Pass 3 alias 'Mariano Moreno' MUST be deleted before merge!",
            )
            # Circular Opta-owned lineups MUST NOT corroborate p_circ_c in Pass 2!
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM core.lineup_players WHERE match_id=%s AND player_id=%s", (mid_cont, p_circ_c)).fetchone()[0],
                1,
                "Pass 2 MUST NOT treat Opta-owned lineups as independent PitchAPI overlap!",
            )

        # 15c. P2-1: Case 3 _apply_joint_opta_parquet_tx preserves chronological ordinal for matched event_ids!
        m_c3 = seed["m_psg_om"]
        p_c3_a = seed["p_dembele"]
        p_c3_b = seed["p_greenwood"]
        p_c3_other = self.db.execute("INSERT INTO core.players(name) VALUES ('Third Party') RETURNING id").fetchone()[0]
        self.db.execute(
            """INSERT INTO core.match_actions(event_id,match_id,ordinal,team_id,player_id,season_id,type_code,period_code,minute,second,outcome_code)
               VALUES (901,%s,1,%s,%s,2025,1,1,10,0,1),
                      (902,%s,2,%s,%s,2025,1,1,15,0,1),
                      (903,%s,3,%s,%s,2025,1,1,20,0,1)""",
            (m_c3, t_h, p_c3_a, m_c3, t_h, p_c3_other, m_c3, t_h, p_c3_b),
        )
        with self.db.transaction():
            with self.db.cursor() as cur:
                ownership._apply_joint_opta_parquet_tx(
                    cur,
                    [(2025, m_c3, {
                        "mode": "opta_parquet",
                        "needs_ma": True, "needs_ev": False, "needs_sh": False,
                        "pq_ma": [
                            (901, "ot_r2_c3", "op_c3_a", 50.0, 50.0, 60.0, 50.0, 1, 1, 10, 0, 1, None),
                            (903, "ot_r2_c3", "op_c3_b", 60.0, 50.0, 70.0, 50.0, 1, 1, 20, 0, 1, None),
                        ],
                        "pq_ev": [], "pq_sh": [],
                    })],
                    p_c3_a, p_c3_b, p_c3_a, "op_c3_a", {"op_c3_b"}, {"ot_r2_c3": t_h},
                    is_po_vs_po=False, c_hist_okeys=set(),
                )
        ords = dict(self.db.execute("SELECT event_id, ordinal FROM core.match_actions WHERE season_id=2025 AND match_id=%s", (m_c3,)).fetchall())
        self.assertEqual(ords, {901: 1, 902: 2, 903: 3}, f"Case 3 match_actions MUST preserve chronological ordinals, got {ords}!")

    # ------------------------------------------------------------------
    # 16. Round 3: R2-P0-1, R2-P0-3, R2-P0-4, R2-P1-3a, R2-P1-5, R2-P1-6, R2-P2-1, R2-P2-3
    # ------------------------------------------------------------------
    def test_r3_p0_1_p0_3_p0_4_p1_5_p1_6_p2_1_p2_3_ownership_hardening(self):
        self._reset_data()
        seed = self._seed_pitchapi_world()
        from vega.panna import ownership

        cs_id = seed["cs_ligue1"]
        t_h, t_a = seed["t_psg"], seed["t_om"]
        m_ref = seed["m_psg_om"]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('team','opta','ot_r3_h',%s)", (t_h,))

        # 16a. R2-P0-1: opta_player_stats.parquet with all minsPlayed=NULL MUST NOT attest omid or delete candidate!
        m_nullm = self.db.execute(
            "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-11-18','finished',%s,%s,1,0,'opta') RETURNING id",
            (cs_id, t_h, t_a),
        ).fetchone()[0]
        p_nullm = self.db.execute("INSERT INTO core.players(name) VALUES ('Null Mins Player') RETURNING id").fetchone()[0]
        self.db.execute(
            "INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','opta','om_r3_nullm',%s,true),('player','opta','op_r3_nullm',%s,true)",
            (m_nullm, p_nullm),
        )
        self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,0)", (m_nullm, t_h, p_nullm))
        self.db.execute("INSERT INTO core.player_match_stats(season_id,match_id,team_id,player_id,minutes_played,goals) VALUES (2025,%s,%s,%s,90,0)", (m_nullm, t_h, p_nullm))
        with tempfile.TemporaryDirectory() as td:
            p_ps = Path(td) / "opta_player_stats_nullm.parquet"
            _write_parquet(p_ps, {"match_id": ["om_r3_nullm"], "player_id": ["op_r3_nullm"], "minsPlayed": [None]})
            rep_nm = ownership.purge_phantom_pms(self.db, opta_player_stats_path=p_ps, calc_conn=self.db, dry_run=False)
        self.assertEqual(rep_nm["purged"], 0, "All-NULL minsPlayed row MUST NOT attest match and purge actionless player!")
        self.assertEqual(rep_nm["skipped_unattested"], 1)
        self.assertEqual(self.db.execute("SELECT count(*) FROM core.player_match_stats WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_nullm, p_nullm)).fetchone()[0], 1)

        # 16b. R2-P0-3 + R2-P0-4: repair_stranded_merged_pfo non-TM guard, relock retry (not break!), partial review closure, & core.player_suspensions!
        # (i) Non-TM observation colliding with TM numeric key MUST NOT trigger TM conflict/history delete!
        p_ntm_s = self.db.execute("INSERT INTO core.players(name, birth_date) VALUES ('NonTM Surv', '2004-04-04') RETURNING id").fetchone()[0]
        p_ntm_d = self.db.execute("INSERT INTO core.players(name, merged_into) VALUES ('NonTM Dup', %s) RETURNING id", (p_ntm_s,)).fetchone()[0]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('player','transfermarkt','777888',%s,true)", (p_ntm_s,))
        self.db.execute(
            """INSERT INTO core.player_fact_observations(source, source_player_id, player_id, source_url, observed_on, birth_date)
               VALUES ('wikidata', '999111', %s, 'https://wd/999111', '2026-01-01', '1988-01-01'),
                      ('wikidata', '777888', %s, 'https://wd/777888', '2026-01-01', '2004-04-04')""",
            (p_ntm_s, p_ntm_d),
        )
        self.db.execute(
            "INSERT INTO core.player_suspensions(player_id, label, start_date, end_date, competition_code, source, as_of) VALUES (%s, 'Red card', '2010-05-01', '2010-05-08', 'FR1', 'transfermarkt', '2026-01-01')",
            (p_ntm_s,),
        )
        # (ii) Real TM conflict where other_pid shifts BEFORE lock (triggering relock loop!) + pre-career suspension cleanup + second stranded source keeping review pending!
        p_rl_s = self.db.execute("INSERT INTO core.players(name, birth_date) VALUES ('Relock Young', '2004-06-15') RETURNING id").fetchone()[0]
        p_rl_d = self.db.execute("INSERT INTO core.players(name, merged_into) VALUES ('Relock Dup', %s) RETURNING id", (p_rl_s,)).fetchone()[0]
        p_rl_o = self.db.execute("INSERT INTO core.players(name, birth_date) VALUES ('Relock Old', '1985-03-01') RETURNING id").fetchone()[0]
        self.db.execute(
            "INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('player','transfermarkt','555200',%s,true),('player','transfermarkt','555100',%s,true)",
            (p_rl_s, p_rl_o),
        )
        self.db.execute(
            """INSERT INTO core.player_fact_observations(source, source_player_id, player_id, source_url, observed_on, birth_date)
               VALUES ('transfermarkt', '555100', %s, 'https://tm/555100', '2026-01-01', '1985-03-01'),
                      ('transfermarkt', '555200', %s, 'https://tm/555200', '2026-01-01', '2004-06-15'),
                      ('wikidata', 'Q12345', %s, 'https://wd/Q12345', '2026-01-01', '2004-06-15'),
                      ('wikidata', 'Q99999', %s, 'https://wd/Q99999', '2026-01-01', '2004-06-15')""",
            (p_rl_s, p_rl_d, p_rl_d, p_rl_s),
        )
        self.db.execute(
            "INSERT INTO core.player_suspensions(player_id, label, start_date, end_date, competition_code, source, as_of) VALUES (%s, 'Old Homonym Ban', '2008-09-01', '2008-09-15', 'FR1', 'transfermarkt', '2026-01-01')",
            (p_rl_s,),
        )
        self.db.execute(
            """INSERT INTO ops.identity_review(entity_type, provider, provider_key, provider_name, candidate_entity_ids, reason, status)
               VALUES ('player', 'transfermarkt', %s, 'Relock Dup', %s, 'CONFLICTING_HISTORY_VALUE', 'pending')""",
            (f"pfo_conflict:{p_rl_d}", sorted([p_rl_s, p_rl_d])),
        )
        # Force live_other_pid discovery inside tx (simulate concurrent TM rebinding after pre-scan!)
        # We temporarily deactivate p_rl_o's TM key before call and re-activate inside tx via a thin proxy?
        # Even simpler: insert a second TM holder with lower id only visible inside the tx by running on a pre-existing row:
        # Actually simulate exact Probe 1: deactivate p_rl_o before pre-scan is tricky without mocking; instead wrap conn.execute once!
        orig_exec = self.db.execute
        flipped = {"done": False}
        def _flip_on_prescan(sql_q, params=None, *a, **kw):
            res = orig_exec(sql_q, params, *a, **kw)
            if not flipped["done"] and isinstance(sql_q, str) and "provider_key = %s AND pi.is_current AND pi.entity_id <> %s" in sql_q and params == ("555100", p_rl_s):
                flipped["done"] = True
                # Return empty on pre-scan so other_pid=None, then real cur.execute inside lock discovers p_rl_o!
                class _Empty:
                    def fetchone(self_inner): return None
                return _Empty()
            return res
        with patch.object(self.db, "execute", side_effect=_flip_on_prescan):
            rep_pfo = ownership.repair_stranded_merged_pfo(self.db, dry_run=False)
        # Non-TM survivor's wikidata obs & suspension MUST be untouched!
        self.assertEqual(self.db.execute("SELECT source_player_id FROM core.player_fact_observations WHERE source='wikidata' AND player_id=%s", (p_ntm_s,)).fetchone(), ("999111",))
        self.assertEqual(self.db.execute("SELECT count(*) FROM core.player_suspensions WHERE player_id=%s", (p_ntm_s,)).fetchone()[0], 1)
        # Relock retry MUST succeed (repaired >= 1), move '555100' to p_rl_o, move '555200' to p_rl_s, AND purge 2008 suspension!
        self.assertGreaterEqual(rep_pfo["repaired"], 1, f"Relock MUST retry (continue, not break!), got {rep_pfo}")
        self.assertEqual(self.db.execute("SELECT source_player_id FROM core.player_fact_observations WHERE source='transfermarkt' AND player_id=%s", (p_rl_s,)).fetchone(), ("555200",))
        self.assertEqual(self.db.execute("SELECT source_player_id FROM core.player_fact_observations WHERE source='transfermarkt' AND player_id=%s", (p_rl_o,)).fetchone(), ("555100",))
        self.assertEqual(self.db.execute("SELECT count(*) FROM core.player_suspensions WHERE player_id=%s", (p_rl_s,)).fetchone()[0], 0, "Pre-career wrong-homonym suspension MUST be purged!")
        # Because wikidata Q12345 is still stranded on p_rl_d, pfo_conflict:{p_rl_d} MUST stay pending!
        self.assertEqual(
            self.db.execute("SELECT status FROM ops.identity_review WHERE provider_key=%s", (f"pfo_conflict:{p_rl_d}",)).fetchone()[0],
            "pending",
            "pfo_conflict review MUST remain pending while another source row is still stranded on dup_pid!",
        )

        # 16c. R2-P0-4: _cleanup_wrong_homonym_tm_history_tx preserves distinct source_key transfers, coalesces matching source_key, and moves/deletes suspensions!
        p_tm_from = self.db.execute("INSERT INTO core.players(name) VALUES ('TM From') RETURNING id").fetchone()[0]
        p_tm_to = self.db.execute("INSERT INTO core.players(name) VALUES ('TM To') RETURNING id").fetchone()[0]
        # Two DISTINCT non-NULL source_keys sharing identical date/teams/kind + one SAME source_key with NULL fee_eur on target!
        self.db.execute(
            """INSERT INTO core.player_transfers(player_id, transfer_date, from_team_id, to_team_id, kind, fee_eur, source, as_of, source_key)
               VALUES (%s, '2024-07-01', %s, %s, 'transfer', 1000000, 'transfermarkt', '2026-01-01', 'tm_sk_A'),
                      (%s, '2024-07-01', %s, %s, 'transfer', 2000000, 'transfermarkt', '2026-01-01', 'tm_sk_B'),
                      (%s, '2023-07-01', %s, %s, 'loan', NULL, 'transfermarkt', '2026-01-01', 'tm_sk_SHARED'),
                      (%s, '2023-07-01', %s, %s, 'loan', 500000, 'transfermarkt', '2026-01-01', 'tm_sk_SHARED')""",
            (p_tm_to, t_h, t_a, p_tm_from, t_h, t_a, p_tm_to, t_h, t_a, p_tm_from, t_h, t_a),
        )
        self.db.execute(
            """INSERT INTO core.player_suspensions(player_id, label, start_date, end_date, competition_code, source, as_of)
               VALUES (%s, 'Yellow card ban', '2024-09-01', '2024-09-05', 'FR1', 'transfermarkt', '2026-01-01')""",
            (p_tm_from,),
        )
        with self.db.transaction():
            with self.db.cursor() as cur:
                ownership._cleanup_wrong_homonym_tm_history_tx(cur, p_tm_from, p_tm_to, ["tm_mv_1"], move_to_target=True)
        to_skeys = {r[0]: r[1] for r in self.db.execute("SELECT source_key, fee_eur FROM core.player_transfers WHERE player_id=%s", (p_tm_to,)).fetchall()}
        self.assertIn("tm_sk_B", to_skeys, "Distinct native source_key transfer MUST NOT be deleted by natural-key OR!")
        self.assertEqual(to_skeys.get("tm_sk_SHARED"), 500000, "Matching source_key MUST coalesce non-NULL fee_eur onto target!")
        self.assertEqual(self.db.execute("SELECT count(*) FROM core.player_suspensions WHERE player_id=%s", (p_tm_from,)).fetchone()[0], 0)
        self.assertEqual(self.db.execute("SELECT count(*) FROM core.player_suspensions WHERE player_id=%s", (p_tm_to,)).fetchone()[0], 1)

        # 16d. R2-P1-5 + R3-P1-2: Assist-only (related_player_id) loser migrated cleanly via _sweep_residual_unindexed_refs (no unindexed seq-scan in _collect_player_sid_mids)!
        p_ast_c = self.db.execute("INSERT INTO core.players(name) VALUES ('Assist Canon') RETURNING id").fetchone()[0]
        p_ast_d = self.db.execute("INSERT INTO core.players(name, merged_into) VALUES ('Assist Dup', %s) RETURNING id", (p_ast_c,)).fetchone()[0]
        self.db.execute(
            "INSERT INTO core.match_events(season_id,match_id,team_id,seq,event_type,minute,period,player_id,related_player_id) VALUES (2025,%s,%s,99,'goal',55,'second_half',%s,%s)",
            (m_ref, t_h, seed["p_dembele"], p_ast_d),
        )
        ownership._sweep_residual_unindexed_refs(self.db, [(p_ast_d, p_ast_c)])
        self.assertEqual(
            self.db.execute("SELECT related_player_id FROM core.match_events WHERE season_id=2025 AND match_id=%s AND seq=99", (m_ref,)).fetchone()[0],
            p_ast_c,
            "_sweep_residual_unindexed_refs MUST migrate match_events.related_player_id!",
        )

        # 16e. R2-P2-1: _sweep_residual_unindexed_refs resolves 2-hop chain A -> B -> C where only A has stranded entity_name!
        p_hop_c = self.db.execute("INSERT INTO core.players(name) VALUES ('Hop Root C') RETURNING id").fetchone()[0]
        p_hop_b = self.db.execute("INSERT INTO core.players(name, merged_into) VALUES ('Hop Mid B', %s) RETURNING id", (p_hop_c,)).fetchone()[0]
        p_hop_a = self.db.execute("INSERT INTO core.players(name, merged_into) VALUES ('Hop Leaf A', %s) RETURNING id", (p_hop_b,)).fetchone()[0]
        self.db.execute("INSERT INTO core.entity_names(entity_type,entity_id,name,normalized,kind,source) VALUES ('player',%s,'Hop Leaf Alias','hop leaf alias','source_spelling','opta')", (p_hop_a,))
        ownership._sweep_residual_unindexed_refs(self.db, [])
        self.assertEqual(self.db.execute("SELECT count(*) FROM core.entity_names WHERE entity_type='player' AND entity_id=%s", (p_hop_a,)).fetchone()[0], 0)
        self.assertEqual(self.db.execute("SELECT count(*) FROM core.entity_names WHERE entity_type='player' AND entity_id=%s AND normalized='hop leaf alias'", (p_hop_c,)).fetchone()[0], 1)

        # 16f. R2-P1-3a + R2-P2-3: _scan_opta_shots_for_omids normalizes float event_id 1005.0 -> '1005'; Case 3 chronological freed slot selection!
        with tempfile.TemporaryDirectory() as td:
            p_sh3 = Path(td) / "sh_f.parquet"
            _write_parquet(p_sh3, {
                "match_id": ["om_f"], "team_id": ["ot_r3_h"], "player_id": ["op_f"],
                "event_id": [1005.0], "minute": [12], "second": [0],
                "x": [88.0], "y": [50.0], "xg": [0.2], "xgot": [0.3],
                "goalmouth_y": [50.0], "goalmouth_z": [10.0],
                "is_goal": [False], "type_id": [15], "body_part": ["RightFoot"],
                "situation": ["OpenPlay"], "is_own_goal": [False], "is_blocked": [False],
            })
            _pr, rows_sh3, _ev_own = ownership._scan_opta_shots_for_omids(p_sh3, {"om_f": {"op_f"}})
            self.assertEqual(rows_sh3["om_f"][0][2], "1005", "Float event_id 1005.0 MUST normalize to '1005' in Case 3!")

        m_ord = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-11-19','finished',%s,%s,1,0,'opta') RETURNING id", (cs_id, t_h, t_a)).fetchone()[0]
        p_oa, p_ob = seed["p_dembele"], seed["p_greenwood"]
        p_o3 = self.db.execute("INSERT INTO core.players(name) VALUES ('Anchor Mid') RETURNING id").fetchone()[0]
        # Existing ordinals: 2 (ev 100, min 10, freed), 5 (ev 200, min 45, 3rd-party anchor!), 8 (ev 300, min 80, freed)
        self.db.execute(
            """INSERT INTO core.match_actions(event_id,match_id,ordinal,team_id,player_id,season_id,type_code,period_code,minute,second,outcome_code)
               VALUES (100,%s,2,%s,%s,2025,1,1,10,0,1),
                      (200,%s,5,%s,%s,2025,1,1,45,0,1),
                      (300,%s,8,%s,%s,2025,1,2,80,0,1)""",
            (m_ord, t_h, p_oa, m_ord, t_h, p_o3, m_ord, t_h, p_ob),
        )
        # Re-insert: ev 300 keeps ordinal 8, while a NEW 2nd-half event 350 (min 85) should NOT steal 1st-half ordinal 2 if ordinal > 8 is cleaner,
        # OR conversely when ev 100 keeps ordinal 2 and a NEW 2nd-half event 350 arrives, freed slot 8 (> 5) is picked!
        # Better direct test: ev 100 is dropped (freed slot 2, min 10) AND ev 300 is dropped (freed slot 8, min 80);
        # we insert ONLY ev 350 (min 85, period 2) — chronological slot matching MUST pick ordinal 8 (after 3rd-party min 45 at ord 5), NOT ordinal 2!
        with self.db.transaction():
            with self.db.cursor() as cur:
                ownership._apply_joint_opta_parquet_tx(
                    cur,
                    [(2025, m_ord, {
                        "mode": "opta_parquet", "needs_ma": True, "needs_ev": False, "needs_sh": False,
                        "pq_ma": [(350, "ot_r3_h", "op_ob", 50.0, 50.0, 60.0, 50.0, 1, 2, 85, 0, 1, None)],
                        "pq_ev": [], "pq_sh": [],
                    })],
                    p_oa, p_ob, p_oa, "op_oa", {"op_ob"}, {"ot_r3_h": t_h},
                    is_po_vs_po=False, c_hist_okeys=set(),
                )
        ord_350 = self.db.execute("SELECT ordinal FROM core.match_actions WHERE season_id=2025 AND match_id=%s AND event_id=350", (m_ord,)).fetchone()[0]
        self.assertGreater(ord_350, 5, f"2nd-half min 85 event MUST NOT take 1st-half ordinal 2 before min 45 anchor (ord 5), got {ord_350}!")

    # ------------------------------------------------------------------
    # 17. Round 3: R2-P0-2, R2-P1-1, R2-P1-2, R2-P1-4a, R2-P1-8b
    # ------------------------------------------------------------------
    def test_r3_p0_2_p1_1_p1_2_p1_4_p1_8_reconcile_store_and_teams_hardening(self):
        self._reset_data()
        seed = self._seed_pitchapi_world()
        from vega import normalize
        from vega.panna import reconcile
        from vega.sources import identity, uefa
        from vega.store import Store

        cs_id = seed["cs_ligue1"]
        c_id = seed["c_ligue1"]
        t_h, t_a = seed["t_psg"], seed["t_om"]

        # 17a. R2-P0-2: identity.merge_teams & uefa.reconcile_teams MUST NOT enqueue <2021 / archive / partial editions into ops.dirty_scopes!
        self.db.execute("INSERT INTO core.seasons(id, label) VALUES (2018, '2018/2019') ON CONFLICT DO NOTHING")
        self.db.execute("SELECT core.ensure_season_partitions(2018)")
        cs_18 = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id, archive_key) VALUES (%s, 2018, 'arch:2018') RETURNING id", (c_id,)).fetchone()[0]
        t_a18_dup = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('PSG Arch 2018', 'FRA') RETURNING id").fetchone()[0]
        self.db.execute("INSERT INTO core.team_seasons(team_id, competition_season_id) VALUES (%s, %s)", (t_a18_dup, cs_18))
        self.db.execute("DELETE FROM ops.dirty_scopes WHERE competition_season_id = %s", (cs_18,))
        cols = identity.team_columns(self.db, [t_a18_dup])
        identity.merge_teams(self.db, [(t_a18_dup, t_h, "openfootball", "PSG Arch 2018")], cols, calc_conn=None)
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM ops.dirty_scopes WHERE scope_kind='competition_season' AND competition_season_id=%s", (cs_18,)).fetchone()[0],
            0,
            "identity.merge_teams MUST NOT enqueue <2021/archive edition into ops.dirty_scopes!",
        )
        # Modern edition with played=38 in agg.standings but only 1 finished core.match MUST be rekey-only (NOT rebuilt!)
        c_part = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('Partial League', 'FRA', 'league') RETURNING id").fetchone()[0]
        cs_part = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id) VALUES (%s, 2025) RETURNING id", (c_part,)).fetchone()[0]
        t_part_dup = self.db.execute("INSERT INTO core.teams(name, merged_into) VALUES ('Part Dup', %s) RETURNING id", (t_h,)).fetchone()[0]
        self.db.execute(
            "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-10-01','finished',%s,%s,2,0,'opta')",
            (cs_part, t_h, t_a),
        )
        self.db.execute(
            """INSERT INTO agg.standings(competition_season_id,team_id,position,played,won,drawn,lost,goals_for,goals_against,points)
               VALUES (%s,%s,1,38,28,6,4,80,25,90),(%s,%s,2,38,24,8,6,70,30,80)""",
            (cs_part, t_part_dup, cs_part, t_a),
        )
        rep_part = reconcile.purge_merged_team_agg(self.db, self.db, team_ids=[t_part_dup], rebuild_historical=True)
        self.assertEqual(rep_part["editions_rebuilt"], 0, "Partially-covered edition (played=38, 1 match) MUST be rekey-only, not wiped/rebuilt!")
        self.assertEqual(self.db.execute("SELECT played FROM agg.standings WHERE competition_season_id=%s AND team_id=%s", (cs_part, t_a)).fetchone()[0], 38)

        # 17b. R2-P1-1: Store.save_matches not_started -> postponed with explicit None scores MUST NOT wipe existing Opta scores!
        store = Store(self.db)
        m_ppn = self.db.execute(
            "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-11-20','not_started',%s,%s,1,0,'opta') RETURNING id",
            (cs_id, t_h, t_a),
        ).fetchone()[0]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','pitchapi','pm_ppn_r3',%s,true)", (m_ppn,))
        self.db.execute("INSERT INTO ops.family_provenance(match_id,family,provider) VALUES (%s,'summary','opta')", (m_ppn,))
        h_pa_k = self.db.execute("SELECT provider_key FROM core.provider_ids WHERE entity_type='team' AND provider='pitchapi' AND entity_id=%s", (t_h,)).fetchone()[0]
        a_pa_k = self.db.execute("SELECT provider_key FROM core.provider_ids WHERE entity_type='team' AND provider='pitchapi' AND entity_id=%s", (t_a,)).fetchone()[0]
        fam_ppn = normalize.NormalizedFamily()
        fam_ppn.add("matches", {
            "id": "pm_ppn_r3", "match_date": date(2025, 11, 20), "status": "postponed",
            "home_team_id": h_pa_k, "away_team_id": a_pa_k,
            "home_score": None, "away_score": None, "home_score_ht": None, "away_score_ht": None,
        })
        store.save_matches(fam_ppn, competition_season_id=cs_id)
        self.assertEqual(
            self.db.execute("SELECT status::text, home_score, away_score FROM core.matches WHERE id=%s", (m_ppn,)).fetchone(),
            ("postponed", 1, 0),
            "not_started->postponed with None scores MUST NOT wipe existing Opta scores!",
        )

        # 17c. R2-P1-4a: repair_zeroed_team_xmetrics MUST NOT touch a PitchAPI-only match lacking core.opta_player_xmetrics!
        m_pa_only = self.db.execute(
            "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-11-21','finished',%s,%s,0,0,'pitchapi') RETURNING id",
            (cs_id, t_h, t_a),
        ).fetchone()[0]
        self.db.execute("INSERT INTO core.team_match_stats(season_id,match_id,team_id,period,xg,npxg,xgot) VALUES (2025,%s,%s,'all',0.0,0.0,0.0)", (m_pa_only, t_h))
        self.db.execute("INSERT INTO core.shots(season_id,match_id,team_id,shot_no,minute,player_id,xg,xgot,outcome) VALUES (2025,%s,%s,1,30,%s,0.35,0.40,'saved')", (m_pa_only, t_h, seed["p_dembele"]))
        rep_pa0 = reconcile.repair_zeroed_team_xmetrics(self.db)
        self.assertEqual(rep_pa0["rows_repaired"], 0, "PitchAPI-only match without core.opta_player_xmetrics MUST NOT be modified!")
        self.assertEqual(self.db.execute("SELECT xg FROM core.team_match_stats WHERE season_id=2025 AND match_id=%s AND team_id=%s AND period='all'", (m_pa_only, t_h)).fetchone()[0], 0.0)

        # 17d. R2-P1-8b: repair_opta_over11_starters MUST NOT flip PitchAPI-provenance lineup when PitchAPI match key is retired!
        m_pprov = self.db.execute(
            "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-11-22','finished',%s,%s,1,0,'pitchapi') RETURNING id",
            (cs_id, t_h, t_a),
        ).fetchone()[0]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','pitchapi','pm_ret_prov',%s,false)", (m_pprov,))
        self.db.execute("INSERT INTO ops.family_provenance(match_id,family,provider) VALUES (%s,'lineups','pitchapi')", (m_pprov,))
        self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,true,7)", (m_pprov, t_h, seed["p_dembele"]))
        self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,position,sub_on_minute,minutes_played) VALUES (2025,%s,%s,%s,'Substitute',60,30)", (m_pprov, t_h, seed["p_dembele"]))
        rep_ov = reconcile.repair_opta_over11_starters(self.db)
        self.assertEqual(rep_ov["rows_flipped"], 0, "Explicit pitchapi lineups provenance MUST NOT be flipped even if pitchapi match key is retired!")
        self.assertTrue(self.db.execute("SELECT is_starter FROM core.lineup_players WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_pprov, seed["p_dembele"])).fetchone()[0])

    # ------------------------------------------------------------------
    # 18. Round 3: R2-P1-3b, R2-P1-4b, R2-P1-8a, R2-P1-10, R2-P2-2
    # ------------------------------------------------------------------
    def test_r3_p1_3b_p1_4b_p1_8a_p1_10_p2_2_ingest_sync_xg_hardening(self):
        self._reset_data()
        seed = self._seed_pitchapi_world()
        from vega import xg
        from vega.panna import ingest, reconcile, sync

        cs_id = seed["cs_ligue1"]
        t_h, t_a = seed["t_psg"], seed["t_om"]
        p_h = seed["p_dembele"]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('team','opta','ot_r3i_h',%s),('team','opta','ot_r3i_a',%s),('player','opta','op_r3i_h',%s)", (t_h, t_a, p_h))

        # 18a. R2-P1-3b + R2-P2-2a: Multi-retired conflicting coords quarantined + dry-run orphan-zero matches_updated parity!
        m_ret2 = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-11-23','finished',%s,%s,1,0,'opta') RETURNING id", (cs_id, t_h, t_a)).fetchone()[0]
        m_oz = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-11-24','finished',%s,%s,0,0,'opta') RETURNING id", (cs_id, t_h, t_a)).fetchone()[0]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','opta','om_ret_1',%s,false),('match','opta','om_ret_2',%s,false)", (m_ret2, m_ret2))
        self.db.execute(
            """INSERT INTO core.shots(season_id,match_id,team_id,shot_no,provider_shot_key,period,minute,player_id,x,y,xg,outcome)
               VALUES (2025,%s,%s,1,'5001','first_half',10,%s,88.0,50.0,0.2,'saved'),
                      (2025,%s,%s,1,'6001','first_half',20,%s,0.0,0.0,0.1,'miss')""",
            (m_ret2, t_h, p_h, m_oz, t_h, p_h),
        )
        with tempfile.TemporaryDirectory() as td:
            p_rc = Path(td) / "ret_conflict.parquet"
            _write_parquet(p_rc, {
                "match_id": ["om_ret_1", "om_ret_2"],
                "event_id": ["5001", "5001"],
                "x": [88.0, 42.0], "y": [50.0, 20.0],
                "xg": [0.2, 0.2], "goalmouth_y": [50.0, 50.0], "goalmouth_z": [10.0, 10.0],
            })
            dry_rc = ingest.repair_shot_coords(self.db, p_rc, calc_conn=self.db, dry_run=True)
            self.assertEqual(dry_rc["matches_updated"], 1, f"dry_run MUST include orphan-zero match m_oz in matches_updated, got {dry_rc}")
            app_rc = ingest.repair_shot_coords(self.db, p_rc, calc_conn=self.db, dry_run=False)
            self.assertEqual(app_rc["matches_updated"], 1)
            # Conflicting retired shot 5001 MUST NOT be overwritten, and review MUST be recorded!
            self.assertAlmostEqual(self.db.execute("SELECT x FROM core.shots WHERE match_id=%s AND provider_shot_key='5001'", (m_ret2,)).fetchone()[0], 88.0, places=2)
            self.assertEqual(self.db.execute("SELECT count(*) FROM ops.identity_review WHERE reason='CONFLICTING_RETIRED_SHOT_COORD'").fetchone()[0], 1)

            # 18b. R2-P1-4b: load_xmetrics team-switch duplicate A->B MUST credit ONLY team B!
            m_tsw = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-11-25','finished',%s,%s,1,0,'opta') RETURNING id", (cs_id, t_h, t_a)).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('match','opta','om_tsw',%s)", (m_tsw,))
            self.db.execute("INSERT INTO ops.family_provenance(match_id,family,provider) VALUES (%s,'team_stats','opta')", (m_tsw,))
            p_tsw = Path(td) / "xm_tsw.parquet"
            _write_parquet(p_tsw, {
                "match_id": ["om_tsw", "om_tsw"],
                "team_id": ["ot_r3i_h", "ot_r3i_a"],
                "player_id": ["op_r3i_h", "op_r3i_h"],
                "xg": [0.70, 0.70], "npxg": [0.70, 0.70], "xgot": [0.50, 0.50],
            })
            ingest.load_xmetrics(self.db, p_tsw)
            self.assertIsNone(
                self.db.execute("SELECT xg FROM core.team_match_stats WHERE season_id=2025 AND match_id=%s AND team_id=%s", (m_tsw, t_h)).fetchone(),
                "Stale first team_id MUST NOT receive credited team_xg after player switched to team B!",
            )
            self.assertAlmostEqual(
                self.db.execute("SELECT xg FROM core.team_match_stats WHERE season_id=2025 AND match_id=%s AND team_id=%s", (m_tsw, t_a)).fetchone()[0],
                0.70, places=3,
            )

            # 18c. R2-P1-8a: load_lineups cross-batch SQL promotes 11th valid formation_place player whose is_starter was false!
            m_xb = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-11-26','finished',%s,%s,1,0,'opta') RETURNING id", (cs_id, t_h, t_a)).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('match','opta','om_xb_lu',%s)", (m_xb,))
            self.db.execute("INSERT INTO core.match_coverage(season_id,match_id) VALUES (2025,%s)", (m_xb,))
            xb_pids = []
            for k in range(1, 14):
                pk = self.db.execute("INSERT INTO core.players(name) VALUES (%s) RETURNING id", (f"XB P{k}",)).fetchone()[0]
                self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('player','opta',%s,%s)", (f"op_xb_{k}", pk))
                xb_pids.append((pk, f"op_xb_{k}"))
            # Pre-seed 11 rows already in DB: players 1..10 starter=true (fp 1..10), player 11 starter=FALSE (fp 11!), player 12 starter=true (fp NULL)
            for idx in range(12):
                pk, opk = xb_pids[idx]
                fp_v = (idx + 1) if idx < 11 else None
                is_st_v = False if idx == 10 else True
                self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,%s,%s)", (m_xb, t_h, pk, is_st_v, idx + 1))
                self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,position,formation_place,minutes_played) VALUES (2025,%s,%s,%s,'Midfielder',%s,90)", (m_xb, t_h, pk, fp_v))
            # Now load ONLY player 13 (starter=true, fp=NULL -> total 12 starters across batches!)
            p_xb = Path(td) / "xb_lu.parquet"
            _write_parquet(p_xb, {
                "match_id": ["om_xb_lu"], "team_id": ["ot_r3i_h"], "player_id": ["op_xb_13"],
                "player_name": ["XB P13"], "team_position": ["home"], "position": ["Midfielder"],
                "shirt_number": [13], "formation_place": [None], "is_starter": [True],
                "minutes_played": [90], "sub_on_minute": [None],
            })
            ingest.load_lineups(self.db, p_xb, {}, {"FRA"})
            st_cnt = self.db.execute("SELECT count(*) FROM core.lineup_players WHERE season_id=2025 AND match_id=%s AND team_id=%s AND is_starter IS TRUE", (m_xb, t_h)).fetchone()[0]
            self.assertEqual(st_cnt, 11, f"Cross-batch SQL MUST symmetrically promote valid fp=11 player so starters==11, got {st_cnt}!")

            # 18d. R2-P1-10: Explicit malformed 'sha256:broken' local digest MUST raise PannaIntegrityError; bare legacy label passes!
            p_dig = Path(td) / "dig.parquet"
            p_dig.write_bytes(b"PAR1test-digest")
            with self.assertRaises(sync.PannaIntegrityError):
                sync._materialize_ephemeral({"release_tag": "opta-latest", "name": "dig.parquet", "path": str(p_dig), "sha256": "sha256:broken"}, Path(td))
            out_legacy = sync._materialize_ephemeral({"release_tag": "opta-latest", "name": "dig.parquet", "path": str(p_dig), "sha256": "pn36_legacy_tag"}, Path(td))
            self.assertEqual(out_legacy[0], p_dig)

            # 18e. R2-P2-2b: Bounded LIMIT chunk_size pruning across >1 chunk!
            model_id = self._seed_xg_model()
            for sno in range(1, 6):
                self.db.execute("INSERT INTO agg.shot_xg(season_id,match_id,shot_no,xg,model_id) VALUES (2025,%s,%s,0.12,%s)", (m_oz, 50 + sno, model_id))
            pruned_5 = xg.prune_orphan_shot_xg(self.db, chunk_size=2)
            self.assertEqual(pruned_5, 5)

    # ------------------------------------------------------------------
    # 19. Round 4: All 3 P0 + 10 P1 fixes from #254 (R3-P0-1..3, R3-P1-1..10)
    # ------------------------------------------------------------------
    def test_r4_final_13_audit_fixes_e2e(self):
        self._reset_data()
        seed = self._seed_pitchapi_world()
        from vega.panna import ingest, ownership, reconcile, sync

        cs_id = seed["cs_ligue1"]
        c_id = seed["c_ligue1"]
        t_h, t_a = seed["t_psg"], seed["t_om"]
        p_h = seed["p_dembele"]
        m_ref = seed["m_psg_om"]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('team','opta','ot_r4_h',%s),('team','opta','ot_r4_a',%s),('player','opta','op_r4_h',%s)", (t_h, t_a, p_h))

        # 19a. R3-P0-1: Mixed match in purge_phantom_pms (Player A mins=90, Candidate B mins=NULL) MUST NOT delete B!
        m_mix = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-11-27','finished',%s,%s,1,0,'opta') RETURNING id", (cs_id, t_h, t_a)).fetchone()[0]
        p_mix_b = self.db.execute("INSERT INTO core.players(name) VALUES ('Mixed Null B') RETURNING id").fetchone()[0]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','opta','om_r4_mix',%s,true),('player','opta','op_r4_mix_b',%s,true)", (m_mix, p_mix_b))
        self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,0)", (m_mix, t_h, p_mix_b))
        self.db.execute("INSERT INTO core.player_match_stats(season_id,match_id,team_id,player_id,minutes_played,goals) VALUES (2025,%s,%s,%s,90,0)", (m_mix, t_h, p_mix_b))
        with tempfile.TemporaryDirectory() as td:
            p_ps = Path(td) / "ps_mix.parquet"
            _write_parquet(p_ps, {
                "match_id": ["om_r4_mix", "om_r4_mix"],
                "player_id": ["op_r4_h", "op_r4_mix_b"],
                "minsPlayed": [90, None],
            })
            rep_mix = ownership.purge_phantom_pms(self.db, opta_player_stats_path=p_ps, calc_conn=self.db, dry_run=False)
        self.assertEqual(rep_mix["purged"], 0, f"Mixed match candidate with minsPlayed=NULL MUST NOT be purged! got {rep_mix}")
        self.assertEqual(rep_mix["skipped_unattested"], 1)
        self.assertEqual(self.db.execute("SELECT count(*) FROM core.player_match_stats WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_mix, p_mix_b)).fetchone()[0], 1)

        # 19b. R3-P0-2: repair_phase3_cleanup(dry_run=True) under vega_collect MUST NOT crash on agg schema;
        #      AND filter_safe_rebuild_editions MUST reject edition where merged club holds played=38 with only 1 match!
        self.db.execute("SET ROLE vega_collect")
        try:
            rep_col = reconcile.repair_phase3_cleanup(self.db, dry_run=True, run_phantom_pms=False)
            self.assertEqual(rep_col["status"], "ok", rep_col)
            self.assertEqual(rep_col["residual6_orphan_forecasts"]["status"], "skipped_no_privilege")
        finally:
            self.db.execute("RESET ROLE")

        c_m38 = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('Merged38 League', 'FRA', 'league') RETURNING id").fetchone()[0]
        cs_m38 = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id) VALUES (%s, 2025) RETURNING id", (c_m38,)).fetchone()[0]
        t_m38_dup = self.db.execute("INSERT INTO core.teams(name, merged_into) VALUES ('M38 Dup', %s) RETURNING id", (t_h,)).fetchone()[0]
        self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-10-02','finished',%s,%s,1,0,'opta')", (cs_m38, t_h, t_a))
        self.db.execute("INSERT INTO agg.standings(competition_season_id,team_id,position,played,won,drawn,lost,goals_for,goals_against,points) VALUES (%s,%s,1,38,30,5,3,90,20,95)", (cs_m38, t_m38_dup))
        self.assertEqual(reconcile.filter_safe_rebuild_editions(self.db, [cs_m38]), [], "Merged club holding played=38 with 1 match MUST block full rebuild!")

        # 19c. R3-P0-3: Unkeyed target transfer MUST NOT delete keyed source transfer; same-key preserves player_transfer_absences;
        #      player_suspensions coalesces end_date on (start_date, competition_code, label)!
        p_t_from = self.db.execute("INSERT INTO core.players(name) VALUES ('R4 TM From') RETURNING id").fetchone()[0]
        p_t_to = self.db.execute("INSERT INTO core.players(name) VALUES ('R4 TM To') RETURNING id").fetchone()[0]
        self.db.execute(
            """INSERT INTO core.player_transfers(player_id, transfer_date, from_team_id, to_team_id, kind, fee_eur, source, as_of, source_key)
               VALUES (%s, '2024-07-01', %s, %s, 'transfer', NULL, 'transfermarkt', '2026-01-01', NULL),
                      (%s, '2024-07-01', %s, %s, 'transfer', 1500000, 'transfermarkt', '2026-01-01', 'tm_keyed_keep')""",
            (p_t_to, t_h, t_a, p_t_from, t_h, t_a),
        )
        tid_to = self.db.execute(
            "INSERT INTO core.player_transfers(player_id, transfer_date, from_team_id, to_team_id, kind, source, as_of, source_key) VALUES (%s, '2023-07-01', %s, %s, 'loan', 'transfermarkt', '2026-01-01', 'tm_abs_shared') RETURNING id",
            (p_t_to, t_h, t_a),
        ).fetchone()[0]
        tid_from = self.db.execute(
            "INSERT INTO core.player_transfers(player_id, transfer_date, from_team_id, to_team_id, kind, source, as_of, source_key) VALUES (%s, '2023-07-01', %s, %s, 'loan', 'transfermarkt', '2026-01-01', 'tm_abs_shared') RETURNING id",
            (p_t_from, t_h, t_a),
        ).fetchone()[0]
        self.db.execute(
            "INSERT INTO core.player_transfer_absences(transfer_id, source_key, absent_since, seen_again_on) VALUES (%s, 'tm_abs_shared', '2025-01-10', '2025-02-10')",
            (tid_from,),
        )
        self.db.execute(
            """INSERT INTO core.player_suspensions(player_id, label, start_date, end_date, competition_code, source, as_of)
               VALUES (%s, 'Red card', '2024-09-01', NULL, 'FR1', 'transfermarkt', '2026-01-01'),
                      (%s, 'Red card', '2024-09-01', '2024-09-10', 'FR1', 'transfermarkt', '2026-01-01')""",
            (p_t_to, p_t_from),
        )
        with self.db.transaction():
            with self.db.cursor() as cur:
                ownership._cleanup_wrong_homonym_tm_history_tx(cur, p_t_from, p_t_to, ["tm_r4"], move_to_target=True)
        self.assertEqual(self.db.execute("SELECT count(*) FROM core.player_transfers WHERE player_id=%s AND source_key='tm_keyed_keep'", (p_t_to,)).fetchone()[0], 1, "Unkeyed target MUST NOT delete keyed source transfer!")
        self.assertEqual(self.db.execute("SELECT count(*) FROM core.player_transfer_absences WHERE transfer_id=%s", (tid_to,)).fetchone()[0], 1, "player_transfer_absences MUST be copied before deleting duplicate source transfer!")
        self.assertEqual(self.db.execute("SELECT end_date FROM core.player_suspensions WHERE player_id=%s", (p_t_to,)).fetchall(), [(date(2024, 9, 10),)], "player_suspensions MUST coalesce end_date on (start_date, competition_code, label)!")

        # 19d. R3-P1-1: Cross-batch load_lineups MUST set is_starter = False (NEVER NULL!) when formation_place IS NULL!
        m_3vl = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-11-28','finished',%s,%s,1,0,'opta') RETURNING id", (cs_id, t_h, t_a)).fetchone()[0]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('match','opta','om_3vl',%s)", (m_3vl,))
        self.db.execute("INSERT INTO core.match_coverage(season_id,match_id) VALUES (2025,%s)", (m_3vl,))
        p3_ids = []
        for k in range(1, 13):
            pk = self.db.execute("INSERT INTO core.players(name) VALUES (%s) RETURNING id", (f"3VL P{k}",)).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('player','opta',%s,%s)", (f"op_3vl_{k}", pk))
            p3_ids.append((pk, f"op_3vl_{k}"))
        for idx in range(11):
            pk, _ = p3_ids[idx]
            self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,true,%s)", (m_3vl, t_h, pk, idx + 1))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,position,formation_place,minutes_played) VALUES (2025,%s,%s,%s,'Midfielder',%s,90)", (m_3vl, t_h, pk, idx + 1))
        with tempfile.TemporaryDirectory() as td:
            p_3vl = Path(td) / "lu_3vl.parquet"
            _write_parquet(p_3vl, {
                "match_id": ["om_3vl"], "team_id": ["ot_r4_h"], "player_id": ["op_3vl_12"],
                "player_name": ["3VL P12"], "team_position": ["home"], "position": ["Midfielder"],
                "shirt_number": [12], "formation_place": [None], "is_starter": [True],
                "minutes_played": [90], "sub_on_minute": [None],
            })
            ingest.load_lineups(self.db, p_3vl, {}, {"FRA"})
            is_st_12 = self.db.execute("SELECT is_starter FROM core.lineup_players WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_3vl, p3_ids[11][0])).fetchone()[0]
            self.assertIs(is_st_12, False, f"NULL formation_place MUST set is_starter=False (not NULL!), got {is_st_12!r}")

            # 19e. R3-P1-4: Single retired key with two conflicting coords in repair_shot_coords MUST quarantine!
            m_sret = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-11-29','finished',%s,%s,1,0,'opta') RETURNING id", (cs_id, t_h, t_a)).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','opta','om_sret_1',%s,false)", (m_sret,))
            self.db.execute("INSERT INTO core.shots(season_id,match_id,team_id,shot_no,provider_shot_key,period,minute,player_id,x,y,xg,outcome) VALUES (2025,%s,%s,1,'7001','first_half',10,%s,88.0,50.0,0.2,'saved')", (m_sret, t_h, p_h))
            p_sret = Path(td) / "sret.parquet"
            _write_parquet(p_sret, {
                "match_id": ["om_sret_1", "om_sret_1"], "event_id": ["7001", "7001"],
                "x": [88.0, 42.0], "y": [50.0, 20.0], "xg": [0.2, 0.2], "goalmouth_y": [50.0, 50.0], "goalmouth_z": [10.0, 10.0],
            })
            ingest.repair_shot_coords(self.db, p_sret, calc_conn=self.db, dry_run=False)
            self.assertAlmostEqual(self.db.execute("SELECT x FROM core.shots WHERE match_id=%s AND provider_shot_key='7001'", (m_sret,)).fetchone()[0], 88.0, places=2)

            # 19f. R3-P1-5: load_xmetrics later duplicate with NULL/unmapped team_id MUST pop earlier team contribution!
            m_ntid = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-11-30','finished',%s,%s,1,0,'opta') RETURNING id", (cs_id, t_h, t_a)).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('match','opta','om_ntid',%s)", (m_ntid,))
            self.db.execute("INSERT INTO ops.family_provenance(match_id,family,provider) VALUES (%s,'team_stats','opta')", (m_ntid,))
            p_ntid = Path(td) / "xm_ntid.parquet"
            _write_parquet(p_ntid, {
                "match_id": ["om_ntid", "om_ntid"], "team_id": ["ot_r4_h", None], "player_id": ["op_r4_h", "op_r4_h"],
                "xg": [0.60, 0.60], "npxg": [0.60, 0.60], "xgot": [0.40, 0.40],
            })
            ingest.load_xmetrics(self.db, p_ntid)
            self.assertIsNone(self.db.execute("SELECT xg FROM core.team_match_stats WHERE season_id=2025 AND match_id=%s AND team_id=%s", (m_ntid, t_h)).fetchone())

            # 19g. R3-P1-8: Empty 'sha256:' rejected on BOTH local and remote paths + _asset_is_current rejects malformed 'sha256:broken'!
            p_d2 = Path(td) / "d2.parquet"
            p_d2.write_bytes(b"PAR1x")
            with self.assertRaises(sync.PannaIntegrityError):
                sync._materialize_ephemeral({"release_tag": "opta-latest", "name": "d2.parquet", "path": str(p_d2), "sha256": "sha256:"}, Path(td))
            with self.assertRaises(sync.PannaIntegrityError):
                sync._materialize_ephemeral({"release_tag": "opta-latest", "name": "d2.parquet", "url": "https://example.test/d2.parquet", "sha256": "sha256:broken"}, Path(td))
            self.db.execute(
                "INSERT INTO ops.panna_sync_state(release_tag,asset_name,asset_sha256,status) VALUES ('opta-latest','d2.parquet','sha256:broken','ok') ON CONFLICT (release_tag,asset_name) DO UPDATE SET asset_sha256='sha256:broken', status='ok'"
            )
            self.assertFalse(sync._asset_is_current(self.db, "opta-latest", "d2.parquet", "sha256:broken", None))

        # 19h. R3-P1-2: _sweep_residual_unindexed_refs fact branch resolves 2-hop A -> B -> C assist row!
        p_fc = self.db.execute("INSERT INTO core.players(name) VALUES ('Fact Root C') RETURNING id").fetchone()[0]
        p_fb = self.db.execute("INSERT INTO core.players(name, merged_into) VALUES ('Fact Mid B', %s) RETURNING id", (p_fc,)).fetchone()[0]
        p_fa = self.db.execute("INSERT INTO core.players(name, merged_into) VALUES ('Fact Leaf A', %s) RETURNING id", (p_fb,)).fetchone()[0]
        self.db.execute("INSERT INTO core.match_events(season_id,match_id,team_id,seq,event_type,minute,period,player_id,related_player_id) VALUES (2025,%s,%s,77,'goal',33,'first_half',%s,%s)", (m_ref, t_h, p_h, p_fa))
        ownership._sweep_residual_unindexed_refs(self.db, [])
        self.assertEqual(self.db.execute("SELECT related_player_id FROM core.match_events WHERE season_id=2025 AND match_id=%s AND seq=77", (m_ref,)).fetchone()[0], p_fc)

    # ------------------------------------------------------------------
    # 20. Round 5: All 7 surgical fixes from #259 (R4-P0-1, R4-P1-1..5, R4-P2-1)
    # ------------------------------------------------------------------
    def test_r5_final_7_audit_fixes_e2e(self):
        self._reset_data()
        seed = self._seed_pitchapi_world()
        from vega import normalize
        from vega.panna import catalog, ingest, ownership, reconcile, sync
        from vega.store import Store

        cs_id = seed["cs_ligue1"]
        c_id = seed["c_ligue1"]
        t_h, t_a = seed["t_psg"], seed["t_om"]
        p_h = seed["p_dembele"]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('team','opta','ot_r5_h',%s),('team','opta','ot_r5_a',%s),('player','opta','op_r5_h',%s)", (t_h, t_a, p_h))

        # 20a. R4-P0-1: filter_safe_rebuild_editions rejects split M+S finished match double-count AND collector-only empty standings_official!
        c_sp = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('SplitMS League', 'FRA', 'league') RETURNING id").fetchone()[0]
        cs_sp = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id) VALUES (%s, 2025) RETURNING id", (c_sp,)).fetchone()[0]
        t_m = self.db.execute("INSERT INTO core.teams(name, merged_into) VALUES ('Split Merged M', %s) RETURNING id", (t_h,)).fetchone()[0]
        # 1 finished match with M + 1 finished match with S; agg.standings has M with played=2!
        self.db.execute(
            """INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source)
               VALUES (%s,2025,'2025-10-01','finished',%s,%s,1,0,'opta'),
                      (%s,2025,'2025-10-08','finished',%s,%s,2,0,'opta')""",
            (cs_sp, t_m, t_a, cs_sp, t_h, t_a),
        )
        self.db.execute("INSERT INTO agg.standings(competition_season_id,team_id,position,played,won,drawn,lost,goals_for,goals_against,points) VALUES (%s,%s,1,2,2,0,0,3,0,6)", (cs_sp, t_m))
        self.assertEqual(reconcile.filter_safe_rebuild_editions(self.db, [cs_sp]), [], "Edition with merged-team finished match MUST NOT be approved for full rebuild!")
        # Collector-only fallback with empty core.standings_official MUST fail closed even when 1 finished match covers active teams!
        c_col = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('ColEmpty League', 'FRA', 'league') RETURNING id").fetchone()[0]
        cs_col = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id) VALUES (%s, 2025) RETURNING id", (c_col,)).fetchone()[0]
        self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-10-05','finished',%s,%s,1,0,'opta')", (cs_col, t_h, t_a))
        self.db.execute("SET ROLE vega_collect")
        try:
            self.assertEqual(reconcile.filter_safe_rebuild_editions(self.db, [cs_col]), [], "Collector-only fallback with empty standings_official MUST fail closed!")
        finally:
            self.db.execute("RESET ROLE")

        # 20b. R4-P1-1: core.player_suspensions coalesces competition_id, season_year, as_of, absent_since!
        p_sf = self.db.execute("INSERT INTO core.players(name) VALUES ('Susp From') RETURNING id").fetchone()[0]
        p_st = self.db.execute("INSERT INTO core.players(name) VALUES ('Susp To') RETURNING id").fetchone()[0]
        self.db.execute(
            """INSERT INTO core.player_suspensions(player_id, label, start_date, end_date, competition_code, competition_id, season_year, source, as_of, absent_since)
               VALUES (%s, 'Red card', '2024-10-01', NULL, 'FR1', NULL, NULL, 'transfermarkt', '2025-01-01', '2025-02-01'),
                      (%s, 'Red card', '2024-10-01', '2024-10-08', 'FR1', %s, 2024, 'transfermarkt', '2026-01-01', NULL)""",
            (p_st, p_sf, c_id),
        )
        with self.db.transaction():
            with self.db.cursor() as cur:
                ownership._cleanup_wrong_homonym_tm_history_tx(cur, p_sf, p_st, ["tm_s5"], move_to_target=True)
        s_row = self.db.execute("SELECT end_date, competition_id, season_year, as_of, absent_since FROM core.player_suspensions WHERE player_id=%s", (p_st,)).fetchone()
        self.assertEqual(s_row, (date(2024, 10, 8), c_id, 2024, date(2026, 1, 1), None))

        # 20c. R4-P1-2: _sweep_residual_unindexed_refs error propagates to status='incomplete' in repair_phase3_cleanup!
        with patch.object(ownership, "_sweep_residual_unindexed_refs", return_value={"errors": 1}):
            rep_inc = reconcile.repair_phase3_cleanup(self.db, calc_conn=self.db, dry_run=False, run_phantom_pms=False)
        self.assertEqual(rep_inc["status"], "incomplete", "Residual sweep error MUST propagate status='incomplete'!")

        # 20d. R4-P1-3: 'suspended' dual-covered fixture stays PitchAPI-owned, advances via Store, and unfreezes cleanly!
        m_susp = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,source) VALUES (%s,2025,'2025-12-02','suspended',%s,%s,'opta') RETURNING id", (cs_id, t_h, t_a)).fetchone()[0]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','pitchapi','pm_susp_r5',%s,true),('match','opta','om_susp_r5',%s,true)", (m_susp, m_susp))
        self.db.execute("INSERT INTO ops.family_provenance(match_id,family,provider) VALUES (%s,'summary','opta')", (m_susp,))
        # Store can advance suspended -> finished with live scores!
        store = Store(self.db)
        h_pa_k = self.db.execute("SELECT provider_key FROM core.provider_ids WHERE entity_type='team' AND provider='pitchapi' AND entity_id=%s", (t_h,)).fetchone()[0]
        a_pa_k = self.db.execute("SELECT provider_key FROM core.provider_ids WHERE entity_type='team' AND provider='pitchapi' AND entity_id=%s", (t_a,)).fetchone()[0]
        fam_s = normalize.NormalizedFamily()
        fam_s.add("matches", {"id": "pm_susp_r5", "match_date": date(2025, 12, 2), "status": "finished", "home_team_id": h_pa_k, "away_team_id": a_pa_k, "home_score": 2, "away_score": 1})
        store.save_matches(fam_s, competition_season_id=cs_id)
        self.assertEqual(self.db.execute("SELECT status::text, home_score, away_score FROM core.matches WHERE id=%s", (m_susp,)).fetchone(), ("finished", 2, 1))
        # And unfreeze_unplayed_dual_matches unfreezes a stuck suspended dual match!
        m_susp2 = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,source) VALUES (%s,2025,'2025-12-03','suspended',%s,%s,'opta') RETURNING id", (cs_id, t_h, t_a)).fetchone()[0]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','pitchapi','pm_susp2_r5',%s,true)", (m_susp2,))
        self.db.execute("INSERT INTO ops.family_provenance(match_id,family,provider) VALUES (%s,'summary','opta')", (m_susp2,))
        self.assertEqual(reconcile.unfreeze_unplayed_dual_matches(self.db)["unfrozen"], 1)

        # 20e. R4-P1-4: catalog preserves raw 'sha256:' AND _asset_is_current rejects malformed digest / NULL stored sha256!
        ts_same = "2026-12-02T12:00:00Z"
        self.db.execute(
            "INSERT INTO ops.panna_sync_state(release_tag,asset_name,asset_sha256,asset_updated_at,status) VALUES ('opta-latest','null_sha.parquet',NULL,%s,'ok') ON CONFLICT (release_tag,asset_name) DO UPDATE SET asset_sha256=NULL, asset_updated_at=%s, status='ok'",
            (ts_same, ts_same),
        )
        self.assertFalse(sync._asset_is_current(self.db, "opta-latest", "null_sha.parquet", "sha256:broken", ts_same), "Malformed sha256 MUST NOT fall through to timestamp match when stored sha256 is NULL!")
        self.assertFalse(sync._asset_is_current(self.db, "opta-latest", "null_sha.parquet", "a" * 64, ts_same), "Present sha256 MUST NOT fall through to timestamp match when stored sha256 is NULL!")
        fake_rel = json.dumps({"assets": [{"name": "opta_fixtures.parquet", "size": 10, "updated_at": ts_same, "digest": "sha256:", "browser_download_url": "https://x/f"}]}).encode()
        with patch("urllib.request.urlopen", return_value=_FakeHTTPResponse(fake_rel)):
            cat_assets = catalog.discover_github_assets(releases=("opta-latest",))
        self.assertEqual(cat_assets[0]["sha256"], "sha256:", "catalog MUST preserve explicit malformed 'sha256:' digest so sync fails closed!")

        # 20f. R4-P1-5: load_xmetrics replay changing sole contributor to team_id=NULL clears stale Opta team_match_stats xG!
        m_rep = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-12-04','finished',%s,%s,1,0,'opta') RETURNING id", (cs_id, t_h, t_a)).fetchone()[0]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('match','opta','om_r5_rep',%s)", (m_rep,))
        self.db.execute("INSERT INTO ops.family_provenance(match_id,family,provider) VALUES (%s,'team_stats','opta')", (m_rep,))
        with tempfile.TemporaryDirectory() as td:
            p_xm1 = Path(td) / "xm1.parquet"
            _write_parquet(p_xm1, {"match_id": ["om_r5_rep"], "team_id": ["ot_r5_h"], "player_id": ["op_r5_h"], "xg": [0.60], "npxg": [0.60], "xgot": [0.40]})
            ingest.load_xmetrics(self.db, p_xm1)
            self.assertAlmostEqual(self.db.execute("SELECT xg FROM core.team_match_stats WHERE season_id=2025 AND match_id=%s AND team_id=%s", (m_rep, t_h)).fetchone()[0], 0.60, places=2)
            p_xm2 = Path(td) / "xm2.parquet"
            _write_parquet(p_xm2, {"match_id": ["om_r5_rep"], "team_id": [None], "player_id": ["op_r5_h"], "xg": [0.60], "npxg": [0.60], "xgot": [0.40]})
            ingest.load_xmetrics(self.db, p_xm2)
            self.assertEqual(
                self.db.execute("SELECT xg, npxg, xgot FROM core.team_match_stats WHERE season_id=2025 AND match_id=%s AND team_id=%s", (m_rep, t_h)).fetchone(),
                (None, None, None),
                "Replay removing last contributor's team_id MUST reset stale Opta team_match_stats xg/npxg/xgot to NULL!",
            )

            # 20g. R4-P2-1: purge_phantom_pms fails closed when same candidate holds BOTH minsPlayed>0 and minsPlayed=NULL keys!
            m_dk = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-12-05','finished',%s,%s,1,0,'opta') RETURNING id", (cs_id, t_h, t_a)).fetchone()[0]
            p_dk = self.db.execute("INSERT INTO core.players(name) VALUES ('Dual Key Mins') RETURNING id").fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','opta','om_r5_dk',%s,true),('player','opta','op_dk_pos',%s,true),('player','opta','op_dk_null',%s,false)",
                (m_dk, p_dk, p_dk),
            )
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,0)", (m_dk, t_h, p_dk))
            self.db.execute("INSERT INTO core.player_match_stats(season_id,match_id,team_id,player_id,minutes_played,goals) VALUES (2025,%s,%s,%s,45,0)", (m_dk, t_h, p_dk))
            p_ps_dk = Path(td) / "ps_dk.parquet"
            _write_parquet(p_ps_dk, {"match_id": ["om_r5_dk", "om_r5_dk"], "player_id": ["op_dk_pos", "op_dk_null"], "minsPlayed": [45, None]})
            rep_dk = ownership.purge_phantom_pms(self.db, opta_player_stats_path=p_ps_dk, calc_conn=self.db, dry_run=False)
            self.assertEqual(rep_dk["skipped_unattested"], 1, f"Candidate with both positive and NULL mins keys MUST fail closed! got {rep_dk}")
            self.assertEqual(rep_dk["preserved_real_played"], 0)

    # ------------------------------------------------------------------
    # 21. Round 6: All 4 surgical fixes from #263 (R5-P0-1, R5-P1-1, R5-P1-2, R5-P2-1)
    # ------------------------------------------------------------------
    def test_r6_final_4_audit_fixes_e2e(self):
        self._reset_data()
        seed = self._seed_pitchapi_world()
        from vega.panna import ingest, ownership, reconcile

        cs_id = seed["cs_ligue1"]
        t_h, t_a = seed["t_psg"], seed["t_om"]
        p_h = seed["p_dembele"]
        self.db.execute(
            "INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('team','opta','ot_r6_h',%s),('team','opta','ot_r6_a',%s),('player','opta','op_r6_h',%s)",
            (t_h, t_a, p_h),
        )

        # 21a. R5-P0-1: unfreeze_unplayed_dual_matches MUST NOT enqueue 'competition_season' into ops.dirty_scopes!
        m_unf = self.db.execute(
            "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,source) VALUES (%s,2025,'2025-12-10','not_started',%s,%s,'opta') RETURNING id",
            (cs_id, t_h, t_a),
        ).fetchone()[0]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','pitchapi','pm_r6_unf',%s,true)", (m_unf,))
        self.db.execute("INSERT INTO ops.family_provenance(match_id,family,provider) VALUES (%s,'summary','opta')", (m_unf,))
        self.db.execute("DELETE FROM ops.dirty_scopes")
        res_unf = reconcile.unfreeze_unplayed_dual_matches(self.db)
        self.assertEqual(res_unf["unfrozen"], 1)
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM ops.dirty_scopes WHERE scope_kind='competition_season' AND competition_season_id=%s", (cs_id,)).fetchone()[0],
            0,
            "unfreeze_unplayed_dual_matches MUST NOT enqueue competition_season into ops.dirty_scopes!",
        )

        # 21b. R5-P1-1: filter_safe_rebuild_editions fails closed under vega_collect even when standings_official has played=1 covered!
        c_off = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('ColOff38 League', 'FRA', 'league') RETURNING id").fetchone()[0]
        cs_off = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id) VALUES (%s, 2025) RETURNING id", (c_off,)).fetchone()[0]
        self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-10-05','finished',%s,%s,1,0,'opta')", (cs_off, t_h, t_a))
        self.db.execute("INSERT INTO agg.standings(competition_season_id,team_id,position,played,won,drawn,lost,goals_for,goals_against,points) VALUES (%s,%s,1,38,30,5,3,80,20,95)", (cs_off, t_h))
        self.db.execute(
            "INSERT INTO core.standings_official(competition_season_id,team_id,position,played,won,drawn,lost,goals_for,goals_against,points,source,as_of) VALUES (%s,%s,1,1,1,0,0,1,0,3,'sportscore','2025-10-06')",
            (cs_off, t_h),
        )
        self.db.execute("SET ROLE vega_collect")
        try:
            self.assertEqual(
                reconcile.filter_safe_rebuild_editions(self.db, [cs_off]),
                [],
                "filter_safe_rebuild_editions MUST fail closed when agg.standings is unreadable (not can_read_agg)!",
            )
        finally:
            self.db.execute("RESET ROLE")

        # 21c. R5-P1-2: load_xmetrics crash-retry idempotency when core.opta_player_xmetrics already committed team_id=NULL
        # while core.team_match_stats still holds stale 0.60 (Opta-owned resets to NULL; PitchAPI-linked stays preserved)!
        m_cr = self.db.execute(
            "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-12-11','finished',%s,%s,1,0,'opta') RETURNING id",
            (cs_id, t_h, t_a),
        ).fetchone()[0]
        m_pa = self.db.execute(
            "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-12-12','finished',%s,%s,2,1,'pitchapi') RETURNING id",
            (cs_id, t_h, t_a),
        ).fetchone()[0]
        self.db.execute(
            "INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','opta','om_r6_cr',%s,true),('match','opta','om_r6_pa',%s,true),('match','pitchapi','pm_r6_pa',%s,true)",
            (m_cr, m_pa, m_pa),
        )
        self.db.execute("INSERT INTO ops.family_provenance(match_id,family,provider) VALUES (%s,'team_stats','opta'),(%s,'team_stats','pitchapi')", (m_cr, m_pa))
        # Pre-seed post-crash state: opta_player_xmetrics ALREADY has team_id=NULL, team_match_stats STILL has stale 0.60 / calibrated 1.75!
        self.db.execute("INSERT INTO core.opta_player_xmetrics(season_id,match_id,team_id,player_id,xg,npxg,xgot) VALUES (2025,%s,NULL,%s,0.60,0.60,0.40),(2025,%s,NULL,%s,0.50,0.50,0.30)", (m_cr, p_h, m_pa, p_h))
        self.db.execute("INSERT INTO core.team_match_stats(season_id,match_id,team_id,period,xg,npxg,xgot) VALUES (2025,%s,%s,'all',0.60,0.60,0.40),(2025,%s,%s,'all',1.75,1.50,1.10)", (m_cr, t_h, m_pa, t_h))
        with tempfile.TemporaryDirectory() as td:
            p_retry = Path(td) / "xm_retry.parquet"
            _write_parquet(
                p_retry,
                {
                    "match_id": ["om_r6_cr", "om_r6_pa"],
                    "team_id": [None, None],
                    "player_id": ["op_r6_h", "op_r6_h"],
                    "xg": [0.60, 0.50],
                    "npxg": [0.60, 0.50],
                    "xgot": [0.40, 0.30],
                },
            )
            ingest.load_xmetrics(self.db, p_retry)
        self.assertEqual(
            self.db.execute("SELECT xg, npxg, xgot FROM core.team_match_stats WHERE season_id=2025 AND match_id=%s AND team_id=%s", (m_cr, t_h)).fetchone(),
            (None, None, None),
            "Crash-retried load_xmetrics MUST still reset stale Opta team_match_stats xG to NULL!",
        )
        self.assertAlmostEqual(
            self.db.execute("SELECT xg FROM core.team_match_stats WHERE season_id=2025 AND match_id=%s AND team_id=%s", (m_pa, t_h)).fetchone()[0],
            1.75,
            places=2,
            msg="Crash-retried load_xmetrics MUST NEVER wipe PitchAPI-linked team_match_stats!",
        )

        # 21d. R5-P2-1: repair_stranded_merged_pfo retries transient DeadlockDetected & marks status='incomplete' if exhausted!
        p_dl_surv = self.db.execute("INSERT INTO core.players(name) VALUES ('DL Surv') RETURNING id").fetchone()[0]
        p_dl_dup = self.db.execute("INSERT INTO core.players(name, merged_into) VALUES ('DL Dup', %s) RETURNING id", (p_dl_surv,)).fetchone()[0]
        self.db.execute(
            "INSERT INTO core.player_fact_observations(source,source_player_id,player_id,source_url,birth_date,observed_on) VALUES ('transfermarkt','tm_dl_1',%s,'https://tm/1','2001-05-05','2025-10-01')",
            (p_dl_dup,),
        )
        orig_tx = self.db.transaction
        calls = {"n": 0}

        def _always_deadlock(*a, **kw):
            calls["n"] += 1
            raise psycopg.errors.DeadlockDetected("simulated 40P01")

        with patch.object(self.db, "transaction", side_effect=_always_deadlock):
            rep_dl = ownership.repair_stranded_merged_pfo(self.db, dry_run=False)
        self.assertEqual(calls["n"], 2, "Deadlock retry MUST attempt exactly twice before giving up!")
        self.assertEqual(rep_dl["status"], "incomplete")
        self.assertEqual(rep_dl["skipped"], 1)
        self.assertEqual(rep_dl["repaired"], 0)
        # Transient single deadlock recovers cleanly on retry 2!
        calls["n"] = 0

        def _once_deadlock(*a, **kw):
            calls["n"] += 1
            if calls["n"] == 1:
                raise psycopg.errors.DeadlockDetected("transient 40P01")
            return orig_tx(*a, **kw)

        with patch.object(self.db, "transaction", side_effect=_once_deadlock):
            rep_dl_ok = ownership.repair_stranded_merged_pfo(self.db, dry_run=False)
        self.assertEqual(calls["n"], 2)
        self.assertEqual(rep_dl_ok["status"], "ok")
        self.assertEqual(rep_dl_ok["repaired"], 1)

    # ------------------------------------------------------------------
    # 22. Round 7: All 3 surgical fixes from #267 (R6-P0-1, R6-P1-1, R6-P1-2)
    # ------------------------------------------------------------------
    def test_r7_final_3_audit_fixes_e2e(self):
        self._reset_data()
        seed = self._seed_pitchapi_world()
        from vega.panna import ingest, reconcile

        cs_id = seed["cs_ligue1"]
        t_h, t_a = seed["t_psg"], seed["t_om"]
        p_h = seed["p_dembele"]
        self.db.execute(
            "INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('team','opta','ot_r7_h',%s),('team','opta','ot_r7_a',%s),('player','opta','op_r7_h',%s)",
            (t_h, t_a, p_h),
        )

        # 22a. R6-P0-1: repair_zeroed_team_xmetrics, repair_opta_over11_starters, and _bump_shots_invalidation_tx
        # MUST enqueue scoped 'team_season'/'player_season' dirty scopes and NEVER 'competition_season'!
        m_sc = self.db.execute(
            "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-12-15','finished',%s,%s,1,0,'opta') RETURNING id",
            (cs_id, t_h, t_a),
        ).fetchone()[0]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','opta','om_r7_sc',%s,true)", (m_sc,))
        self.db.execute("INSERT INTO ops.family_provenance(match_id,family,provider) VALUES (%s,'team_stats','opta'),(%s,'lineups','opta')", (m_sc, m_sc))
        # (i) repair_zeroed_team_xmetrics -> team_season
        self.db.execute("INSERT INTO core.opta_player_xmetrics(season_id,match_id,team_id,player_id,xg,xgot) VALUES (2025,%s,%s,%s,0.50,0.0)", (m_sc, t_h, p_h))
        self.db.execute("INSERT INTO core.team_match_stats(season_id,match_id,team_id,period,xg,npxg,xgot) VALUES (2025,%s,%s,'all',0.50,0.50,0.0)", (m_sc, t_h))
        self.db.execute("INSERT INTO core.shots(season_id,match_id,team_id,shot_no,minute,player_id,xg,xgot,outcome) VALUES (2025,%s,%s,1,15,%s,0.50,0.95,'goal')", (m_sc, t_h, p_h))
        self.db.execute("DELETE FROM ops.dirty_scopes")
        self.assertEqual(reconcile.repair_zeroed_team_xmetrics(self.db)["rows_repaired"], 1)
        ds_z = self.db.execute("SELECT scope_kind::text, player_id, team_id, competition_season_id FROM ops.dirty_scopes ORDER BY scope_kind, team_id").fetchall()
        self.assertEqual(
            ds_z,
            [("team_season", None, min(t_h, t_a), cs_id), ("team_season", None, max(t_h, t_a), cs_id)],
            f"Expected team_season scopes for BOTH participating clubs (updating opponent xpts & keeper_xgot_against), got {ds_z}",
        )

        # (ii) repair_opta_over11_starters -> player_season
        self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter) VALUES (2025,%s,%s,%s,true)", (m_sc, t_h, p_h))
        self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,position,sub_on_minute,minutes_played) VALUES (2025,%s,%s,%s,'Substitute',70,20)", (m_sc, t_h, p_h))
        self.db.execute("DELETE FROM ops.dirty_scopes")
        self.assertEqual(reconcile.repair_opta_over11_starters(self.db)["rows_flipped"], 1)
        ds_lu = self.db.execute("SELECT scope_kind::text, player_id, team_id, competition_season_id FROM ops.dirty_scopes").fetchall()
        self.assertEqual(ds_lu, [("player_season", p_h, t_h, cs_id)], f"Expected player_season scope only, got {ds_lu}")

        # (iii) _bump_shots_invalidation_tx -> team_season for participating home/away clubs
        self.db.execute("DELETE FROM ops.dirty_scopes")
        with self.db.transaction():
            ingest._bump_shots_invalidation_tx(self.db, [(2025, m_sc)], asset_prefix="r7_test")
        ds_sh = self.db.execute("SELECT scope_kind::text, player_id, team_id, competition_season_id FROM ops.dirty_scopes ORDER BY team_id").fetchall()
        self.assertEqual(ds_sh, [("team_season", None, min(t_h, t_a), cs_id), ("team_season", None, max(t_h, t_a), cs_id)], f"Expected team_season scopes only, got {ds_sh}")

        # 22b. R6-P1-1: Shot-backed opponent xgot=1.15 on Team B (0 opta_player_xmetrics rows) MUST be preserved
        # when Team A receives a NULL-team replay (while Team A resets to NULL)!
        m_shb = self.db.execute(
            "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-12-16','finished',%s,%s,0,1,'opta') RETURNING id",
            (cs_id, t_h, t_a),
        ).fetchone()[0]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','opta','om_r7_shb',%s,true)", (m_shb,))
        self.db.execute("INSERT INTO ops.family_provenance(match_id,family,provider) VALUES (%s,'team_stats','opta')", (m_shb,))
        self.db.execute("INSERT INTO core.team_match_stats(season_id,match_id,team_id,period,xg,npxg,xgot) VALUES (2025,%s,%s,'all',0.60,0.60,0.40),(2025,%s,%s,'all',0.85,NULL,1.15)", (m_shb, t_h, m_shb, t_a))
        self.db.execute("INSERT INTO core.shots(season_id,match_id,team_id,shot_no,minute,xg,xgot,outcome) VALUES (2025,%s,%s,1,55,0.85,1.15,'goal')", (m_shb, t_a))

        # 22c. R6-P1-2: Non-NULL team reassignment A -> B (0.60) crash-retry idempotency!
        # Pre-seed post-crash state: opta_player_xmetrics ALREADY has team_id=B (0.60), team_match_stats STILL has Team A (0.60)!
        m_ab = self.db.execute(
            "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-12-17','finished',%s,%s,0,1,'opta') RETURNING id",
            (cs_id, t_h, t_a),
        ).fetchone()[0]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','opta','om_r7_ab',%s,true)", (m_ab,))
        self.db.execute("INSERT INTO ops.family_provenance(match_id,family,provider) VALUES (%s,'team_stats','opta')", (m_ab,))
        self.db.execute("INSERT INTO core.opta_player_xmetrics(season_id,match_id,team_id,player_id,xg,npxg,xgot) VALUES (2025,%s,%s,%s,0.60,0.60,0.40)", (m_ab, t_a, p_h))
        self.db.execute("INSERT INTO core.team_match_stats(season_id,match_id,team_id,period,xg,npxg,xgot) VALUES (2025,%s,%s,'all',0.60,0.60,0.40)", (m_ab, t_h))

        with tempfile.TemporaryDirectory() as td:
            p_xm = Path(td) / "xm_r7.parquet"
            _write_parquet(
                p_xm,
                {
                    "match_id": ["om_r7_shb", "om_r7_ab"],
                    "team_id": [None, "ot_r7_a"],
                    "player_id": ["op_r7_h", "op_r7_h"],
                    "xg": [0.60, 0.60],
                    "npxg": [0.60, 0.60],
                    "xgot": [0.40, 0.40],
                },
            )
            ingest.load_xmetrics(self.db, p_xm)

        self.assertEqual(
            self.db.execute("SELECT xg, npxg, xgot FROM core.team_match_stats WHERE season_id=2025 AND match_id=%s AND team_id=%s", (m_shb, t_h)).fetchone(),
            (None, None, None),
        )
        b_shb = self.db.execute("SELECT xg, npxg, xgot FROM core.team_match_stats WHERE season_id=2025 AND match_id=%s AND team_id=%s", (m_shb, t_a)).fetchone()
        self.assertAlmostEqual(b_shb[0], 0.85, places=2, msg="Shot-backed opponent xg MUST be preserved!")
        self.assertAlmostEqual(b_shb[2], 1.15, places=2, msg="Shot-backed opponent xgot MUST be preserved!")
        self.assertEqual(
            self.db.execute("SELECT xg, npxg, xgot FROM core.team_match_stats WHERE season_id=2025 AND match_id=%s AND team_id=%s", (m_ab, t_h)).fetchone(),
            (None, None, None),
            "Crash-retried non-NULL A->B reassignment MUST clear stale Team A xG!",
        )
        self.assertAlmostEqual(
            self.db.execute("SELECT xg FROM core.team_match_stats WHERE season_id=2025 AND match_id=%s AND team_id=%s", (m_ab, t_a)).fetchone()[0],
            0.60,
            places=2,
        )

    # ------------------------------------------------------------------
    # 23. Round 8: All 3 surgical fixes from #270 (R7-P0-1, R7-P1-1, R7-P1-2)
    # ------------------------------------------------------------------
    def test_r8_final_3_audit_fixes_e2e(self):
        self._reset_data()
        seed = self._seed_pitchapi_world()
        from vega.panna import ingest, ownership, reconcile

        cs_id = seed["cs_ligue1"]
        t_h, t_a = seed["t_psg"], seed["t_om"]
        p_h = seed["p_dembele"]
        self.db.execute(
            "INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('team','opta','ot_r8_h',%s),('team','opta','ot_r8_a',%s),('player','opta','op_r8_h',%s)",
            (t_h, t_a, p_h),
        )

        # 23a. R7-P0-1: purge_phantom_pms, merge_reep_zero_fact_stubs, and _sweep_residual_unindexed_refs
        # MUST enqueue scoped 'player_season'/'team_season' dirty scopes and ZERO 'competition_season'!
        m_r8 = self.db.execute(
            "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-12-18','finished',%s,%s,1,0,'opta') RETURNING id",
            (cs_id, t_h, t_a),
        ).fetchone()[0]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','opta','om_r8_1',%s,true)", (m_r8,))
        self.db.execute("INSERT INTO ops.family_provenance(match_id,family,provider) VALUES (%s,'player_stats','opta'),(%s,'team_stats','opta')", (m_r8, m_r8))
        # (i) purge_phantom_pms -> player_season (0 competition_season)
        p_ph = self.db.execute("INSERT INTO core.players(name) VALUES ('R8 Phantom') RETURNING id").fetchone()[0]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('player','opta','op_r8_ph',%s,true)", (p_ph,))
        self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,0)", (m_r8, t_h, p_ph))
        self.db.execute("INSERT INTO core.player_match_stats(season_id,match_id,team_id,player_id,minutes_played,goals) VALUES (2025,%s,%s,%s,12,0)", (m_r8, t_h, p_ph))
        with tempfile.TemporaryDirectory() as td:
            p_ps = Path(td) / "ps_r8.parquet"
            _write_parquet(p_ps, {"match_id": ["om_r8_1", "om_r8_1"], "player_id": ["op_r8_h", "op_r8_ph"], "minsPlayed": [90, 0]})
            self.db.execute("DELETE FROM ops.dirty_scopes")
            res_ph = ownership.purge_phantom_pms(self.db, opta_player_stats_path=p_ps, calc_conn=self.db, dry_run=False)
            self.assertEqual(res_ph["purged"], 1)
            ds_ph = self.db.execute("SELECT scope_kind::text, player_id, team_id, competition_season_id FROM ops.dirty_scopes").fetchall()
            self.assertEqual(ds_ph, [("player_season", p_ph, t_h, cs_id)], f"purge_phantom_pms MUST queue player_season only, got {ds_ph}")

            # (ii) merge_reep_zero_fact_stubs -> player_season (0 competition_season)
            p_opta = self.db.execute("INSERT INTO core.players(name, birth_date, country_code) VALUES ('R8 Stub Target', '1999-03-04', 'FRA') RETURNING id").fetchone()[0]
            p_stub = self.db.execute("INSERT INTO core.players(name, birth_date, country_code) VALUES ('R8 Stub Target', '1999-03-04', 'FRA') RETURNING id").fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('player','opta','op_r8_st',%s,true),('player','pitchapi','pa_r8_st',%s,true),('player','transfermarkt','tm_r8_st',%s,true)",
                (p_opta, p_stub, p_stub),
            )
            self.db.execute("INSERT INTO core.player_match_stats(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,90)", (m_r8, t_h, p_opta))
            reep_idx = _make_real_reep_index({("player", "opta", "op_r8_st", "transfermarkt"): "tm_r8_st"})
            self.db.execute("DELETE FROM ops.dirty_scopes")
            res_st = ownership.merge_reep_zero_fact_stubs(self.db, reep_index=reep_idx, calc_conn=self.db, dry_run=False)
            self.assertEqual(res_st["merged"], 1)
            ds_st = self.db.execute("SELECT scope_kind::text, player_id, team_id, competition_season_id FROM ops.dirty_scopes").fetchall()
            self.assertEqual(ds_st, [("player_season", p_stub, t_h, cs_id)], f"merge_reep_zero_fact_stubs MUST queue player_season only, got {ds_st}")

            # (iii) _sweep_residual_unindexed_refs -> team_season fallback for event-only ref (0 competition_season)
            p_sw_c = self.db.execute("INSERT INTO core.players(name) VALUES ('R8 Sweep Canon') RETURNING id").fetchone()[0]
            p_sw_d = self.db.execute("INSERT INTO core.players(name, merged_into) VALUES ('R8 Sweep Dup', %s) RETURNING id", (p_sw_c,)).fetchone()[0]
            self.db.execute("INSERT INTO core.match_events(season_id,match_id,team_id,seq,event_type,minute,period,player_id,related_player_id) VALUES (2025,%s,%s,88,'goal',40,'first_half',%s,%s)", (m_r8, t_h, p_h, p_sw_d))
            self.db.execute("DELETE FROM ops.dirty_scopes")
            ownership._sweep_residual_unindexed_refs(self.db, [])
            ds_sw = self.db.execute("SELECT scope_kind::text, player_id, team_id, competition_season_id FROM ops.dirty_scopes ORDER BY scope_kind, team_id").fetchall()
            self.assertEqual(ds_sw, [("team_season", None, min(t_h, t_a), cs_id), ("team_season", None, max(t_h, t_a), cs_id)], f"_sweep_residual_unindexed_refs MUST NOT queue competition_season, got {ds_sw}")

            # 23b. R7-P1-2: Crash-retried A->B reassignment converges Team A from stale 0.60 to exact shot sum 0.20 (xgot 0.10)!
            m_sh_ab = self.db.execute(
                "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-12-19','finished',%s,%s,0,1,'opta') RETURNING id",
                (cs_id, t_h, t_a),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','opta','om_r8_shab',%s,true)", (m_sh_ab,))
            self.db.execute("INSERT INTO ops.family_provenance(match_id,family,provider) VALUES (%s,'team_stats','opta')", (m_sh_ab,))
            # Post-crash state: opta_player_xmetrics ALREADY moved to Team B (0.60), Team A still holds stale 0.60/0.60/0.40,
            # AND Team A has 1 genuine shot (xg=0.20, xgot=0.10)!
            self.db.execute("INSERT INTO core.opta_player_xmetrics(season_id,match_id,team_id,player_id,xg,npxg,xgot) VALUES (2025,%s,%s,%s,0.60,0.60,0.40)", (m_sh_ab, t_a, p_h))
            self.db.execute("INSERT INTO core.team_match_stats(season_id,match_id,team_id,period,xg,npxg,xgot) VALUES (2025,%s,%s,'all',0.60,0.60,0.40)", (m_sh_ab, t_h))
            self.db.execute("INSERT INTO core.shots(season_id,match_id,team_id,shot_no,minute,xg,xgot,outcome) VALUES (2025,%s,%s,1,30,0.20,0.10,'saved')", (m_sh_ab, t_h))
            p_xm_ab = Path(td) / "xm_r8_ab.parquet"
            _write_parquet(p_xm_ab, {"match_id": ["om_r8_shab"], "team_id": ["ot_r8_a"], "player_id": ["op_r8_h"], "xg": [0.60], "npxg": [0.60], "xgot": [0.40]})
            ingest.load_xmetrics(self.db, p_xm_ab)
            a_vals = self.db.execute("SELECT xg, npxg, xgot FROM core.team_match_stats WHERE season_id=2025 AND match_id=%s AND team_id=%s", (m_sh_ab, t_h)).fetchone()
            self.assertAlmostEqual(a_vals[0], 0.20, places=2, msg=f"Team A stale xg=0.60 MUST converge to exact shot sum 0.20, got {a_vals}")
            self.assertIsNone(a_vals[1], f"Team A npxg with 0 opta_player_xmetrics MUST reset to NULL, got {a_vals}")
            self.assertAlmostEqual(a_vals[2], 0.10, places=2, msg=f"Team A stale xgot=0.40 MUST converge to exact shot sum 0.10, got {a_vals}")
            b_vals = self.db.execute("SELECT xg FROM core.team_match_stats WHERE season_id=2025 AND match_id=%s AND team_id=%s", (m_sh_ab, t_a)).fetchone()
            self.assertAlmostEqual(b_vals[0], 0.60, places=2)

    # ------------------------------------------------------------------
    # 24. Round 9: All 4 surgical fixes from #274 (R8-P0-1, R8-P1-1, R8-P1-2, R8-P1-3)
    # ------------------------------------------------------------------
    def test_r9_final_4_audit_fixes_e2e(self):
        self._reset_data()
        seed = self._seed_pitchapi_world()
        from vega.panna import ingest, ownership

        cs_id = seed["cs_ligue1"]
        t_h, t_a = seed["t_psg"], seed["t_om"]
        p_h = seed["p_dembele"]
        self.db.execute(
            "INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('team','opta','ot_r9_h',%s),('team','opta','ot_r9_a',%s),('player','opta','op_r9_h',%s)",
            (t_h, t_a, p_h),
        )

        # 24a. R8-P0-1: Pass 6 replay of Phase 3 scoped _ownership_agg_pending MUST NOT promote to 'competition_season'!
        m_r9 = self.db.execute(
            "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-12-20','finished',%s,%s,1,0,'opta') RETURNING id",
            (cs_id, t_h, t_a),
        ).fetchone()[0]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','opta','om_r9_1',%s,true)", (m_r9,))
        self.db.execute("INSERT INTO ops.family_provenance(match_id,family,provider) VALUES (%s,'player_stats','opta'),(%s,'team_stats','opta')", (m_r9, m_r9))
        p_ph = self.db.execute("INSERT INTO core.players(name) VALUES ('R9 Phantom') RETURNING id").fetchone()[0]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('player','opta','op_r9_ph',%s,true)", (p_ph,))
        self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,0)", (m_r9, t_h, p_ph))
        self.db.execute("INSERT INTO core.player_match_stats(season_id,match_id,team_id,player_id,minutes_played,goals) VALUES (2025,%s,%s,%s,15,0)", (m_r9, t_h, p_ph))
        with tempfile.TemporaryDirectory() as td:
            p_ps = Path(td) / "ps_r9.parquet"
            _write_parquet(p_ps, {"match_id": ["om_r9_1", "om_r9_1"], "player_id": ["op_r9_h", "op_r9_ph"], "minsPlayed": [90, 0]})
            # Run purge_phantom_pms with agg delete unavailable so the _ownership_agg_pending journal row persists for Pass 6!
            with patch.object(ownership, "_can_delete_agg", return_value=False):
                res_ph = ownership.purge_phantom_pms(self.db, opta_player_stats_path=p_ps, calc_conn=self.db, dry_run=False)
            self.assertEqual(res_ph["purged"], 1)
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM ops.panna_sync_state WHERE release_tag = %s AND status = 'pending'", (ownership._AGG_PENDING_TAG,)).fetchone()[0],
                1,
            )
            self.db.execute("DELETE FROM ops.dirty_scopes")
            p_bio = Path(td) / "bios_r9.parquet"
            p_lu = Path(td) / "lu_r9.parquet"
            _write_parquet(p_bio, {"player_id": ["op_r9_h"], "player_name": ["Ousmane Dembele"]})
            _write_parquet(p_lu, {"match_id": ["om_r9_1"], "team_id": ["ot_r9_h"], "player_id": ["op_r9_h"], "player_name": ["Ousmane Dembele"], "shirt_number": [10], "is_starter": [True], "minutes_played": [90]})
            rep_p6 = ownership.repair_player_ownership(self.db, opta_players_path=p_bio, opta_lineups_path=p_lu, calc_conn=self.db, dry_run=False)
            self.assertEqual(rep_p6["status"], "ok")
            ds_p6 = self.db.execute("SELECT scope_kind::text, player_id, team_id, competition_season_id FROM ops.dirty_scopes ORDER BY scope_kind, player_id, team_id").fetchall()
            self.assertEqual(
                ds_p6,
                [("player_season", p_ph, t_h, cs_id)],
                f"Pass 6 journal replay of scoped Phase 3 entry MUST keep player_season and NEVER promote to competition_season! got {ds_p6}",
            )

            # 24b. R8-P1-1: _sweep_residual_unindexed_refs resolves player_season scope from core.player_match_advanced!
            p_adv_c = self.db.execute("INSERT INTO core.players(name) VALUES ('R9 Adv Canon') RETURNING id").fetchone()[0]
            p_adv_d = self.db.execute("INSERT INTO core.players(name, merged_into) VALUES ('R9 Adv Dup', %s) RETURNING id", (p_adv_c,)).fetchone()[0]
            self.db.execute("INSERT INTO core.player_match_advanced(season_id,match_id,team_id,player_id,minutes_played,progressive_passes) VALUES (2025,%s,%s,%s,90,7)", (m_r9, t_h, p_adv_d))
            self.db.execute("DELETE FROM ops.dirty_scopes")
            ownership._sweep_residual_unindexed_refs(self.db, [])
            ds_adv = self.db.execute("SELECT scope_kind::text, player_id, team_id, competition_season_id FROM ops.dirty_scopes ORDER BY scope_kind, player_id, team_id").fetchall()
            self.assertEqual(
                ds_adv,
                [("player_season", p_adv_c, t_h, cs_id)],
                f"Advanced-only sweep MUST resolve player_season from core.player_match_advanced! got {ds_adv}",
            )

            # 24c + 24d. R8-P1-2 + R8-P1-3: load_xmetrics reconciles NULL -> known shot sum (0.20, 0.10) AND
            # bumps core.matches.revision, ops.dirty_scopes('team_season' for BOTH clubs), and ops.resource_versions!
            m_nsh = self.db.execute(
                "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-12-21','finished',%s,%s,0,1,'opta') RETURNING id",
                (cs_id, t_h, t_a),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','opta','om_r9_nsh',%s,true)", (m_nsh,))
            self.db.execute("INSERT INTO ops.family_provenance(match_id,family,provider) VALUES (%s,'team_stats','opta')", (m_nsh,))
            self.db.execute("INSERT INTO core.opta_player_xmetrics(season_id,match_id,team_id,player_id,xg,npxg,xgot) VALUES (2025,%s,%s,%s,0.60,0.60,0.40)", (m_nsh, t_a, p_h))
            # Team A starts at (NULL, NULL, NULL) with genuine shots (0.20, 0.10)!
            self.db.execute("INSERT INTO core.team_match_stats(season_id,match_id,team_id,period,xg,npxg,xgot) VALUES (2025,%s,%s,'all',NULL,NULL,NULL)", (m_nsh, t_h))
            self.db.execute("INSERT INTO core.shots(season_id,match_id,team_id,shot_no,minute,xg,xgot,outcome) VALUES (2025,%s,%s,1,42,0.20,0.10,'saved')", (m_nsh, t_h))
            rev_before = self.db.execute("SELECT revision FROM core.matches WHERE id = %s", (m_nsh,)).fetchone()[0]
            self.db.execute("DELETE FROM ops.dirty_scopes")
            p_xm_nsh = Path(td) / "xm_r9_nsh.parquet"
            _write_parquet(p_xm_nsh, {"match_id": ["om_r9_nsh"], "team_id": ["ot_r9_a"], "player_id": ["op_r9_h"], "xg": [0.60], "npxg": [0.60], "xgot": [0.40]})
            ingest.load_xmetrics(self.db, p_xm_nsh)
            a_nsh = self.db.execute("SELECT xg, npxg, xgot FROM core.team_match_stats WHERE season_id=2025 AND match_id=%s AND team_id=%s", (m_nsh, t_h)).fetchone()
            self.assertAlmostEqual(a_nsh[0], 0.20, places=2, msg=f"NULL team xg MUST converge to known shot sum 0.20! got {a_nsh}")
            self.assertIsNone(a_nsh[1])
            self.assertAlmostEqual(a_nsh[2], 0.10, places=2, msg=f"NULL team xgot MUST converge to known shot sum 0.10! got {a_nsh}")
            rev_after = self.db.execute("SELECT revision FROM core.matches WHERE id = %s", (m_nsh,)).fetchone()[0]
            self.assertGreater(rev_after, rev_before, "load_xmetrics reconciliation MUST bump core.matches.revision!")
            ds_nsh = self.db.execute("SELECT scope_kind::text, player_id, team_id, competition_season_id FROM ops.dirty_scopes ORDER BY scope_kind, team_id").fetchall()
            self.assertEqual(
                ds_nsh,
                [("team_season", None, min(t_h, t_a), cs_id), ("team_season", None, max(t_h, t_a), cs_id)],
                f"load_xmetrics reconciliation MUST enqueue team_season for BOTH clubs (0 competition_season)! got {ds_nsh}",
            )

    def test_r10_final_3_audit_fixes_e2e(self):
        """R10 E2E verification for the 3 Round 9 audit fixes (#277):
        25a. R9-P0-1: Legacy pre-R9 pending sweep:/reep_stub:/phantom_pms: journal rows without
             scoped_only/player_scopes/team_scopes derive scoped player_season/team_season in Pass 6
             and NEVER promote to competition_season!
        25b. R9-P1-1: Pass 6 live-player purge on scoped entries deletes ONLY (player_id, team_id,
             competition_season_id) in agg.player_season_stats / agg.player_list_teams (preserving
             Club B in the same edition AND other editions in the same season_id!) and deletes ONLY
             (player_id, competition_season_id) in agg.player_list_positions (preserving other editions!).
        25c. R9-P1-2: load_xmetrics player-backed Opta upsert (0.60 -> 0.20) AND PitchAPI NULL->filled
             upsert bump core.matches.revision, both clubs' team_season ops.dirty_scopes, and
             ops.resource_versions, while identical / preserved no-op replays perform ZERO invalidation writes!
        """
        self._reset_data()
        seed = self._seed_pitchapi_world()
        from vega.panna import ingest, ownership

        cs_id = seed["cs_ligue1"]
        comp_cup = self.db.execute("INSERT INTO core.competitions(name,kind,country_code) VALUES ('R10 Cup','cup','FRA') RETURNING id").fetchone()[0]
        cs_cup = self.db.execute("INSERT INTO core.competition_seasons(competition_id,season_id) VALUES (%s,2025) RETURNING id", (comp_cup,)).fetchone()[0]
        t_h, t_a = seed["t_psg"], seed["t_om"]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('team','opta','ot_r10_h',%s,true),('team','opta','ot_r10_a',%s,true)", (t_h, t_a))

        with tempfile.TemporaryDirectory() as td:
            p_bio = Path(td) / "bios_r10.parquet"
            p_lu = Path(td) / "lu_r10.parquet"
            p_anchor = self.db.execute("INSERT INTO core.players(name) VALUES ('R10 Anchor') RETURNING id").fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('player','opta','op_r10_anc',%s,true)", (p_anchor,))
            m_anc = self.db.execute(
                "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-12-01','finished',%s,%s,1,0,'opta') RETURNING id",
                (cs_id, t_h, t_a),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','opta','om_r10_anc',%s,true)", (m_anc,))
            _write_parquet(p_bio, {"player_id": ["op_r10_anc"], "player_name": ["R10 Anchor"]})
            _write_parquet(p_lu, {"match_id": ["om_r10_anc"], "team_id": ["ot_r10_h"], "player_id": ["op_r10_anc"], "player_name": ["R10 Anchor"], "shirt_number": [9], "is_starter": [True], "minutes_played": [90]})

            # 25a. R9-P0-1: Legacy pre-R9 sweep: (appearance + edge-only) and reep_stub: journal rows
            # without scoped_only/player_scopes/team_scopes MUST derive scoped dirty scopes & 0 competition_season!
            p_sw = self.db.execute("INSERT INTO core.players(name) VALUES ('R10 Sweep Canon') RETURNING id").fetchone()[0]
            p_dup = self.db.execute("INSERT INTO core.players(name, merged_into) VALUES ('R10 Sweep Dup', %s) RETURNING id", (p_sw,)).fetchone()[0]
            p_edge = self.db.execute("INSERT INTO core.players(name) VALUES ('R10 Edge Only') RETURNING id").fetchone()[0]
            m_sw = self.db.execute(
                "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-12-02','finished',%s,%s,2,1,'opta') RETURNING id",
                (cs_id, t_h, t_a),
            ).fetchone()[0]
            m_edge = self.db.execute(
                "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-12-03','finished',%s,%s,0,0,'opta') RETURNING id",
                (cs_id, t_h, t_a),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.player_match_stats(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,90)", (m_sw, t_h, p_sw))
            # Edge-only match has NO PMS/LP/PMA for p_edge — only a shot reference
            self.db.execute("INSERT INTO core.shots(season_id,match_id,team_id,player_id,shot_no,minute,outcome) VALUES (2025,%s,%s,%s,1,33,'saved')", (m_edge, t_h, p_edge))
            p_ph_leg = self.db.execute("INSERT INTO core.players(name) VALUES ('R10 Legacy Phantom') RETURNING id").fetchone()[0]
            m_ph_leg = self.db.execute(
                "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-12-04','finished',%s,%s,1,1,'opta') RETURNING id",
                (cs_id, t_h, t_a),
            ).fetchone()[0]
            # Phantom PMS in m_ph_leg was already purged; stale agg row exists on t_h while valid row exists on cs_cup!
            self.db.execute(
                """INSERT INTO agg.player_season_stats(player_id, team_id, competition_season_id, season_id, appearances, starts, minutes)
                   VALUES (%s, %s, %s, 2025, 1, 0, 15), (%s, %s, %s, 2025, 4, 4, 360)""",
                (p_ph_leg, t_h, cs_id, p_ph_leg, t_h, cs_cup),
            )
            legacy_rows = [
                ("sweep:r10_legacy_pms", {"pids": [p_dup, p_sw], "eds": [cs_id], "mids": [m_sw], "seasons": [2025]}),
                ("sweep:r10_legacy_edge", {"pids": [p_edge], "eds": [cs_id], "mids": [m_edge], "seasons": [2025]}),
                ("reep_stub:r10_legacy_stub", {"pids": [p_dup, p_sw], "eds": [cs_id], "mids": [m_sw], "seasons": [2025]}),
                ("phantom_pms:r10_legacy_ph", {"pids": [p_ph_leg], "eds": [cs_id], "mids": [m_ph_leg], "seasons": [2025]}),
            ]
            for asset_k, payload in legacy_rows:
                self.db.execute(
                    """INSERT INTO ops.panna_sync_state(release_tag, asset_name, status, checkpoint)
                       VALUES (%s, %s, 'pending', %s)""",
                    (ownership._AGG_PENDING_TAG, asset_k, json.dumps(payload)),
                )
            self.db.execute("DELETE FROM ops.dirty_scopes")
            rep_a = ownership.repair_player_ownership(self.db, opta_players_path=p_bio, opta_lineups_path=p_lu, calc_conn=self.db, dry_run=False)
            self.assertEqual(rep_a["status"], "ok")
            ds_a = self.db.execute("SELECT scope_kind::text, player_id, team_id, competition_season_id FROM ops.dirty_scopes ORDER BY scope_kind, player_id NULLS FIRST, team_id").fetchall()
            self.assertFalse(
                any(r[0] == "competition_season" for r in ds_a),
                f"Legacy pre-R9 sweep:/reep_stub:/phantom_pms: rows MUST NEVER promote to competition_season! got {ds_a}",
            )
            self.assertIn(("player_season", p_sw, t_h, cs_id), ds_a, f"Legacy sweep:/reep_stub: MUST derive player_season! got {ds_a}")
            self.assertIn(("player_season", p_ph_leg, t_h, cs_id), ds_a, f"Legacy phantom_pms: MUST derive player_season! got {ds_a}")
            self.assertIn(("team_season", None, t_h, cs_id), ds_a, f"Legacy edge-only sweep: MUST derive home team_season fallback! got {ds_a}")
            self.assertIn(("team_season", None, t_a, cs_id), ds_a, f"Legacy edge-only sweep: MUST derive away team_season fallback! got {ds_a}")
            ph_leg_left = self.db.execute(
                "SELECT competition_season_id, team_id FROM agg.player_season_stats WHERE player_id = %s",
                (p_ph_leg,),
            ).fetchall()
            self.assertEqual(ph_leg_left, [(cs_cup, t_h)], f"Legacy phantom_pms: MUST purge stale (cs_id, t_h) while preserving cs_cup! got {ph_leg_left}")

            # 25b. R9-P1-1: Scoped Pass 6 live-player purge MUST delete ONLY the targeted
            # (player_id, team_id, competition_season_id) in agg.player_season_stats / agg.player_list_teams
            # (preserving Club B in the same edition AND other editions in season_id=2025!)
            # AND delete ONLY (player_id, competition_season_id) in agg.player_list_positions!
            p_dual = self.db.execute("INSERT INTO core.players(name) VALUES ('R10 Dual Club') RETURNING id").fetchone()[0]
            self.db.execute(
                """INSERT INTO agg.player_season_stats(player_id, team_id, competition_season_id, season_id, appearances, starts, minutes)
                   VALUES (%s, %s, %s, 2025, 5, 5, 450),
                          (%s, %s, %s, 2025, 12, 12, 1080),
                          (%s, %s, %s, 2025, 3, 3, 270)""",
                (p_dual, t_h, cs_id, p_dual, t_a, cs_id, p_dual, t_h, cs_cup),
            )
            self.db.execute(
                """INSERT INTO agg.player_list_teams(competition_season_id, player_id, team_id, season_id, first_order)
                   VALUES (%s, %s, %s, 2025, 1),
                          (%s, %s, %s, 2025, 2),
                          (%s, %s, %s, 2025, 1)""",
                (cs_id, p_dual, t_h, cs_id, p_dual, t_a, cs_cup, p_dual, t_h),
            )
            self.db.execute(
                """INSERT INTO agg.player_list_positions(competition_season_id, player_id, position_number, season_id, minutes, first_order)
                   VALUES (%s, %s, 9, 2025, 450, 1),
                          (%s, %s, 9, 2025, 270, 1)""",
                (cs_id, p_dual, cs_cup, p_dual),
            )
            self.db.execute(
                """INSERT INTO ops.panna_sync_state(release_tag, asset_name, status, checkpoint)
                   VALUES (%s, 'phantom_pms:r10_scoped_club_a', 'pending', %s)""",
                (
                    ownership._AGG_PENDING_TAG,
                    json.dumps({
                        "scoped_only": True,
                        "pids": [p_dual],
                        "eds": [cs_id],
                        "mids": [m_sw],
                        "seasons": [2025],
                        "pid_seasons": [[p_dual, 2025]],
                        "player_scopes": [[cs_id, p_dual, t_h]],
                    }),
                ),
            )
            self.db.execute("DELETE FROM ops.dirty_scopes")
            rep_b = ownership.repair_player_ownership(self.db, opta_players_path=p_bio, opta_lineups_path=p_lu, calc_conn=self.db, dry_run=False)
            self.assertEqual(rep_b["status"], "ok")
            pss_left = self.db.execute(
                "SELECT competition_season_id, team_id, appearances FROM agg.player_season_stats WHERE player_id = %s ORDER BY competition_season_id, team_id",
                (p_dual,),
            ).fetchall()
            self.assertEqual(
                pss_left,
                [(cs_id, t_a, 12), (cs_cup, t_h, 3)],
                f"Scoped Pass 6 purge MUST delete ONLY (cs_id, t_h) and PRESERVE Club B (cs_id, t_a) AND Cup (cs_cup, t_h)! got {pss_left}",
            )
            plt_left = self.db.execute(
                "SELECT competition_season_id, team_id FROM agg.player_list_teams WHERE player_id = %s ORDER BY competition_season_id, team_id",
                (p_dual,),
            ).fetchall()
            self.assertEqual(
                plt_left,
                [(cs_id, t_a), (cs_cup, t_h)],
                f"Scoped Pass 6 purge MUST preserve unaffected club & edition in agg.player_list_teams! got {plt_left}",
            )
            plp_left = self.db.execute(
                "SELECT competition_season_id, position_number FROM agg.player_list_positions WHERE player_id = %s ORDER BY competition_season_id",
                (p_dual,),
            ).fetchall()
            self.assertEqual(
                plp_left,
                [(cs_cup, 9)],
                f"Scoped Pass 6 purge MUST preserve other editions in agg.player_list_positions! got {plp_left}",
            )
            ds_b = self.db.execute("SELECT scope_kind::text, player_id, team_id, competition_season_id FROM ops.dirty_scopes ORDER BY scope_kind, player_id, team_id").fetchall()
            self.assertEqual(ds_b, [("player_season", p_dual, t_h, cs_id)])

            # 25c. R9-P1-2: load_xmetrics player-backed Opta upsert (0.60 -> 0.20) AND PitchAPI NULL->filled
            # MUST bump core.matches.revision, both clubs' team_season dirty scopes, and ops.resource_versions,
            # while identical / preserved no-op replays MUST do ZERO invalidation writes!
            p_xm = self.db.execute("INSERT INTO core.players(name) VALUES ('R10 XM Player') RETURNING id").fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('player','opta','op_r10_xm',%s,true)", (p_xm,))
            m_xm = self.db.execute(
                "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-12-05','finished',%s,%s,1,0,'opta') RETURNING id",
                (cs_id, t_h, t_a),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','opta','om_r10_xm',%s,true)", (m_xm,))
            self.db.execute("INSERT INTO ops.family_provenance(match_id,family,provider) VALUES (%s,'team_stats','opta')", (m_xm,))
            self.db.execute("INSERT INTO core.opta_player_xmetrics(season_id,match_id,team_id,player_id,xg,npxg,xgot) VALUES (2025,%s,%s,%s,0.60,0.60,0.40)", (m_xm, t_h, p_xm))
            self.db.execute("INSERT INTO core.team_match_stats(season_id,match_id,team_id,period,xg,npxg,xgot) VALUES (2025,%s,%s,'all',0.60,0.60,0.40)", (m_xm, t_h))
            self.db.execute("DELETE FROM ops.dirty_scopes")
            rev_xm0 = self.db.execute("SELECT revision FROM core.matches WHERE id = %s", (m_xm,)).fetchone()[0]
            rv_xm0 = dict(
                self.db.execute(
                    "SELECT (resource_kind::text || ':' || resource_id::text), version FROM ops.resource_versions WHERE (resource_kind='home' AND resource_id=1) OR (resource_kind='match' AND resource_id=%s) OR (resource_kind='competition_season' AND resource_id=%s)",
                    (m_xm, cs_id),
                ).fetchall()
            )
            p_xm_upd = Path(td) / "xm_r10_upd.parquet"
            _write_parquet(p_xm_upd, {"match_id": ["om_r10_xm"], "team_id": ["ot_r10_h"], "player_id": ["op_r10_xm"], "xg": [0.20], "npxg": [0.20], "xgot": [0.15]})
            ingest.load_xmetrics(self.db, p_xm_upd)
            tms_xm = self.db.execute("SELECT xg, npxg, xgot FROM core.team_match_stats WHERE season_id=2025 AND match_id=%s AND team_id=%s", (m_xm, t_h)).fetchone()
            self.assertAlmostEqual(tms_xm[0], 0.20, places=2)
            rev_xm1 = self.db.execute("SELECT revision FROM core.matches WHERE id = %s", (m_xm,)).fetchone()[0]
            self.assertEqual(rev_xm1, rev_xm0 + 1, "Player-backed Opta team_match_stats change (0.60->0.20) MUST bump core.matches.revision!")
            ds_xm1 = self.db.execute("SELECT scope_kind::text, player_id, team_id, competition_season_id FROM ops.dirty_scopes ORDER BY scope_kind, team_id").fetchall()
            self.assertEqual(
                ds_xm1,
                [("team_season", None, min(t_h, t_a), cs_id), ("team_season", None, max(t_h, t_a), cs_id)],
                f"Player-backed Opta xG change MUST enqueue team_season for BOTH clubs! got {ds_xm1}",
            )
            rv_xm1 = dict(
                self.db.execute(
                    "SELECT (resource_kind::text || ':' || resource_id::text), version FROM ops.resource_versions WHERE (resource_kind='home' AND resource_id=1) OR (resource_kind='match' AND resource_id=%s) OR (resource_kind='competition_season' AND resource_id=%s)",
                    (m_xm, cs_id),
                ).fetchall()
            )
            for rk in (f"match:{m_xm}", f"competition_season:{cs_id}", "home:1"):
                self.assertGreater(rv_xm1.get(rk, 0), rv_xm0.get(rk, 0), f"ops.resource_versions[{rk}] MUST bump on player-backed xG change!")

            # Identical no-op replay MUST produce ZERO revision bump, ZERO dirty_scopes, and ZERO resource_versions bump!
            self.db.execute("DELETE FROM ops.dirty_scopes")
            ingest.load_xmetrics(self.db, p_xm_upd)
            self.assertEqual(self.db.execute("SELECT revision FROM core.matches WHERE id = %s", (m_xm,)).fetchone()[0], rev_xm1, "Identical no-op load_xmetrics replay MUST NOT bump revision!")
            self.assertEqual(self.db.execute("SELECT count(*) FROM ops.dirty_scopes").fetchone()[0], 0, "Identical no-op load_xmetrics replay MUST enqueue 0 dirty_scopes!")
            rv_xm2 = dict(
                self.db.execute(
                    "SELECT (resource_kind::text || ':' || resource_id::text), version FROM ops.resource_versions WHERE (resource_kind='home' AND resource_id=1) OR (resource_kind='match' AND resource_id=%s) OR (resource_kind='competition_season' AND resource_id=%s)",
                    (m_xm, cs_id),
                ).fetchall()
            )
            self.assertEqual(rv_xm2, rv_xm1, "Identical no-op load_xmetrics replay MUST NOT bump ops.resource_versions!")

            # PitchAPI-linked match: NULL -> filled triggers invalidation, while already-calibrated PitchAPI preserve is a 0-write no-op!
            m_pa = self.db.execute(
                "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-12-06','finished',%s,%s,2,1,'pitchapi') RETURNING id",
                (cs_id, t_h, t_a),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','opta','om_r10_pa',%s,true),('match','pitchapi','pa_r10_pa',%s,true)", (m_pa, m_pa))
            self.db.execute("INSERT INTO core.team_match_stats(season_id,match_id,team_id,period,xg,npxg,xgot) VALUES (2025,%s,%s,'all',NULL,NULL,NULL),(2025,%s,%s,'all',1.45,1.20,0.90)", (m_pa, t_h, m_pa, t_a))
            self.db.execute("DELETE FROM ops.dirty_scopes")
            rev_pa0 = self.db.execute("SELECT revision FROM core.matches WHERE id = %s", (m_pa,)).fetchone()[0]
            p_pa1 = Path(td) / "xm_r10_pa1.parquet"
            _write_parquet(
                p_pa1,
                {
                    "match_id": ["om_r10_pa", "om_r10_pa"],
                    "team_id": ["ot_r10_h", "ot_r10_a"],
                    "player_id": ["op_r10_xm", "op_r10_anc"],
                    "xg": [0.35, 0.99],
                    "npxg": [0.35, 0.80],
                    "xgot": [0.25, 0.50],
                },
            )
            ingest.load_xmetrics(self.db, p_pa1)
            pa_h = self.db.execute("SELECT xg FROM core.team_match_stats WHERE season_id=2025 AND match_id=%s AND team_id=%s", (m_pa, t_h)).fetchone()[0]
            pa_a = self.db.execute("SELECT xg FROM core.team_match_stats WHERE season_id=2025 AND match_id=%s AND team_id=%s", (m_pa, t_a)).fetchone()[0]
            self.assertAlmostEqual(pa_h, 0.35, places=2)
            self.assertAlmostEqual(pa_a, 1.45, places=2, msg="PitchAPI calibrated xG MUST remain preserved!")
            rev_pa1 = self.db.execute("SELECT revision FROM core.matches WHERE id = %s", (m_pa,)).fetchone()[0]
            self.assertEqual(rev_pa1, rev_pa0 + 1, "PitchAPI NULL->filled team_match_stats change MUST bump core.matches.revision!")
            ds_pa1 = self.db.execute("SELECT scope_kind::text, player_id, team_id, competition_season_id FROM ops.dirty_scopes ORDER BY scope_kind, team_id").fetchall()
            self.assertEqual(ds_pa1, [("team_season", None, min(t_h, t_a), cs_id), ("team_season", None, max(t_h, t_a), cs_id)])

            # Second run with different Opta values on PitchAPI match where BOTH clubs are already populated -> preserved -> 0 writes!
            self.db.execute("DELETE FROM ops.dirty_scopes")
            p_pa2 = Path(td) / "xm_r10_pa2.parquet"
            _write_parquet(
                p_pa2,
                {
                    "match_id": ["om_r10_pa", "om_r10_pa"],
                    "team_id": ["ot_r10_h", "ot_r10_a"],
                    "player_id": ["op_r10_xm", "op_r10_anc"],
                    "xg": [0.88, 0.77],
                    "npxg": [0.88, 0.66],
                    "xgot": [0.55, 0.44],
                },
            )
            ingest.load_xmetrics(self.db, p_pa2)
            self.assertEqual(self.db.execute("SELECT revision FROM core.matches WHERE id = %s", (m_pa,)).fetchone()[0], rev_pa1, "Preserved PitchAPI no-op replay MUST NOT bump revision!")
            self.assertEqual(self.db.execute("SELECT count(*) FROM ops.dirty_scopes").fetchone()[0], 0, "Preserved PitchAPI no-op replay MUST enqueue 0 dirty_scopes!")

    def test_r11_final_2_audit_fixes_e2e(self):
        """R11 E2E verification for the 2 Round 10 Pass 6 audit fixes (#282):
        26a. R10-P1-1: Multi-player legacy phantom_pms: journal replay tracks per-(match_id, root_pid)
             coverage (so p7 matching lineup_players NEVER short-circuits p8's agg.player_season_stats
             pinpoint or p9's team_scopes fallback!) and multi-player not-j_mids legacy journal
             tracks per-(ed, root_pid) coverage instead of gating on `if not entry_p_scopes:`.
        26b. R10-P1-2: Pass 6 full-edition live-player purge on competition_season_id + team_id tables
             runs live_pid_eds_full_list BEFORE season_id so a full journal in ed_a + scoped journal
             for (ed_b, p7, t1) preserves untouched (ed_b, p7, t2) in agg.player_season_stats and
             agg.player_list_teams; and multi-season uncovered_full_ps is keyed by (p, s) so a known
             edition in 2025 NEVER shadows an edition-less full journal in 2024!
        """
        self._reset_data()
        seed = self._seed_pitchapi_world()
        from vega.panna import ownership

        ed_a = seed["cs_ligue1"]
        comp_cup = self.db.execute("INSERT INTO core.competitions(name,kind,country_code) VALUES ('R11 Cup','cup','FRA') RETURNING id").fetchone()[0]
        ed_b = self.db.execute("INSERT INTO core.competition_seasons(competition_id,season_id) VALUES (%s,2025) RETURNING id", (comp_cup,)).fetchone()[0]
        self.db.execute("INSERT INTO core.seasons(id, label) VALUES (2024, '2024/2025') ON CONFLICT DO NOTHING")
        ed_2024 = self.db.execute("INSERT INTO core.competition_seasons(competition_id,season_id) VALUES (%s,2024) RETURNING id", (comp_cup,)).fetchone()[0]
        t1, t2 = seed["t_psg"], seed["t_om"]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('team','opta','ot_r11_1',%s,true),('team','opta','ot_r11_2',%s,true)", (t1, t2))

        with tempfile.TemporaryDirectory() as td:
            p_anc = self.db.execute("INSERT INTO core.players(name) VALUES ('R11 Anchor') RETURNING id").fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('player','opta','op_r11_anc',%s,true)", (p_anc,))
            m_anc = self.db.execute(
                "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-12-01','finished',%s,%s,1,0,'opta') RETURNING id",
                (ed_a, t1, t2),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','opta','om_r11_anc',%s,true)", (m_anc,))
            p_bio = Path(td) / "bios_r11.parquet"
            p_lu = Path(td) / "lu_r11.parquet"
            _write_parquet(p_bio, {"player_id": ["op_r11_anc"], "player_name": ["R11 Anchor"]})
            _write_parquet(p_lu, {"match_id": ["om_r11_anc"], "team_id": ["ot_r11_1"], "player_id": ["op_r11_anc"], "player_name": ["R11 Anchor"], "shirt_number": [9], "is_starter": [True], "minutes_played": [90]})

            # 26a. R10-P1-1: Legacy multi-player phantom_pms: with p7 in lineup_players (t1) AND p8 ONLY in
            # stale agg.player_season_stats (t2) in the SAME match m_ph (plus p_no_m2 in a not-j_mids legacy row)!
            p7 = self.db.execute("INSERT INTO core.players(name) VALUES ('R11 P7 Lineup') RETURNING id").fetchone()[0]
            p8 = self.db.execute("INSERT INTO core.players(name) VALUES ('R11 P8 AggOnly') RETURNING id").fetchone()[0]
            p9 = self.db.execute("INSERT INTO core.players(name) VALUES ('R11 P9 Uncovered') RETURNING id").fetchone()[0]
            m_ph = self.db.execute(
                "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-12-02','finished',%s,%s,2,1,'opta') RETURNING id",
                (ed_a, t1, t2),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,true,7)", (m_ph, t1, p7))
            self.db.execute(
                """INSERT INTO agg.player_season_stats(player_id, team_id, competition_season_id, season_id, appearances, starts, minutes)
                   VALUES (%s, %s, %s, 2025, 1, 1, 90),
                          (%s, %s, %s, 2025, 1, 0, 12),
                          (%s, %s, %s, 2025, 4, 4, 360)""",
                (p7, t1, ed_a, p8, t2, ed_a, p8, t2, ed_b),
            )
            self.db.execute(
                """INSERT INTO ops.panna_sync_state(release_tag, asset_name, status, checkpoint)
                   VALUES (%s, 'phantom_pms:r11_multi', 'pending', %s)""",
                (ownership._AGG_PENDING_TAG, json.dumps({"pids": [p7, p8], "eds": [ed_a], "mids": [m_ph], "seasons": [2025]})),
            )
            # Also test not-j_mids multi-player legacy row where p7 has core appearance in ed_a and p9 has ONLY agg row in ed_a!
            self.db.execute(
                "INSERT INTO agg.player_season_stats(player_id, team_id, competition_season_id, season_id, appearances, starts, minutes) VALUES (%s, %s, %s, 2025, 2, 2, 180)",
                (p9, t2, ed_a),
            )
            self.db.execute(
                """INSERT INTO ops.panna_sync_state(release_tag, asset_name, status, checkpoint)
                   VALUES (%s, 'phantom_pms:r11_no_mids', 'pending', %s)""",
                (ownership._AGG_PENDING_TAG, json.dumps({"pids": [p7, p9], "eds": [ed_a], "seasons": [2025]})),
            )
            # Also test multi-player legacy row where p7 matches lineup_players AND p10 has neither core nor agg -> team_scopes fallback MUST fire!
            p10 = self.db.execute("INSERT INTO core.players(name) VALUES ('R11 P10 EdgeFallback') RETURNING id").fetchone()[0]
            m_ph2 = self.db.execute(
                "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-12-03','finished',%s,%s,0,0,'opta') RETURNING id",
                (ed_b, t1, t2),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,true,7)", (m_ph2, t1, p7))
            self.db.execute(
                """INSERT INTO ops.panna_sync_state(release_tag, asset_name, status, checkpoint)
                   VALUES (%s, 'phantom_pms:r11_multi_fallback', 'pending', %s)""",
                (ownership._AGG_PENDING_TAG, json.dumps({"pids": [p7, p10], "eds": [ed_b], "mids": [m_ph2], "seasons": [2025]})),
            )
            self.db.execute("DELETE FROM ops.dirty_scopes")
            rep_a = ownership.repair_player_ownership(self.db, opta_players_path=p_bio, opta_lineups_path=p_lu, calc_conn=self.db, dry_run=False)
            self.assertEqual(rep_a["status"], "ok")
            ds_a = self.db.execute("SELECT scope_kind::text, player_id, team_id, competition_season_id FROM ops.dirty_scopes ORDER BY scope_kind, player_id NULLS FIRST, team_id").fetchall()
            self.assertFalse(any(r[0] == "competition_season" for r in ds_a), f"Legacy multi-player phantom_pms MUST NEVER promote to competition_season! got {ds_a}")
            self.assertIn(("player_season", p7, t1, ed_a), ds_a, f"Expected p7 queued! got {ds_a}")
            self.assertIn(("player_season", p8, t2, ed_a), ds_a, f"p7 matching lineup_players MUST NOT skip p8 agg pinpoint! got {ds_a}")
            self.assertIn(("player_season", p9, t2, ed_a), ds_a, f"p7 matching core in not-j_mids branch MUST NOT skip p9 agg fallback! got {ds_a}")
            self.assertIn(("team_season", None, t1, ed_b), ds_a, f"Uncovered p10 in m_ph2 MUST trigger home team_season fallback even though p7 matched! got {ds_a}")
            self.assertIn(("team_season", None, t2, ed_b), ds_a, f"Uncovered p10 in m_ph2 MUST trigger away team_season fallback even though p7 matched! got {ds_a}")
            p8_left = self.db.execute("SELECT competition_season_id, team_id FROM agg.player_season_stats WHERE player_id = %s", (p8,)).fetchall()
            self.assertEqual(p8_left, [(ed_b, t2)], f"p8 stale (ed_a, t2) MUST be purged while preserving (ed_b, t2)! got {p8_left}")
            self.assertEqual(self.db.execute("SELECT count(*) FROM agg.player_season_stats WHERE player_id = %s AND competition_season_id = %s", (p9, ed_a)).fetchone()[0], 0)

            # 26b. R10-P1-2: Full journal for p_mix in ed_a + scoped journal for (ed_b, p_mix, t1) in season_id=2025
            # MUST delete (ed_a, p_mix, t1) and (ed_b, p_mix, t1) while PRESERVING untouched (ed_b, p_mix, t2)!
            # AND a multi-season full journal with eds=[ed_a] (2025) + pid_seasons=[[p_mix, 2024], [p_mix, 2025]]
            # MUST still purge 2024 (ed_2024) because uncovered_full_ps is keyed by (p, s), not just p!
            p_mix = self.db.execute("INSERT INTO core.players(name) VALUES ('R11 Mixed Full+Scoped') RETURNING id").fetchone()[0]
            self.db.execute(
                """INSERT INTO agg.player_season_stats(player_id, team_id, competition_season_id, season_id, appearances, starts, minutes)
                   VALUES (%s, %s, %s, 2025, 10, 10, 900),
                          (%s, %s, %s, 2025, 6, 6, 540),
                          (%s, %s, %s, 2025, 8, 8, 720),
                          (%s, %s, %s, 2024, 5, 5, 450)""",
                (p_mix, t1, ed_a, p_mix, t1, ed_b, p_mix, t2, ed_b, p_mix, t1, ed_2024),
            )
            self.db.execute(
                """INSERT INTO agg.player_list_teams(competition_season_id, player_id, team_id, season_id, first_order)
                   VALUES (%s, %s, %s, 2025, 1),
                          (%s, %s, %s, 2025, 1),
                          (%s, %s, %s, 2025, 2),
                          (%s, %s, %s, 2024, 1)""",
                (ed_a, p_mix, t1, ed_b, p_mix, t1, ed_b, p_mix, t2, ed_2024, p_mix, t1),
            )
            self.db.execute(
                """INSERT INTO agg.player_list_positions(competition_season_id, player_id, position_number, season_id, minutes, first_order)
                   VALUES (%s, %s, 9, 2025, 900, 1),
                          (%s, %s, 9, 2025, 540, 1),
                          (%s, %s, 9, 2024, 450, 1)""",
                (ed_a, p_mix, ed_b, p_mix, ed_2024, p_mix),
            )
            self.db.execute(
                """INSERT INTO ops.panna_sync_state(release_tag, asset_name, status, checkpoint)
                   VALUES (%s, 'p1:r11_full_ed_a', 'pending', %s),
                          (%s, 'phantom_pms:r11_scoped_ed_b_t1', 'pending', %s)""",
                (
                    ownership._AGG_PENDING_TAG,
                    json.dumps({"pids": [p_mix], "eds": [ed_a], "seasons": [2024, 2025], "pid_seasons": [[p_mix, 2024], [p_mix, 2025]]}),
                    ownership._AGG_PENDING_TAG,
                    json.dumps({"scoped_only": True, "pids": [p_mix], "eds": [ed_b], "seasons": [2025], "pid_seasons": [[p_mix, 2025]], "player_scopes": [[ed_b, p_mix, t1]]}),
                ),
            )
            self.db.execute("DELETE FROM ops.dirty_scopes")
            rep_b = ownership.repair_player_ownership(self.db, opta_players_path=p_bio, opta_lineups_path=p_lu, calc_conn=self.db, dry_run=False)
            self.assertEqual(rep_b["status"], "ok")
            pss_mix = self.db.execute(
                "SELECT competition_season_id, team_id, appearances FROM agg.player_season_stats WHERE player_id = %s ORDER BY competition_season_id, team_id",
                (p_mix,),
            ).fetchall()
            self.assertEqual(
                pss_mix,
                [(ed_b, t2, 8)],
                f"Full journal (ed_a, 2024+2025) + scoped (ed_b, t1) MUST preserve untouched (ed_b, t2) AND purge ed_a, (ed_b, t1), and uncovered 2024! got {pss_mix}",
            )
            plt_mix = self.db.execute(
                "SELECT competition_season_id, team_id FROM agg.player_list_teams WHERE player_id = %s ORDER BY competition_season_id, team_id",
                (p_mix,),
            ).fetchall()
            self.assertEqual(plt_mix, [(ed_b, t2)], f"agg.player_list_teams MUST preserve untouched (ed_b, t2) and purge ed_2024! got {plt_mix}")
            plp_mix = self.db.execute(
                "SELECT competition_season_id FROM agg.player_list_positions WHERE player_id = %s",
                (p_mix,),
            ).fetchall()
            self.assertEqual(plp_mix, [], f"agg.player_list_positions MUST purge ed_a, ed_b, AND uncovered 2024 (ed_2024)! got {plp_mix}")
            ds_mix = self.db.execute("SELECT scope_kind::text, player_id, team_id, competition_season_id FROM ops.dirty_scopes ORDER BY scope_kind, competition_season_id, player_id NULLS FIRST, team_id NULLS FIRST").fetchall()
            self.assertEqual(
                ds_mix,
                [("competition_season", None, None, ed_a), ("player_season", p_mix, t1, ed_b)],
                f"Expected competition_season(ed_a) + player_season(ed_b, p_mix, t1)! got {ds_mix}",
            )

    def test_r12_final_2_audit_fixes_e2e(self):
        """R12 E2E verification for the 2 Round 11 Pass 6 audit fixes (#286):
        27a. R11-P1-1: Full journal explicitly naming a deleted edition (e.g. eds=[999999] in 2025)
             MUST NOT widen into uncovered_full_ps and wipe surviving sibling edition ed_b in 2025!
        27b. R11-P1-2: Genuinely edition-less 2024 full journal with a surviving core appearance in
             ed_2024 MUST purge stale 2024 agg rows AND enqueue ('player_season', p_24, t1, ed_2024)
             in ops.dirty_scopes (never widening ed_2024 to competition_season) + bump
             ops.resource_versions for ed_2024 AND for any zero-fact purged agg edition ed_2024_zero!
        """
        self._reset_data()
        seed = self._seed_pitchapi_world()
        from vega.panna import ownership

        ed_a = seed["cs_ligue1"]
        comp_cup = self.db.execute("INSERT INTO core.competitions(name,kind,country_code) VALUES ('R12 Cup','cup','FRA') RETURNING id").fetchone()[0]
        comp_cup2 = self.db.execute("INSERT INTO core.competitions(name,kind,country_code) VALUES ('R12 Cup2','cup','FRA') RETURNING id").fetchone()[0]
        ed_b = self.db.execute("INSERT INTO core.competition_seasons(competition_id,season_id) VALUES (%s,2025) RETURNING id", (comp_cup,)).fetchone()[0]
        self.db.execute("INSERT INTO core.seasons(id, label) VALUES (2024, '2024/2025') ON CONFLICT DO NOTHING")
        self.db.execute("SELECT core.ensure_season_partitions(2024)")
        ed_2024 = self.db.execute("INSERT INTO core.competition_seasons(competition_id,season_id) VALUES (%s,2024) RETURNING id", (comp_cup,)).fetchone()[0]
        ed_2024_zero = self.db.execute("INSERT INTO core.competition_seasons(competition_id,season_id) VALUES (%s,2024) RETURNING id", (comp_cup2,)).fetchone()[0]
        t1, t2 = seed["t_psg"], seed["t_om"]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('team','opta','ot_r12_1',%s,true),('team','opta','ot_r12_2',%s,true)", (t1, t2))

        with tempfile.TemporaryDirectory() as td:
            p_anc = self.db.execute("INSERT INTO core.players(name) VALUES ('R12 Anchor') RETURNING id").fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('player','opta','op_r12_anc',%s,true)", (p_anc,))
            m_anc = self.db.execute(
                "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-12-01','finished',%s,%s,1,0,'opta') RETURNING id",
                (ed_a, t1, t2),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','opta','om_r12_anc',%s,true)", (m_anc,))
            p_bio = Path(td) / "bios_r12.parquet"
            p_lu = Path(td) / "lu_r12.parquet"
            _write_parquet(p_bio, {"player_id": ["op_r12_anc"], "player_name": ["R12 Anchor"]})
            _write_parquet(p_lu, {"match_id": ["om_r12_anc"], "team_id": ["ot_r12_1"], "player_id": ["op_r12_anc"], "player_name": ["R12 Anchor"], "shirt_number": [9], "is_starter": [True], "minutes_played": [90]})

            # 27a. R11-P1-1: Deleted explicit edition (999999) in season 2025 MUST NOT wipe surviving sibling ed_b!
            p_del = self.db.execute("INSERT INTO core.players(name) VALUES ('R12 DeletedEd Survivor') RETURNING id").fetchone()[0]
            self.db.execute(
                "INSERT INTO agg.player_season_stats(player_id, team_id, competition_season_id, season_id, appearances, starts, minutes) VALUES (%s, %s, %s, 2025, 9, 9, 810)",
                (p_del, t1, ed_b),
            )
            self.db.execute(
                "INSERT INTO agg.player_list_teams(competition_season_id, player_id, team_id, season_id, first_order) VALUES (%s, %s, %s, 2025, 1)",
                (ed_b, p_del, t1),
            )
            self.db.execute(
                "INSERT INTO agg.player_list_positions(competition_season_id, player_id, position_number, season_id, minutes, first_order) VALUES (%s, %s, 9, 2025, 810, 1)",
                (ed_b, p_del),
            )
            self.db.execute(
                """INSERT INTO ops.panna_sync_state(release_tag, asset_name, status, checkpoint)
                   VALUES (%s, 'p1:r12_deleted_ed', 'pending', %s)""",
                (ownership._AGG_PENDING_TAG, json.dumps({"pids": [p_del], "eds": [999999], "seasons": [2025], "pid_seasons": [[p_del, 2025]]})),
            )
            self.db.execute("DELETE FROM ops.dirty_scopes")
            rep_a = ownership.repair_player_ownership(self.db, opta_players_path=p_bio, opta_lineups_path=p_lu, calc_conn=self.db, dry_run=False)
            self.assertEqual(rep_a["status"], "ok")
            self.assertEqual(
                self.db.execute("SELECT competition_season_id, team_id, appearances FROM agg.player_season_stats WHERE player_id = %s", (p_del,)).fetchall(),
                [(ed_b, t1, 9)],
                "Deleted explicit edition 999999 MUST NEVER wipe surviving sibling edition ed_b in agg.player_season_stats!",
            )
            self.assertEqual(
                self.db.execute("SELECT competition_season_id, team_id FROM agg.player_list_teams WHERE player_id = %s", (p_del,)).fetchall(),
                [(ed_b, t1)],
                "Deleted explicit edition 999999 MUST NEVER wipe surviving sibling edition ed_b in agg.player_list_teams!",
            )
            self.assertEqual(
                self.db.execute("SELECT competition_season_id FROM agg.player_list_positions WHERE player_id = %s", (p_del,)).fetchall(),
                [(ed_b,)],
                "Deleted explicit edition 999999 MUST NEVER wipe surviving sibling edition ed_b in agg.player_list_positions!",
            )
            self.assertEqual(self.db.execute("SELECT count(*) FROM ops.panna_sync_state WHERE release_tag = %s", (ownership._AGG_PENDING_TAG,)).fetchone()[0], 0)

            # 27b. R11-P1-2: Genuinely edition-less 2024 full journal with surviving core appearance in ed_2024
            # MUST enqueue ('player_season', p_24, t1, ed_2024) + bump ops.resource_versions(ed_2024), AND bump
            # ops.resource_versions(ed_2024_zero) when zero-fact stale agg rows are purged!
            p_24 = self.db.execute("INSERT INTO core.players(name) VALUES ('R12 Editionless 2024 Live') RETURNING id").fetchone()[0]
            p_24_zero = self.db.execute("INSERT INTO core.players(name) VALUES ('R12 Editionless 2024 Zero') RETURNING id").fetchone()[0]
            m_2024 = self.db.execute(
                "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2024,'2024-11-15','finished',%s,%s,2,0,'opta') RETURNING id",
                (ed_2024, t1, t2),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.player_match_stats(season_id,match_id,team_id,player_id,minutes_played) VALUES (2024,%s,%s,%s,90)", (m_2024, t1, p_24))
            self.db.execute(
                """INSERT INTO agg.player_season_stats(player_id, team_id, competition_season_id, season_id, appearances, starts, minutes)
                   VALUES (%s, %s, %s, 2024, 5, 5, 450),
                          (%s, %s, %s, 2024, 1, 0, 10),
                          (%s, %s, %s, 2024, 2, 2, 180)""",
                (p_24, t1, ed_2024, p_24, t2, ed_2024, p_24_zero, t1, ed_2024_zero),
            )
            self.db.execute(
                """INSERT INTO ops.panna_sync_state(release_tag, asset_name, status, checkpoint)
                   VALUES (%s, 'p1:r12_edless_2024_live', 'pending', %s),
                          (%s, 'p1:r12_edless_2024_zero', 'pending', %s)""",
                (
                    ownership._AGG_PENDING_TAG,
                    json.dumps({"pids": [p_24], "eds": [ed_a], "seasons": [2024, 2025], "pid_seasons": [[p_24, 2024], [p_24, 2025]]}),
                    ownership._AGG_PENDING_TAG,
                    json.dumps({"pids": [p_24_zero], "eds": [], "seasons": [2024], "pid_seasons": [[p_24_zero, 2024]]}),
                ),
            )
            self.db.execute("DELETE FROM ops.dirty_scopes")
            rv_before = dict(
                self.db.execute(
                    "SELECT resource_id, version FROM ops.resource_versions WHERE resource_kind = 'competition_season' AND resource_id = ANY(%s)",
                    ([ed_2024, ed_2024_zero],),
                ).fetchall()
            )
            rep_b = ownership.repair_player_ownership(self.db, opta_players_path=p_bio, opta_lineups_path=p_lu, calc_conn=self.db, dry_run=False)
            self.assertEqual(rep_b["status"], "ok")
            self.assertEqual(self.db.execute("SELECT count(*) FROM agg.player_season_stats WHERE player_id = ANY(%s)", ([p_24, p_24_zero],)).fetchone()[0], 0)
            ds_b = self.db.execute("SELECT scope_kind::text, player_id, team_id, competition_season_id FROM ops.dirty_scopes ORDER BY scope_kind, competition_season_id, player_id NULLS FIRST, team_id NULLS FIRST").fetchall()
            self.assertEqual(
                ds_b,
                [("competition_season", None, None, ed_a), ("player_season", p_24, t1, ed_2024)],
                f"Edition-less 2024 with live core appearance MUST enqueue surgical ('player_season', p_24, t1, ed_2024)! got {ds_b}",
            )
            rv_after = dict(
                self.db.execute(
                    "SELECT resource_id, version FROM ops.resource_versions WHERE resource_kind = 'competition_season' AND resource_id = ANY(%s)",
                    ([ed_2024, ed_2024_zero],),
                ).fetchall()
            )
            self.assertGreater(rv_after.get(ed_2024, 0), rv_before.get(ed_2024, 0), "ops.resource_versions MUST bump for ed_2024!")
            self.assertGreater(rv_after.get(ed_2024_zero, 0), rv_before.get(ed_2024_zero, 0), "ops.resource_versions MUST bump for zero-fact purged ed_2024_zero!")
            self.assertEqual(self.db.execute("SELECT count(*) FROM ops.panna_sync_state WHERE release_tag = %s", (ownership._AGG_PENDING_TAG,)).fetchone()[0], 0)

    def test_r13_final_3_audit_fixes_e2e(self):
        """R13 E2E verification for the 3 Round 12 Pass 6 audit fixes (#289):
        28a. R12-P1-1: Independent explicit-edition full journal (ed_4, 2025) MUST NOT suppress an
             independent edition-less full journal (eds=[], 2025) for the same player — ed_5 MUST be
             purged and queued as surgical ('player_season', p_co, t1, ed_5) without redundant
             player_season on ed_4 (already queued as competition_season).
        28b. R12-P2-1: Zero-fact edition discovery covers ALL competition_season_id-bearing agg.* tables
             (e.g. agg.player_grade_editions for live uncovered_full_ps AND agg.player_list_positions
             for merged_pids_all) and bumps ops.resource_versions for every discovered edition!
        28c. R12-P2-2: Discovered zero-fact editions are durably persisted to pass6:discovered_eds
             BEFORE any agg_target delete chunk so a crash after agg delete still bumps
             ops.resource_versions on retry and clears pass6:discovered_eds atomically!
        """
        from unittest.mock import patch

        self._reset_data()
        seed = self._seed_pitchapi_world()
        from vega.panna import ownership

        ed_4 = seed["cs_ligue1"]
        c_5 = self.db.execute("INSERT INTO core.competitions(name,kind,country_code) VALUES ('R13 Cup5','cup','FRA') RETURNING id").fetchone()[0]
        c_g = self.db.execute("INSERT INTO core.competitions(name,kind,country_code) VALUES ('R13 CupG','cup','FRA') RETURNING id").fetchone()[0]
        c_m = self.db.execute("INSERT INTO core.competitions(name,kind,country_code) VALUES ('R13 CupM','cup','FRA') RETURNING id").fetchone()[0]
        c_cr = self.db.execute("INSERT INTO core.competitions(name,kind,country_code) VALUES ('R13 CupCr','cup','FRA') RETURNING id").fetchone()[0]
        ed_5 = self.db.execute("INSERT INTO core.competition_seasons(competition_id,season_id) VALUES (%s,2025) RETURNING id", (c_5,)).fetchone()[0]
        self.db.execute("INSERT INTO core.seasons(id, label) VALUES (2024, '2024/2025') ON CONFLICT DO NOTHING")
        self.db.execute("SELECT core.ensure_season_partitions(2024)")
        ed_grade = self.db.execute("INSERT INTO core.competition_seasons(competition_id,season_id) VALUES (%s,2024) RETURNING id", (c_g,)).fetchone()[0]
        ed_mloser = self.db.execute("INSERT INTO core.competition_seasons(competition_id,season_id) VALUES (%s,2024) RETURNING id", (c_m,)).fetchone()[0]
        ed_crash = self.db.execute("INSERT INTO core.competition_seasons(competition_id,season_id) VALUES (%s,2024) RETURNING id", (c_cr,)).fetchone()[0]
        t1, t2 = seed["t_psg"], seed["t_om"]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('team','opta','ot_r13_1',%s,true),('team','opta','ot_r13_2',%s,true)", (t1, t2))

        with tempfile.TemporaryDirectory() as td:
            p_anc = self.db.execute("INSERT INTO core.players(name) VALUES ('R13 Anchor') RETURNING id").fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('player','opta','op_r13_anc',%s,true)", (p_anc,))
            m_anc = self.db.execute(
                "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-12-01','finished',%s,%s,1,0,'opta') RETURNING id",
                (ed_4, t1, t2),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','opta','om_r13_anc',%s,true)", (m_anc,))
            p_bio = Path(td) / "bios_r13.parquet"
            p_lu = Path(td) / "lu_r13.parquet"
            _write_parquet(p_bio, {"player_id": ["op_r13_anc"], "player_name": ["R13 Anchor"]})
            _write_parquet(p_lu, {"match_id": ["om_r13_anc"], "team_id": ["ot_r13_1"], "player_id": ["op_r13_anc"], "player_name": ["R13 Anchor"], "shirt_number": [9], "is_starter": [True], "minutes_played": [90]})

            # 28a. R12-P1-1: Independent explicit-edition (ed_4, 2025) + edition-less (eds=[], 2025) for same player
            p_co = self.db.execute("INSERT INTO core.players(name) VALUES ('R13 Coexisting 2025') RETURNING id").fetchone()[0]
            m_4 = self.db.execute(
                "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-12-02','finished',%s,%s,1,0,'opta') RETURNING id",
                (ed_4, t1, t2),
            ).fetchone()[0]
            m_5 = self.db.execute(
                "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-12-03','finished',%s,%s,2,1,'opta') RETURNING id",
                (ed_5, t1, t2),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.player_match_stats(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,90),(2025,%s,%s,%s,90)", (m_4, t1, p_co, m_5, t1, p_co))
            self.db.execute(
                """INSERT INTO agg.player_season_stats(player_id, team_id, competition_season_id, season_id, appearances, starts, minutes)
                   VALUES (%s, %s, %s, 2025, 3, 3, 270), (%s, %s, %s, 2025, 4, 4, 360)""",
                (p_co, t1, ed_4, p_co, t1, ed_5),
            )
            self.db.execute(
                """INSERT INTO ops.panna_sync_state(release_tag, asset_name, status, checkpoint)
                   VALUES (%s, 'p1:r13_ed4', 'pending', %s),
                          (%s, 'p1:r13_edless_25', 'pending', %s)""",
                (
                    ownership._AGG_PENDING_TAG,
                    json.dumps({"pids": [p_co], "eds": [ed_4], "seasons": [2025], "pid_seasons": [[p_co, 2025]]}),
                    ownership._AGG_PENDING_TAG,
                    json.dumps({"pids": [p_co], "eds": [], "seasons": [2025], "pid_seasons": [[p_co, 2025]]}),
                ),
            )
            self.db.execute("DELETE FROM ops.dirty_scopes")
            rv_a0 = dict(self.db.execute("SELECT resource_id, version FROM ops.resource_versions WHERE resource_kind='competition_season' AND resource_id=ANY(%s)", ([ed_4, ed_5],)).fetchall())
            rep_a = ownership.repair_player_ownership(self.db, opta_players_path=p_bio, opta_lineups_path=p_lu, calc_conn=self.db, dry_run=False)
            self.assertEqual(rep_a["status"], "ok")
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM agg.player_season_stats WHERE player_id = %s", (p_co,)).fetchone()[0],
                0,
                "Explicit-edition journal (ed_4, 2025) MUST NOT suppress edition-less journal (eds=[], 2025) purging ed_5!",
            )
            ds_a = self.db.execute("SELECT scope_kind::text, player_id, team_id, competition_season_id FROM ops.dirty_scopes ORDER BY scope_kind, competition_season_id, player_id NULLS FIRST").fetchall()
            self.assertEqual(
                ds_a,
                [("competition_season", None, None, ed_4), ("player_season", p_co, t1, ed_5)],
                f"Expected competition_season(ed_4) + surgical player_season(ed_5) without redundant player_season(ed_4)! got {ds_a}",
            )
            rv_a1 = dict(self.db.execute("SELECT resource_id, version FROM ops.resource_versions WHERE resource_kind='competition_season' AND resource_id=ANY(%s)", ([ed_4, ed_5],)).fetchall())
            self.assertGreater(rv_a1.get(ed_5, 0), rv_a0.get(ed_5, 0), "ops.resource_versions MUST bump for ed_5!")

            # 28b. R12-P2-1: Discover zero-fact editions across ALL competition_season_id agg.* tables + merged_pids_all!
            p_grade_zero = self.db.execute("INSERT INTO core.players(name) VALUES ('R13 GradeZero') RETURNING id").fetchone()[0]
            p_mloser = self.db.execute("INSERT INTO core.players(name, merged_into) VALUES ('R13 MergedLoser', %s) RETURNING id", (p_anc,)).fetchone()[0]
            self.db.execute(
                "INSERT INTO agg.player_grade_editions(season_id, competition_season_id, player_id, grade_count, grade_minutes, zm_sum) VALUES (2024, %s, %s, 2, 180, 1.0)",
                (ed_grade, p_grade_zero),
            )
            self.db.execute(
                "INSERT INTO agg.player_list_positions(competition_season_id, player_id, position_number, season_id, minutes, first_order) VALUES (%s, %s, 9, 2024, 90, 1)",
                (ed_mloser, p_mloser),
            )
            self.db.execute(
                """INSERT INTO ops.panna_sync_state(release_tag, asset_name, status, checkpoint)
                   VALUES (%s, 'p1:r13_grade_zero', 'pending', %s)""",
                (ownership._AGG_PENDING_TAG, json.dumps({"pids": [p_grade_zero], "eds": [], "seasons": [2024], "pid_seasons": [[p_grade_zero, 2024]]})),
            )
            rv_b0 = dict(self.db.execute("SELECT resource_id, version FROM ops.resource_versions WHERE resource_kind='competition_season' AND resource_id=ANY(%s)", ([ed_grade, ed_mloser],)).fetchall())
            rep_b = ownership.repair_player_ownership(self.db, opta_players_path=p_bio, opta_lineups_path=p_lu, calc_conn=self.db, dry_run=False)
            self.assertEqual(rep_b["status"], "ok")
            self.assertEqual(self.db.execute("SELECT count(*) FROM agg.player_grade_editions WHERE player_id = %s", (p_grade_zero,)).fetchone()[0], 0)
            self.assertEqual(self.db.execute("SELECT count(*) FROM agg.player_list_positions WHERE player_id = %s", (p_mloser,)).fetchone()[0], 0)
            rv_b1 = dict(self.db.execute("SELECT resource_id, version FROM ops.resource_versions WHERE resource_kind='competition_season' AND resource_id=ANY(%s)", ([ed_grade, ed_mloser],)).fetchall())
            self.assertGreater(rv_b1.get(ed_grade, 0), rv_b0.get(ed_grade, 0), "Zero-fact agg.player_grade_editions purge MUST bump ops.resource_versions!")
            self.assertGreater(rv_b1.get(ed_mloser, 0), rv_b0.get(ed_mloser, 0), "Merged-loser agg.player_list_positions purge MUST bump ops.resource_versions!")

            # 28c. R12-P2-2: Crash AFTER agg_target deletes zero-fact row in ed_crash, BEFORE final conn.transaction()
            # MUST durably preserve ed_crash via pass6:discovered_eds and bump ops.resource_versions on retry!
            p_crash = self.db.execute("INSERT INTO core.players(name) VALUES ('R13 CrashZero') RETURNING id").fetchone()[0]
            self.db.execute(
                "INSERT INTO agg.player_season_stats(player_id, team_id, competition_season_id, season_id, appearances, starts, minutes) VALUES (%s, %s, %s, 2024, 2, 2, 180)",
                (p_crash, t1, ed_crash),
            )
            self.db.execute(
                """INSERT INTO ops.panna_sync_state(release_tag, asset_name, status, checkpoint)
                   VALUES (%s, 'p1:r13_crash_edless', 'pending', %s)""",
                (ownership._AGG_PENDING_TAG, json.dumps({"pids": [p_crash], "eds": [], "seasons": [2024], "pid_seasons": [[p_crash, 2024]]})),
            )
            rv_c0 = dict(self.db.execute("SELECT resource_id, version FROM ops.resource_versions WHERE resource_kind='competition_season' AND resource_id=%s", (ed_crash,)).fetchall())

            class _PostPurgeCrash(RuntimeError):
                pass

            with patch.object(ownership, "_bump_invalidation_tx", side_effect=_PostPurgeCrash("simulated crash after agg purge")):
                with self.assertRaises(_PostPurgeCrash):
                    ownership.repair_player_ownership(self.db, opta_players_path=p_bio, opta_lineups_path=p_lu, calc_conn=self.db, dry_run=False)
            # Zero-fact agg row is ALREADY gone, resource_versions not bumped yet, pass6:discovered_eds persisted!
            self.assertEqual(self.db.execute("SELECT count(*) FROM agg.player_season_stats WHERE player_id = %s", (p_crash,)).fetchone()[0], 0)
            disc_row = self.db.execute(
                "SELECT checkpoint FROM ops.panna_sync_state WHERE release_tag = %s AND asset_name = 'pass6:discovered_eds' AND status = 'pending'",
                (ownership._AGG_PENDING_TAG,),
            ).fetchone()
            self.assertIsNotNone(disc_row, "pass6:discovered_eds MUST be persisted BEFORE agg_target delete chunks!")
            self.assertIn(ed_crash, json.loads(disc_row[0]).get("eds", []))
            rv_c_mid = dict(self.db.execute("SELECT resource_id, version FROM ops.resource_versions WHERE resource_kind='competition_season' AND resource_id=%s", (ed_crash,)).fetchall())
            self.assertEqual(rv_c_mid.get(ed_crash, 0), rv_c0.get(ed_crash, 0))

            # Retry MUST bump ops.resource_versions for ed_crash from pass6:discovered_eds and clear all pending rows!
            rep_c = ownership.repair_player_ownership(self.db, opta_players_path=p_bio, opta_lineups_path=p_lu, calc_conn=self.db, dry_run=False)
            self.assertEqual(rep_c["status"], "ok")
            rv_c1 = dict(self.db.execute("SELECT resource_id, version FROM ops.resource_versions WHERE resource_kind='competition_season' AND resource_id=%s", (ed_crash,)).fetchall())
            self.assertGreater(rv_c1.get(ed_crash, 0), rv_c0.get(ed_crash, 0), "Retry after post-purge crash MUST still bump ops.resource_versions for ed_crash!")
            self.assertEqual(self.db.execute("SELECT count(*) FROM ops.panna_sync_state WHERE release_tag = %s", (ownership._AGG_PENDING_TAG,)).fetchone()[0], 0)

    def test_r14_final_2_audit_fixes_e2e(self):
        """R14 E2E verification for the 2 Round 13 Pass 6 audit fixes (#294):
        29a. R13-P1-1: Pass 6 NEVER runs blind WHERE (player_id, season_id) deletes on
             competition_season_id-bearing tables — a concurrently published new edition ed_6
             inserted after pre-purge discovery MUST survive Pass 6 100% intact while pre-discovered
             stale ed_5 is purged!
        29b. R13-P2-1: pass6:discovered_eds persists discovered_seasons alongside discovered_ed_ids
             before any agg_target delete chunk so a post-purge crash on a merged loser's historical
             season 2024 row STILL bumps a finished 2024 league match's updated_at on retry!
        """
        from unittest.mock import patch

        self._reset_data()
        seed = self._seed_pitchapi_world()
        from vega.panna import ownership

        ed_4 = seed["cs_ligue1"]
        c_5 = self.db.execute("INSERT INTO core.competitions(name,kind,country_code) VALUES ('R14 Cup5','cup','FRA') RETURNING id").fetchone()[0]
        c_6 = self.db.execute("INSERT INTO core.competitions(name,kind,country_code) VALUES ('R14 Cup6','cup','FRA') RETURNING id").fetchone()[0]
        ed_5 = self.db.execute("INSERT INTO core.competition_seasons(competition_id,season_id) VALUES (%s,2025) RETURNING id", (c_5,)).fetchone()[0]
        ed_6 = self.db.execute("INSERT INTO core.competition_seasons(competition_id,season_id) VALUES (%s,2025) RETURNING id", (c_6,)).fetchone()[0]
        self.db.execute("INSERT INTO core.seasons(id, label) VALUES (2024, '2024/2025') ON CONFLICT DO NOTHING")
        self.db.execute("SELECT core.ensure_season_partitions(2024)")
        ed_2024_lg = self.db.execute("INSERT INTO core.competition_seasons(competition_id,season_id) VALUES (%s,2024) RETURNING id", (seed["c_ligue1"],)).fetchone()[0]
        t1, t2 = seed["t_psg"], seed["t_om"]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('team','opta','ot_r14_1',%s,true),('team','opta','ot_r14_2',%s,true)", (t1, t2))

        with tempfile.TemporaryDirectory() as td:
            p_anc = self.db.execute("INSERT INTO core.players(name) VALUES ('R14 Anchor') RETURNING id").fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('player','opta','op_r14_anc',%s,true)", (p_anc,))
            m_anc = self.db.execute(
                "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-12-01','finished',%s,%s,1,0,'opta') RETURNING id",
                (ed_4, t1, t2),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','opta','om_r14_anc',%s,true)", (m_anc,))
            p_bio = Path(td) / "bios_r14.parquet"
            p_lu = Path(td) / "lu_r14.parquet"
            _write_parquet(p_bio, {"player_id": ["op_r14_anc"], "player_name": ["R14 Anchor"]})
            _write_parquet(p_lu, {"match_id": ["om_r14_anc"], "team_id": ["ot_r14_1"], "player_id": ["op_r14_anc"], "player_name": ["R14 Anchor"], "shirt_number": [9], "is_starter": [True], "minutes_played": [90]})

            # 29a. R13-P1-1: Concurrent calculator publishes ed_6 right before agg_target deletes begin!
            p_conc = self.db.execute("INSERT INTO core.players(name) VALUES ('R14 Concurrent Ed6') RETURNING id").fetchone()[0]
            self.db.execute(
                "INSERT INTO agg.player_season_stats(player_id, team_id, competition_season_id, season_id, appearances, starts, minutes) VALUES (%s, %s, %s, 2025, 3, 3, 270)",
                (p_conc, t1, ed_5),
            )
            self.db.execute(
                "INSERT INTO agg.player_list_positions(competition_season_id, player_id, position_number, season_id, minutes, first_order) VALUES (%s, %s, 9, 2025, 270, 1)",
                (ed_5, p_conc),
            )
            self.db.execute(
                """INSERT INTO ops.panna_sync_state(release_tag, asset_name, status, checkpoint)
                   VALUES (%s, 'p1:r14_edless_25', 'pending', %s)""",
                (ownership._AGG_PENDING_TAG, json.dumps({"pids": [p_conc], "eds": [], "seasons": [2025], "pid_seasons": [[p_conc, 2025]]})),
            )
            injected = [False]
            real_del_pk = ownership._delete_agg_pk_ordered

            def _inject_concurrent_ed6(*args, **kwargs):
                if not injected[0]:
                    injected[0] = True
                    # Simulate concurrent calculator publishing fresh ed_6 AFTER pre-purge discovery!
                    with psycopg.connect(DSN, autocommit=True) as conc_conn:
                        conc_conn.execute(
                            "INSERT INTO agg.player_season_stats(player_id, team_id, competition_season_id, season_id, appearances, starts, minutes) VALUES (%s, %s, %s, 2025, 1, 1, 90)",
                            (p_conc, t2, ed_6),
                        )
                        conc_conn.execute(
                            "INSERT INTO agg.player_list_positions(competition_season_id, player_id, position_number, season_id, minutes, first_order) VALUES (%s, %s, 7, 2025, 90, 1)",
                            (ed_6, p_conc),
                        )
                return real_del_pk(*args, **kwargs)

            with patch.object(ownership, "_delete_agg_pk_ordered", side_effect=_inject_concurrent_ed6):
                rep_a = ownership.repair_player_ownership(self.db, opta_players_path=p_bio, opta_lineups_path=p_lu, calc_conn=self.db, dry_run=False)
            self.assertEqual(rep_a["status"], "ok")
            self.assertTrue(injected[0], "Expected concurrent ed_6 injection to run before first agg delete")
            pss_conc = self.db.execute(
                "SELECT competition_season_id, team_id, appearances FROM agg.player_season_stats WHERE player_id = %s ORDER BY competition_season_id",
                (p_conc,),
            ).fetchall()
            self.assertEqual(
                pss_conc,
                [(ed_6, t2, 1)],
                f"Pre-discovered ed_5 MUST be purged while concurrently published ed_6 survives untouched! got {pss_conc}",
            )
            plp_conc = self.db.execute(
                "SELECT competition_season_id, position_number FROM agg.player_list_positions WHERE player_id = %s ORDER BY competition_season_id",
                (p_conc,),
            ).fetchall()
            self.assertEqual(
                plp_conc,
                [(ed_6, 7)],
                f"Pre-discovered ed_5 position MUST be purged while concurrently published ed_6 position survives! got {plp_conc}",
            )

            # 29b. R13-P2-1: Post-purge crash on merged loser's historical 2024 row MUST durably preserve
            # discovered_seasons=[2024] in pass6:discovered_eds and bump m_2024_lg.updated_at on retry!
            m_2024_lg = self.db.execute(
                "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source,updated_at) VALUES (%s,2024,'2024-11-20','finished',%s,%s,2,1,'opta','2024-12-01 00:00:00+00') RETURNING id",
                (ed_2024_lg, t1, t2),
            ).fetchone()[0]
            ts_before = self.db.execute("SELECT updated_at FROM core.matches WHERE id = %s", (m_2024_lg,)).fetchone()[0]
            p_hist_dup = self.db.execute("INSERT INTO core.players(name, merged_into) VALUES ('R14 HistDup', %s) RETURNING id", (p_anc,)).fetchone()[0]
            self.db.execute(
                "INSERT INTO agg.player_list_positions(competition_season_id, player_id, position_number, season_id, minutes, first_order) VALUES (%s, %s, 9, 2024, 90, 1)",
                (ed_2024_lg, p_hist_dup),
            )
            cr_id = self.db.execute("INSERT INTO agg.calc_runs(kind, model_version) VALUES ('index', 'r14-test') RETURNING id").fetchone()[0]
            self.db.execute(
                "INSERT INTO agg.player_index(player_id, season_id, vega_index, calc_run_id) VALUES (%s, 2024, 72, %s)",
                (p_hist_dup, cr_id),
            )

            class _PostPurgeHistCrash(RuntimeError):
                pass

            with patch.object(ownership, "_bump_invalidation_tx", side_effect=_PostPurgeHistCrash("crash after merged hist purge")):
                with self.assertRaises(_PostPurgeHistCrash):
                    ownership.repair_player_ownership(self.db, opta_players_path=p_bio, opta_lineups_path=p_lu, calc_conn=self.db, dry_run=False)
            self.assertEqual(self.db.execute("SELECT count(*) FROM agg.player_list_positions WHERE player_id = %s", (p_hist_dup,)).fetchone()[0], 0)
            self.assertEqual(self.db.execute("SELECT count(*) FROM agg.player_index WHERE player_id = %s", (p_hist_dup,)).fetchone()[0], 0)
            self.assertEqual(self.db.execute("SELECT updated_at FROM core.matches WHERE id = %s", (m_2024_lg,)).fetchone()[0], ts_before)
            disc_h = self.db.execute(
                "SELECT checkpoint FROM ops.panna_sync_state WHERE release_tag = %s AND asset_name = 'pass6:discovered_eds' AND status = 'pending'",
                (ownership._AGG_PENDING_TAG,),
            ).fetchone()
            self.assertIsNotNone(disc_h, "pass6:discovered_eds MUST persist before merged-loser agg delete!")
            disc_payload = json.loads(disc_h[0])
            self.assertIn(2024, disc_payload.get("seasons", []), f"pass6:discovered_eds MUST persist discovered_seasons=[2024]! got {disc_payload}")
            self.assertIn(ed_2024_lg, disc_payload.get("eds", []), f"pass6:discovered_eds MUST persist ed_2024_lg! got {disc_payload}")

            # Retry MUST still bump m_2024_lg.updated_at even though agg rows are already gone, and clear pass6:discovered_eds!
            rep_b = ownership.repair_player_ownership(self.db, opta_players_path=p_bio, opta_lineups_path=p_lu, calc_conn=self.db, dry_run=False)
            self.assertEqual(rep_b["status"], "ok")
            ts_after = self.db.execute("SELECT updated_at FROM core.matches WHERE id = %s", (m_2024_lg,)).fetchone()[0]
            self.assertGreater(ts_after, ts_before, "Retry after post-purge crash MUST bump finished 2024 league match updated_at for worker.due_seasons()!")
            self.assertEqual(self.db.execute("SELECT count(*) FROM ops.panna_sync_state WHERE release_tag = %s", (ownership._AGG_PENDING_TAG,)).fetchone()[0], 0)

    def test_r15_final_4_audit_fixes_e2e(self):
        """R15 E2E verification for the 4 Round 14 Pass 6 audit fixes (#299):
        30a. R14-P1-1: Pre-purge discovery scans agg.* BEFORE core.matches JOIN (PMS U LP U PMA),
             eliminating the race window where a new edition committed between the two scans was
             classified as stale and deleted without queueing a player_season rebuild!
        30b. R14-P1-2: pass6:discovered_eds seasons and merged-loser discovered/deleted seasons
             stay isolated in checkpoint_refresh_seasons until after the agg loop (NEVER widening
             cohort_id fallback cur_aff_seasons to unrelated historical seasons!), AND merged-player
             scoped journals resolve canonical root into fact_changed_pid_seasons!
        30c. R14-P2-1: Edition-only frozen table (agg.round_season_race) resolves competition_season_id
             to season_id into discovered_seasons/checkpoint_refresh_seasons so a post-repoint crash
             still bumps the historical league match on retry!
        30d. R14-P2-2: Deliberately retained protected first_z grades in agg.player_match_grades are
             skipped during pre-purge merged-loser discovery so subsequent runs are true 0-op idempotent
             (no repeated pass6:discovered_eds creation and no repeated historical match updated_at bumps!).
        """
        from unittest.mock import patch

        self._reset_data()
        seed = self._seed_pitchapi_world()
        from vega.panna import ownership

        ed_4 = seed["cs_ligue1"]
        c_5 = self.db.execute("INSERT INTO core.competitions(name,kind,country_code) VALUES ('R15 Cup5','cup','FRA') RETURNING id").fetchone()[0]
        c_6 = self.db.execute("INSERT INTO core.competitions(name,kind,country_code) VALUES ('R15 Cup6','cup','FRA') RETURNING id").fetchone()[0]
        ed_5 = self.db.execute("INSERT INTO core.competition_seasons(competition_id,season_id) VALUES (%s,2025) RETURNING id", (c_5,)).fetchone()[0]
        ed_6 = self.db.execute("INSERT INTO core.competition_seasons(competition_id,season_id) VALUES (%s,2025) RETURNING id", (c_6,)).fetchone()[0]
        self.db.execute("INSERT INTO core.seasons(id, label) VALUES (2024, '2024/2025') ON CONFLICT DO NOTHING")
        self.db.execute("SELECT core.ensure_season_partitions(2024)")
        ed_2024_lg = self.db.execute("INSERT INTO core.competition_seasons(competition_id,season_id) VALUES (%s,2024) RETURNING id", (seed["c_ligue1"],)).fetchone()[0]
        t1, t2 = seed["t_psg"], seed["t_om"]
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('team','opta','ot_r15_1',%s,true),('team','opta','ot_r15_2',%s,true)", (t1, t2))

        with tempfile.TemporaryDirectory() as td:
            p_anc = self.db.execute("INSERT INTO core.players(name) VALUES ('R15 Anchor') RETURNING id").fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('player','opta','op_r15_anc',%s,true)", (p_anc,))
            m_anc = self.db.execute(
                "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-12-01','finished',%s,%s,1,0,'opta') RETURNING id",
                (ed_4, t1, t2),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','opta','om_r15_anc',%s,true)", (m_anc,))
            p_bio = Path(td) / "bios_r15.parquet"
            p_lu = Path(td) / "lu_r15.parquet"
            _write_parquet(p_bio, {"player_id": ["op_r15_anc"], "player_name": ["R15 Anchor"]})
            _write_parquet(p_lu, {"match_id": ["om_r15_anc"], "team_id": ["ot_r15_1"], "player_id": ["op_r15_anc"], "player_name": ["R15 Anchor"], "shirt_number": [9], "is_starter": [True], "minutes_played": [90]})

            # 30a. R14-P1-1: Commit core.PMS(ed_6) + agg.PSS(ed_6) right BEFORE agg.player_season_stats pre-purge discovery!
            # When agg.* runs FIRST and core runs SECOND, core observes ed_6 and queues ('player_season', p_race, t2, ed_6)
            # in ops.dirty_scopes so ed_6 is NEVER deleted without a guaranteed rebuild!
            p_race = self.db.execute("INSERT INTO core.players(name) VALUES ('R15 RaceEd6') RETURNING id").fetchone()[0]
            m_6 = self.db.execute(
                "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-12-02','finished',%s,%s,2,1,'opta') RETURNING id",
                (ed_6, t1, t2),
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO agg.player_season_stats(player_id, team_id, competition_season_id, season_id, appearances, starts, minutes) VALUES (%s, %s, %s, 2025, 2, 2, 180)",
                (p_race, t1, ed_5),
            )
            self.db.execute(
                """INSERT INTO ops.panna_sync_state(release_tag, asset_name, status, checkpoint)
                   VALUES (%s, 'p1:r15_edless_race', 'pending', %s)""",
                (ownership._AGG_PENDING_TAG, json.dumps({"pids": [p_race], "eds": [], "seasons": [2025], "pid_seasons": [[p_race, 2025]]})),
            )
            self.db.execute("DELETE FROM ops.dirty_scopes")

            race_injected = [False]

            class _RaceAggConn:
                def __init__(self, raw):
                    self._raw = raw

                def execute(self, query, params=None):
                    q_txt = query.as_string(self._raw) if hasattr(query, "as_string") else str(query)
                    if (
                        not race_injected[0]
                        and "SELECT DISTINCT" in q_txt
                        and "player_season_stats" in q_txt
                        and "season_id" in q_txt
                    ):
                        race_injected[0] = True
                        with psycopg.connect(DSN, autocommit=True) as conc_conn:
                            conc_conn.execute(
                                "INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025, %s, %s, %s, 90)",
                                (m_6, t2, p_race),
                            )
                            conc_conn.execute(
                                "INSERT INTO agg.player_season_stats(player_id, team_id, competition_season_id, season_id, appearances, starts, minutes) VALUES (%s, %s, %s, 2025, 1, 1, 90)",
                                (p_race, t2, ed_6),
                            )
                    return self._raw.execute(query, params)

                def transaction(self):
                    return self._raw.transaction()

                def __getattr__(self, name):
                    return getattr(self._raw, name)

            with psycopg.connect(DSN, autocommit=True) as raw_calc_conn:
                rep_a = ownership.repair_player_ownership(
                    self.db, opta_players_path=p_bio, opta_lineups_path=p_lu,
                    calc_conn=_RaceAggConn(raw_calc_conn), dry_run=False,
                )
            self.assertEqual(rep_a["status"], "ok")
            self.assertTrue(race_injected[0], "Expected concurrent ed_6 commit right before agg.player_season_stats discovery")
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM agg.player_season_stats WHERE player_id = %s AND competition_season_id = %s", (p_race, ed_5)).fetchone()[0],
                0,
                "Stale zero-fact ed_5 MUST still be purged",
            )
            ds_race = self.db.execute(
                "SELECT scope_kind::text, player_id, team_id, competition_season_id FROM ops.dirty_scopes WHERE player_id = %s",
                (p_race,),
            ).fetchall()
            self.assertIn(
                ("player_season", p_race, t2, ed_6),
                ds_race,
                f"R14-P1-1: agg.* discovery MUST run BEFORE core discovery so ed_6 is ALWAYS queued in ops.dirty_scopes! got {ds_race}",
            )

            # 30b. R14-P1-2: pass6:discovered_eds + merged-loser 2024 seasons MUST NOT widen cohort_id fallback
            # cur_aff_seasons to unrelated 2024 cohorts, AND merged-player scoped journals MUST map root into fact_changed_pid_seasons!
            m_2024_lg = self.db.execute(
                "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source,updated_at) VALUES (%s,2024,'2024-11-20','finished',%s,%s,2,1,'opta','2024-12-01 00:00:00+00') RETURNING id",
                (ed_2024_lg, t1, t2),
            ).fetchone()[0]
            ts_24_b0 = self.db.execute("SELECT updated_at FROM core.matches WHERE id = %s", (m_2024_lg,)).fetchone()[0]
            p_m_canon = self.db.execute("INSERT INTO core.players(name) VALUES ('R15 MergedCanon') RETURNING id").fetchone()[0]
            p_m_dup = self.db.execute("INSERT INTO core.players(name, merged_into) VALUES ('R15 MergedDup', %s) RETURNING id", (p_m_canon,)).fetchone()[0]
            cr_id = self.db.execute("INSERT INTO agg.calc_runs(kind, model_version) VALUES ('index', 'r15-test') RETURNING id").fetchone()[0]
            coh_2024 = self.db.execute(
                "INSERT INTO agg.cohorts(key, entity_type, label, season_id, universe, calc_run_id) VALUES ('player:r15:2024', 'player', 'R15 2024', 2024, 'league', %s) RETURNING id",
                (cr_id,),
            ).fetchone()[0]
            coh_2025 = self.db.execute(
                "INSERT INTO agg.cohorts(key, entity_type, label, season_id, universe, calc_run_id) VALUES ('player:r15:2025', 'player', 'R15 2025', 2025, 'league', %s) RETURNING id",
                (cr_id,),
            ).fetchone()[0]
            self.db.execute(
                """INSERT INTO agg.player_percentiles(cohort_id, player_id, metric_key, value_p90, covered_minutes, percentile, rank)
                   VALUES (%s, %s, 'goals', 0.45, 900, 82, 4), (%s, %s, 'goals', 0.55, 900, 88, 2)""",
                (coh_2024, p_m_canon, coh_2025, p_m_canon),
            )
            self.db.execute(
                """INSERT INTO ops.panna_sync_state(release_tag, asset_name, status, checkpoint)
                   VALUES (%s, 'sweep:r15_scoped_merged', 'pending', %s),
                          (%s, 'pass6:discovered_eds', 'pending', %s)""",
                (
                    ownership._AGG_PENDING_TAG,
                    json.dumps({
                        "scoped_only": True, "pids": [p_m_dup], "eds": [ed_4], "seasons": [2025],
                        "pid_seasons": [[p_m_dup, 2025]], "player_scopes": [[ed_4, p_m_dup, t1]],
                    }),
                    ownership._AGG_PENDING_TAG,
                    json.dumps({"scoped_only": True, "pids": [], "eds": [ed_2024_lg], "seasons": [2024]}),
                ),
            )
            rep_b1 = ownership.repair_player_ownership(self.db, opta_players_path=p_bio, opta_lineups_path=p_lu, calc_conn=self.db, dry_run=False)
            self.assertEqual(rep_b1["status"], "ok")
            pct_canon = self.db.execute(
                "SELECT cohort_id FROM agg.player_percentiles WHERE player_id = %s ORDER BY cohort_id",
                (p_m_canon,),
            ).fetchall()
            self.assertEqual(
                pct_canon,
                [(coh_2024,)],
                f"R14-P1-2: p_m_canon MUST keep 2024 percentiles while purging 2025 percentiles via live_pid_seasons_list! got {pct_canon}",
            )
            self.assertGreater(
                self.db.execute("SELECT updated_at FROM core.matches WHERE id = %s", (m_2024_lg,)).fetchone()[0],
                ts_24_b0,
                "pass6:discovered_eds 2024 season MUST still bump finished 2024 league match via checkpoint_refresh_seasons!",
            )

            # 30b-ii: Even with empty live_pid_seasons_list (season-less legacy journal) + stale 2024 merged-loser player_index + pass6:discovered_eds(2024),
            # cur_aff_seasons MUST NOT widen into 2024 and wipe an unrelated live player's 2024 cohort rows!
            self.db.execute("UPDATE core.matches SET updated_at = '2024-12-01 00:00:00+00' WHERE id = %s", (m_2024_lg,))
            ts_24_b2 = self.db.execute("SELECT updated_at FROM core.matches WHERE id = %s", (m_2024_lg,)).fetchone()[0]
            p_live_hist = self.db.execute("INSERT INTO core.players(name) VALUES ('R15 LiveHist') RETURNING id").fetchone()[0]
            self.db.execute(
                "INSERT INTO agg.player_percentiles(cohort_id, player_id, metric_key, value_p90, covered_minutes, percentile, rank) VALUES (%s, %s, 'goals', 0.30, 900, 65, 9)",
                (coh_2024, p_live_hist),
            )
            self.db.execute(
                "INSERT INTO agg.player_index(player_id, season_id, vega_index, calc_run_id) VALUES (%s, 2024, 68, %s)",
                (p_m_dup, cr_id),
            )
            self.db.execute(
                """INSERT INTO ops.panna_sync_state(release_tag, asset_name, status, checkpoint)
                   VALUES (%s, 'p1:r15_legacy_seasonless', 'pending', %s),
                          (%s, 'pass6:discovered_eds', 'pending', %s)""",
                (
                    ownership._AGG_PENDING_TAG,
                    json.dumps({"pids": [p_live_hist], "eds": [ed_4], "seasons": [], "pid_seasons": []}),
                    ownership._AGG_PENDING_TAG,
                    json.dumps({"scoped_only": True, "pids": [], "eds": [ed_2024_lg], "seasons": [2024]}),
                ),
            )
            rep_b2 = ownership.repair_player_ownership(self.db, opta_players_path=p_bio, opta_lineups_path=p_lu, calc_conn=self.db, dry_run=False)
            self.assertEqual(rep_b2["status"], "ok")
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM agg.player_percentiles WHERE player_id = %s AND cohort_id = %s", (p_live_hist, coh_2024)).fetchone()[0],
                1,
                "R14-P1-2: Neither pass6:discovered_eds nor merged-loser agg.player_index deletes may pollute cur_aff_seasons for unrelated 2024 cohorts!",
            )
            self.assertEqual(self.db.execute("SELECT count(*) FROM agg.player_index WHERE player_id = %s", (p_m_dup,)).fetchone()[0], 0)
            self.assertGreater(
                self.db.execute("SELECT updated_at FROM core.matches WHERE id = %s", (m_2024_lg,)).fetchone()[0],
                ts_24_b2,
                "2024 merged-loser refresh MUST still bump finished 2024 league match after agg loop completes!",
            )

            # 30c. R14-P2-1: Edition-only frozen table agg.round_season_race (no season_id col) MUST resolve
            # competition_season_id -> season_id into discovered_seasons so post-repoint crash still bumps 2024!
            self.db.execute("UPDATE core.matches SET updated_at = '2024-12-01 00:00:00+00' WHERE id = %s", (m_2024_lg,))
            ts_24_c0 = self.db.execute("SELECT updated_at FROM core.matches WHERE id = %s", (m_2024_lg,)).fetchone()[0]
            p_rsr_dup = self.db.execute("INSERT INTO core.players(name, merged_into) VALUES ('R15 RaceDup', %s) RETURNING id", (p_anc,)).fetchone()[0]
            self.db.execute(
                """INSERT INTO agg.league_rounds(competition_season_id, round_key, season_id, label, window_start, window_end, matches, played, excused, last_match_at, status, closed_at)
                   VALUES (%s, 'r15_w1', 2024, 'R15 W1', '2024-11-18', '2024-11-22', 1, 1, 0, '2024-11-20', 'closed', now())""",
                (ed_2024_lg,),
            )
            self.db.execute(
                "INSERT INTO agg.round_season_race(competition_season_id, round_key, rank, player_id, team_id, z, matches, minutes) VALUES (%s, 'r15_w1', 1, %s, %s, 1.85, 1, 90)",
                (ed_2024_lg, p_rsr_dup, t1),
            )

            class _PostRepointCrash30c(RuntimeError):
                pass

            with patch.object(ownership, "_bump_invalidation_tx", side_effect=_PostRepointCrash30c("crash after round_season_race repoint")):
                with self.assertRaises(_PostRepointCrash30c):
                    ownership.repair_player_ownership(self.db, opta_players_path=p_bio, opta_lineups_path=p_lu, calc_conn=self.db, dry_run=False)
            self.assertEqual(self.db.execute("SELECT player_id FROM agg.round_season_race WHERE competition_season_id = %s AND round_key = 'r15_w1'", (ed_2024_lg,)).fetchone()[0], p_anc)
            disc_c = self.db.execute(
                "SELECT checkpoint FROM ops.panna_sync_state WHERE release_tag = %s AND asset_name = 'pass6:discovered_eds' AND status = 'pending'",
                (ownership._AGG_PENDING_TAG,),
            ).fetchone()
            self.assertIsNotNone(disc_c, "pass6:discovered_eds MUST persist before round_season_race repoint!")
            disc_c_payload = json.loads(disc_c[0])
            self.assertIn(ed_2024_lg, disc_c_payload.get("eds", []))
            self.assertIn(2024, disc_c_payload.get("seasons", []), f"R14-P2-1: round_season_race MUST resolve ed_2024_lg -> season 2024 in pass6:discovered_eds! got {disc_c_payload}")
            rep_c = ownership.repair_player_ownership(self.db, opta_players_path=p_bio, opta_lineups_path=p_lu, calc_conn=self.db, dry_run=False)
            self.assertEqual(rep_c["status"], "ok")
            self.assertGreater(
                self.db.execute("SELECT updated_at FROM core.matches WHERE id = %s", (m_2024_lg,)).fetchone()[0],
                ts_24_c0,
                "R14-P2-1: Retry after round_season_race post-repoint crash MUST bump finished 2024 league match!",
            )
            self.assertEqual(self.db.execute("SELECT count(*) FROM ops.panna_sync_state WHERE release_tag = %s", (ownership._AGG_PENDING_TAG,)).fetchone()[0], 0)

            # 30d. R14-P2-2: Deliberately retained protected first_z grades in agg.player_match_grades MUST NOT
            # be rediscovered on subsequent runs (no pass6:discovered_eds creation and no repeated 2024 match bumps)!
            p_fz_canon = self.db.execute("INSERT INTO core.players(name) VALUES ('R15 FzCanon') RETURNING id").fetchone()[0]
            p_fz_dup = self.db.execute("INSERT INTO core.players(name, merged_into) VALUES ('R15 FzDup', %s) RETURNING id", (p_fz_canon,)).fetchone()[0]
            prun_24 = self.db.execute(
                "INSERT INTO agg.power_runs(kind, season_id, method_version, status) VALUES ('players', 2024, 'power-v1', 'published') RETURNING id"
            ).fetchone()[0]
            self.db.execute(
                """INSERT INTO agg.player_match_grades(season_id, match_id, player_id, award_season, team_id, role, minutes, z, first_z, run_id)
                   VALUES (2024, %s, %s, 2024, %s, 'midfielder', 90, 0.40, 0.40, %s),
                          (2024, %s, %s, 2024, %s, 'midfielder', 90, 1.90, 1.90, %s)""",
                (m_2024_lg, p_fz_dup, t1, prun_24, m_2024_lg, p_fz_canon, t1, prun_24),
            )
            self.db.execute(
                """INSERT INTO ops.identity_review(entity_type, provider, provider_key, provider_name, candidate_entity_ids, reason, status)
                   VALUES ('player', 'opta', %s, %s, %s, 'CONFLICTING_FIRST_Z_GRADE', 'pending')""",
                (f"grade_first_z_split_conflict:2024:{m_2024_lg}:{p_fz_dup}:{p_fz_canon}", f"player:{p_fz_canon}", sorted([p_fz_dup, p_fz_canon])),
            )
            self.db.execute("UPDATE core.matches SET updated_at = '2024-12-01 00:00:00+00' WHERE id = %s", (m_2024_lg,))
            ts_24_d0 = self.db.execute("SELECT updated_at FROM core.matches WHERE id = %s", (m_2024_lg,)).fetchone()[0]

            recorded_assets: list[str] = []
            real_rec_pending = ownership._record_agg_pending_tx

            def _spy_rec_pending(cur, asset_name, *args, **kwargs):
                recorded_assets.append(str(asset_name))
                return real_rec_pending(cur, asset_name, *args, **kwargs)

            with patch.object(ownership, "_record_agg_pending_tx", side_effect=_spy_rec_pending):
                rep_d = ownership.repair_player_ownership(self.db, opta_players_path=p_bio, opta_lineups_path=p_lu, calc_conn=self.db, dry_run=False)
            self.assertEqual(rep_d["status"], "ok")
            fz_rows = self.db.execute(
                "SELECT player_id, round(first_z::numeric, 2) FROM agg.player_match_grades WHERE season_id = 2024 AND match_id = %s ORDER BY player_id",
                (m_2024_lg,),
            ).fetchall()
            self.assertEqual(len(fz_rows), 2, f"Both protected conflicting first_z grades MUST remain intact! got {fz_rows}")
            self.assertNotIn(
                "pass6:discovered_eds",
                recorded_assets,
                f"R14-P2-2: Retained protected first_z grades MUST NOT repeatedly recreate pass6:discovered_eds! recorded={recorded_assets}",
            )
            self.assertEqual(
                self.db.execute("SELECT updated_at FROM core.matches WHERE id = %s", (m_2024_lg,)).fetchone()[0],
                ts_24_d0,
                "R14-P2-2: Retained protected first_z grades MUST NOT repeatedly bump historical 2024 match updated_at!",
            )


if __name__ == "__main__":
    unittest.main()
