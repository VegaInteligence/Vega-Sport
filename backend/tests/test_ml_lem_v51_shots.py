"""Tests for migration 235_ml_shadow_lem_v51.sql and streamed Arrow Vega-LEM v5.1 shot ingestion."""

from __future__ import annotations

from datetime import date, datetime, timezone
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from urllib.parse import urlparse
from uuid import UUID

import pyarrow as pa
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from prerequisites import required  # noqa: E402
from vega import ml_lem_ingest, ml_registry  # noqa: E402

try:
    import psycopg
except ImportError:
    psycopg = None

DSN = os.environ.get("VEGA_V2_AGG_TEST_DSN")
_REL_LEM = UUID("20261212-0000-4000-8000-000000000051")
_LEM_GIT_SHA = "e510585000000000000000000000000000000000"


def _sha(label: str) -> bytes:
    return hashlib.sha256(label.encode("utf-8")).digest()


def _write_shot_parquet(path: Path, rows: list[dict], *, regime: str = "production_frozen", schema_version: str = "5.1", is_strict_asof: bool = True) -> dict:
    cols_order = list(ml_lem_ingest.SHOT_BRIDGE_REQUIRED_COLUMNS) + ["is_goal"]
    data = {col: [r[col] for r in rows] for col in cols_order}
    table = pa.table(data)
    pq.write_table(table, path)
    file_sha = hashlib.sha256(path.read_bytes()).hexdigest()
    return {
        "artifact_name": f"matchnet_bridge_shots_v5_1_{regime}",
        "parquet_path": str(path),
        "sha256": file_sha,
        "schema_version": schema_version,
        "scientific_status": "VALIDATED",
        "n_rows": len(rows),
        "primary_key": ["match_id", "event_id"],
        "columns": cols_order,
        "regime": regime,
        "is_strict_asof": is_strict_asof,
        "model": "v4_stack_xg__v5_nested_stack_psxg",
    }


def _sample_shot_rows(*, regime: str = "production_frozen", schema_version: str = "5.1", is_strict_asof: bool = True, shooter_placement: bool = False, gk_adj: str = "shadow_only", bad_psxg_no_gm: bool = False) -> list[dict]:
    return [
        {
            "match_id": "opta_m_1001",
            "event_id": "ev_1",
            "team_id": "opta_t_1",
            "shooter_id": "opta_p_10",
            "gk_player_id": "opta_p_1",
            "period_id": 1,
            "minute": 12,
            "second": 30,
            "is_goal": 1,  # Realized target: MUST NEVER be read into shot_predictions!
            "is_penalty": False,
            "is_on_target": True,
            "has_valid_gm102": True,
            "match_date": date(2026, 9, 15),
            "schema_version": schema_version,
            "shooter_placement_enabled": shooter_placement,
            "gk_adjustment": gk_adj,
            "available_after": "2026-09-16T00:00:00Z",
            "fit_end": date(2026, 6, 30),
            "is_strict_asof": is_strict_asof,
            "model_id": "v4_stack_xg__v5_nested_stack_psxg",
            "regime": regime,
            "xg_v5_1": 0.24,
            "psxg_v5_1": 0.62,
        },
        {
            "match_id": "opta_m_1001",
            "event_id": "ev_2",
            "team_id": "opta_t_1",
            "shooter_id": None,  # Nullable shooter preserved honestly!
            "gk_player_id": None,  # Nullable goalkeeper preserved honestly!
            "period_id": 2,
            "minute": 67,
            "second": 5,
            "is_goal": 0,
            "is_penalty": False,
            "is_on_target": False,
            "has_valid_gm102": False,
            "match_date": date(2026, 9, 15),
            "schema_version": schema_version,
            "shooter_placement_enabled": shooter_placement,
            "gk_adjustment": gk_adj,
            "available_after": "2026-09-16T00:00:00Z",
            "fit_end": date(2026, 6, 30),
            "is_strict_asof": is_strict_asof,
            "model_id": "v4_stack_xg__v5_nested_stack_psxg",
            "regime": regime,
            "xg_v5_1": 0.08,
            "psxg_v5_1": (0.15 if bad_psxg_no_gm else None),
        },
        {
            "match_id": "opta_m_unresolved",
            "event_id": "ev_99",
            "team_id": "opta_t_missing",
            "shooter_id": "opta_p_missing",
            "gk_player_id": "opta_p_1",
            "period_id": 1,
            "minute": 44,
            "second": 0,
            "is_goal": 0,
            "is_penalty": False,
            "is_on_target": True,
            "has_valid_gm102": True,
            "match_date": date(2026, 9, 15),
            "schema_version": schema_version,
            "shooter_placement_enabled": shooter_placement,
            "gk_adjustment": gk_adj,
            "available_after": "2026-09-16T00:00:00Z",
            "fit_end": date(2026, 6, 30),
            "is_strict_asof": is_strict_asof,
            "model_id": "v4_stack_xg__v5_nested_stack_psxg",
            "regime": regime,
            "xg_v5_1": 0.14,
            "psxg_v5_1": 0.31,
        },
    ]


