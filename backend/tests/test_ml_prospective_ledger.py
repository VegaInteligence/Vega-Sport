"""Gate C grid integrity tests and Full 15-Step Gate D Prospective Ledger E2E Test (Astra §24–§25)."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import hashlib
import math
import os
from pathlib import Path
import sys
import threading
import unittest
from urllib.parse import urlparse
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from prerequisites import required  # noqa: E402
from vega import forecast, ml_grid, ml_ledger, ml_observations, ml_registry  # noqa: E402

try:
    import psycopg
except ImportError:
    psycopg = None

DSN = os.environ.get("VEGA_V2_AGG_TEST_DSN")

_EXP_ID = UUID("20270101-0000-4000-8000-000000000001")
_REL_INC = UUID("20270101-0000-4000-8000-000000000010")
_REL_CHL = UUID("20270101-0000-4000-8000-000000000020")
_REL_CHL_V2 = UUID("20270101-0000-4000-8000-000000000021")
_SNAP_ID = UUID("20270101-0000-4000-8000-000000000100")

_FROZEN_MODEL = {"home": (0.28, 0.95), "away": (-0.02, 0.92), "rho": -0.06}


def _sha(label: str) -> bytes:
    return hashlib.sha256(label.encode("utf-8")).digest()


def _make_poisson_grid(lh: float, la: float, size: int) -> tuple[tuple[float, ...], ...]:
    top = size - 1
    ph = forecast.poisson(lh, top=top)
    pa = forecast.poisson(la, top=top)
    raw = [[ph[i] * pa[j] for j in range(size)] for i in range(size)]
    s = sum(sum(r) for r in raw)
    return tuple(tuple(v / s for v in r) for r in raw)


class GateCGridIntegrityTest(unittest.TestCase):
    def test_17x17_and_11x11_lossless_roundtrip_and_zero_pad_rejection(self):
        g17 = _make_poisson_grid(1.55, 1.15, 17)
        payload17, sha17, n17 = ml_grid.encode_score_grid(g17, expected_size=17)
        self.assertEqual((len(payload17), n17), (2312, 17))
        dec17 = ml_grid.decode_score_grid(payload17, rows=17, cols=17, expected_sha256=sha17)
        self.assertEqual(dec17, g17)

        g11 = ml_ledger.compute_frozen_forecast_v4_grid(model=_FROZEN_MODEL, home_elo=1620.0, away_elo=1510.0)
        payload11, sha11, n11 = ml_grid.encode_score_grid(g11, expected_size=11)
        self.assertEqual((len(payload11), n11), (968, 11))
        dec11 = ml_grid.decode_score_grid(payload11, rows=11, cols=11, expected_sha256=sha11)
        self.assertEqual(dec11, g11)

        # Common 0..10+ support collapse preserves total mass and 0..9 interior cells exactly.
        collapsed = ml_grid.collapse_grid_to_support(g17, max_goals=10)
        self.assertEqual(len(collapsed), 11)
        self.assertAlmostEqual(sum(sum(r) for r in collapsed), 1.0, places=12)
        for i in range(10):
            for j in range(10):
                self.assertEqual(collapsed[i][j], g17[i][j])
        self.assertAlmostEqual(
            collapsed[10][10],
            sum(g17[i][j] for i in range(10, 17) for j in range(10, 17)),
            places=15,
        )

        # Zero-padding an 11x11 incumbent grid up to 17x17 MUST be refused (Astra §12.8).
        with self.assertRaises(ml_grid.GridValidationError):
            ml_grid.collapse_grid_to_support(g11, max_goals=16)

        # Corrupt checksum / wrong mass / negative / NaN must fail cleanly.
        with self.assertRaises(ml_grid.GridValidationError):
            ml_grid.decode_score_grid(payload17, rows=17, cols=17, expected_sha256=_sha("wrong"))
        bad_neg = [list(r) for r in g11]
        bad_neg[0][0] = -0.01
        with self.assertRaises(ml_grid.GridValidationError):
            ml_grid.encode_score_grid(bad_neg)
        bad_nan = [list(r) for r in g11]
        bad_nan[0][0] = float("nan")
        with self.assertRaises(ml_grid.GridValidationError):
            ml_grid.encode_score_grid(bad_nan)

    def test_gate_c_conditional_tilt_preserves_1x2_and_shared_goal_tilt_preserves_margins_and_ah(self):
        g17 = _make_poisson_grid(1.65, 1.25, 17)
        base = ml_grid.derive_grid_markets(g17)

        # Conditional score tilt must preserve 1X2 identically while changing expected goals / OU2.5.
        cond_tilted = ml_grid.apply_conditional_score_tilt(g17, beta_total=0.22)
        m_cond = ml_grid.derive_grid_markets(cond_tilted)
        self.assertAlmostEqual(m_cond["p_home"], base["p_home"], places=12)
        self.assertAlmostEqual(m_cond["p_draw"], base["p_draw"], places=12)
        self.assertAlmostEqual(m_cond["p_away"], base["p_away"], places=12)
        self.assertGreater(m_cond["p_over_25"], base["p_over_25"] + 0.05)

        # Shared-goal tilt must preserve EVERY signed margin AND EVERY fixed Asian Handicap settlement!
        shared_tilted = ml_grid.apply_shared_goal_tilt(g17, gamma=0.35)
        m_shared = ml_grid.derive_grid_markets(shared_tilted)
        self.assertAlmostEqual(m_shared["p_home"], base["p_home"], places=12)
        self.assertAlmostEqual(m_shared["p_draw"], base["p_draw"], places=12)
        self.assertAlmostEqual(m_shared["p_away"], base["p_away"], places=12)
        for d, p_orig in base["margin_probs"].items():
            self.assertAlmostEqual(m_shared["margin_probs"][d], p_orig, places=12)
        for line, settle_orig in base["asian_handicaps"].items():
            settle_new = m_shared["asian_handicaps"][line]
            self.assertAlmostEqual(settle_new["home_win"], settle_orig["home_win"], places=12)
            self.assertAlmostEqual(settle_new["push"], settle_orig["push"], places=12)
            self.assertAlmostEqual(settle_new["away_win"], settle_orig["away_win"], places=12)
        self.assertGreater(m_shared["p_btts"], base["p_btts"] + 0.05)

    def test_paired_block_se_7d_and_14d(self):
        t0 = datetime(2027, 1, 2, 15, 0, tzinfo=timezone.utc)
        diffs = [
            (t0, -0.05),
            (t0 + timedelta(days=1), -0.04),
            (t0 + timedelta(days=9), -0.02),
            (t0 + timedelta(days=10), -0.01),
            (t0 + timedelta(days=20), -0.03),
            (t0 + timedelta(days=21), -0.06),
        ]
        se7 = ml_ledger.compute_time_block_se(diffs, block_days=7)
        se14 = ml_ledger.compute_time_block_se(diffs, block_days=14)
        self.assertIsNotNone(se7)
        self.assertIsNotNone(se14)
        self.assertGreater(se7, 0.0)
        self.assertTrue(math.isfinite(se7) and math.isfinite(se14))


@required(DSN and psycopg, "requires disposable local agg DB (VEGA_V2_AGG_TEST_DSN) and psycopg")
class GateDProspectiveLedgerE2ETest(unittest.TestCase):
    """Complete 15-Step Gate D Prospective Ledger E2E test on live PostgreSQL 18 (Astra §24–§25)."""

    @classmethod
    def setUpClass(cls):
        target = urlparse(DSN)
        if target.hostname not in ("localhost", "127.0.0.1", "::1") or target.path != "/vega_v2_agg_test":
            raise RuntimeError("dedicated local agg DB required")
        from template_base import fresh

        cls.db = fresh(DSN)

    @classmethod
    def tearDownClass(cls):
        cls.db.execute("RESET ROLE")
        cls.db.execute("DROP SCHEMA IF EXISTS ml_shadow,api,ops,agg,core CASCADE")
        cls.db.close()

    def setUp(self):
        self.db.execute("RESET ROLE")

    def tearDown(self):
        self.db.execute("RESET ROLE")

    def _admit_releases_and_snapshot(self):
        def make_manifest(rid: UUID, program: str, version: str) -> ml_registry.ReleaseManifest:
            payload = {"program": program, "model_version": version, "release_id": str(rid)}
            return ml_registry.ReleaseManifest(
                release_id=rid,
                program=program,
                model_version=version,
                git_sha="1234567890abcdef1234567890abcdef12345678",
                schema_version="1.0.0",
                trained_through=datetime(2026, 12, 15, 0, 0, tzinfo=timezone.utc),
                frozen_at=datetime(2026, 12, 20, 0, 0, tzinfo=timezone.utc),
                manifest_sha256=ml_registry.compute_manifest_sha256(payload),
                artifact_uri=f"s3://vega-ml-releases/{program}/{version}/bundle.tar.zst",
                artifact_sha256=_sha(f"bundle:{version}"),
                feature_schema_sha256=_sha(f"fschema:{version}"),
                registry_sha256=_sha(f"reg:{version}"),
                runtime_digest="sha256:" + _sha(f"rt:{version}").hex(),
                scientific_status="prospective_active",
                permitted_uses=("prospective_shadow", "historical_asof"),
                manifest_payload=payload,
            )

        with self.db.transaction():
            self.db.execute("SET LOCAL ROLE vega_ml_writer")
            ml_registry.admit_release(self.db, make_manifest(_REL_INC, "incumbent_forecast_v4", "forecast-v4-frozen"))
            ml_registry.admit_release(self.db, make_manifest(_REL_CHL, "m2_matchnet", "matchnet-v5.1"))
            ml_registry.admit_release(self.db, make_manifest(_REL_CHL_V2, "m2_matchnet", "matchnet-v5.2"))
            ml_registry.register_input_snapshot(
                self.db,
                ml_registry.InputSnapshotSpec(
                    snapshot_id=_SNAP_ID,
                    as_of=datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc),
                    observation_cutoff=datetime(2027, 1, 1, 11, 55, tzinfo=timezone.utc),
                    identity_map_sha256=_sha("idmap:h1"),
                    source_manifest_sha256=_sha("src:h1"),
                    source_manifest_uri="s3://vega-ml-snapshots/2027-h1/s1.json",
                ),
            )

    def test_gate_d_complete_15_step_prospective_lifecycle(self):
        self._admit_releases_and_snapshot()

        sid = 2026
        comp_id = 61
        elig_sha = _sha("elig-rule-2027-h1")

        # Match 1: Jan 3 2027 (J-2 OK, missing away XI at T-60 -> fallback -> late XI -> supplemental; concurrent workers).
        m1 = 770001
        ko1 = datetime(2027, 1, 3, 15, 0, tzinfo=timezone.utc)
        j2_1 = ko1 - timedelta(hours=48)
        t60_1 = ko1 - timedelta(minutes=60)

        # Match 2: Jan 12 2027 -> postponed to Jan 19 2027 -> replacement opportunity issued & evaluated.
        m2 = 770002
        ko2_orig = datetime(2027, 1, 12, 19, 0, tzinfo=timezone.utc)
        ko2_new = datetime(2027, 1, 19, 19, 0, tzinfo=timezone.utc)

        # Match 3: Jan 26 2027 -> registered but missed by challenger (verifies missed denominator!).
        m3 = 770003
        ko3 = datetime(2027, 1, 26, 20, 0, tzinfo=timezone.utc)

        # --- STEP 1: Fixture registration (and rejection of date_only fixture without midnight UTC fabrication) ---
        with self.db.transaction():
            self.db.execute("SET LOCAL ROLE vega_ml_writer")
            r_date_only = ml_observations.record_schedule_revision(
                self.db,
                season_id=sid,
                match_id=770999,
                competition_season_id=None,
                source="pitchapi",
                status="not_started",
                match_date="2027-01-05",
                scheduled_kickoff_at=None,
                home_team_id=10,
                away_team_id=11,
                observed_at=j2_1 - timedelta(days=2),
            )
            with self.assertRaises(ml_ledger.LedgerValidationError):
                ml_ledger.register_opportunity(
                    self.db,
                    experiment_id=_EXP_ID,
                    season_id=sid,
                    match_id=770999,
                    competition_id=comp_id,
                    universe="men",
                    schedule_revision=r_date_only["schedule_revision"],
                    scheduled_kickoff_at=None,
                    kickoff_precision="date_only",
                    horizon="J2",
                    eligibility_rule_sha256=elig_sha,
                    schedule_snapshot_sha256=r_date_only["schedule_hash"],
                )

            s1 = ml_observations.record_schedule_revision(
                self.db,
                season_id=sid,
                match_id=m1,
                competition_season_id=None,
                source="pitchapi",
                status="not_started",
                match_date=ko1.date(),
                scheduled_kickoff_at=ko1,
                home_team_id=101,
                away_team_id=102,
                observed_at=j2_1 - timedelta(days=1),
            )
            opp1_j2 = ml_ledger.register_opportunity(
                self.db,
                experiment_id=_EXP_ID,
                season_id=sid,
                match_id=m1,
                competition_id=comp_id,
                universe="men",
                schedule_revision=s1["schedule_revision"],
                scheduled_kickoff_at=ko1,
                kickoff_precision="exact",
                horizon="J2",
                eligibility_rule_sha256=elig_sha,
                schedule_snapshot_sha256=s1["schedule_hash"],
            )
            opp1_t60 = ml_ledger.register_opportunity(
                self.db,
                experiment_id=_EXP_ID,
                season_id=sid,
                match_id=m1,
                competition_id=comp_id,
                universe="men",
                schedule_revision=s1["schedule_revision"],
                scheduled_kickoff_at=ko1,
                kickoff_precision="exact",
                horizon="T60",
                eligibility_rule_sha256=elig_sha,
                schedule_snapshot_sha256=s1["schedule_hash"],
            )
            self.assertEqual(opp1_j2["status"], "registered")
            self.assertEqual(opp1_t60["status"], "registered")

            # Seed an early confirmed lineup BEFORE J-2 to prove J-2 STILL physically excludes target XI!
            ml_observations.record_lineup_observation(
                self.db,
                season_id=sid,
                match_id=m1,
                team_id=101,
                confirmation_status="confirmed",
                starter_ids=list(range(1, 12)),
                bench_ids=[12, 13],
                observed_at=j2_1 - timedelta(hours=1),
                published_at=j2_1 - timedelta(hours=2),
                received_at=j2_1 - timedelta(hours=1),
            )

        # --- STEP 2: J-2 issuance (incumbent 11x11 + challenger 17x17; physically excludes target XI) ---
        chl_grid_m1_j2 = _make_poisson_grid(1.60, 1.05, 17)
        with self.db.transaction():
            self.db.execute("SET LOCAL ROLE vega_ml_writer")
            inc_m1_j2 = ml_ledger.issue_frozen_incumbent(
                self.db,
                opportunity_id=opp1_j2["opportunity_id"],
                release_id=_REL_INC,
                input_snapshot_id=_SNAP_ID,
                model=_FROZEN_MODEL,
                home_elo=1630.0,
                away_elo=1500.0,
                home_team_id=101,
                away_team_id=102,
                issued_at=j2_1,
                latest_observation_at=j2_1 - timedelta(minutes=5),
                latest_available_at=j2_1 - timedelta(minutes=2),
                confirmed_xi_home_delta_elo=50.0,  # MUST be ignored at J-2!
            )
            self.assertEqual(inc_m1_j2["status"], "issued")
            j2_lu = ml_ledger.resolve_horizon_lineups(
                self.db,
                horizon="J2",
                season_id=sid,
                match_id=m1,
                home_team_id=101,
                away_team_id=102,
                deadline_at=j2_1,
            )
            self.assertEqual((j2_lu["home_xi_status"], j2_lu["away_xi_status"]), ("excluded_j2", "excluded_j2"))
            chl_m1_j2 = ml_ledger.issue_forecast(
                self.db,
                opportunity_id=opp1_j2["opportunity_id"],
                system_id="matchnet_v5_1",
                release_id=_REL_CHL,
                input_snapshot_id=_SNAP_ID,
                grid=chl_grid_m1_j2,
                tail_policy="truncate_and_renormalize",
                issued_at=j2_1,
                computed_at=j2_1,
                latest_observation_at=j2_1 - timedelta(minutes=5),
                latest_available_at=j2_1 - timedelta(minutes=2),
                filter_state_sha256=_sha("fs:m1:j2"),
                filter_state_uri="s3://vega-ml-states/m1/j2.bin",
                calibration_sha256=_sha("cal:v51"),
                feature_vector_sha256=_sha("fv:m1:j2"),
                input_manifest_sha256=_sha("im:m1:j2"),
                lineup_info=j2_lu,
            )
            self.assertEqual(chl_m1_j2["status"], "issued")

        # --- STEPS 3 & 4: Missing away official XI at T-60 -> registered fallback issuance ---
        # Home team 101 is confirmed before T-60; away team 102 is NOT confirmed by T-60!
        with self.db.transaction():
            self.db.execute("SET LOCAL ROLE vega_ml_writer")
            inc_m1_t60 = ml_ledger.issue_frozen_incumbent(
                self.db,
                opportunity_id=opp1_t60["opportunity_id"],
                release_id=_REL_INC,
                input_snapshot_id=_SNAP_ID,
                model=_FROZEN_MODEL,
                home_elo=1630.0,
                away_elo=1500.0,
                home_team_id=101,
                away_team_id=102,
                issued_at=t60_1,
                latest_observation_at=t60_1 - timedelta(minutes=5),
                latest_available_at=t60_1 - timedelta(minutes=2),
                confirmed_xi_home_delta_elo=25.0,
            )
            self.assertEqual(inc_m1_t60["status"], "fallback_issued")
            self.assertEqual(inc_m1_t60["fallback_code"], ml_ledger.MISSING_CONFIRMED_XI_FALLBACK)

            t60_lu = ml_ledger.resolve_horizon_lineups(
                self.db,
                horizon="T60",
                season_id=sid,
                match_id=m1,
                home_team_id=101,
                away_team_id=102,
                deadline_at=t60_1,
            )
            self.assertFalse(t60_lu["xi_complete"])
            self.assertEqual(t60_lu["home_xi_status"], "confirmed")
            self.assertEqual(t60_lu["away_xi_status"], "fallback_missing")
            chl_m1_t60 = ml_ledger.issue_forecast(
                self.db,
                opportunity_id=opp1_t60["opportunity_id"],
                system_id="matchnet_v5_1",
                release_id=_REL_CHL,
                input_snapshot_id=_SNAP_ID,
                grid=_make_poisson_grid(1.62, 1.04, 17),
                tail_policy="truncate_and_renormalize",
                issued_at=t60_1,
                computed_at=t60_1,
                latest_observation_at=t60_1 - timedelta(minutes=5),
                latest_available_at=t60_1 - timedelta(minutes=2),
                filter_state_sha256=_sha("fs:m1:t60"),
                filter_state_uri="s3://vega-ml-states/m1/t60.bin",
                calibration_sha256=_sha("cal:v51"),
                feature_vector_sha256=_sha("fv:m1:t60"),
                input_manifest_sha256=_sha("im:m1:t60"),
                lineup_info=t60_lu,
                fallback_model_id="matchnet-v5.1-no-xi",
            )
            self.assertEqual(chl_m1_t60["status"], "fallback_issued")
            self.assertEqual(chl_m1_t60["fallback_code"], ml_ledger.MISSING_CONFIRMED_XI_FALLBACK)

        # --- STEPS 5 & 6: Late official away XI arrives at T-35 -> separate supplemental confirmed-XI forecast ---
        late_xi_ts = ko1 - timedelta(minutes=35)
        with self.db.transaction():
            self.db.execute("SET LOCAL ROLE vega_ml_writer")
            ml_observations.record_lineup_observation(
                self.db,
                season_id=sid,
                match_id=m1,
                team_id=102,
                confirmation_status="confirmed",
                starter_ids=list(range(201, 212)),
                bench_ids=[212, 213],
                observed_at=late_xi_ts,
                published_at=late_xi_ts - timedelta(minutes=2),
                received_at=late_xi_ts,
            )
            supp_opp = ml_ledger.register_supplemental_confirmed_xi_opportunity(
                self.db,
                primary_t60_opportunity_id=opp1_t60["opportunity_id"],
                confirmed_xi_received_at=late_xi_ts,
                evidence_sha256=_sha("late-xi-m1"),
            )
            self.assertEqual(supp_opp["status"], "registered")
            inc_m1_supp = ml_ledger.issue_frozen_incumbent(
                self.db,
                opportunity_id=supp_opp["opportunity_id"],
                release_id=_REL_INC,
                input_snapshot_id=_SNAP_ID,
                model=_FROZEN_MODEL,
                home_elo=1630.0,
                away_elo=1500.0,
                home_team_id=101,
                away_team_id=102,
                issued_at=late_xi_ts,
                latest_observation_at=late_xi_ts,
                latest_available_at=late_xi_ts,
                confirmed_xi_home_delta_elo=25.0,
                confirmed_xi_away_delta_elo=-15.0,
            )
            self.assertEqual(inc_m1_supp["status"], "issued")
            self.assertIsNone(inc_m1_supp["fallback_code"])
            # Primary T-60 issue stays completely separate & unchanged!
            self.assertNotEqual(inc_m1_supp["issue_id"], inc_m1_t60["issue_id"])

        # --- STEP 7: Duplicate worker delivery -> duplicate_noop + attempt logged ---
        with self.db.transaction():
            self.db.execute("SET LOCAL ROLE vega_ml_writer")
            dup = ml_ledger.issue_frozen_incumbent(
                self.db,
                opportunity_id=opp1_j2["opportunity_id"],
                release_id=_REL_INC,
                input_snapshot_id=_SNAP_ID,
                model=_FROZEN_MODEL,
                home_elo=1630.0,
                away_elo=1500.0,
                home_team_id=101,
                away_team_id=102,
                issued_at=j2_1,
                latest_observation_at=j2_1 - timedelta(minutes=5),
                latest_available_at=j2_1 - timedelta(minutes=2),
                worker_id="worker-dup",
                attempt_no=2,
            )
            self.assertEqual(dup["status"], "duplicate_noop")
            self.assertEqual(dup["issue_id"], inc_m1_j2["issue_id"])

        # --- STEP 8: Concurrent two-connection workers racing for the same (opportunity, system) ---
        with self.db.transaction():
            self.db.execute("SET LOCAL ROLE vega_ml_writer")
            s3 = ml_observations.record_schedule_revision(
                self.db,
                season_id=sid,
                match_id=m3,
                competition_season_id=None,
                source="pitchapi",
                status="not_started",
                match_date=ko3.date(),
                scheduled_kickoff_at=ko3,
                home_team_id=301,
                away_team_id=302,
                observed_at=ko3 - timedelta(days=5),
            )
            opp3_t60 = ml_ledger.register_opportunity(
                self.db,
                experiment_id=_EXP_ID,
                season_id=sid,
                match_id=m3,
                competition_id=comp_id,
                universe="men",
                schedule_revision=s3["schedule_revision"],
                scheduled_kickoff_at=ko3,
                kickoff_precision="exact",
                horizon="T60",
                eligibility_rule_sha256=elig_sha,
                schedule_snapshot_sha256=s3["schedule_hash"],
            )

        barrier = threading.Barrier(2)
        race_results: list[dict] = []
        race_errors: list[BaseException] = []

        def worker_race(tag: str):
            try:
                with psycopg.connect(DSN, autocommit=True) as conn:
                    with conn.transaction():
                        conn.execute("SET LOCAL ROLE vega_ml_writer")
                        barrier.wait(timeout=10)
                        res = ml_ledger.issue_frozen_incumbent(
                            conn,
                            opportunity_id=opp3_t60["opportunity_id"],
                            release_id=_REL_INC,
                            input_snapshot_id=_SNAP_ID,
                            model=_FROZEN_MODEL,
                            home_elo=1580.0,
                            away_elo=1560.0,
                            home_team_id=301,
                            away_team_id=302,
                            issued_at=ko3 - timedelta(minutes=60),
                            latest_observation_at=ko3 - timedelta(minutes=65),
                            latest_available_at=ko3 - timedelta(minutes=62),
                            worker_id=tag,
                        )
                        race_results.append(res)
            except BaseException as exc:
                race_errors.append(exc)

        t_a = threading.Thread(target=worker_race, args=("worker-A",))
        t_b = threading.Thread(target=worker_race, args=("worker-B",))
        t_a.start()
        t_b.start()
        t_a.join(timeout=15)
        t_b.join(timeout=15)
        self.assertEqual(race_errors, [], f"Concurrent workers raised unexpected error: {race_errors}")
        self.assertEqual(sorted(r["status"] for r in race_results), ["duplicate_noop", "fallback_issued"])
        self.assertEqual(race_results[0]["issue_id"], race_results[1]["issue_id"])

        # --- STEPS 9 & 10: Kickoff postponement -> original history preserved + replacement opportunity ---
        with self.db.transaction():
            self.db.execute("SET LOCAL ROLE vega_ml_writer")
            s2_orig = ml_observations.record_schedule_revision(
                self.db,
                season_id=sid,
                match_id=m2,
                competition_season_id=None,
                source="pitchapi",
                status="not_started",
                match_date=ko2_orig.date(),
                scheduled_kickoff_at=ko2_orig,
                home_team_id=201,
                away_team_id=202,
                observed_at=ko2_orig - timedelta(days=5),
            )
            opp2_t60_orig = ml_ledger.register_opportunity(
                self.db,
                experiment_id=_EXP_ID,
                season_id=sid,
                match_id=m2,
                competition_id=comp_id,
                universe="men",
                schedule_revision=s2_orig["schedule_revision"],
                scheduled_kickoff_at=ko2_orig,
                kickoff_precision="exact",
                horizon="T60",
                eligibility_rule_sha256=elig_sha,
                schedule_snapshot_sha256=s2_orig["schedule_hash"],
            )
            # Issue original forecast BEFORE postponement (must remain preserved forever!).
            inc_m2_orig = ml_ledger.issue_frozen_incumbent(
                self.db,
                opportunity_id=opp2_t60_orig["opportunity_id"],
                release_id=_REL_INC,
                input_snapshot_id=_SNAP_ID,
                model=_FROZEN_MODEL,
                home_elo=1550.0,
                away_elo=1540.0,
                home_team_id=201,
                away_team_id=202,
                issued_at=ko2_orig - timedelta(minutes=60),
                latest_observation_at=ko2_orig - timedelta(minutes=65),
                latest_available_at=ko2_orig - timedelta(minutes=62),
            )
            # Postpone match 2 to ko2_new -> schedule_revision=2 + replacement opportunity!
            s2_new = ml_observations.record_schedule_revision(
                self.db,
                season_id=sid,
                match_id=m2,
                competition_season_id=None,
                source="pitchapi",
                status="not_started",
                match_date=ko2_new.date(),
                scheduled_kickoff_at=ko2_new,
                home_team_id=201,
                away_team_id=202,
                observed_at=ko2_orig - timedelta(minutes=30),
            )
            opp2_t60_rep = ml_ledger.register_postponement_replacement(
                self.db,
                old_opportunity_id=opp2_t60_orig["opportunity_id"],
                new_schedule_revision=s2_new["schedule_revision"],
                new_kickoff_at=ko2_new,
                new_schedule_snapshot_sha256=s2_new["schedule_hash"],
            )
            self.assertEqual(opp2_t60_rep["status"], "registered")

            # Both teams confirm lineups on time for the rescheduled match 2!
            t60_2_new = ko2_new - timedelta(minutes=60)
            for tid, base_p in ((201, 1001), (202, 2001)):
                ml_observations.record_lineup_observation(
                    self.db,
                    season_id=sid,
                    match_id=m2,
                    team_id=tid,
                    confirmation_status="confirmed",
                    starter_ids=list(range(base_p, base_p + 11)),
                    bench_ids=[base_p + 11, base_p + 12],
                    observed_at=t60_2_new - timedelta(minutes=5),
                    published_at=t60_2_new - timedelta(minutes=10),
                    received_at=t60_2_new - timedelta(minutes=5),
                )
            inc_m2_rep = ml_ledger.issue_frozen_incumbent(
                self.db,
                opportunity_id=opp2_t60_rep["opportunity_id"],
                release_id=_REL_INC,
                input_snapshot_id=_SNAP_ID,
                model=_FROZEN_MODEL,
                home_elo=1550.0,
                away_elo=1540.0,
                home_team_id=201,
                away_team_id=202,
                issued_at=t60_2_new,
                latest_observation_at=t60_2_new - timedelta(minutes=5),
                latest_available_at=t60_2_new - timedelta(minutes=2),
            )
            self.assertEqual(inc_m2_rep["status"], "issued")
            t60_2_lu = ml_ledger.resolve_horizon_lineups(
                self.db, horizon="T60", season_id=sid, match_id=m2, home_team_id=201, away_team_id=202, deadline_at=t60_2_new
            )
            self.assertTrue(t60_2_lu["xi_complete"])
            chl_m2_rep = ml_ledger.issue_forecast(
                self.db,
                opportunity_id=opp2_t60_rep["opportunity_id"],
                system_id="matchnet_v5_1",
                release_id=_REL_CHL,
                input_snapshot_id=_SNAP_ID,
                grid=_make_poisson_grid(1.45, 1.35, 17),
                tail_policy="truncate_and_renormalize",
                issued_at=t60_2_new,
                computed_at=t60_2_new,
                latest_observation_at=t60_2_new - timedelta(minutes=5),
                latest_available_at=t60_2_new - timedelta(minutes=2),
                filter_state_sha256=_sha("fs:m2:t60"),
                filter_state_uri="s3://vega-ml-states/m2/t60.bin",
                calibration_sha256=_sha("cal:v51"),
                feature_vector_sha256=_sha("fv:m2:t60"),
                input_manifest_sha256=_sha("im:m2:t60"),
                lineup_info=t60_2_lu,
            )
            self.assertEqual(chl_m2_rep["status"], "issued")

        # --- STEPS 11 & 12: Realized outcome & independent external benchmark ingestion (vega_ml_evaluator ONLY) ---
        # First prove vega_ml_inference is blocked from reading outcomes/odds/benchmarks!
        for tbl in (
            "ml_shadow.match_outcomes",
            "ml_shadow.forecast_benchmark_odds",
            "ml_shadow.forecast_benchmark_predictions",
            "ml_shadow.forecast_evaluations",
        ):
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                with self.db.transaction():
                    self.db.execute("SET LOCAL ROLE vega_ml_inference")
                    self.db.execute(f"SELECT 1 FROM {tbl} LIMIT 1")

        with self.db.transaction():
            self.db.execute("SET LOCAL ROLE vega_ml_evaluator")
            for mid, hg, ag, ko in ((m1, 2, 1, ko1), (m2, 1, 1, ko2_new), (m3, 0, 2, ko3)):
                out_res = ml_ledger.record_match_outcome(
                    self.db,
                    season_id=sid,
                    match_id=mid,
                    source="opta",
                    status="finished",
                    home_goals_90=hg,
                    away_goals_90=ag,
                    regulation_complete=True,
                    observed_at=ko + timedelta(hours=2),
                )
                self.assertTrue(out_res["inserted"])
                odds_res = ml_ledger.record_benchmark_odds(
                    self.db,
                    season_id=sid,
                    match_id=mid,
                    horizon="T60",
                    bookmaker="pinnacle",
                    captured_at=ko - timedelta(minutes=60),
                    odds_home=2.05,
                    odds_draw=3.45,
                    odds_away=3.80,
                )
                self.assertTrue(odds_res["inserted"])
                pred_res = ml_ledger.record_benchmark_prediction(
                    self.db,
                    season_id=sid,
                    match_id=mid,
                    horizon="T60",
                    provider="pannadata",
                    captured_at=ko - timedelta(minutes=60),
                    p_home=0.47,
                    p_draw=0.27,
                    p_away=0.26,
                    p_over_25=0.53,
                    p_btts=0.51,
                )
                self.assertTrue(pred_res["inserted"])

        # --- STEP 13: Complete deterministic replay verification (bit-exact float64 grid + record_sha256) ---
        expected_inc_m1_j2_grid = ml_ledger.compute_frozen_forecast_v4_grid(
            model=_FROZEN_MODEL, home_elo=1630.0, away_elo=1500.0
        )
        with self.db.transaction():
            self.db.execute("SET LOCAL ROLE vega_ml_evaluator")
            rep_inc = ml_ledger.verify_deterministic_replay(
                self.db, issue_id=inc_m1_j2["issue_id"], replayed_grid=expected_inc_m1_j2_grid
            )
            rep_chl = ml_ledger.verify_deterministic_replay(
                self.db, issue_id=chl_m1_j2["issue_id"], replayed_grid=chl_grid_m1_j2
            )
            self.assertTrue(rep_inc["verified"] and rep_chl["verified"])
            # Tampered replay must raise ReplayMismatchError!
            with self.assertRaises(ml_ledger.ReplayMismatchError):
                ml_ledger.verify_deterministic_replay(
                    self.db,
                    issue_id=chl_m1_j2["issue_id"],
                    replayed_grid=_make_poisson_grid(1.61, 1.05, 17),
                )

        # --- STEP 14: Attempted mutation of an original forecast rejected by role, trigger & uniqueness ---
        with self.assertRaises(psycopg.errors.InsufficientPrivilege):
            with self.db.transaction():
                self.db.execute("SET LOCAL ROLE vega_ml_writer")
                self.db.execute(
                    "UPDATE ml_shadow.forecast_issues SET p_home = 0.99 WHERE issue_id = %s",
                    (inc_m2_orig["issue_id"],),
                )
        with self.assertRaises(psycopg.errors.RestrictViolation):
            with self.db.transaction():
                self.db.execute(
                    "UPDATE ml_shadow.forecast_issues SET p_home = 0.99 WHERE issue_id = %s",
                    (inc_m2_orig["issue_id"],),
                )
        with self.assertRaises(psycopg.errors.RestrictViolation):
            with self.db.transaction():
                self.db.execute("DELETE FROM ml_shadow.forecast_issues WHERE issue_id = %s", (inc_m2_orig["issue_id"],))

        # Replacement model release (_REL_CHL_V2) cannot overwrite/duplicate primary forecast for same (opp, system)!
        with self.db.transaction():
            self.db.execute("SET LOCAL ROLE vega_ml_writer")
            second_rel = ml_ledger.issue_forecast(
                self.db,
                opportunity_id=opp1_j2["opportunity_id"],
                system_id="matchnet_v5_1",
                release_id=_REL_CHL_V2,
                input_snapshot_id=_SNAP_ID,
                grid=_make_poisson_grid(1.90, 0.90, 17),
                tail_policy="truncate_and_renormalize",
                issued_at=j2_1,
                computed_at=j2_1,
                latest_observation_at=j2_1 - timedelta(minutes=5),
                latest_available_at=j2_1 - timedelta(minutes=2),
                filter_state_sha256=_sha("fs:m1:j2:v2"),
                filter_state_uri="s3://vega-ml-states/m1/j2-v2.bin",
                calibration_sha256=_sha("cal:v52"),
                feature_vector_sha256=_sha("fv:m1:j2:v2"),
                input_manifest_sha256=_sha("im:m1:j2:v2"),
                lineup_info=j2_lu,
            )
            self.assertEqual(second_rel["status"], "duplicate_noop")
            self.assertEqual(second_rel["record_sha256"], chl_m1_j2["record_sha256"])

        # --- STEP 15: Verification of evaluation denominators, paired common 0-10+ ScoreLL, block SEs, digest & EXPLAIN ---
        with self.db.transaction():
            self.db.execute("SET LOCAL ROLE vega_ml_evaluator")
            ev = ml_ledger.evaluate_experiment(
                self.db,
                experiment_id=_EXP_ID,
                horizon="T60",
                evaluation_version="eval-h1-v1",
                system_ids=[ml_ledger.INCUMBENT_SYSTEM_ID, "matchnet_v5_1"],
                primary_pair=("matchnet_v5_1", ml_ledger.INCUMBENT_SYSTEM_ID),
            )
            # Active T-60 opportunities: m1 (fallback), m2_rep (complete), m3 (incumbent issued, challenger missed).
            # m2_orig is counted in postponed (1) and excluded from primary eligible (3).
            self.assertEqual(
                ev["denominators"][ml_ledger.INCUMBENT_SYSTEM_ID],
                {"eligible": 3, "issued": 3, "fallback": 2, "missed": 0, "postponed": 1, "cancelled": 0, "evaluated": 3},
            )
            self.assertEqual(
                ev["denominators"]["matchnet_v5_1"],
                {"eligible": 3, "issued": 2, "fallback": 1, "missed": 1, "postponed": 1, "cancelled": 0, "evaluated": 2},
            )
            # Paired comparison covers the 2 jointly evaluated active matches (m1 on Jan 3 & m2_rep on Jan 19 -> 2 distinct 7d & 14d blocks!).
            self.assertEqual(ev["paired"]["jointly_evaluated"], 2)
            self.assertIsNotNone(ev["paired"]["mean_diff_ll_1x2"])
            self.assertIsNotNone(ev["paired"]["mean_diff_ll_score_common_11"])
            self.assertIsNotNone(ev["paired"]["block_se_7d_ll_1x2"])
            self.assertIsNotNone(ev["paired"]["block_se_14d_ll_score_common_11"])

            digest = ml_ledger.export_daily_ledger_digest(self.db, for_date=datetime.now(timezone.utc).date())
            self.assertGreaterEqual(digest["issue_count"], 6)
            self.assertEqual(len(digest["digest_sha256"]), 64)

        # EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON): 0 Temp Written Blocks.
        plan = self.db.execute(
            """EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)
               SELECT o.opportunity_id, i.system_id, i.p_home, i.p_draw, i.p_away, e.ll_score_common_11
               FROM ml_shadow.forecast_opportunities o
               JOIN ml_shadow.forecast_issues i ON i.opportunity_id = o.opportunity_id
               LEFT JOIN ml_shadow.forecast_evaluations e ON e.issue_id = i.issue_id
               WHERE o.experiment_id = %s AND o.horizon = 'T60' AND o.opportunity_kind = 'primary'
               ORDER BY o.scheduled_kickoff_at, o.opportunity_id""",
            (_EXP_ID,),
        ).fetchone()[0]
        self.assertEqual(plan[0]["Plan"].get("Temp Written Blocks", 0), 0)


if __name__ == "__main__":
    unittest.main()
