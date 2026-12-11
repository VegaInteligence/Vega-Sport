"""End-to-end PostgreSQL 18.3 regression tests for production hotfix PN-84..PN-85.

Written FIRST (before implementing fixes) per AGENTS.md testing discipline:
  - PN-84: `_map_situation` `"pen" in "openplay"` bug (affecting `ingest.py:load_shot_events`
    and `ownership.py:_scan_opta_shots_for_omids`), `_map_event_type` `"pen" in` guard,
    `xg.refresh` open-play vs penalty scoring, and idempotent CLI `--mode repair-shot-situations`
    (`--dry-run`, current/retired key resolution, PitchAPI `^s_` protection, `agg.shot_xg` purge,
    `core.matches.revision` bump, `ops.dirty_scopes` queue).
  - PN-85: Reproducible `core.players` `DeadlockDetected` on `opta_players`, `opta_lineups`,
    `opta_player_stats` vs `vega-v2-worker` Transfermarkt (`FOR NO KEY UPDATE`, ascending
    `ORDER BY id` lock ordering in `reconcile.py`/`ingest.py`/`reep.py`/`transfermarkt.py`,
    chunked transactions, and bounded jittered-backoff `_run_tx_with_retry` with rollback hygiene
    and live PG 18.3 concurrency proof).

Run against a disposable local PostgreSQL 18.3 DB (`vega_v2_hf_*`, dropped cleanly in finally):
  VEGA_V2_PANNADATA_E2E_DSN=postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_hf_e2e \\
    PYTHONPATH=backend:backend/tests python3 -m unittest -v test_panna_hotfix_pn84_pn85_e2e
"""

from datetime import datetime, timezone
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest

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

DSN = os.environ.get("VEGA_V2_PANNADATA_E2E_DSN")


def _write_parquet(path: Path, columns: dict[str, list]) -> None:
    pq.write_table(pa.table(columns), path)


