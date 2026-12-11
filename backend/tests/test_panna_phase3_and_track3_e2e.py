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

import test_pannadata_native_e2e as _native_mod


def _write_parquet(path: Path, columns: dict[str, list]):
    pq.write_table(pa.table(columns), path)


DSN = os.environ.get("VEGA_V2_PANNADATA_E2E_DSN")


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
        from template_base import fresh, is_disposable_local_dsn

        if not is_disposable_local_dsn(DSN):
            raise RuntimeError("Disposable local test database required")
        cls.db = fresh(DSN)

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "db"):
            cls.db.execute("RESET ROLE")
            for sch in ("api", "ops", "agg", "core"):
                cls.db.execute(f"DROP SCHEMA IF EXISTS {sch} CASCADE")
            cls.db.close()

    def _reset_data(self):
        from template_base import fresh

        type(self).db = fresh(DSN, self.db)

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


if __name__ == "__main__":
    unittest.main()
