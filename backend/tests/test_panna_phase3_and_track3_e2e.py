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


class _FakeReepIndex:
    """Minimal Reep v1 index stub matching `ReepIndex.resolve_1to1_detailed`."""

    def __init__(self, pairs: dict[tuple[str, str, str, str], tuple[str | None, str | None]]):
        self._pairs = dict(pairs)
        self.stamp = "2026-11-23.1"

    def resolve_1to1_detailed(
        self,
        entity_type: str,
        src_provider: str,
        src_key: str,
        dst_provider: str,
    ) -> tuple[str | None, str | None]:
        return self._pairs.get((entity_type, src_provider, src_key, dst_provider), (None, "not_found"))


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
        return self.db.execute(
            """INSERT INTO agg.xg_models(version, shots, goals, penalty, intercept, angle, distance, distance_sq,
                 angle_distance, header, other_body, from_corner, set_piece, fast_break, free_kick, throw_in,
                 individual_play, header_distance)
               VALUES ('xg-v2', 25000, 2500, 0.7788, -1.2, 1.1, -0.12, 0.0, 0.0, -0.35, -0.2, 0.0, 0.0, 0.1, -0.2, 0.0, 0.0, 0.0)
               RETURNING id"""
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

        # Unit checks on normalize_opta_shot_coords
        self.assertEqual(catalog.normalize_opta_shot_coords(88.5, 50.0, 45.2, 0.6), (92.925, 34.0, 30.34, 0.0379))
        self.assertEqual(catalog.normalize_opta_shot_coords(90.0, 50.0, 54.8, 38.0), (94.5, 34.0, 37.66, 2.4021))
        self.assertEqual(catalog.normalize_opta_shot_coords(90.0, 50.0, 50.0, 38.6), (94.5, 34.0, 34.0, 2.44))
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
            # Exact scaled coords (single-precision real tolerance 1e-3)
            self.assertAlmostEqual(by_key["1001"][0], 92.925, places=3)
            self.assertAlmostEqual(by_key["1001"][1], 34.0, places=3)
            self.assertAlmostEqual(by_key["1001"][2], 30.34, places=3)
            self.assertAlmostEqual(by_key["1001"][3], 0.0379, places=3)
            self.assertEqual(by_key["1001"][4], "goal")
            self.assertEqual(by_key["1001"][5], "first_half")

            self.assertAlmostEqual(by_key["1002"][2], 37.66, places=3)
            self.assertAlmostEqual(by_key["1002"][3], 2.4021, places=3)

            # 2H stoppage time minute 94 on regular match stays second_half; crossbar gz=38.6 -> 2.44
            self.assertAlmostEqual(by_key["1003"][1], 51.0, places=3)  # 75 * 0.68 = 51.0 (<= 68!)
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

            # Corrupt m_reg shots back to raw unscaled 0..100 values to test idempotent repair_shot_coords!
            self.db.execute("UPDATE core.shots SET x = 88.5, y = 50.0, goal_crossed_y = 45.2, goal_crossed_z = 0.6 WHERE provider_shot_key = '1001'")
            self.db.execute("UPDATE core.shots SET x = 86.0, y = 75.0, goal_crossed_y = 50.0, goal_crossed_z = 38.6 WHERE provider_shot_key = '1003'")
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
        # xg.refresh(2025) rescores the 1 valid shot AND prunes the 2024 orphan!
        xg.refresh(self.db, 2025)
        self.assertEqual(self.db.execute("SELECT count(*) FROM agg.shot_xg WHERE match_id = %s", (m_id,)).fetchone()[0], 1)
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

        # Opta takeover clears ops.family_state.fingerprint!
        with self.db.transaction():
            ingest._mark_family_opta(self.db, {(m_rb, 2025)}, ("events",))
        self.assertIsNone(self.db.execute("SELECT fingerprint FROM ops.family_state WHERE match_id=%s AND family='events'", (m_rb,)).fetchone()[0])

        # Simulate pre-fix rollback trap: stale fingerprint still matches pa_batch, rows replaced by Opta, prov deleted!
        self.db.execute("UPDATE core.match_events SET minute = 99 WHERE season_id=2025 AND match_id=%s", (m_rb,))
        self.db.execute("UPDATE ops.family_state SET fingerprint = %s WHERE match_id=%s AND family='events'", (orig_fp, m_rb))
        self.db.execute("DELETE FROM ops.family_provenance WHERE match_id=%s AND family='events'", (m_rb,))
        self.assertTrue(store.save_family(m_rb, "events", pa_batch), "PitchAPI rollback MUST rewrite Opta rows even when stale fingerprint matches")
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

        reep_idx = _FakeReepIndex({
            ("player", "opta", "op_sm", "transfermarkt"): ("470009", None),
            ("player", "opta", "op_nf", "transfermarkt"): ("tm_nf", None),
            ("player", "opta", "op_cc", "transfermarkt"): ("tm_cc", None),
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


if __name__ == "__main__":
    unittest.main()