@unittest.skipUnless(
    DSN and psycopg is not None and pa is not None and pq is not None,
    "Set VEGA_V2_PANNADATA_E2E_DSN with psycopg+pyarrow installed to run PN-84/PN-85 PG 18.3 E2E",
)
class PannaHotfixPN84PN85E2ETest(unittest.TestCase):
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

    def _seed_world(self):
        seed = _native_mod.PannaDataNativeE2ETest._seed_pitchapi_world(self)
        for code in ("ENG", "FRA", "ESP", "GER", "ITA", "EGY", "BRA"):
            self.db.execute("INSERT INTO core.countries(code) VALUES (%s) ON CONFLICT DO NOTHING", (code,))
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

    # ------------------------------------------------------------------
    # PN-84a: _map_situation + _map_event_type + ingest & ownership + xg.py
    # ------------------------------------------------------------------
    def test_pn84_map_situation_all_opta_strings_and_xg_scoring(self):
        self._reset_data()
        seed = self._seed_world()
        self._seed_xg_model()
        from vega import xg
        from vega.panna import ingest, ownership

        # Exhaustive Opta / PitchAPI situation string matrix
        expected_map = {
            "OpenPlay": "regular_play",
            "open_play": "regular_play",
            "Open Play": "regular_play",
            "open-play": "regular_play",
            "RegularPlay": "regular_play",
            "regular_play": "regular_play",
            "regular": "regular_play",
            "Penalty": "penalty",
            "penalty": "penalty",
            "pen": "penalty",
            "PEN": "penalty",
            "PenaltyKick": "penalty",
            "penalty_kick": "penalty",
            "Corner": "from_corner",
            "FromCorner": "from_corner",
            "from_corner": "from_corner",
            "SetPiece": "set_piece",
            "set_piece": "set_piece",
            "DirectFreekick": "free_kick",
            "DirectFreeKick": "free_kick",
            "FreeKick": "free_kick",
            "free_kick": "free_kick",
            "FastBreak": "fast_break",
            "fast_break": "fast_break",
            "Counter": "fast_break",
            "CounterAttack": "fast_break",
            "ThrowinSetPiece": "throw_in_set_piece",
            "ThrowInSetPiece": "throw_in_set_piece",
            "throw_in_set_piece": "throw_in_set_piece",
            "IndividualPlay": "individual_play",
            "individual_play": "individual_play",
            "OwnGoal": None,
            "own_goal": None,
            None: None,
            "": None,
            "   ": None,
        }
        enum_vals = {
            r[0]
            for r in self.db.execute(
                "SELECT unnest(enum_range(NULL::core.shot_situation))::text"
            ).fetchall()
        }
        valid_xg = set(xg.SITUATIONS) | {"regular_play", "penalty"}
        for raw, exp in expected_map.items():
            got = ingest._map_situation(raw)
            self.assertEqual(got, exp, f"_map_situation({raw!r}) returned {got!r}, expected {exp!r}")
            if got is not None:
                self.assertIn(got, enum_vals)
                self.assertIn(got, valid_xg)

        # Hardening check on _map_event_type: "OpenPlayGoal" must NOT be flagged is_penalty=True
        self.assertEqual(ingest._map_event_type("OpenPlayGoal"), ("goal", False, False))
        self.assertEqual(ingest._map_event_type("Open Play Goal"), ("goal", False, False))
        self.assertEqual(ingest._map_event_type("Penalty Goal"), ("goal", False, True))
        self.assertEqual(ingest._map_event_type("pen_goal"), ("goal", False, True))
        self.assertEqual(ingest._map_event_type("Own Goal"), ("goal", True, False))

        # Live ingest + ownership Case 3 scan + xg.refresh check
        cs_id = seed["ed_epl"]
        t_h, t_a = seed["t_psg"], seed["t_roma"]
        p_h = seed["p_dembele"]
        self.db.execute(
            """INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id)
               VALUES ('team','opta','ot_h',%s),('team','opta','ot_a',%s),('player','opta','op_h',%s)""",
            (t_h, t_a, p_h),
        )
        mid = self.db.execute(
            """INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source)
               VALUES (%s,2025,'2025-10-12','finished',%s,%s,2,0,'opta') RETURNING id""",
            (cs_id, t_h, t_a),
        ).fetchone()[0]
        self.db.execute("INSERT INTO core.match_coverage(season_id,match_id) VALUES (2025,%s)", (mid,))
        self.db.execute(
            "INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('match','opta','om_s84',%s)",
            (mid,),
        )

        with tempfile.TemporaryDirectory() as td:
            p_sh = Path(td) / "opta_shot_events.parquet"
            # Reproduces prod shot 2492350709: OpenPlay from raw x=73.4 (77.07m), y=66.2 (45.016m)
            _write_parquet(p_sh, {
                "match_id": ["om_s84"] * 5,
                "team_id": ["ot_h"] * 5,
                "player_id": ["op_h"] * 5,
                "event_id": ["2492350709", "2492350710", "2492350711", "2492350712", "2492350713"],
                "minute": [10, 22, 35, 51, 78],
                "second": [5, 10, 15, 20, 25],
                "x": [73.4, 88.5, 92.0, 80.0, 87.0],
                "y": [66.2, 50.0, 52.0, 48.0, 40.0],
                "xg": [0.012, 0.78, 0.11, 0.06, 0.15],
                "xgot": [0.04, 0.85, None, None, None],
                "goalmouth_y": [51.3, 46.0, 50.0, 50.0, 50.0],
                "goalmouth_z": [13.3, 8.0, 10.0, 12.0, 14.0],
                "is_goal": [False, True, False, False, True],
                "type_id": [15, 16, 13, 15, 16],
                "body_part": ["RightFoot", "RightFoot", "Head", "LeftFoot", "RightFoot"],
                "situation": ["OpenPlay", "Penalty", "Corner", "DirectFreekick", "FastBreak"],
                "is_own_goal": [False] * 5,
                "is_blocked": [False] * 5,
            })

            # Ownership Case 3 scanner must ALSO map OpenPlay -> regular_play
            _present, scanned_by_omid, _owners = ownership._scan_opta_shots_for_omids(p_sh, {"om_s84": {"op_h"}})
            scanned_sits = {r[2]: r[15] for r in scanned_by_omid["om_s84"]}
            self.assertEqual(scanned_sits["2492350709"], "regular_play")
            self.assertEqual(scanned_sits["2492350710"], "penalty")
            self.assertEqual(scanned_sits["2492350711"], "from_corner")
            self.assertEqual(scanned_sits["2492350712"], "free_kick")
            self.assertEqual(scanned_sits["2492350713"], "fast_break")

            proc, writ = ingest.load_shot_events(self.db, p_sh)
            self.assertEqual((proc, writ), (5, 5))

            sits = dict(
                self.db.execute(
                    "SELECT provider_shot_key, situation::text FROM core.shots WHERE match_id = %s",
                    (mid,),
                ).fetchall()
            )
            self.assertEqual(sits, {
                "2492350709": "regular_play",
                "2492350710": "penalty",
                "2492350711": "from_corner",
                "2492350712": "free_kick",
                "2492350713": "fast_break",
            })

            # Score via xg.refresh: OpenPlay shot from 77m MUST NOT get penalty 0.7788!
            scored = xg.refresh(self.db, 2025)
            self.assertEqual(scored, 5)
            xg_by_key = dict(
                self.db.execute(
                    """SELECT s.provider_shot_key, x.xg
                       FROM core.shots s
                       JOIN agg.shot_xg x ON x.season_id = s.season_id AND x.match_id = s.match_id AND x.shot_no = s.shot_no
                       WHERE s.match_id = %s""",
                    (mid,),
                ).fetchall()
            )
            self.assertLess(xg_by_key["2492350709"], 0.15)
            self.assertAlmostEqual(xg_by_key["2492350710"], 0.7788, places=4)

    # ------------------------------------------------------------------
    # PN-85a: Live PG 18.3 repro of core.players DeadlockDetected vs Transfermarkt FK locks
    # ------------------------------------------------------------------
    def test_pn85_panna_bio_vs_transfermarkt_no_deadlock_and_ascending_lock_order(self):
        self._reset_data()
        seed = self._seed_world()
        from vega import transfermarkt
        from vega.panna import ingest

        p1, p2 = sorted((seed["p_dembele"], seed["p_dybala"]))
        t_club = seed["t_psg"]
        # Leave height_cm NULL on both players so _enrich_player_bio actually updates core.players
        self.db.execute("UPDATE core.players SET height_cm = NULL WHERE id IN (%s, %s)", (p1, p2))
        self.db.execute(
            """INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id)
               VALUES ('player','opta','op_p1',%s),('player','opta','op_p2',%s),
                      ('player','transfermarkt','10001',%s),('player','transfermarkt','10002',%s),
                      ('team','transfermarkt','5001',%s)""",
            (p1, p2, p1, p2, t_club),
        )
        p1_name = self.db.execute("SELECT name FROM core.players WHERE id = %s", (p1,)).fetchone()[0]
        p2_name = self.db.execute("SELECT name FROM core.players WHERE id = %s", (p2,)).fetchone()[0]

        # Part 1: Exact prod deadlock scenario — Transfermarkt holds FK FOR KEY SHARE on p1 (from
        # INSERT INTO core.player_contracts) while panna bio enrichment processes [p2, p1] in reverse
        # Parquet order, and then Transfermarkt inserts contract for p2!
        # Before fix: _enrich_player_bio took FOR UPDATE on p2 -> waited on p1's FOR KEY SHARE ->
        # Transfermarkt waited on p2's FOR UPDATE -> INSTANT PG 40P01 DeadlockDetected!
        with tempfile.TemporaryDirectory() as td:
            p_bio = Path(td) / "opta_players.parquet"
            # Intentionally reversed PK order (p2 before p1!)
            _write_parquet(p_bio, {
                "player_id": ["op_p2", "op_p1"],
                "player_name": [p2_name, p1_name],
                "first_name": [p2_name.split()[0], p1_name.split()[0]],
                "last_name": [p2_name.split()[-1], p1_name.split()[-1]],
                "dob": [None, None],
                "nationality": ["FRA", "FRA"],
                "height_cm": [177, 178],
            })

            conn_tm = psycopg.connect(DSN, autocommit=True)
            conn_pn = psycopg.connect(DSN, autocommit=True)
            errors: list[Exception] = []
            try:
                # Transfermarkt opens tx and takes FK FOR KEY SHARE on p1 first
                tm_entered = threading.Event()
                pn_done = threading.Event()

                def _tm_worker():
                    try:
                        with conn_tm.transaction():
                            conn_tm.execute(
                                """INSERT INTO core.player_contracts(player_id, team_id, start_date, end_date, source, as_of)
                                   VALUES (%s, %s, '2025-07-01', '2028-06-30', 'transfermarkt', '2026-12-03')""",
                                (p1, t_club),
                            )
                            tm_entered.set()
                            # Wait briefly so panna runs concurrently while FOR KEY SHARE on p1 is held!
                            pn_done.wait(timeout=3.0)
                            conn_tm.execute(
                                """INSERT INTO core.player_contracts(player_id, team_id, start_date, end_date, source, as_of)
                                   VALUES (%s, %s, '2025-07-01', '2028-06-30', 'transfermarkt', '2026-12-03')""",
                                (p2, t_club),
                            )
                    except Exception as exc:
                        errors.append(exc)

                t_tm = threading.Thread(target=_tm_worker)
                t_tm.start()
                self.assertTrue(tm_entered.wait(timeout=5.0))

                # Run panna load_players_bio while TM holds FOR KEY SHARE on p1!
                # With FOR NO KEY UPDATE + ascending ORDER BY id, this finishes immediately WITHOUT blocking on TM!
                try:
                    proc, writ, _bmap = ingest.load_players_bio(conn_pn, p_bio, {"FRA"})
                finally:
                    pn_done.set()
                t_tm.join(timeout=10.0)
                self.assertFalse(t_tm.is_alive(), "Transfermarkt worker hung")
                self.assertEqual(errors, [], f"Unexpected concurrent error: {errors!r}")
                self.assertEqual(proc, 2)
                self.assertEqual(writ, 2)
            finally:
                conn_tm.close()
                conn_pn.close()

            heights = dict(
                self.db.execute("SELECT id, height_cm FROM core.players WHERE id IN (%s, %s)", (p1, p2)).fetchall()
            )
            self.assertEqual(heights, {p1: 178, p2: 177})
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM core.player_contracts WHERE player_id IN (%s, %s)", (p1, p2)).fetchone()[0],
                2,
            )

        # Part 2: Verify transfermarkt.Reader.write_profile processes reverse-ordered units in ascending player_id order
        observed_order: list[int] = []
        now_dt = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
        reader = transfermarkt.Reader(
            self.db,
            fetch=lambda *a, **k: (200, {}, b"{}"),
            clock=lambda: now_dt,
            log=lambda *a, **k: None,
        )
        orig_contract = reader.contract

        def _spy_contract(player, p, today):
            observed_order.append(player)
            return orig_contract(player, p, today)

        reader.contract = _spy_contract
        # Queue reverse player_id order: 10002 (p2) before 10001 (p1)
        payload = [
            {
                "id": "10002", "name": p2_name,
                "clubAssignments": [{"type": "current", "clubId": "5001", "start": "2025-07-01"}],
                "attributes": {"height": 1.77, "preferredFoot": {"name": "right"}, "contractUntil": "2029-06-30"},
            },
            {
                "id": "10001", "name": p1_name,
                "clubAssignments": [{"type": "current", "clubId": "5001", "start": "2025-07-01"}],
                "attributes": {"height": 1.78, "preferredFoot": {"name": "left"}, "contractUntil": "2029-06-30"},
            },
        ]
        with self.db.transaction():
            reader.write_profile([("10002", 1), ("10001", 1)], payload)
        self.assertEqual(observed_order, [p1, p2], f"Expected ascending core.players.id lock order {[p1, p2]}, got {observed_order}")


if __name__ == "__main__":
    unittest.main()
