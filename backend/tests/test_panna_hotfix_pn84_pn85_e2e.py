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

from contextlib import redirect_stdout
from datetime import date, datetime, timezone
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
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
    # PN-84b: CLI --mode repair-shot-situations (--dry-run, live, idempotent, retired, PitchAPI guard)
    # ------------------------------------------------------------------
    def test_pn84_repair_shot_situations_cli_dryrun_live_retired_and_idempotent(self):
        self._reset_data()
        seed = self._seed_world()
        model_id = self._seed_xg_model()
        from vega import xg
        from vega.panna import __main__ as panna_cli

        cs_id = seed["ed_epl"]
        t_h, t_a = seed["t_psg"], seed["t_roma"]
        p_h = seed["p_dembele"]
        self.db.execute(
            """INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id)
               VALUES ('team','opta','ot_h',%s),('team','opta','ot_a',%s),('player','opta','op_h',%s)""",
            (t_h, t_a, p_h),
        )

        # 1. Current Opta match with corrupted OpenPlay->penalty, DirectFreekick->set_piece, plus already-correct Penalty & Corner
        m_cur = self.db.execute(
            """INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source)
               VALUES (%s,2025,'2025-10-15','finished',%s,%s,1,0,'opta') RETURNING id""",
            (cs_id, t_h, t_a),
        ).fetchone()[0]
        # 2. Retired-only Opta match (is_current=false, no current key)
        m_ret = self.db.execute(
            """INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source)
               VALUES (%s,2025,'2025-10-16','finished',%s,%s,1,0,'opta') RETURNING id""",
            (cs_id, t_h, t_a),
        ).fetchone()[0]
        # 3. Conflicting retired keys on same event_id -> must quarantine & skip
        m_conf = self.db.execute(
            """INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source)
               VALUES (%s,2025,'2025-10-17','finished',%s,%s,1,0,'opta') RETURNING id""",
            (cs_id, t_h, t_a),
        ).fetchone()[0]
        # 4. PitchAPI match with ^s_ shot key (must NEVER be touched!)
        m_pa = seed["m_psg_roma"]
        for mid in (m_cur, m_ret, m_conf):
            self.db.execute("INSERT INTO core.match_coverage(season_id,match_id) VALUES (2025,%s)", (mid,))

        self.db.execute(
            """INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current)
               VALUES ('match','opta','om_cur',%s,true),
                      ('match','opta','om_cur_ret',%s,false),
                      ('match','opta','om_ret_only',%s,false),
                      ('match','opta','om_conf_a',%s,false),
                      ('match','opta','om_conf_b',%s,false),
                      ('match','opta','om_pa_linked',%s,true)""",
            (m_cur, m_cur, m_ret, m_conf, m_conf, m_pa),
        )

        # Seed corrupted shots directly (reproducing prod state BEFORE hotfix!)
        self.db.execute(
            """INSERT INTO core.shots(season_id,match_id,team_id,shot_no,provider_shot_key,period,minute,player_id,x,y,outcome,situation,body_part,is_own_goal)
               VALUES
                 (2025,%s,%s,1,'2492350709','first_half',10,%s,77.07,45.016,'saved','penalty','right_foot',false),
                 (2025,%s,%s,2,'2492350710','first_half',20,%s,92.925,34.0,'goal','penalty','right_foot',false),
                 (2025,%s,%s,3,'2492350711','first_half',30,%s,96.0,35.0,'miss','from_corner','header',false),
                 (2025,%s,%s,4,'2492350712','second_half',60,%s,84.0,32.0,'saved','set_piece','left_foot',false),
                 (2025,%s,%s,1,'8001','first_half',15,%s,90.0,34.0,'goal','penalty','right_foot',false),
                 (2025,%s,%s,1,'9001','first_half',25,%s,88.0,34.0,'miss','penalty','right_foot',false),
                 (2025,%s,%s,1,'s_ABC123','first_half',12,%s,92.93,34.0,'goal','penalty','right_foot',false)""",
            (m_cur, t_h, p_h, m_cur, t_h, p_h, m_cur, t_h, p_h, m_cur, t_h, p_h, m_ret, t_h, p_h, m_conf, t_h, p_h, m_pa, t_h, p_h),
        )
        # Seed stale agg.shot_xg reflecting the broken penalty situation (0.7788 on OpenPlay shot 2492350709!)
        self.db.execute(
            """INSERT INTO agg.shot_xg(season_id,match_id,shot_no,xg,model_id)
               VALUES (2025,%s,1,0.7788,%s),(2025,%s,2,0.7788,%s),(2025,%s,1,0.7788,%s),(2025,%s,1,0.7788,%s)""",
            (m_cur, model_id, m_cur, model_id, m_ret, model_id, m_pa, model_id),
        )
        rev_before = dict(
            self.db.execute(
                "SELECT id, revision FROM core.matches WHERE id = ANY(%s)",
                ([m_cur, m_ret, m_conf, m_pa],),
            ).fetchall()
        )
        self.db.execute("DELETE FROM ops.dirty_scopes")

        with tempfile.TemporaryDirectory() as td:
            p_sh = Path(td) / "opta_shot_events.parquet"
            _write_parquet(p_sh, {
                "match_id": [
                    "om_cur", "om_cur", "om_cur", "om_cur",
                    "om_cur_ret",  # retired key on a match WITH a current key -> MUST be ignored!
                    "om_ret_only",
                    "om_conf_a", "om_conf_b",
                    "om_pa_linked",  # non-numeric / PitchAPI shot must stay untouched!
                ],
                "event_id": [
                    "2492350709", "2492350710", "2492350711", "2492350712",
                    "2492350710",
                    "8001",
                    "9001", "9001",
                    "s_ABC123",
                ],
                "situation": [
                    "OpenPlay", "Penalty", "Corner", "DirectFreekick",
                    "OpenPlay",  # conflicting retired key on m_cur must NOT override om_cur!
                    "OpenPlay",
                    "OpenPlay", "Penalty",  # genuine conflict on retired-only m_conf!
                    "OpenPlay",
                ],
            })

            def _run_cli(*extra_args: str) -> tuple[int, dict]:
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = panna_cli.main([
                        "--mode", "repair-shot-situations",
                        "--database-url", DSN,
                        "--opta-shot-events", str(p_sh),
                        "--scratch", td,
                        *extra_args,
                    ])
                return rc, json.loads(buf.getvalue())

            # 1) --dry-run reports exact diffs with ZERO DB mutations
            rc_dry, dry = _run_cli("--dry-run")
            self.assertEqual(rc_dry, 0)
            self.assertTrue(dry["dry_run"])
            self.assertEqual(dry["status"], "ok")
            # m_cur has 2 changed shots (2492350709 penalty->regular_play, 2492350712 set_piece->free_kick),
            # m_ret has 1 changed shot (8001 penalty->regular_play) -> 3 rows across 2 matches!
            self.assertEqual(dry["rows_updated"], 3)
            self.assertEqual(dry["matches_updated"], 2)
            self.assertEqual(dry["agg_shot_xg_purged"], 0)
            # Zero DB mutation during dry-run!
            self.assertEqual(
                self.db.execute("SELECT situation::text FROM core.shots WHERE provider_shot_key = '2492350709'").fetchone()[0],
                "penalty",
            )
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM agg.shot_xg WHERE match_id = %s", (m_cur,)).fetchone()[0],
                2,
            )

            # 2) Live run applies ONLY Opta diffs, bumps revisions + dirty_scopes, purges stale agg.shot_xg
            rc_live, live = _run_cli()
            self.assertEqual(rc_live, 0)
            self.assertFalse(live["dry_run"])
            self.assertEqual(live["status"], "ok")
            self.assertEqual(live["rows_updated"], 3)
            self.assertEqual(live["matches_updated"], 2)
            self.assertEqual(live["agg_shot_xg_purged"], 3)  # 2 rows on m_cur + 1 row on m_ret

            sits_after = dict(
                self.db.execute(
                    "SELECT provider_shot_key, situation::text FROM core.shots WHERE match_id = ANY(%s)",
                    ([m_cur, m_ret, m_conf, m_pa],),
                ).fetchall()
            )
            self.assertEqual(sits_after["2492350709"], "regular_play")
            self.assertEqual(sits_after["2492350710"], "penalty")  # current key beat retired om_cur_ret!
            self.assertEqual(sits_after["2492350711"], "from_corner")
            self.assertEqual(sits_after["2492350712"], "free_kick")
            self.assertEqual(sits_after["8001"], "regular_play")
            self.assertEqual(sits_after["9001"], "penalty")  # quarantined conflict untouched!
            self.assertEqual(sits_after["s_ABC123"], "penalty")  # PitchAPI shot NEVER touched!

            # Retired conflict quarantined in ops.identity_review
            conf_rev = self.db.execute(
                "SELECT count(*) FROM ops.identity_review WHERE reason = 'CONFLICTING_RETIRED_SHOT_SITUATION' AND provider_key = %s",
                (f"retired_shot_situation_conflict:{m_conf}",),
            ).fetchone()[0]
            self.assertEqual(conf_rev, 1)

            # Revision bumped ONLY on updated matches; dirty_scopes queued; stale agg.shot_xg purged & PitchAPI agg.shot_xg preserved!
            rev_after = dict(
                self.db.execute(
                    "SELECT id, revision FROM core.matches WHERE id = ANY(%s)",
                    ([m_cur, m_ret, m_conf, m_pa],),
                ).fetchall()
            )
            self.assertGreater(rev_after[m_cur], rev_before[m_cur])
            self.assertGreater(rev_after[m_ret], rev_before[m_ret])
            self.assertEqual(rev_after[m_conf], rev_before[m_conf])
            self.assertEqual(rev_after[m_pa], rev_before[m_pa])

            self.assertGreaterEqual(
                self.db.execute("SELECT count(*) FROM ops.dirty_scopes WHERE scope_kind = 'team_season'").fetchone()[0],
                1,
            )
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM agg.shot_xg WHERE match_id IN (%s, %s)", (m_cur, m_ret)).fetchone()[0],
                0,
            )
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM agg.shot_xg WHERE match_id = %s", (m_pa,)).fetchone()[0],
                1,
            )
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM ops.panna_sync_state WHERE release_tag = '_shots_agg_pending'").fetchone()[0],
                0,
            )

            # Rescoring via xg.refresh produces accurate low open-play xG for 2492350709
            xg.refresh(self.db, 2025)
            rescored_open = self.db.execute(
                """SELECT x.xg FROM core.shots s
                   JOIN agg.shot_xg x ON x.season_id=s.season_id AND x.match_id=s.match_id AND x.shot_no=s.shot_no
                   WHERE s.provider_shot_key = '2492350709'"""
            ).fetchone()[0]
            self.assertLess(rescored_open, 0.15)

            # 3) 2nd run is 100% idempotent (0 updates, 0 revision bumps)
            rc_2nd, second = _run_cli()
            self.assertEqual(rc_2nd, 0)
            self.assertEqual(second["rows_updated"], 0)
            self.assertEqual(second["matches_updated"], 0)
            self.assertEqual(second["agg_shot_xg_purged"], 0)
            rev_after_2 = dict(
                self.db.execute(
                    "SELECT id, revision FROM core.matches WHERE id = ANY(%s)",
                    ([m_cur, m_ret],),
                ).fetchall()
            )
            self.assertEqual(rev_after_2[m_cur], rev_after[m_cur])
            self.assertEqual(rev_after_2[m_ret], rev_after[m_ret])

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

    # ------------------------------------------------------------------
    # PN-85b: Live PG 18.3 concurrency & retry hygiene under real/simulated DeadlockDetected
    # ------------------------------------------------------------------
    def test_pn85_live_deadlock_retry_and_savepoint_rollback_hygiene(self):
        self._reset_data()
        seed = self._seed_world()
        from vega.panna import ingest, reconcile

        p1, p2 = sorted((seed["p_dembele"], seed["p_dybala"]))
        self.db.execute("UPDATE core.players SET height_cm = NULL, preferred_foot = NULL WHERE id IN (%s, %s)", (p1, p2))

        # 1) Authentic PostgreSQL 18.3 server-raised 40P01 DeadlockDetected between two live sessions!
        #    Session A wraps its work in reconcile._run_tx_with_retry; Session B deliberately acquires
        #    locks in opposite order on attempt 1 via Barrier to force a real PG deadlock.
        #    After PG aborts one victim with 40P01, BOTH sessions must retry/finish with ZERO lost updates!
        conn_a = psycopg.connect(DSN, autocommit=True)
        conn_b = psycopg.connect(DSN, autocommit=True)
        barrier = threading.Barrier(2)
        a_attempts = 0
        b_attempts = 0
        thread_errs: list[Exception] = []

        def _work_a():
            nonlocal a_attempts
            a_attempts += 1
            conn_a.execute("UPDATE core.players SET height_cm = 181 WHERE id = %s", (p1,))
            if a_attempts == 1:
                try:
                    barrier.wait(timeout=3.0)
                except threading.BrokenBarrierError:
                    pass
            conn_a.execute("UPDATE core.players SET height_cm = 182 WHERE id = %s", (p2,))

        def _work_b():
            nonlocal b_attempts
            b_attempts += 1
            conn_b.execute("UPDATE core.players SET preferred_foot = 'left' WHERE id = %s", (p2,))
            if b_attempts == 1:
                try:
                    barrier.wait(timeout=3.0)
                except threading.BrokenBarrierError:
                    pass
            conn_b.execute("UPDATE core.players SET preferred_foot = 'right' WHERE id = %s", (p1,))

        def _run_side(conn_x, fn_x, lbl):
            try:
                reconcile._run_tx_with_retry(
                    conn_x, fn_x, label=lbl, max_attempts=6, base_sleep=0.01, max_sleep=0.05,
                )
            except Exception as exc:
                thread_errs.append(exc)

        try:
            ta = threading.Thread(target=_run_side, args=(conn_a, _work_a, "live_a"))
            tb = threading.Thread(target=_run_side, args=(conn_b, _work_b, "live_b"))
            ta.start()
            tb.start()
            ta.join(timeout=15.0)
            tb.join(timeout=15.0)
            self.assertEqual(thread_errs, [], f"Live deadlock retry failed: {thread_errs!r}")
            # At least one side MUST have been aborted by genuine PG 40P01 and retried!
            self.assertGreaterEqual(a_attempts + b_attempts, 3)
        finally:
            conn_a.close()
            conn_b.close()

        # Verify ZERO lost updates on BOTH players after deadlock recovery!
        rows = {
            r[0]: (r[1], r[2])
            for r in self.db.execute(
                "SELECT id, height_cm, preferred_foot::text FROM core.players WHERE id IN (%s, %s)",
                (p1, p2),
            ).fetchall()
        }
        self.assertEqual(rows, {p1: (181, "right"), p2: (182, "left")})

        # 2) Non-retryable error (ValueError / IntegrityError) propagates immediately with 0 retries & full rollback
        bad_calls = 0

        def _bad_tx():
            nonlocal bad_calls
            bad_calls += 1
            self.db.execute("UPDATE core.players SET height_cm = 199 WHERE id = %s", (p1,))
            raise ValueError("NON_RETRYABLE_BOOM")

        with self.assertRaisesRegex(ValueError, "NON_RETRYABLE_BOOM"):
            reconcile._run_tx_with_retry(self.db, _bad_tx, label="non_retryable", max_attempts=5, sleep_fn=lambda _: None)
        self.assertEqual(bad_calls, 1)
        self.assertEqual(
            self.db.execute("SELECT height_cm FROM core.players WHERE id = %s", (p1,)).fetchone()[0],
            181,
        )

        # 3) Exhausted retry budget raises DeadlockDetected cleanly after exact max_attempts with rollback
        dl_calls = 0

        def _always_dl():
            nonlocal dl_calls
            dl_calls += 1
            self.db.execute("UPDATE core.players SET height_cm = 198 WHERE id = %s", (p1,))
            raise psycopg.errors.DeadlockDetected("simulated persistent deadlock")

        with self.assertRaises(psycopg.errors.DeadlockDetected):
            reconcile._run_tx_with_retry(self.db, _always_dl, label="exhaust", max_attempts=3, sleep_fn=lambda _: None)
        self.assertEqual(dl_calls, 3)
        self.assertEqual(
            self.db.execute("SELECT height_cm FROM core.players WHERE id = %s", (p1,)).fetchone()[0],
            181,
        )

        # 4) End-to-end load_players_bio + load_lineups + load_player_stats + repair_shot_situations
        #    recover cleanly with ZERO lost rows when attempt 1 hits DeadlockDetected mid-transaction!
        cs_id = seed["ed_epl"]
        t_h, t_a = seed["t_psg"], seed["t_roma"]
        mid = self.db.execute(
            """INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source)
               VALUES (%s,2025,'2025-11-01','finished',%s,%s,1,0,'opta') RETURNING id""",
            (cs_id, t_h, t_a),
        ).fetchone()[0]
        self.db.execute("INSERT INTO core.match_coverage(season_id,match_id) VALUES (2025,%s)", (mid,))
        self.db.execute(
            """INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id)
               VALUES ('team','opta','ot_h',%s),('team','opta','ot_a',%s),
                      ('match','opta','om_dl',%s),
                      ('player','opta','op_p1',%s),('player','opta','op_p2',%s)""",
            (t_h, t_a, mid, p1, p2),
        )
        self.db.execute("UPDATE core.players SET country_code = NULL WHERE id IN (%s, %s)", (p1, p2))
        self.db.execute(
            """INSERT INTO core.shots(season_id,match_id,team_id,shot_no,provider_shot_key,period,minute,player_id,x,y,outcome,situation,body_part,is_own_goal)
               VALUES (2025,%s,%s,1,'55001','first_half',11,%s,85.0,34.0,'goal','penalty','right_foot',false)""",
            (mid, t_h, p1),
        )
        p1_name = self.db.execute("SELECT name FROM core.players WHERE id = %s", (p1,)).fetchone()[0]
        p2_name = self.db.execute("SELECT name FROM core.players WHERE id = %s", (p2,)).fetchone()[0]

        with tempfile.TemporaryDirectory() as td:
            p_bio = Path(td) / "opta_players.parquet"
            _write_parquet(p_bio, {
                "player_id": ["op_p2", "op_p1"],
                "player_name": [p2_name, p1_name],
                "first_name": [p2_name.split()[0], p1_name.split()[0]],
                "last_name": [p2_name.split()[-1], p1_name.split()[-1]],
                "dob": [None, None],
                "nationality": ["BRA", "EGY"],
                "height_cm": [182, 181],
            })
            p_lu = Path(td) / "opta_lineups.parquet"
            _write_parquet(p_lu, {
                "match_id": ["om_dl", "om_dl"],
                "team_id": ["ot_h", "ot_a"],
                "team_position": ["home", "away"],
                "player_id": ["op_p1", "op_p2"],
                "player_name": [p1_name, p2_name],
                "position": ["Forward", "Midfielder"],
                "shirt_number": [10, 21],
                "is_starter": [True, True],
                "minutes_played": [90, 90],
                "formation_place": [9, 10],
            })
            p_ps = Path(td) / "opta_player_stats.parquet"
            _write_parquet(p_ps, {
                "match_id": ["om_dl", "om_dl"],
                "team_id": ["ot_h", "ot_a"],
                "player_id": ["op_p1", "op_p2"],
                "player_name": [p1_name, p2_name],
                "position": ["Forward", "Midfielder"],
                "shirt_number": [10, 21],
                "minsPlayed": [90, 90],
                "touches": [45, 52],
                "goals": [1, 0],
                "totalPass": [30, 40],
                "accuratePass": [25, 35],
            })
            p_sh = Path(td) / "opta_shot_events.parquet"
            _write_parquet(p_sh, {
                "match_id": ["om_dl"],
                "event_id": ["55001"],
                "situation": ["OpenPlay"],
            })

            # Inject a single DeadlockDetected on attempt 1 of EVERY retryable tx in this section!
            injected_labels: set[str] = set()
            orig_retry = reconcile._run_tx_with_retry

            def _inject_once_retry(conn_r, fn_r, *, label="panna_tx", **kwargs):
                def _wrapped():
                    res = fn_r()
                    if label not in injected_labels:
                        injected_labels.add(label)
                        raise psycopg.errors.DeadlockDetected(f"injected deadlock after partial writes in {label}")
                    return res
                return orig_retry(conn_r, _wrapped, label=label, base_sleep=0.001, max_sleep=0.005, **kwargs)

            with patch.object(reconcile, "_run_tx_with_retry", side_effect=_inject_once_retry), \
                 patch.object(ingest, "_run_tx_with_retry", side_effect=_inject_once_retry):
                country_cache: set[str] = set()
                # Note: country_cache is EMPTY initially; attempt 1 inserts countries + updates core.players
                # then rolls back on DeadlockDetected; attempt 2 must still insert countries & update cleanly!
                _, writ_bio, bmap = ingest.load_players_bio(self.db, p_bio, country_cache)
                self.assertEqual(writ_bio, 2)
                self.assertTrue({"BRA", "EGY"}.issubset(country_cache))

                _, writ_lu = ingest.load_lineups(self.db, p_lu, bmap, country_cache)
                self.assertEqual(writ_lu, 2)

                _, writ_ps = ingest.load_player_stats(self.db, p_ps, bmap, country_cache)
                self.assertEqual(writ_ps, 2)

                rep_sum = ingest.repair_shot_situations(self.db, p_sh)
                self.assertEqual(rep_sum["rows_updated"], 1)
                self.assertEqual(rep_sum["matches_updated"], 1)

            # Confirm EVERY write committed cleanly with ZERO lost rows and ZERO double-counted stats!
            self.assertGreaterEqual(len(injected_labels), 4)
            countries = dict(
                self.db.execute("SELECT id, country_code FROM core.players WHERE id IN (%s, %s)", (p1, p2)).fetchall()
            )
            self.assertEqual(countries, {p1: "EGY", p2: "BRA"})
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM core.lineup_players WHERE match_id = %s", (mid,)).fetchone()[0],
                2,
            )
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM core.player_match_stats WHERE match_id = %s", (mid,)).fetchone()[0],
                2,
            )
            tms_passes = dict(
                self.db.execute("SELECT team_id, passes FROM core.team_match_stats WHERE match_id = %s", (mid,)).fetchall()
            )
            # Zero double-counting on retry! (Would be 60/80 if team_agg accumulated before rollback!)
            self.assertEqual(tms_passes, {t_h: 30, t_a: 40})
            self.assertEqual(
                self.db.execute("SELECT situation::text FROM core.shots WHERE provider_shot_key = '55001'").fetchone()[0],
                "regular_play",
            )


if __name__ == "__main__":
    unittest.main()