class LemGateAOfflineTest(unittest.TestCase):
    def test_gate_a_rejects_bad_sha_old_schema_and_denied_regimes(self):
        with tempfile.TemporaryDirectory() as tmp:
            fp = Path(tmp) / "shots.parquet"
            manifest = _write_shot_parquet(fp, _sample_shot_rows())
            meta = ml_lem_ingest.validate_v51_manifest(
                manifest,
                fp,
                required_columns=ml_lem_ingest.SHOT_BRIDGE_REQUIRED_COLUMNS,
                allowed_regimes=ml_lem_ingest.ALLOWED_SHOT_REGIMES,
            )
            self.assertEqual(meta["n_rows"], 3)

            # Tampered SHA-256 rejected.
            bad_sha = {**manifest, "sha256": "0" * 64}
            with self.assertRaises(ml_lem_ingest.LemAdmissionError):
                ml_lem_ingest.validate_v51_manifest(bad_sha, fp, required_columns=ml_lem_ingest.SHOT_BRIDGE_REQUIRED_COLUMNS)

            # Old v3.1 bundle rejected where v5.1 required.
            v31 = _write_shot_parquet(Path(tmp) / "v31.parquet", _sample_shot_rows(schema_version="3.1"), schema_version="3.1")
            with self.assertRaises(ml_lem_ingest.LemAdmissionError):
                ml_lem_ingest.validate_v51_manifest(v31, Path(tmp) / "v31.parquet", required_columns=ml_lem_ingest.SHOT_BRIDGE_REQUIRED_COLUMNS)

            # research_oof & legacy regimes denied for chronological inputs.
            for denied_reg in ("research_oof", "legacy"):
                m_den = _write_shot_parquet(
                    Path(tmp) / f"{denied_reg}.parquet",
                    _sample_shot_rows(regime=denied_reg, is_strict_asof=False),
                    regime=denied_reg,
                    is_strict_asof=False,
                )
                with self.assertRaises(ml_lem_ingest.LemAdmissionError):
                    ml_lem_ingest.validate_v51_manifest(
                        m_den,
                        Path(tmp) / f"{denied_reg}.parquet",
                        required_columns=ml_lem_ingest.SHOT_BRIDGE_REQUIRED_COLUMNS,
                        require_chronological=True,
                        allowed_regimes=ml_lem_ingest.ALLOWED_SHOT_REGIMES,
                    )

    def test_streamed_iter_batches_yields_bounded_chunks_without_is_goal(self):
        with tempfile.TemporaryDirectory() as tmp:
            fp = Path(tmp) / "shots.parquet"
            _write_shot_parquet(fp, _sample_shot_rows())
            batches = list(ml_lem_ingest.iter_parquet_column_batches(fp, ml_lem_ingest._SHOT_READ_COLUMNS, batch_size=2))
            self.assertEqual([len(b["event_id"]) for b in batches], [2, 1])
            self.assertNotIn("is_goal", batches[0])


@required(DSN and psycopg, "requires disposable local agg DB (VEGA_V2_AGG_TEST_DSN) and psycopg")
class MlLemV51ShotsPgTest(unittest.TestCase):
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

    def test_streamed_ingestion_exclusions_idempotency_and_role_isolation(self):
        from vega.store import Store

        # Seed core entities + Opta provider IDs.
        store = Store(self.db)
        with self.db.transaction():
            sid = store.season("2026/2027")
            self.db.execute("INSERT INTO core.competitions(id, name, kind) VALUES (9501, 'LEM League', 'league') ON CONFLICT DO NOTHING")
            self.db.execute(
                "INSERT INTO core.competition_seasons(id, competition_id, season_id, native_label) VALUES (9501, 9501, %s, '2026/2027') ON CONFLICT DO NOTHING",
                (sid,),
            )
            self.db.execute("INSERT INTO core.teams(id, name) VALUES (9511, 'LEM Home'), (9512, 'LEM Away') ON CONFLICT DO NOTHING")
            self.db.execute("INSERT INTO core.players(id, name) VALUES (9521, 'LEM GK'), (9522, 'LEM Striker') ON CONFLICT DO NOTHING")
            self.db.execute(
                """INSERT INTO core.matches(id, competition_season_id, season_id, source, status, home_team_id, away_team_id, match_date)
                   VALUES (95501, 9501, %s, 'opta', 'finished', 9511, 9512, DATE '2026-09-15') ON CONFLICT DO NOTHING""",
                (sid,),
            )
            self.db.execute(
                """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id) VALUES
                     ('match', 'opta', 'opta_m_1001', 95501),
                     ('team', 'opta', 'opta_t_1', 9511),
                     ('player', 'opta', 'opta_p_1', 9521),
                     ('player', 'opta', 'opta_p_10', 9522)
                   ON CONFLICT DO NOTHING"""
            )

        # Admit signed Vega-LEM v5.1 release under vega_ml_writer.
        payload = {"program": "m1_lem", "model_version": "vega-lem-v5.1", "git_sha": _LEM_GIT_SHA}
        manifest_rel = ml_registry.ReleaseManifest(
            release_id=_REL_LEM,
            program="m1_lem",
            model_version="vega-lem-v5.1",
            git_sha=_LEM_GIT_SHA,
            schema_version="5.1",
            trained_through=datetime(2026, 6, 30, tzinfo=timezone.utc),
            frozen_at=datetime(2026, 12, 12, tzinfo=timezone.utc),
            manifest_sha256=ml_registry.compute_manifest_sha256(payload),
            artifact_uri="modal://vega-runs/01_vega_lem/v5_1/",
            artifact_sha256=_sha("lem-v51-bundle"),
            feature_schema_sha256=_sha("lem-v51-features"),
            registry_sha256=_sha("lem-v51-reg"),
            runtime_digest="sha256:" + _sha("lem-v51-rt").hex(),
            scientific_status="shadow_admitted",
            permitted_uses=("completed_match_serving", "historical_asof"),
            manifest_payload=payload,
        )
        with self.db.transaction():
            self.db.execute("SET LOCAL ROLE vega_ml_writer")
            ml_registry.admit_release(self.db, manifest_rel)

        with tempfile.TemporaryDirectory() as tmp:
            fp = Path(tmp) / "shots_frozen.parquet"
            m = _write_shot_parquet(fp, _sample_shot_rows())
            with self.db.transaction():
                self.db.execute("SET LOCAL ROLE vega_ml_writer")
                res1 = ml_lem_ingest.ingest_shot_predictions_parquet(
                    self.db, release_id=_REL_LEM, manifest=m, parquet_path=fp, batch_size=2
                )
            self.assertEqual(res1["batches_processed"], 2)
            self.assertEqual(res1["rows_read"], 3)
            self.assertEqual(res1["rows_inserted"], 2)
            self.assertEqual(res1["exclusions_logged"], 1)

            xmins_1 = self.db.execute(
                "SELECT event_key, shooter_id, goalkeeper_id, xg, psxg, xg_recipe, psxg_recipe, xmin::text "
                "FROM ml_shadow.shot_predictions WHERE release_id = %s ORDER BY event_key",
                (_REL_LEM,),
            ).fetchall()
            self.assertEqual(len(xmins_1), 2)
            self.assertEqual(xmins_1[0][:7], ("ev_1", 9522, 9521, 0.24, 0.62, "v4_stack_xg", "v5_nested_stack_psxg"))
            self.assertEqual(xmins_1[1][:5], ("ev_2", None, None, 0.08, None))

            # Unresolved match was recorded in ml_shadow.ingestion_exclusions.
            excl = self.db.execute(
                "SELECT exclusion_reason, raw_entity_kind, raw_entity_key FROM ml_shadow.ingestion_exclusions WHERE release_id = %s",
                (_REL_LEM,),
            ).fetchall()
            self.assertEqual(excl, [("UNRESOLVED_MATCH_ID", "match", "opta_m_unresolved")])

            # Restart / independent reload is 100% idempotent (0 new inserts, xmin preserved!).
            with self.db.transaction():
                self.db.execute("SET LOCAL ROLE vega_ml_writer")
                res2 = ml_lem_ingest.ingest_shot_predictions_parquet(
                    self.db, release_id=_REL_LEM, manifest=m, parquet_path=fp, batch_size=2
                )
            self.assertEqual((res2["rows_inserted"], res2["rows_skipped_duplicate"], res2["exclusions_logged"]), (0, 2, 0))
            xmins_2 = self.db.execute(
                "SELECT event_key, xmin::text FROM ml_shadow.shot_predictions WHERE release_id = %s ORDER BY event_key",
                (_REL_LEM,),
            ).fetchall()
            self.assertEqual([r[1] for r in xmins_2], [r[7] for r in xmins_1])

            # Invalid non-null psxg when has_valid_gm102=False rejected before commit!
            fp_bad = Path(tmp) / "shots_bad.parquet"
            m_bad = _write_shot_parquet(fp_bad, _sample_shot_rows(bad_psxg_no_gm=True))
            with self.assertRaises(ml_lem_ingest.LemAdmissionError):
                with self.db.transaction():
                    self.db.execute("SET LOCAL ROLE vega_ml_writer")
                    ml_lem_ingest.ingest_shot_predictions_parquet(
                        self.db, release_id=_REL_LEM, manifest=m_bad, parquet_path=fp_bad, batch_size=2
                    )

        # vega_read denied; EXPLAIN 0 Temp Written Blocks.
        with self.assertRaises(psycopg.errors.InsufficientPrivilege):
            with self.db.transaction():
                self.db.execute("SET LOCAL ROLE vega_read")
                self.db.execute("SELECT 1 FROM ml_shadow.shot_predictions LIMIT 1")

        plan = self.db.execute(
            """EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)
               SELECT event_key, xg, psxg
               FROM ml_shadow.shot_predictions
               WHERE release_id = %s AND regime = 'production_frozen' AND season_id = %s AND match_id = 95501""",
            (_REL_LEM, sid),
        ).fetchone()[0]
        self.assertEqual(plan[0]["Plan"].get("Temp Written Blocks", 0), 0)


if __name__ == "__main__":
    unittest.main()
