"""End-to-end PostgreSQL 18.3 regression tests for Phase 2c Unblock & Pass 6 Resilience (PN-69..PN-71).

Written FIRST (before implementing fixes) per AGENTS.md testing discipline.
Covers every operational blocker proven in the read-only production RDS diagnostic (prod_diag_p2c_parsed.json):
  1. PN-69: Duplicate-entity first_z policy (survivor/canonical wins on confirmed same-player merges in
     Passes 1/3/4/6 and on duplicate matches in knockout_aet_same_day & pitch_same_day_result when
     forecasts=0 and round_teams conflicts=0, while strictly preserving CONFLICTING_FIRST_Z_GRADE on
     Pass 1 migrated_pm cross-identity splits and on all non-whitelisted/forecast-bearing/round_teams-
     conflicting matches) + Liga Pro 11-table coalescing (_PITCH_DUP_COALESCIBLE_TABLES).
  2. PN-70: Pass 1 UNSEPARABLE_JOINT_MATCH_FACTS exact separation:
     - Case 1 (0 shared event/shot/action rows on c_pid) directly in SQL
     - Case 2 (opposing teams team_h != team_v, incl. shots.keeper_id on opposing team) directly in SQL
     - Case 3 (same team, Opta-owned has_pa=false, e.g. Salah AFCON) via predicate-pushdown Opta Parquet
       re-attribution preserving 100% of other players' rows, mutual substitutions/assists, and failing
       closed on PitchAPI-owned or missing/incomplete Parquets, with full transaction atomicity.
  3. PN-71: Pass 6 agg_target per-table PK-sorted chunked transactions + 6-attempt jittered-backoff
     retry on (DeadlockDetected, SerializationFailure), post-chunk _ownership_agg_pending deletion
     crash safety, and calculator.py deterministic PK ORDER BY on agg.player_season_stats.

Run against disposable local PostgreSQL 18.3 (vega_v2_p2c_*):
  VEGA_V2_PANNADATA_E2E_DSN=postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_p2c_test \\
    PYTHONPATH=backend:backend/tests python3 -m unittest -v test_panna_phase2c_e2e
"""

from datetime import date, datetime, timezone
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
from test_panna_phase2_ownership_r2_e2e import _emit_lineup_match

_write_parquet = _native_mod._write_parquet

DSN = os.environ.get("VEGA_V2_PANNADATA_E2E_DSN")


def _emit_lineup_match_both(
    pq_lu: dict[str, list],
    omid: str,
    hotid: str,
    aotid: str,
    h_rows: list[tuple[str, str, int, bool, int]],
    a_rows: list[tuple[str, str, int, bool, int]],
):
    """Emit >=11-per-side attested match with explicit players on BOTH home and away sides."""
    for side_tag, otid, rows in (("fh", hotid, h_rows), ("fa", aotid, a_rows)):
        for opid, pn, sh, st, mins in rows:
            pq_lu["match_id"].append(omid)
            pq_lu["team_id"].append(otid)
            pq_lu["player_id"].append(opid)
            pq_lu["player_name"].append(pn)
            pq_lu["shirt_number"].append(sh)
            pq_lu["is_starter"].append(st)
            pq_lu["minutes_played"].append(mins)
            pq_lu["formation_place"].append(5 if st else None)
        for fi in range(max(0, 11 - len(rows))):
            pq_lu["match_id"].append(omid)
            pq_lu["team_id"].append(otid)
            pq_lu["player_id"].append(f"op_p2c_{side_tag}_{omid}_{fi}")
            pq_lu["player_name"].append(f"{side_tag.upper()}{fi}")
            pq_lu["shirt_number"].append(40 + fi)
            pq_lu["is_starter"].append(True)
            pq_lu["minutes_played"].append(90)
            pq_lu["formation_place"].append(fi + 1)


@unittest.skipUnless(
    DSN and psycopg is not None and pa is not None and pq is not None,
    "Set VEGA_V2_PANNADATA_E2E_DSN with psycopg+pyarrow installed to run Phase 2c PG 18.3 E2E",
)
class PannaPhase2cE2ETest(unittest.TestCase):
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
        return _native_mod.PannaDataNativeE2ETest._seed_pitchapi_world(self)

    def _empty_lu(self) -> dict[str, list]:
        return {
            "match_id": [],
            "team_id": [],
            "player_id": [],
            "player_name": [],
            "shirt_number": [],
            "is_starter": [],
            "minutes_played": [],
            "formation_place": [],
        }

    def _mk_team(self, name: str, cc: str, opta_key: str, *, pitch_key: str | None = None, is_national: bool = False) -> int:
        self.db.execute("INSERT INTO core.countries(code, name_fr) VALUES (%s, %s) ON CONFLICT DO NOTHING", (cc, cc))
        tid = self.db.execute(
            "INSERT INTO core.teams(name, country_code, is_national) VALUES (%s, %s, %s) RETURNING id",
            (name, cc, is_national),
        ).fetchone()[0]
        self.db.execute(
            "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('team', 'opta', %s, %s, true)",
            (opta_key, tid),
        )
        if pitch_key:
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('team', 'pitchapi', %s, %s, true)",
                (pitch_key, tid),
            )
        return tid

    def _mk_player(
        self,
        name: str,
        dob: date | None,
        cc: str | None,
        *,
        pitch_key: str | None = None,
        opta_key: str | None = None,
        tm_key: str | None = None,
        tm_name: str | None = None,
        tm_dob: date | None = None,
        pa_names: tuple[str, ...] = (),
        opta_names: tuple[str, ...] = (),
    ) -> int:
        if cc:
            self.db.execute("INSERT INTO core.countries(code, name_fr) VALUES (%s, %s) ON CONFLICT DO NOTHING", (cc, cc))
        pid = self.db.execute(
            "INSERT INTO core.players(name, birth_date, country_code) VALUES (%s, %s, %s) RETURNING id",
            (name, dob, cc),
        ).fetchone()[0]
        if pitch_key:
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('player', 'pitchapi', %s, %s, true)",
                (pitch_key, pid),
            )
        if opta_key:
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('player', 'opta', %s, %s, true)",
                (opta_key, pid),
            )
        if tm_key:
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('player', 'transfermarkt', %s, %s, true)",
                (tm_key, pid),
            )
            self.db.execute(
                "INSERT INTO core.provider_players(provider, provider_key, name, birth_date, read_on) VALUES ('transfermarkt', %s, %s, %s, '2026-11-28') ON CONFLICT DO NOTHING",
                (tm_key, tm_name or name, tm_dob or dob),
            )
        for pn in pa_names:
            self.db.execute(
                "INSERT INTO core.entity_names(entity_type, entity_id, name, normalized, kind, source) VALUES ('player', %s, %s, lower(%s), 'source_spelling', 'pitchapi') ON CONFLICT DO NOTHING",
                (pid, pn, pn),
            )
        for on in opta_names:
            self.db.execute(
                "INSERT INTO core.entity_names(entity_type, entity_id, name, normalized, kind, source) VALUES ('player', %s, %s, lower(%s), 'source_spelling', 'opta') ON CONFLICT DO NOTHING",
                (pid, on, on),
            )
        return pid

    def _mk_match(
        self,
        ed_id: int,
        sid: int,
        mday: date,
        htid: int,
        atid: int,
        *,
        status: str = "finished",
        hs: int | None = 2,
        as_: int | None = 1,
        hs_ht: int | None = None,
        as_ht: int | None = None,
        round_id: int | None = None,
        kickoff_at: datetime | None = None,
        pitch_key: str | None = None,
        opta_key: str | None = None,
        source: str = "pitchapi",
    ) -> int:
        mid = self.db.execute(
            """INSERT INTO core.matches(
                 competition_season_id, season_id, match_date, kickoff_at, status,
                 home_team_id, away_team_id, home_score, away_score, home_score_ht, away_score_ht,
                 round_id, source
               ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
            (ed_id, sid, mday, kickoff_at, status, htid, atid, hs, as_, hs_ht, as_ht, round_id, source),
        ).fetchone()[0]
        if pitch_key:
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match', 'pitchapi', %s, %s, true)",
                (pitch_key, mid),
            )
        if opta_key:
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match', 'opta', %s, %s, true)",
                (opta_key, mid),
            )
        return mid

    def _mk_power_run(self, sid: int = 2025, version: str = "p2c_test") -> int:
        return self.db.execute(
            """INSERT INTO agg.power_runs(
                 kind, season_id, method_version, elo_initial, elo_k, elo_home_advantage,
                 regularisation_minutes, eligibility_minutes, total_weight, rate_weight, min_reference_matches, status
               ) VALUES ('players', %s, %s, 1500, 20, 60, 450, 900, 0.5, 0.5, 10, 'published') RETURNING id""",
            (sid, version),
        ).fetchone()[0]

    # ------------------------------------------------------------------
    # 1. PN-69 (Players): Survivor published first_z wins on confirmed
    #    same-player merges (Pass 1, Pass 3, Pass 4, Pass 6) while
    #    STRICTLY retaining CONFLICTING_FIRST_Z_GRADE on Pass 1
    #    migrated_pm cross-identity splits (c_pid -> h_pid)!
    # ------------------------------------------------------------------
    def test_pn69_player_same_entity_first_z_survivor_wins_and_split_retained(self):
        from vega.panna import ownership

        self._reset_data()
        seed = self._seed_pitchapi_world()
        pq_lu = self._empty_lu()

        with self.db.transaction():
            t_h = self._mk_team("P2C Grade Home", "ENG", "ot_p2c_gh", pitch_key="t_p2c_gh")
            t_o = self._mk_team("P2C Grade Opp", "ENG", "ot_p2c_go", pitch_key="t_p2c_go")
            t_kh = self._mk_team("P2C Hijacker Club", "ESP", "ot_p2c_kh")
            run_id = self._mk_power_run(2025, "p2c_pn69_pl")

            # --- Pair 1 (Pass 1 PO_vs_O): Mohamed Salah / Salah Mohsen + adopted existing hijacker with split conflict! ---
            p1_c = self._mk_player(
                "Mohamed Salah", date(1992, 6, 15), "EGY",
                pitch_key="p_p2c_p1c", opta_key="op_p2c_p1_kh",
                tm_key="148455", tm_name="Mohamed Salah", tm_dob=date(1992, 6, 15),
                pa_names=("Mohamed Salah",),
            )
            p1_d = self._mk_player("M. Salah", date(1992, 6, 15), "EGY", opta_key="op_p2c_p1_kv")
            # Pre-existing Opta-key-less PitchAPI row for hijacker Salah Mohsen -> adopted as h_pid!
            p1_adopt = self._mk_player(
                "Salah Mohsen", date(1998, 9, 1), "EGY",
                pitch_key="p_p2c_p1adopt", tm_key="571111", tm_name="Salah Mohsen", tm_dob=date(1998, 9, 1),
                pa_names=("Salah Mohsen",),
            )
            p1_mids = []
            for k in range(3):
                m = self._mk_match(seed["ed_epl"], 2025, date(2025, 9, 1 + k), t_h, t_o, pitch_key=f"m_p1s_{k}", opta_key=f"om_p1s_{k}")
                p1_mids.append(m)
                self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m, t_h, m, t_o))
                for pid in (p1_c, p1_d):
                    self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,11)", (m, t_h, pid))
                    self.db.execute("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_h, pid))
                self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_h, p1_d))
                _emit_lineup_match(pq_lu, f"om_p1s_{k}", "ot_p2c_gh", "ot_p2c_go", [("op_p2c_p1_kv", "Mohamed Salah", 11, True, 90)])
            # Shared match conflicting first_z on p1_c (1.35) vs p1_d (0.75) -> survivor p1_c=1.35 MUST win!
            self.db.execute(
                "INSERT INTO agg.player_match_grades(season_id, match_id, player_id, award_season, team_id, role, minutes, z, first_z, run_id, graded_at, changed_at) VALUES (2025,%s,%s,2025,%s,'winger',90,1.35,1.35,%s,'2025-11-15','2025-11-15'),(2025,%s,%s,2025,%s,'winger',90,0.75,0.75,%s,'2025-11-01','2025-11-01')",
                (p1_mids[0], p1_c, t_h, run_id, p1_mids[0], p1_d, t_h, run_id),
            )
            # Loser-only match grade on p1_d (0.92) where p1_c lacks a grade -> MUST migrate to p1_c!
            self.db.execute(
                "INSERT INTO agg.player_match_grades(season_id, match_id, player_id, award_season, team_id, role, minutes, z, first_z, run_id, graded_at, changed_at) VALUES (2025,%s,%s,2025,%s,'winger',90,0.92,0.92,%s,'2025-11-02','2025-11-02')",
                (p1_mids[1], p1_d, t_h, run_id),
            )
            # kh_only Opta match migrated c_pid -> p1_adopt (cross-identity split!) where BOTH p1_c AND p1_adopt already have differing first_z!
            m_kh_split = self._mk_match(seed["ed_epl"], 2025, date(2025, 9, 20), t_kh, t_o, opta_key="om_p1_kh_split", source="opta")
            self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m_kh_split, t_kh, m_kh_split, t_o))
            self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,9),(2025,%s,%s,%s,true,9)", (m_kh_split, t_kh, p1_c, m_kh_split, t_kh, p1_adopt))
            self.db.execute("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90),(2025,%s,%s,%s,90)", (m_kh_split, t_kh, p1_c, m_kh_split, t_kh, p1_adopt))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m_kh_split, t_kh, p1_c))
            _emit_lineup_match(pq_lu, "om_p1_kh_split", "ot_p2c_kh", "ot_p2c_go", [("op_p2c_p1_kh", "Salah Mohsen", 9, True, 90)])
            self.db.execute(
                "INSERT INTO agg.player_match_grades(season_id, match_id, player_id, award_season, team_id, role, minutes, z, first_z, run_id, graded_at, changed_at) VALUES (2025,%s,%s,2025,%s,'centre_forward',90,0.40,0.40,%s,'2025-11-03','2025-11-03'),(2025,%s,%s,2025,%s,'centre_forward',90,1.90,1.90,%s,'2025-11-04','2025-11-04')",
                (m_kh_split, p1_c, t_kh, run_id, m_kh_split, p1_adopt, t_kh, run_id),
            )

            # --- Pair 2 (Pass 3 dual PitchAPI: Guðmundsson pattern) ---
            p3_only = self._mk_player("Albert Guðmundsson", date(1997, 6, 15), "ISL", pitch_key="p_p2c_p3p", pa_names=("Albert Guðmundsson",))
            p3_po = self._mk_player(
                "A. Guðmundsson", date(1997, 6, 15), "ISL",
                pitch_key="p_p2c_p3po", opta_key="op_p2c_p3_gud",
                tm_key="305947", tm_name="Albert Guðmundsson", tm_dob=date(1997, 6, 15),
                pa_names=("Albert Guðmundsson",),
            )
            p3_mids = []
            for k in range(3):
                m = self._mk_match(seed["ed_epl"], 2025, date(2025, 10, 1 + k), t_h, t_o, pitch_key=f"m_p3s_{k}", opta_key=f"om_p3s_{k}")
                p3_mids.append(m)
                self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m, t_h, m, t_o))
                for pid in (p3_only, p3_po):
                    self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,10)", (m, t_h, pid))
                    self.db.execute("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_h, pid))
                self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_h, p3_po))
                _emit_lineup_match(pq_lu, f"om_p3s_{k}", "ot_p2c_gh", "ot_p2c_go", [("op_p2c_p3_gud", "A. Guðmundsson", 10, True, 90)])
            # p3_po has TM -> p3_po survives over p3_only! Both hold conflicting first_z on p3_mids[0]; loser-only on p3_mids[1]
            self.db.execute(
                "INSERT INTO agg.player_match_grades(season_id, match_id, player_id, award_season, team_id, role, minutes, z, first_z, run_id, graded_at, changed_at) VALUES (2025,%s,%s,2025,%s,'winger',90,0.55,0.55,%s,'2025-11-01','2025-11-01'),(2025,%s,%s,2025,%s,'winger',90,-0.50,-0.50,%s,'2025-11-15','2025-11-15')",
                (p3_mids[0], p3_only, t_h, run_id, p3_mids[0], p3_po, t_h, run_id),
            )
            self.db.execute(
                "INSERT INTO agg.player_match_grades(season_id, match_id, player_id, award_season, team_id, role, minutes, z, first_z, run_id, graded_at, changed_at) VALUES (2025,%s,%s,2025,%s,'winger',90,1.11,1.11,%s,'2025-11-05','2025-11-05')",
                (p3_mids[1], p3_only, t_h, run_id),
            )

            # --- Pair 3 (Pass 4 dual Opta alias: O_vs_PO) ---
            p4_o = self._mk_player("Ali Youssef", date(2001, 7, 9), "LBY", opta_key="op_p2c_p4_o")
            p4_po = self._mk_player(
                "Ali Youssef", date(2001, 7, 9), "LBY",
                pitch_key="p_p2c_p4po", opta_key="op_p2c_p4_po",
                tm_key="777401", tm_name="Ali Youssef", tm_dob=date(2001, 7, 9),
                pa_names=("Ali Youssef",),
            )
            p4_mids = []
            for k in range(3):
                m = self._mk_match(seed["ed_epl"], 2025, date(2025, 11, 1 + k), t_h, t_o, pitch_key=f"m_p4s_{k}", opta_key=f"om_p4s_{k}")
                p4_mids.append(m)
                self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m, t_h, m, t_o))
                for pid in (p4_o, p4_po):
                    self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,4)", (m, t_h, pid))
                    self.db.execute("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_h, pid))
                _emit_lineup_match(pq_lu, f"om_p4s_{k}", "ot_p2c_gh", "ot_p2c_go", [("op_p2c_p4_o" if k < 2 else "op_p2c_p4_po", "Ali Youssef", 4, True, 90)])
            self.db.execute(
                "INSERT INTO agg.player_match_grades(season_id, match_id, player_id, award_season, team_id, role, minutes, z, first_z, run_id, graded_at, changed_at) VALUES (2025,%s,%s,2025,%s,'centre_back',90,0.20,0.20,%s,'2025-11-01','2025-11-01'),(2025,%s,%s,2025,%s,'centre_back',90,0.88,0.88,%s,'2025-11-15','2025-11-15')",
                (p4_mids[0], p4_o, t_h, run_id, p4_mids[0], p4_po, t_h, run_id),
            )

        with tempfile.TemporaryDirectory() as td, psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            p_pl = _write_parquet(
                Path(td), "opta_players.parquet",
                {
                    "player_id": ["op_p2c_p1_kh", "op_p2c_p1_kv", "op_p2c_p3_gud", "op_p2c_p4_o", "op_p2c_p4_po"],
                    "player_name": ["Salah Mohsen", "Mohamed Salah", "A. Guðmundsson", "Ali Youssef", "Ali Youssef"],
                    "first_name": ["Salah", "Mohamed", "Albert", "Ali", "Ali"],
                    "last_name": ["Mohsen", "Salah", "Guðmundsson", "Youssef", "Youssef"],
                    "dob": ["1998-09-01", "1992-06-15", "1997-06-15", "2001-07-09", "2001-07-09"],
                    "nationality": ["Egypt", "Egypt", "Iceland", "Libya", "Libya"],
                },
            )
            p_lu = _write_parquet(Path(td), "opta_lineups.parquet", pq_lu)
            self.db.execute("SET ROLE vega_collect")
            try:
                res = ownership.repair_player_ownership(
                    self.db, calc_conn=calc_conn, opta_players_path=p_pl, opta_lineups_path=p_lu, scratch_dir=Path(td),
                )
            finally:
                self.db.execute("RESET ROLE")

            # ALL 3 confirmed duplicate-player pairs MUST unblock and merge!
            self.assertEqual(res["hijacks_repaired"], 1, res)
            self.assertEqual(res["dual_pitchapi_merged"], 1, res)
            self.assertEqual(res["dual_opta_aliases_merged"], 1, res)

            # Pass 1: survivor p1_c first_z=1.35 wins on p1_mids[0], p1_d duplicate deleted, p1_mids[1] migrated!
            self.assertEqual(
                self.db.execute("SELECT player_id, round(first_z::numeric, 2)::float8 FROM agg.player_match_grades WHERE match_id=%s ORDER BY player_id", (p1_mids[0],)).fetchall(),
                [(p1_c, 1.35)],
            )
            self.assertEqual(
                self.db.execute("SELECT player_id, round(first_z::numeric, 2)::float8 FROM agg.player_match_grades WHERE match_id=%s ORDER BY player_id", (p1_mids[1],)).fetchall(),
                [(p1_c, 0.92)],
            )

            # Pass 3: survivor p3_po first_z=-0.50 wins on p3_mids[0], p3_only duplicate deleted, p3_mids[1] migrated!
            self.assertEqual(
                self.db.execute("SELECT player_id, round(first_z::numeric, 2)::float8 FROM agg.player_match_grades WHERE match_id=%s ORDER BY player_id", (p3_mids[0],)).fetchall(),
                [(p3_po, -0.50)],
            )
            self.assertEqual(
                self.db.execute("SELECT player_id, round(first_z::numeric, 2)::float8 FROM agg.player_match_grades WHERE match_id=%s ORDER BY player_id", (p3_mids[1],)).fetchall(),
                [(p3_po, 1.11)],
            )

            # Pass 4: survivor p4_po first_z=0.88 wins on p4_mids[0], p4_o duplicate deleted!
            self.assertEqual(
                self.db.execute("SELECT player_id, round(first_z::numeric, 2)::float8 FROM agg.player_match_grades WHERE match_id=%s ORDER BY player_id", (p4_mids[0],)).fetchall(),
                [(p4_po, 0.88)],
            )

            # CRITICAL: Pass 1 migrated_pm cross-identity split (p1_c -> p1_adopt on m_kh_split) MUST STILL
            # protect BOTH differing first_z rows and record CONFLICTING_FIRST_Z_GRADE review!
            split_grades = self.db.execute(
                "SELECT player_id, round(first_z::numeric, 2)::float8 FROM agg.player_match_grades WHERE match_id=%s ORDER BY player_id",
                (m_kh_split,),
            ).fetchall()
            self.assertEqual(split_grades, sorted([(p1_c, 0.40), (p1_adopt, 1.90)]), f"Cross-identity split must preserve both grades: {split_grades}")
            self.assertEqual(
                self.db.execute(
                    "SELECT count(*) FROM ops.identity_review WHERE reason='CONFLICTING_FIRST_Z_GRADE' AND provider_key LIKE 'grade_first_z_split_conflict:%'"
                ).fetchone()[0],
                1,
                "Cross-identity split must record CONFLICTING_FIRST_Z_GRADE review",
            )
            self.assertEqual(
                self.db.execute(
                    "SELECT count(*) FROM ops.identity_review WHERE reason='CONFLICTING_FIRST_Z_GRADE' AND provider_key LIKE 'grade_first_z_conflict:%'"
                ).fetchone()[0],
                0,
                "Same-player confirmed merges must NOT emit CONFLICTING_FIRST_Z_GRADE reviews",
            )

    # ------------------------------------------------------------------
    # 2. PN-69 (Matches): AET & Liga Pro first_z canonical wins (ONLY when
    #    forecasts=0 and round_teams=0) + Liga Pro 11-table coalescing +
    #    strict preservation of non-coalescible tables & other rules!
    # ------------------------------------------------------------------
    def test_pn69_match_first_z_and_liga_pro_11_table_coalescing_and_guards(self):
        from vega.panna.reconcile import repair_duplicate_entities

        self._reset_data()
        seed = self._seed_pitchapi_world()
        run_id = self._mk_power_run(2025, "p2c_pn69_m")

        with self.db.transaction():
            # --- Sub-case A: knockout_aet_same_day with conflicting first_z + 0 forecasts + 0 round_teams ---
            c_wc = self.db.execute(
                "INSERT INTO core.competitions(name, kind, tier) VALUES ('World Cup', 'international', 1) RETURNING id"
            ).fetchone()[0]
            ed_wc = self.db.execute(
                "INSERT INTO core.competition_seasons(competition_id, season_id) VALUES (%s, 2025) RETURNING id",
                (c_wc,),
            ).fetchone()[0]
            r_qf = self.db.execute(
                "INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'Quarter-Finals', 'knockout') RETURNING id",
                (ed_wc,),
            ).fetchone()[0]
            t_arg = self._mk_team("Argentina", "ARG", "ot_p2c_arg", pitch_key="t_p2c_arg", is_national=True)
            t_fra = self._mk_team("France", "FRA", "ot_p2c_fra", pitch_key="t_p2c_fra", is_national=True)
            aet_c = self._mk_match(ed_wc, 2025, date(2025, 12, 18), t_arg, t_fra, hs=3, as_=3, hs_ht=2, as_ht=0, round_id=r_qf, pitch_key="m_aet_c", source="pitchapi")
            aet_d = self._mk_match(ed_wc, 2025, date(2025, 12, 18), t_arg, t_fra, hs=2, as_=2, hs_ht=2, as_ht=0, round_id=r_qf, opta_key="om_aet_d", source="opta")
            self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, formation) VALUES (2025,%s,%s,'home','4-3-3'),(2025,%s,%s,'away','4-2-3-1'),(2025,%s,%s,'home','4-4-2'),(2025,%s,%s,'away','4-2-3-1')", (aet_c, t_arg, aet_c, t_fra, aet_d, t_arg, aet_d, t_fra))
            aet_pids = []
            for side_idx, tid in enumerate((t_arg, t_fra)):
                for i in range(1, 7):
                    pid = self._mk_player(f"AET Player {side_idx}_{i}", date(1995, 1, i), "ARG" if side_idx == 0 else "FRA")
                    aet_pids.append((tid, pid))
                    for mid in (aet_c, aet_d):
                        self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,%s)", (mid, tid, pid, i))
                        self.db.execute("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played, xg) VALUES (2025,%s,%s,%s,120,%s)", (mid, tid, pid, 0.50 if mid == aet_c else 0.72))
            p_aet_shared = aet_pids[0][1]
            p_aet_d_only = aet_pids[1][1]
            self.db.execute(
                "INSERT INTO agg.player_match_grades(season_id, match_id, player_id, award_season, team_id, role, minutes, z, first_z, run_id) VALUES (2025,%s,%s,2025,%s,'winger',120,1.25,1.25,%s),(2025,%s,%s,2025,%s,'winger',90,2.70,2.70,%s),(2025,%s,%s,2025,%s,'winger',90,0.66,0.66,%s)",
                (aet_c, p_aet_shared, t_arg, run_id, aet_d, p_aet_shared, t_arg, run_id, aet_d, p_aet_d_only, t_arg, run_id),
            )

            # --- Sub-case B: Liga Pro pitch_same_day_result with conflicting first_z + ALL 11 coalescible tables ---
            c_lp = self.db.execute(
                "INSERT INTO core.competitions(name, country_code, kind, tier) VALUES ('Liga Profesional', 'ARG', 'league', 1) RETURNING id"
            ).fetchone()[0]
            ed_lp = self.db.execute(
                "INSERT INTO core.competition_seasons(competition_id, season_id) VALUES (%s, 2025) RETURNING id",
                (c_lp,),
            ).fetchone()[0]
            r_lp1 = self.db.execute("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'Clausura - Round 9', 'regular') RETURNING id", (ed_lp,)).fetchone()[0]
            r_lp2 = self.db.execute("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, '9', 'regular') RETURNING id", (ed_lp,)).fetchone()[0]
            t_boc = self._mk_team("Boca Juniors", "ARG", "ot_p2c_boc", pitch_key="t_p2c_boc")
            t_riv = self._mk_team("River Plate", "ARG", "ot_p2c_riv", pitch_key="t_p2c_riv")
            ko_lp = datetime(2025, 10, 10, 20, 0, tzinfo=timezone.utc)
            lp_c = self._mk_match(ed_lp, 2025, date(2025, 10, 10), t_boc, t_riv, hs=2, as_=1, round_id=r_lp1, kickoff_at=ko_lp, pitch_key="m_lp_c", opta_key="om_lp_c", source="pitchapi")
            lp_d = self._mk_match(ed_lp, 2025, date(2025, 10, 10), t_boc, t_riv, hs=2, as_=1, round_id=r_lp2, kickoff_at=ko_lp, pitch_key="m_lp_d", source="pitchapi")
            # Table 1: lineups (formation diff)
            self.db.execute(
                "INSERT INTO core.lineups(season_id, match_id, team_id, side, formation) VALUES (2025,%s,%s,'home','4-4-2'),(2025,%s,%s,'away','4-3-3'),(2025,%s,%s,'home','4-2-3-1'),(2025,%s,%s,'away','4-3-3')",
                (lp_c, t_boc, lp_c, t_riv, lp_d, t_boc, lp_d, t_riv),
            )
            lp_players = []
            for side_idx, tid in enumerate((t_boc, t_riv)):
                for i in range(1, 12):
                    pid = self._mk_player(f"LP Starter {side_idx}_{i}", date(1996, 2, i), "ARG")
                    lp_players.append((tid, pid))
                    # Table 2: lineup_players (position_id / pitch_x diff, plus NULL pitch_y on c filled from d!)
                    self.db.execute(
                        "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number, position_id, pitch_x, pitch_y) VALUES (2025,%s,%s,%s,true,%s,32,0.40,NULL),(2025,%s,%s,%s,true,%s,35,0.45,0.62)",
                        (lp_c, tid, pid, i, lp_d, tid, pid, i),
                    )
            p_lp0 = lp_players[0][1]
            p_lp_disjoint = self._mk_player("LP Disjoint Sub", date(1999, 5, 5), "ARG")
            self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,false,22)", (lp_d, t_boc, p_lp_disjoint))
            # Table 3: team_match_stats
            self.db.execute("INSERT INTO core.team_match_stats(season_id, match_id, team_id, period, passes, yellow_cards) VALUES (2025,%s,%s,'all',410,2),(2025,%s,%s,'all',412,3)", (lp_c, t_boc, lp_d, t_boc))
            # Table 4: team_match_advanced
            self.db.execute("INSERT INTO core.team_match_advanced(season_id, match_id, team_id, actions, passes) VALUES (2025,%s,%s,600,410),(2025,%s,%s,605,412)", (lp_c, t_boc, lp_d, t_boc))
            # Table 5: player_match_stats (c keeps 45 touches, coalesces NULL xa from d=0.33)
            self.db.execute("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played, touches, xa) VALUES (2025,%s,%s,%s,90,45,NULL),(2025,%s,%s,%s,90,47,0.33)", (lp_c, t_boc, p_lp0, lp_d, t_boc, p_lp0))
            # Table 6: player_match_advanced
            self.db.execute("INSERT INTO core.player_match_advanced(season_id, match_id, team_id, player_id, actions, passes) VALUES (2025,%s,%s,%s,55,30),(2025,%s,%s,%s,58,31)", (lp_c, t_boc, p_lp0, lp_d, t_boc, p_lp0))
            # Table 7: player_match_half_stats
            self.db.execute("INSERT INTO core.player_match_half_stats(season_id, match_id, team_id, player_id, period, touches) VALUES (2025,%s,%s,%s,'first_half',22),(2025,%s,%s,%s,'first_half',24)", (lp_c, t_boc, p_lp0, lp_d, t_boc, p_lp0))
            # Table 8: player_heatmaps
            self.db.execute("INSERT INTO core.player_heatmaps(season_id, match_id, team_id, player_id, actions, cells) VALUES (2025,%s,%s,%s,20,array_fill(1::smallint, ARRAY[192])),(2025,%s,%s,%s,22,array_fill(2::smallint, ARRAY[192]))", (lp_c, t_boc, p_lp0, lp_d, t_boc, p_lp0))
            # Table 9: team_heatmaps
            self.db.execute("INSERT INTO core.team_heatmaps(season_id, match_id, team_id, actions, cells) VALUES (2025,%s,%s,200,array_fill(1::smallint, ARRAY[192])),(2025,%s,%s,205,array_fill(2::smallint, ARRAY[192]))", (lp_c, t_boc, lp_d, t_boc))
            # Table 10: pass_network_nodes
            self.db.execute("INSERT INTO core.pass_network_nodes(season_id, match_id, team_id, player_id, avg_x, avg_y) VALUES (2025,%s,%s,%s,50.0,40.0),(2025,%s,%s,%s,51.2,40.5)", (lp_c, t_boc, p_lp0, lp_d, t_boc, p_lp0))
            # Table 11: match_h2h
            self.db.execute("INSERT INTO core.match_h2h(season_id, match_id, home_wins, draws, away_wins, total_matches) VALUES (2025,%s,10,5,8,23),(2025,%s,11,5,8,24)", (lp_c, lp_d))
            # Conflicting first_z on lp_c (0.40) vs lp_d (1.15)
            self.db.execute(
                "INSERT INTO agg.player_match_grades(season_id, match_id, player_id, award_season, team_id, role, minutes, z, first_z, run_id) VALUES (2025,%s,%s,2025,%s,'midfielder',90,0.40,0.40,%s),(2025,%s,%s,2025,%s,'midfielder',90,1.15,1.15,%s)",
                (lp_c, p_lp0, t_boc, run_id, lp_d, p_lp0, t_boc, run_id),
            )

            # --- Sub-case C: Negative guards (MUST STILL DEFER!) ---
            # C1: Liga Pro pitch_same_day_result WITH non-coalescible match_momentum conflict -> MUST defer!
            ko_c1 = datetime(2025, 10, 17, 20, 0, tzinfo=timezone.utc)
            c1_k = self._mk_match(ed_lp, 2025, date(2025, 10, 17), t_riv, t_boc, hs=1, as_=0, round_id=r_lp1, kickoff_at=ko_c1, pitch_key="m_lpc1_k", source="pitchapi")
            c1_d = self._mk_match(ed_lp, 2025, date(2025, 10, 17), t_riv, t_boc, hs=1, as_=0, round_id=r_lp2, kickoff_at=ko_c1, pitch_key="m_lpc1_d", source="pitchapi")
            for tid, pid in lp_players:
                for mid in (c1_k, c1_d):
                    self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,1)", (mid, tid, pid))
            self.db.execute("INSERT INTO core.match_momentum(season_id, match_id, minute, value) VALUES (2025,%s,15,12.0),(2025,%s,15,-8.0)", (c1_k, c1_d))

            # C2: Liga Pro pitch_same_day_result WITH forecast on c_mid + conflicting first_z -> MUST defer!
            t_rac = self._mk_team("Racing Club", "ARG", "ot_p2c_rac", pitch_key="t_p2c_rac")
            t_ind = self._mk_team("Independiente", "ARG", "ot_p2c_ind", pitch_key="t_p2c_ind")
            ko_c2 = datetime(2025, 10, 24, 20, 0, tzinfo=timezone.utc)
            c2_k = self._mk_match(ed_lp, 2025, date(2025, 10, 24), t_rac, t_ind, hs=0, as_=0, round_id=r_lp1, kickoff_at=ko_c2, pitch_key="m_lpc2_k", source="pitchapi")
            c2_d = self._mk_match(ed_lp, 2025, date(2025, 10, 24), t_rac, t_ind, hs=0, as_=0, round_id=r_lp2, kickoff_at=ko_c2, pitch_key="m_lpc2_d", source="pitchapi")
            for side_idx, tid in enumerate((t_rac, t_ind)):
                for i in range(1, 12):
                    pid = lp_players[side_idx * 11 + (i - 1)][1]
                    for mid in (c2_k, c2_d):
                        self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,%s)", (mid, tid, pid, i))
            self.db.execute(
                """INSERT INTO agg.match_forecast_log(
                     match_id, season_id, home_win, draw, away_win, home_goals, away_goals, rho,
                     home_elo, away_elo, home_form, away_form, model_version, kickoff_at, first_computed_at, computed_at
                   ) VALUES (%s, 2025, 0.4, 0.3, 0.3, 1.2, 1.0, -0.05, 1500, 1500, 0.0, 0.0, 'v1', %s, %s, %s)""",
                (c2_k, ko_c2, datetime(2025, 10, 24, 18, 0, tzinfo=timezone.utc), datetime(2025, 10, 24, 18, 0, tzinfo=timezone.utc)),
            )
            self.db.execute(
                "INSERT INTO agg.player_match_grades(season_id, match_id, player_id, award_season, team_id, role, minutes, z, first_z, run_id) VALUES (2025,%s,%s,2025,%s,'midfielder',90,0.40,0.40,%s),(2025,%s,%s,2025,%s,'midfielder',90,1.15,1.15,%s)",
                (c2_k, p_lp0, t_rac, run_id, c2_d, p_lp0, t_rac, run_id),
            )

            # C3: Non-whitelisted rule (pitch_same_day, round_id IS NULL) WITH conflicting first_z -> MUST defer!
            c3_k = self._mk_match(seed["ed_epl"], 2025, date(2025, 10, 25), t_boc, t_riv, hs=1, as_=1, pitch_key="m_c3_k", source="pitchapi")
            c3_d = self._mk_match(seed["ed_epl"], 2025, date(2025, 10, 25), t_boc, t_riv, hs=1, as_=1, pitch_key="m_c3_d", source="pitchapi")
            self.db.execute(
                "INSERT INTO agg.player_match_grades(season_id, match_id, player_id, award_season, team_id, role, minutes, z, first_z, run_id) VALUES (2025,%s,%s,2025,%s,'midfielder',90,0.40,0.40,%s),(2025,%s,%s,2025,%s,'midfielder',90,1.15,1.15,%s)",
                (c3_k, p_lp0, t_boc, run_id, c3_d, p_lp0, t_boc, run_id),
            )

        with psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            self.db.execute("SET ROLE vega_collect")
            try:
                res = repair_duplicate_entities(self.db, calc_conn=calc_conn, dry_run=False)
            finally:
                self.db.execute("RESET ROLE")

            # AET merged, canonical first_z=1.25 wins, d_only player grade migrated!
            self.assertEqual(res["matches_merged"], 1, res)
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id=%s", (aet_d,)).fetchone()[0], 0)
            self.assertEqual(
                self.db.execute("SELECT match_id, round(first_z::numeric, 2)::float8 FROM agg.player_match_grades WHERE player_id=%s AND match_id=ANY(%s)", (p_aet_shared, [aet_c, aet_d])).fetchall(),
                [(aet_c, 1.25)],
            )
            self.assertEqual(
                self.db.execute("SELECT match_id, round(first_z::numeric, 2)::float8 FROM agg.player_match_grades WHERE player_id=%s", (p_aet_d_only,)).fetchall(),
                [(aet_c, 0.66)],
            )

            # Liga Pro merged, c_mid facts kept, NULLs coalesced, disjoint row preserved, c_mid first_z=0.40 wins!
            self.assertEqual(res["pitch_dup_matches_merged"], 1, res)
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id=%s", (lp_d,)).fetchone()[0], 0)
            self.assertEqual(self.db.execute("SELECT formation FROM core.lineups WHERE match_id=%s AND team_id=%s", (lp_c, t_boc)).fetchone()[0], "4-4-2")
            lp_row = self.db.execute("SELECT position_id, round(pitch_x::numeric, 2)::float8, round(pitch_y::numeric, 2)::float8 FROM core.lineup_players WHERE match_id=%s AND player_id=%s", (lp_c, p_lp0)).fetchone()
            self.assertEqual(lp_row, (32, 0.40, 0.62), f"c_mid non-NULL kept and NULL pitch_y coalesced: {lp_row}")
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.lineup_players WHERE match_id=%s AND player_id=%s", (lp_c, p_lp_disjoint)).fetchone()[0], 1)
            pms_row = self.db.execute("SELECT touches, round(xa::numeric, 2)::float8 FROM core.player_match_stats WHERE match_id=%s AND player_id=%s", (lp_c, p_lp0)).fetchone()
            self.assertEqual(pms_row, (45, 0.33))
            self.assertEqual(self.db.execute("SELECT total_matches FROM core.match_h2h WHERE match_id=%s", (lp_c,)).fetchone()[0], 23)
            self.assertEqual(
                self.db.execute("SELECT match_id, round(first_z::numeric, 2)::float8 FROM agg.player_match_grades WHERE player_id=%s AND match_id=ANY(%s)", (p_lp0, [lp_c, lp_d])).fetchall(),
                [(lp_c, 0.40)],
            )

            # Negative guards: C1 (match_momentum), C2 (forecast on c_mid + first_z), C3 (pitch_same_day + first_z) ALL deferred!
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id=ANY(%s)", ([c1_k, c1_d],)).fetchone()[0], 2)
            self.assertGreaterEqual(self.db.execute("SELECT count(*) FROM ops.identity_review WHERE reason='CONFLICTING_MATCH_MOMENTUM_PAYLOAD'").fetchone()[0], 1)
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id=ANY(%s)", ([c2_k, c2_d],)).fetchone()[0], 2)
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id=ANY(%s)", ([c3_k, c3_d],)).fetchone()[0], 2)
            self.assertGreaterEqual(self.db.execute("SELECT count(*) FROM ops.identity_review WHERE reason='CONFLICTING_PUBLISHED_FIRST_GRADE'").fetchone()[0], 2)

    # ------------------------------------------------------------------
    # 3. PN-70 Cases 1 & 2: Zero shared facts + Opposing teams (incl.
    #    shots.keeper_id on opposing side) separated cleanly in SQL;
    #    NULL team_id fails closed!
    # ------------------------------------------------------------------
    def test_pn70_joint_match_case1_zero_facts_and_case2_opposing_teams(self):
        from vega.panna import ownership

        self._reset_data()
        seed = self._seed_pitchapi_world()
        pq_lu = self._empty_lu()

        with self.db.transaction():
            t_club = self._mk_team("Al Wasl", "UAE", "ot_p2c_wasl", pitch_key="t_p2c_wasl")
            t_opp = self._mk_team("Al Ain", "UAE", "ot_p2c_ain", pitch_key="t_p2c_ain")

            # Pair A: Case 1 (0 event/shot/action rows on c_pid) + Case 2 (opposing teams with events, shots, keeper_id, match_actions)
            p_c = self._mk_player(
                "Ali Saleh", date(2000, 1, 22), "UAE",
                pitch_key="p_p2c_as_c", opta_key="op_p2c_as_kh",
                tm_key="818001", tm_name="Ali Saleh", tm_dob=date(2000, 1, 22),
                pa_names=("Ali Saleh",),
            )
            p_d = self._mk_player("Ali Saleh", date(2000, 1, 22), "UAE", opta_key="op_p2c_as_kv")
            p_teammate_h = self._mk_player("Teammate H", date(1998, 3, 3), "UAE", opta_key="op_p2c_tmh")
            p_teammate_v = self._mk_player("Teammate V", date(1998, 4, 4), "UAE", opta_key="op_p2c_tmv")

            # 3 attested PitchAPI shared-shirt matches for Pass 1 hijack qualification
            for k in range(3):
                m = self._mk_match(seed["ed_epl"], 2025, date(2025, 8, 1 + k), t_club, t_opp, pitch_key=f"m_as_{k}", opta_key=f"om_as_{k}")
                self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m, t_club, m, t_opp))
                for pid in (p_c, p_d):
                    self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,7)", (m, t_club, pid))
                    self.db.execute("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_club, pid))
                self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_club, p_d))
                _emit_lineup_match(pq_lu, f"om_as_{k}", "ot_p2c_wasl", "ot_p2c_ain", [("op_p2c_as_kv", "Ali Saleh", 7, True, 90)])

            # Joint match 1 (Case 1 — same team, 0 events/shots/actions on p_c, d_pid has 1 event)
            m_c1 = self._mk_match(seed["ed_epl"], 2025, date(2025, 9, 10), t_club, t_opp, opta_key="om_as_c1", source="opta")
            self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m_c1, t_club, m_c1, t_opp))
            self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,false,3),(2025,%s,%s,%s,true,7)", (m_c1, t_club, p_c, m_c1, t_club, p_d))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,20),(2025,%s,%s,%s,90)", (m_c1, t_club, p_c, m_c1, t_club, p_d))
            self.db.execute("INSERT INTO core.match_events(season_id, match_id, team_id, seq, event_type, minute, player_id) VALUES (2025,%s,%s,1,'goal',33,%s)", (m_c1, t_club, p_d))
            _emit_lineup_match(pq_lu, "om_as_c1", "ot_p2c_wasl", "ot_p2c_ain", [("op_p2c_as_kh", "Ali Saleh H", 3, False, 20), ("op_p2c_as_kv", "Ali Saleh", 7, True, 90)])

            # Joint match 2 (Case 2 — opposing teams: k_h on t_opp #3, k_v on t_club #7)
            m_c2 = self._mk_match(seed["ed_epl"], 2025, date(2025, 9, 15), t_club, t_opp, opta_key="om_as_c2", source="opta")
            self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m_c2, t_club, m_c2, t_opp))
            self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,3),(2025,%s,%s,%s,true,7)", (m_c2, t_opp, p_c, m_c2, t_club, p_d))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90),(2025,%s,%s,%s,90)", (m_c2, t_opp, p_c, m_c2, t_club, p_d))
            # Mixed match_actions on p_c across t_opp (k_h) and t_club (k_v) + d_pid actions on t_club
            self.db.execute(
                "INSERT INTO core.match_actions(season_id, match_id, ordinal, event_id, team_id, player_id) VALUES (2025,%s,0,9001,%s,%s),(2025,%s,1,9002,%s,%s),(2025,%s,2,9003,%s,%s)",
                (m_c2, t_opp, p_c, m_c2, t_club, p_c, m_c2, t_club, p_d),
            )
            # match_events on p_c: goal on t_opp (k_h) + assist (related_player_id) on t_opp (k_h) + card on t_club (k_v)
            self.db.execute(
                "INSERT INTO core.match_events(season_id, match_id, team_id, seq, event_type, minute, player_id, related_player_id) VALUES (2025,%s,%s,1,'goal',12,%s,%s),(2025,%s,%s,2,'goal',44,%s,%s),(2025,%s,%s,3,'yellow_card',70,%s,NULL)",
                (m_c2, t_opp, p_c, p_teammate_h, m_c2, t_opp, p_teammate_h, p_c, m_c2, t_club, p_c),
            )
            # shots on p_c: shot by t_opp (player_id=p_c -> k_h), shot by t_club (player_id=p_c -> k_v),
            # AND shot by t_club saved by keeper_id=p_c (keeper is on opposing t_opp -> MUST move to h_pid!)
            self.db.execute(
                "INSERT INTO core.shots(season_id, match_id, team_id, shot_no, minute, player_id, keeper_id, outcome) VALUES (2025,%s,%s,1,12,%s,NULL,'goal'),(2025,%s,%s,2,55,%s,NULL,'miss'),(2025,%s,%s,3,68,%s,%s,'saved')",
                (m_c2, t_opp, p_c, m_c2, t_club, p_c, m_c2, t_club, p_teammate_v, p_c),
            )
            _emit_lineup_match_both(pq_lu, "om_as_c2", "ot_p2c_wasl", "ot_p2c_ain", [("op_p2c_as_kv", "Ali Saleh", 7, True, 90)], [("op_p2c_as_kh", "Ali Saleh H", 3, True, 90)])

            # Pair B (Negative guard): opposing teams but match_actions has team_id IS NULL (and no parquet) -> MUST defer!
            pb_c = self._mk_player(
                "Null Team Victim", date(2000, 5, 5), "UAE",
                pitch_key="p_p2c_nt_c", opta_key="op_p2c_nt_kh",
                tm_key="818002", tm_name="Null Team Victim", tm_dob=date(2000, 5, 5),
                pa_names=("Null Team Victim",),
            )
            pb_d = self._mk_player("N. Victim", date(2000, 5, 5), "UAE", opta_key="op_p2c_nt_kv")
            for k in range(3):
                m = self._mk_match(seed["ed_epl"], 2025, date(2025, 8, 10 + k), t_club, t_opp, pitch_key=f"m_nt_{k}", opta_key=f"om_nt_{k}")
                self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m, t_club, m, t_opp))
                for pid in (pb_c, pb_d):
                    self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,8)", (m, t_club, pid))
                    self.db.execute("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_club, pid))
                self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_club, pb_d))
                _emit_lineup_match(pq_lu, f"om_nt_{k}", "ot_p2c_wasl", "ot_p2c_ain", [("op_p2c_nt_kv", "Null Team Victim", 8, True, 90)])
            m_ntj = self._mk_match(seed["ed_epl"], 2025, date(2025, 9, 22), t_club, t_opp, opta_key="om_nt_j", source="opta")
            self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m_ntj, t_club, m_ntj, t_opp))
            self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,4),(2025,%s,%s,%s,true,8)", (m_ntj, t_opp, pb_c, m_ntj, t_club, pb_d))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90),(2025,%s,%s,%s,90)", (m_ntj, t_opp, pb_c, m_ntj, t_club, pb_d))
            self.db.execute("INSERT INTO core.match_actions(season_id, match_id, ordinal, event_id, team_id, player_id) VALUES (2025,%s,0,9901,NULL,%s)", (m_ntj, pb_c))
            _emit_lineup_match_both(pq_lu, "om_nt_j", "ot_p2c_wasl", "ot_p2c_ain", [("op_p2c_nt_kv", "Null Team Victim", 8, True, 90)], [("op_p2c_nt_kh", "Other Hijacker", 4, True, 90)])

        with tempfile.TemporaryDirectory() as td, psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            p_pl = _write_parquet(
                Path(td), "opta_players.parquet",
                {
                    "player_id": ["op_p2c_as_kh", "op_p2c_as_kv", "op_p2c_nt_kh", "op_p2c_nt_kv"],
                    "player_name": ["H. Hijacker", "Ali Saleh", "O. Hijacker", "Null Team Victim"],
                    "first_name": ["Hassan", "Ali", "Omar", "Null Team"],
                    "last_name": ["Hijacker", "Saleh", "Hijacker", "Victim"],
                    "dob": ["1995-01-01", "2000-01-22", "1994-01-01", "2000-05-05"],
                    "nationality": ["UAE", "UAE", "UAE", "UAE"],
                },
            )
            p_lu = _write_parquet(Path(td), "opta_lineups.parquet", pq_lu)
            self.db.execute("SET ROLE vega_collect")
            try:
                dry = ownership.repair_player_ownership(self.db, calc_conn=calc_conn, opta_players_path=p_pl, opta_lineups_path=p_lu, scratch_dir=Path(td), dry_run=True)
                self.assertEqual(dry["hijacks_found"], 2, dry)
                self.assertEqual(dry["hijacks_deferred_joint_facts"], 1, dry)

                res = ownership.repair_player_ownership(self.db, calc_conn=calc_conn, opta_players_path=p_pl, opta_lineups_path=p_lu, scratch_dir=Path(td), dry_run=False)
            finally:
                self.db.execute("RESET ROLE")

            # Pair A repaired cleanly; Pair B deferred (NULL team_id)!
            self.assertEqual(res["hijacks_repaired"], 1, res)
            self.assertEqual(res["hijacks_deferred_joint_facts"], 1, res)
            h_pid = self.db.execute("SELECT entity_id FROM core.provider_ids WHERE entity_type='player' AND provider='opta' AND provider_key='op_p2c_as_kh' AND is_current").fetchone()[0]
            self.assertNotEqual(h_pid, p_c)

            # Case 1 match: d_pid's event moved to p_c, c_pid's lineup moved to h_pid
            self.assertEqual(self.db.execute("SELECT player_id FROM core.match_events WHERE match_id=%s AND seq=1", (m_c1,)).fetchone()[0], p_c)
            self.assertEqual(self.db.execute("SELECT player_id FROM core.opta_lineup_details WHERE match_id=%s AND player_id=%s", (m_c1, h_pid)).fetchone()[0], h_pid)

            # Case 2 match: actions, events (player_id + related_player_id), shots (player_id + opposing keeper_id) exact!
            self.assertEqual(
                self.db.execute("SELECT event_id, player_id FROM core.match_actions WHERE match_id=%s ORDER BY event_id", (m_c2,)).fetchall(),
                [(9001, h_pid), (9002, p_c), (9003, p_c)],
            )
            self.assertEqual(
                self.db.execute("SELECT seq, player_id, related_player_id FROM core.match_events WHERE match_id=%s ORDER BY seq", (m_c2,)).fetchall(),
                [(1, h_pid, p_teammate_h), (2, p_teammate_h, h_pid), (3, p_c, None)],
            )
            self.assertEqual(
                self.db.execute("SELECT shot_no, player_id, keeper_id FROM core.shots WHERE match_id=%s ORDER BY shot_no", (m_c2,)).fetchall(),
                [(1, h_pid, None), (2, p_c, None), (3, p_teammate_v, h_pid)],
                "Opposing-team shots.keeper_id MUST follow the opposing team (t_club shot -> t_opp keeper -> h_pid!)",
            )
            # Pair B stayed deferred untouched
            self.assertIsNone(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (pb_d,)).fetchone()[0])

    # ------------------------------------------------------------------
    # 4. PN-70 Case 3: Exact Opta-Parquet Re-attribution (Salah AFCON
    #    same-team pattern) + fail-closed guards (PitchAPI-owned, missing
    #    parquet/match, atomic rollback on mid-write error)!
    # ------------------------------------------------------------------
    def test_pn70_joint_match_case3_opta_parquet_salah_afcon_and_fail_closed(self):
        from vega.panna import ownership

        self._reset_data()
        seed = self._seed_pitchapi_world()
        pq_lu = self._empty_lu()
        run_id = self._mk_power_run(2025, "p2c_salah")

        with self.db.transaction():
            c_afcon = self.db.execute(
                "INSERT INTO core.competitions(name, kind, tier) VALUES ('Africa Cup of Nations', 'international', 1) RETURNING id"
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('competition', 'opta', 'AFCON', %s, true)", (c_afcon,))
            ed_afcon = self.db.execute(
                "INSERT INTO core.competition_seasons(competition_id, season_id) VALUES (%s, 2025) RETURNING id",
                (c_afcon,),
            ).fetchone()[0]

            t_liv = self._mk_team("Liverpool", "ENG", "ot_p2c_liv", pitch_key="t_p2c_liv")
            t_opp = self._mk_team("Arsenal", "ENG", "ot_p2c_ars", pitch_key="t_p2c_ars")
            t_egy = self._mk_team("Egypt", "EGY", "ot_p2c_egy", is_national=True)
            t_zim = self._mk_team("Zimbabwe", "ZIM", "ot_p2c_zim", is_national=True)

            p_c = self._mk_player(
                "Mohamed Salah", date(1992, 6, 15), "EGY",
                pitch_key="p_p2c_sal_c", opta_key="op_p2c_smohsen",
                tm_key="148455", tm_name="Mohamed Salah", tm_dob=date(1992, 6, 15),
                pa_names=("Mohamed Salah",),
            )
            p_d = self._mk_player("M. Salah", date(1992, 6, 15), "EGY", opta_key="op_p2c_msalah")
            p_trez = self._mk_player("Trezeguet", date(1994, 10, 1), "EGY", opta_key="op_p2c_trez")
            p_marm = self._mk_player("Omar Marmoush", date(1999, 2, 7), "EGY", opta_key="op_p2c_marm")

            # 3 attested Liverpool EPL PitchAPI matches + conflicting first_z (tests Fix A + Fix B together!)
            for k in range(3):
                m = self._mk_match(seed["ed_epl"], 2025, date(2025, 10, 1 + k), t_liv, t_opp, pitch_key=f"m_liv_{k}", opta_key=f"om_liv_{k}")
                self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m, t_liv, m, t_opp))
                for pid in (p_c, p_d):
                    self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,11)", (m, t_liv, pid))
                    self.db.execute("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_liv, pid))
                self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_liv, p_d))
                _emit_lineup_match(pq_lu, f"om_liv_{k}", "ot_p2c_liv", "ot_p2c_ars", [("op_p2c_msalah", "Mohamed Salah", 11, True, 90)])
                if k == 0:
                    self.db.execute(
                        "INSERT INTO agg.player_match_grades(season_id, match_id, player_id, award_season, team_id, role, minutes, z, first_z, run_id) VALUES (2025,%s,%s,2025,%s,'winger',90,1.35,1.35,%s),(2025,%s,%s,2025,%s,'winger',90,0.75,0.75,%s)",
                        (m, p_c, t_liv, run_id, m, p_d, t_liv, run_id),
                    )

            # Egypt AFCON Opta-only joint match (has_pa=false!): Salah Mohsen (#9 sub) + Mohamed Salah (#10 starter)
            m_af = self._mk_match(ed_afcon, 2025, date(2025, 12, 22), t_egy, t_zim, opta_key="om_afcon_739034", source="opta")
            self.db.execute("INSERT INTO ops.family_provenance(match_id, family, provider) VALUES (%s,'summary','opta'),(%s,'events','opta'),(%s,'shots','opta'),(%s,'lineups','opta'),(%s,'player_stats','opta')", (m_af,) * 5)
            self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m_af, t_egy, m_af, t_zim))
            self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,false,9),(2025,%s,%s,%s,true,10),(2025,%s,%s,%s,true,7),(2025,%s,%s,%s,true,22)", (m_af, t_egy, p_c, m_af, t_egy, p_d, m_af, t_egy, p_trez, m_af, t_egy, p_marm))
            self.db.execute("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,15),(2025,%s,%s,%s,75),(2025,%s,%s,%s,90)", (m_af, t_egy, p_c, m_af, t_egy, p_d, m_af, t_egy, p_trez))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,15),(2025,%s,%s,%s,75)", (m_af, t_egy, p_c, m_af, t_egy, p_d))
            _emit_lineup_match(
                pq_lu, "om_afcon_739034", "ot_p2c_egy", "ot_p2c_zim",
                [("op_p2c_smohsen", "Salah Mohsen", 9, False, 15), ("op_p2c_msalah", "Mohamed Salah", 10, True, 75), ("op_p2c_trez", "Trezeguet", 7, True, 90)],
            )
            # Corrupted DB state on m_af: ALL 4 actions of BOTH Salahs landed on p_c while p_d has 0, PLUS p_trez's untouched action!
            self.db.execute(
                """INSERT INTO core.match_actions(season_id, match_id, ordinal, event_id, team_id, player_id, type_code, period_code, minute, second, outcome_code, x, y)
                   VALUES (2025,%s,0,70001,%s,%s,1,1,10,5,1,50.0,50.0),
                          (2025,%s,1,70002,%s,%s,1,1,20,10,1,60.0,40.0),
                          (2025,%s,2,70003,%s,%s,1,1,35,0,1,70.0,30.0),
                          (2025,%s,3,70004,%s,%s,1,2,82,12,1,80.0,20.0),
                          (2025,%s,4,70005,%s,%s,1,2,88,30,1,85.0,15.0)""",
                (m_af, t_egy, p_trez, m_af, t_egy, p_c, m_af, t_egy, p_c, m_af, t_egy, p_c, m_af, t_egy, p_c),
            )
            # Corrupted DB match_events: p_trez untouched yellow_card, plus mixed events touching p_c & p_d!
            self.db.execute(
                """INSERT INTO core.match_events(season_id, match_id, team_id, seq, event_type, minute, period, player_id, related_player_id, is_own_goal, is_penalty)
                   VALUES (2025,%s,%s,1,'yellow_card',15,'first_half',%s,NULL,false,false),
                          (2025,%s,%s,2,'goal',35,'first_half',%s,%s,false,false),
                          (2025,%s,%s,3,'substitution',75,'second_half',%s,%s,false,false),
                          (2025,%s,%s,4,'goal',88,'second_half',%s,%s,false,false)""",
                (m_af, t_egy, p_trez, m_af, t_egy, p_c, p_marm, m_af, t_egy, p_c, p_d, m_af, t_egy, p_c, p_trez),
            )
            # Corrupted DB shots: p_trez untouched shot, plus shots on p_c & p_d
            self.db.execute(
                """INSERT INTO core.shots(season_id, match_id, team_id, shot_no, provider_shot_key, period, minute, player_id, x, y, xg, outcome, is_on_target, is_blocked, is_own_goal)
                   VALUES (2025,%s,%s,1,'sh_trez','first_half',18,%s,85.0,45.0,0.12,'miss',false,false,false),
                          (2025,%s,%s,2,'sh_msal','first_half',35,%s,92.0,50.0,0.45,'goal',true,false,false),
                          (2025,%s,%s,3,'sh_smoh','second_half',88,%s,90.0,48.0,0.31,'goal',true,false,false)""",
                (m_af, t_egy, p_trez, m_af, t_egy, p_c, m_af, t_egy, p_c),
            )

            # Fail-closed Pair 2: PitchAPI-owned same-team joint match (has_pa=true) with Opta-owned match_events
            # (has_c_ev=True) -> MUST still defer even after PN-88 Upgrade B unlocks actions-only PitchAPI matches!
            pa_c = self._mk_player(
                "Pitch Owned Victim", date(1995, 5, 5), "ENG",
                pitch_key="p_p2c_pa_c", opta_key="op_p2c_pa_kh",
                tm_key="999501", tm_name="Pitch Owned Victim", tm_dob=date(1995, 5, 5),
                pa_names=("Pitch Owned Victim",),
            )
            pa_d = self._mk_player("P. Victim", date(1995, 5, 5), "ENG", opta_key="op_p2c_pa_kv")
            for k in range(3):
                m = self._mk_match(seed["ed_epl"], 2025, date(2025, 11, 1 + k), t_liv, t_opp, pitch_key=f"m_pa_{k}", opta_key=f"om_pa_{k}")
                self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m, t_liv, m, t_opp))
                for pid in (pa_c, pa_d):
                    self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,19)", (m, t_liv, pid))
                    self.db.execute("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_liv, pid))
                self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_liv, pa_d))
                _emit_lineup_match(pq_lu, f"om_pa_{k}", "ot_p2c_liv", "ot_p2c_ars", [("op_p2c_pa_kv", "Pitch Owned Victim", 19, True, 90)])
            m_pa_joint = self._mk_match(ed_afcon, 2025, date(2025, 12, 26), t_egy, t_zim, pitch_key="m_pa_joint_pk", opta_key="om_afcon_pa_joint", source="pitchapi")
            self.db.execute("INSERT INTO ops.family_provenance(match_id, family, provider) VALUES (%s,'events','opta')", (m_pa_joint,))
            self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m_pa_joint, t_egy, m_pa_joint, t_zim))
            self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,false,18),(2025,%s,%s,%s,true,19)", (m_pa_joint, t_egy, pa_c, m_pa_joint, t_egy, pa_d))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,15),(2025,%s,%s,%s,90)", (m_pa_joint, t_egy, pa_c, m_pa_joint, t_egy, pa_d))
            self.db.execute("INSERT INTO core.match_events(season_id, match_id, team_id, seq, event_type, minute, period, player_id) VALUES (2025,%s,%s,1,'goal',22,'first_half',%s)", (m_pa_joint, t_egy, pa_c))
            self.db.execute("INSERT INTO core.match_actions(season_id, match_id, ordinal, event_id, team_id, player_id) VALUES (2025,%s,0,80001,%s,%s)", (m_pa_joint, t_egy, pa_c))
            _emit_lineup_match(pq_lu, "om_afcon_pa_joint", "ot_p2c_egy", "ot_p2c_zim", [("op_p2c_pa_kh", "Other PA Hijacker", 18, False, 15), ("op_p2c_pa_kv", "Pitch Owned Victim", 19, True, 90)])

            # Fail-closed Pair 3: Opta-owned joint match MISSING from events_AFCON.parquet -> MUST defer!
            ms_c = self._mk_player(
                "Missing Parquet Victim", date(1996, 6, 6), "EGY",
                pitch_key="p_p2c_ms_c", opta_key="op_p2c_ms_kh",
                tm_key="999601", tm_name="Missing Parquet Victim", tm_dob=date(1996, 6, 6),
                pa_names=("Missing Parquet Victim",),
            )
            ms_d = self._mk_player("M. Victim", date(1996, 6, 6), "EGY", opta_key="op_p2c_ms_kv")
            for k in range(3):
                m = self._mk_match(seed["ed_epl"], 2025, date(2025, 11, 10 + k), t_liv, t_opp, pitch_key=f"m_ms_{k}", opta_key=f"om_ms_{k}")
                self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m, t_liv, m, t_opp))
                for pid in (ms_c, ms_d):
                    self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,20)", (m, t_liv, pid))
                    self.db.execute("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_liv, pid))
                self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_liv, ms_d))
                _emit_lineup_match(pq_lu, f"om_ms_{k}", "ot_p2c_liv", "ot_p2c_ars", [("op_p2c_ms_kv", "Missing Parquet Victim", 20, True, 90)])
            m_ms_joint = self._mk_match(ed_afcon, 2025, date(2025, 12, 29), t_egy, t_zim, opta_key="om_afcon_missing", source="opta")
            self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m_ms_joint, t_egy, m_ms_joint, t_zim))
            self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,false,21),(2025,%s,%s,%s,true,20)", (m_ms_joint, t_egy, ms_c, m_ms_joint, t_egy, ms_d))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,15),(2025,%s,%s,%s,90)", (m_ms_joint, t_egy, ms_c, m_ms_joint, t_egy, ms_d))
            self.db.execute("INSERT INTO core.match_actions(season_id, match_id, ordinal, event_id, team_id, player_id) VALUES (2025,%s,0,81001,%s,%s)", (m_ms_joint, t_egy, ms_c))
            _emit_lineup_match(pq_lu, "om_afcon_missing", "ot_p2c_egy", "ot_p2c_zim", [("op_p2c_ms_kh", "Other Missing Hijacker", 21, False, 15), ("op_p2c_ms_kv", "Missing Parquet Victim", 20, True, 90)])

        with tempfile.TemporaryDirectory() as td, psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            td_path = Path(td)
            p_pl = _write_parquet(
                td_path, "opta_players.parquet",
                {
                    "player_id": ["op_p2c_smohsen", "op_p2c_msalah", "op_p2c_pa_kh", "op_p2c_pa_kv", "op_p2c_ms_kh", "op_p2c_ms_kv"],
                    "player_name": ["Salah Mohsen", "Mohamed Salah", "O. PA Hijacker", "Pitch Owned Victim", "O. MS Hijacker", "Missing Parquet Victim"],
                    "first_name": ["Salah", "Mohamed", "Other", "Pitch Owned", "Other", "Missing Parquet"],
                    "last_name": ["Mohsen", "Salah", "PA Hijacker", "Victim", "MS Hijacker", "Victim"],
                    "dob": ["1998-09-01", "1992-06-15", "1991-01-01", "1995-05-05", "1991-02-02", "1996-06-06"],
                    "nationality": ["Egypt", "Egypt", "England", "England", "Egypt", "Egypt"],
                },
            )
            p_lu = _write_parquet(td_path, "opta_lineups.parquet", pq_lu)
            # Authoritative Opta parquets in scratch_dir (including double-encoded ints for PN-22 parity!)
            _write_parquet(
                td_path, "events_AFCON.parquet",
                {
                    "match_id": ["om_afcon_739034"] * 5 + ["om_afcon_pa_joint", "om_unrelated_999"],
                    "team_id": ["ot_p2c_egy"] * 6 + ["ot_p2c_zim"],
                    "player_id": ["op_p2c_trez", "op_p2c_msalah", "op_p2c_msalah", "op_p2c_smohsen", "op_p2c_smohsen", "op_p2c_pa_kh", "op_p2c_trez"],
                    "event_id": [70001.0, 70002.0, 70003.0, 70004.0, 70005.0, 80001.0, 99999.0],
                    "type_id": [1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0],
                    "period_id": [1.0, 1.0, 1.0, 2.0, 2.0, 1.0, 1.0],
                    "minute": [10.0, 20.0, 35.0, 82.0, 88.0, 12.0, 5.0],
                    "second": [5.0, 10.0, 0.0, 12.0, 30.0, 0.0, 0.0],
                    "outcome": [1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0],
                    "x": [50.0, 60.0, 70.0, 80.0, 85.0, 40.0, 10.0],
                    "y": [50.0, 40.0, 30.0, 20.0, 15.0, 40.0, 10.0],
                    "end_x": [55.0, 65.0, 75.0, 85.0, 90.0, 45.0, 15.0],
                    "end_y": [50.0, 40.0, 30.0, 20.0, 15.0, 40.0, 10.0],
                    "qualifier_json": ["{}"] * 7,
                },
            )
            _write_parquet(
                td_path, "opta_events.parquet",
                {
                    "match_id": ["om_afcon_739034"] * 4,
                    "team_id": ["ot_p2c_egy"] * 4,
                    "event_id": ["ev1", "ev2", "ev3", "ev4"],
                    "event_type": ["yellow_card", "goal", "substitution", "goal"],
                    "minute": [15, 35, 75, 88],
                    "second": [0, 0, 0, 0],
                    "player_id": ["op_p2c_trez", "op_p2c_msalah", None, "op_p2c_smohsen"],
                    "assist_player_id": [None, "op_p2c_marm", None, "op_p2c_trez"],
                    "player_on_id": [None, None, "op_p2c_smohsen", None],
                    "player_off_id": [None, None, "op_p2c_msalah", None],
                },
            )
            _write_parquet(
                td_path, "opta_shot_events.parquet",
                {
                    "match_id": ["om_afcon_739034"] * 3,
                    "team_id": ["ot_p2c_egy"] * 3,
                    "event_id": ["sh_trez", "sh_msal", "sh_smoh"],
                    "player_id": ["op_p2c_trez", "op_p2c_msalah", "op_p2c_smohsen"],
                    "minute": [18, 35, 88],
                    "second": [0, 0, 0],
                    "x": [85.0, 92.0, 90.0],
                    "y": [45.0, 50.0, 48.0],
                    "xg": [0.12, 0.45, 0.31],
                    "xgot": [0.0, 0.70, 0.65],
                    "goalmouth_y": [50.0, 51.0, 49.0],
                    "goalmouth_z": [10.0, 12.0, 11.0],
                    "is_goal": [False, True, True],
                    "type_id": [13, 16, 16],
                    "body_part": ["RightFoot", "LeftFoot", "Header"],
                    "situation": ["OpenPlay", "OpenPlay", "OpenPlay"],
                    "is_own_goal": [False, False, False],
                    "is_blocked": [False, False, False],
                },
            )

            self.db.execute("SET ROLE vega_collect")
            try:
                # 1. Dry-run MUST accurately report 1 unblocked (Salah) and 2 still deferred (PitchAPI-owned + missing parquet)!
                dry = ownership.repair_player_ownership(
                    self.db, calc_conn=calc_conn, opta_players_path=p_pl, opta_lineups_path=p_lu, scratch_dir=td_path, dry_run=True,
                )
                self.assertEqual(dry["hijacks_found"], 3, dry)
                self.assertEqual(dry["hijacks_deferred_joint_facts"], 2, dry)
                self.assertEqual(dry["hijacks_joint_resolved_parquet"], 1, dry)

                # 1b. Atomic rollback test: mid-write failure inside _apply_joint_opta_parquet_tx rolls back ENTIRE pair!
                orig_apply_pq = ownership._apply_joint_opta_parquet_tx

                def _boom_after_delete(cur, *args, **kwargs):
                    cur.execute("DELETE FROM core.match_actions WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_af, p_c))
                    raise psycopg.errors.InternalError("simulated mid-parquet-rewrite failure")

                with patch.object(ownership, "_apply_joint_opta_parquet_tx", side_effect=_boom_after_delete):
                    res_rb = ownership.repair_player_ownership(
                        self.db, calc_conn=calc_conn, opta_players_path=p_pl, opta_lineups_path=p_lu, scratch_dir=td_path, dry_run=False,
                    )
                self.assertEqual(res_rb["hijacks_repaired"], 0, res_rb)
                self.assertEqual(res_rb["pairs_skipped_on_error"], 1, res_rb)
                self.assertIsNone(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_d,)).fetchone()[0])
                self.assertEqual(
                    self.db.execute("SELECT count(*) FROM core.match_actions WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_af, p_c)).fetchone()[0],
                    4,
                    "Mid-write failure MUST atomically roll back partial match_actions DELETE and pair mutations!",
                )
                self.assertEqual(
                    self.db.execute("SELECT entity_id FROM core.provider_ids WHERE entity_type='player' AND provider='opta' AND provider_key='op_p2c_smohsen' AND is_current").fetchone()[0],
                    p_c,
                )

                # 2. Live apply: Salah unblocked cleanly; PitchAPI-owned & missing-parquet pairs STAY deferred!
                res = ownership.repair_player_ownership(
                    self.db, calc_conn=calc_conn, opta_players_path=p_pl, opta_lineups_path=p_lu, scratch_dir=td_path, dry_run=False,
                )
            finally:
                self.db.execute("RESET ROLE")

            self.assertEqual(res["hijacks_repaired"], 1, res)
            self.assertEqual(res["hijacks_deferred_joint_facts"], 2, res)
            self.assertEqual(res["hijacks_joint_resolved_parquet"], 1, res)

            h_pid = self.db.execute("SELECT entity_id FROM core.provider_ids WHERE entity_type='player' AND provider='opta' AND provider_key='op_p2c_smohsen' AND is_current").fetchone()[0]
            self.assertNotEqual(h_pid, p_c)
            self.assertEqual(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_d,)).fetchone()[0], p_c)

            # Verify exact match_actions attribution + 100% untouched third-party p_trez row!
            ma_rows = self.db.execute(
                "SELECT event_id, player_id FROM core.match_actions WHERE season_id=2025 AND match_id=%s ORDER BY event_id",
                (m_af,),
            ).fetchall()
            self.assertEqual(ma_rows, [(70001, p_trez), (70002, p_c), (70003, p_c), (70004, h_pid), (70005, h_pid)])
            # Verify exact untouched ordinal of p_trez!
            self.assertEqual(
                self.db.execute("SELECT ordinal FROM core.match_actions WHERE season_id=2025 AND match_id=%s AND event_id=70001", (m_af,)).fetchone()[0],
                0,
            )

            # Verify exact match_events attribution: untouched p_trez, Mohamed Salah goal+Marmoush assist,
            # mutual sub (Salah Mohsen ON -> h_pid, Mohamed Salah OFF -> p_c), Salah Mohsen goal+Trezeguet assist!
            ev_rows = self.db.execute(
                "SELECT minute, event_type::text, player_id, related_player_id FROM core.match_events WHERE season_id=2025 AND match_id=%s ORDER BY minute, seq",
                (m_af,),
            ).fetchall()
            self.assertEqual(
                ev_rows,
                [
                    (15, "yellow_card", p_trez, None),
                    (35, "goal", p_c, p_marm),
                    (75, "substitution", h_pid, p_c),
                    (88, "goal", h_pid, p_trez),
                ],
            )
            self.assertEqual(
                self.db.execute("SELECT seq FROM core.match_events WHERE season_id=2025 AND match_id=%s AND minute=15", (m_af,)).fetchone()[0],
                1,
            )

            # Verify exact shots attribution + untouched p_trez shot!
            sh_rows = self.db.execute(
                "SELECT provider_shot_key, player_id FROM core.shots WHERE season_id=2025 AND match_id=%s ORDER BY minute, shot_no",
                (m_af,),
            ).fetchall()
            self.assertEqual(sh_rows, [("sh_trez", p_trez), ("sh_msal", p_c), ("sh_smoh", h_pid)])

            # Verify PitchAPI-owned pair and missing-parquet pair stayed deferred with 0 mutations!
            self.assertIsNone(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (pa_d,)).fetchone()[0])
            self.assertIsNone(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (ms_d,)).fetchone()[0])
            self.assertEqual(self.db.execute("SELECT player_id FROM core.match_actions WHERE match_id=%s AND event_id=80001", (m_pa_joint,)).fetchone()[0], pa_c)
            self.assertEqual(self.db.execute("SELECT player_id FROM core.match_actions WHERE match_id=%s AND event_id=81001", (m_ms_joint,)).fetchone()[0], ms_c)

    # ------------------------------------------------------------------
    # 5. PN-71: Pass 6 agg_target per-table PK-sorted chunked transactions
    #    with 6-attempt deadlock retry, crash/rollback journal safety,
    #    and calculator.py deterministic ORDER BY!
    # ------------------------------------------------------------------
    def test_pn71_pass6_agg_chunked_deadlock_retry_crash_safety_and_calculator_order(self):
        from vega import calculator
        from vega.panna import ownership

        # 1. Verify calculator.py deterministic PK ORDER BY on agg.player_season_stats upsert!
        self.assertIn("ORDER BY k.player_id, k.team_id", calculator.PLAYER_SQL)

        self._reset_data()
        seed = self._seed_pitchapi_world()
        with self.db.transaction():
            t_h = self._mk_team("P6 Home", "ENG", "ot_p6_h", pitch_key="t_p6_h")
            t_o = self._mk_team("P6 Opp", "ENG", "ot_p6_o", pitch_key="t_p6_o")
            m1 = self._mk_match(seed["ed_epl"], 2025, date(2025, 10, 1), t_h, t_o, pitch_key="m_p6_1", opta_key="om_p6_1")
            m2 = self._mk_match(seed["ed_epl"], 2025, date(2025, 10, 8), t_h, t_o, pitch_key="m_p6_2", opta_key="om_p6_2")

            # Seed 5 live players + 3 merged losers in agg.player_season_stats so CHUNK_SIZE=2 forces multiple chunk txs!
            live_pids = []
            for i in range(5):
                p = self._mk_player(f"P6 Live {i}", date(1998, 1, 1 + i), "ENG", pitch_key=f"p_p6_l_{i}")
                live_pids.append(p)
                self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,%s)", (m1, t_h, p, 1 + i))
                self.db.execute("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played, touches, accurate_passes, accurate_passes_total) VALUES (2025,%s,%s,%s,90,40,30,35)", (m1, t_h, p))
                self.db.execute(
                    "INSERT INTO agg.player_season_stats(player_id, team_id, competition_season_id, season_id, appearances, starts, minutes) VALUES (%s,%s,%s,2025,1,1,90)",
                    (p, t_h, seed["ed_epl"]),
                )
            dup_pids = []
            for i in range(3):
                d = self._mk_player(f"P6 Dup {i}", date(1998, 2, 1 + i), "ENG", opta_key=f"op_p6_d_{i}")
                dup_pids.append(d)
                self.db.execute("UPDATE core.players SET merged_into=%s WHERE id=%s", (live_pids[i], d))
                self.db.execute(
                    "INSERT INTO agg.player_season_stats(player_id, team_id, competition_season_id, season_id, appearances, starts, minutes) VALUES (%s,%s,%s,2025,1,1,90)",
                    (d, t_h, seed["ed_epl"]),
                )
            with self.db.cursor() as cur:
                ownership._record_agg_pending_tx(
                    cur, "p6-deadlock-test-1",
                    pids=set(live_pids) | set(dup_pids),
                    eds={seed["ed_epl"]},
                    mids={m1, m2},
                    seasons={2025},
                    recent={(2025, m1)},
                    pid_seasons={(p, 2025) for p in live_pids},
                    pid_mids={(p, m1) for p in live_pids},
                )

        with tempfile.TemporaryDirectory() as td, psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            p_pl = _write_parquet(Path(td), "bio.parquet", {"player_id": ["unused"], "player_name": ["Unused"], "first_name": ["Unused"], "last_name": ["Ex"], "dob": ["1990-01-01"]})
            p_lu = _write_parquet(Path(td), "lu.parquet", self._empty_lu())

            # A. Crash mid-Pass-6 on 2nd agg_target DELETE into player_season_stats -> MUST leave _ownership_agg_pending intact!
            class _MidPass6Crash(RuntimeError):
                pass

            crash_hits = [0]

            class _CrashingCalc:
                def __getattr__(self, k):
                    return getattr(calc_conn, k)

                def execute(self, stmt, *a, **kw):
                    s_txt = str(stmt)
                    if "DELETE FROM" in s_txt and "player_season_stats" in s_txt:
                        crash_hits[0] += 1
                        if crash_hits[0] == 2:
                            raise _MidPass6Crash("simulated crash mid-Pass-6 chunk 2")
                    return calc_conn.execute(stmt, *a, **kw)

            self.db.execute("SET ROLE vega_collect")
            try:
                with patch.object(ownership, "_PASS6_CHUNK_SIZE", 2):
                    with self.assertRaises(_MidPass6Crash):
                        ownership.repair_player_ownership(self.db, calc_conn=_CrashingCalc(), opta_players_path=p_pl, opta_lineups_path=p_lu, scratch_dir=Path(td))
            finally:
                self.db.execute("RESET ROLE")

            # Journal MUST STILL be pending after mid-Pass-6 crash (chunk 1 committed, chunk 2 crashed)!
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM ops.panna_sync_state WHERE release_tag='_ownership_agg_pending' AND status='pending'").fetchone()[0],
                1,
                "Mid-Pass-6 failure MUST NOT delete _ownership_agg_pending journal rows!",
            )

            # B. Retry with 2 transient DeadlockDetected errors on player_season_stats -> MUST retry & succeed cleanly!
            dl_injected = [0]

            class _FlakyDeadlockCalc:
                def __getattr__(self, k):
                    return getattr(calc_conn, k)

                def execute(self, stmt, *a, **kw):
                    s_txt = str(stmt)
                    if "DELETE FROM" in s_txt and "player_season_stats" in s_txt and dl_injected[0] < 2:
                        dl_injected[0] += 1
                        raise psycopg.errors.DeadlockDetected("simulated 40P01 with vega_v2_calc")
                    return calc_conn.execute(stmt, *a, **kw)

            self.db.execute("SET ROLE vega_collect")
            try:
                with patch.object(ownership, "_PASS6_CHUNK_SIZE", 2):
                    res_ok = ownership.repair_player_ownership(
                        self.db, calc_conn=_FlakyDeadlockCalc(), opta_players_path=p_pl, opta_lineups_path=p_lu, scratch_dir=Path(td),
                    )
            finally:
                self.db.execute("RESET ROLE")

            self.assertEqual(dl_injected[0], 2, "Expected 2 transient DeadlockDetected retries")
            self.assertEqual(res_ok["status"], "ok", res_ok)
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM agg.player_season_stats WHERE competition_season_id=%s", (seed["ed_epl"],)).fetchone()[0],
                0,
                "All stale merged + live agg.player_season_stats rows MUST be purged after chunked retry",
            )
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM ops.panna_sync_state WHERE release_tag='_ownership_agg_pending'").fetchone()[0],
                0,
                "_ownership_agg_pending MUST be deleted ONLY after all agg_target chunks commit cleanly",
            )

            # C. Verify calculator.py rebuilds agg.player_season_stats accurately with ORDER BY k.player_id, k.team_id!
            with calc_conn.transaction():
                calc_conn.execute(
                    calculator.PLAYER_SQL,
                    {"cs": seed["ed_epl"], "sid": 2025, "all": True, "players": [], "teams": []},
                )
            rebuilt = self.db.execute(
                "SELECT player_id, appearances, minutes, accurate_passes_sum FROM agg.player_season_stats WHERE competition_season_id=%s ORDER BY player_id",
                (seed["ed_epl"],),
            ).fetchall()
            self.assertEqual(rebuilt, [(p, 1, 90, 30) for p in sorted(live_pids)])

            # D. Live PG 18.3 two-connection concurrent contention: calculator.PLAYER_SQL racing Pass 6 PK-ordered deletes -> 0 deadlocks!
            import threading

            with self.db.transaction():
                with self.db.cursor() as cur:
                    ownership._record_agg_pending_tx(
                        cur, "p6-concurrent-test",
                        pids=set(live_pids),
                        eds={seed["ed_epl"]},
                        mids={m1},
                        seasons={2025},
                        recent={(2025, m1)},
                        pid_seasons={(p, 2025) for p in live_pids},
                        pid_mids={(p, m1) for p in live_pids},
                    )
            worker_errors: list[Exception] = []
            stop_worker = threading.Event()

            def _calc_hammer():
                try:
                    with psycopg.connect(DSN, autocommit=True) as wconn:
                        wconn.execute("SET ROLE vega_calc")
                        for _ in range(12):
                            if stop_worker.is_set():
                                break
                            with wconn.transaction():
                                wconn.execute(
                                    calculator.PLAYER_SQL,
                                    {"cs": seed["ed_epl"], "sid": 2025, "all": True, "players": [], "teams": []},
                                )
                                wconn.execute(
                                    calculator.PLAYER_STALE_SQL,
                                    {"cs": seed["ed_epl"], "all": True, "players": [], "teams": []},
                                )
                except Exception as exc:
                    worker_errors.append(exc)

            t_calc = threading.Thread(target=_calc_hammer, daemon=True)
            t_calc.start()
            try:
                self.db.execute("SET ROLE vega_collect")
                try:
                    with patch.object(ownership, "_PASS6_CHUNK_SIZE", 2):
                        res_conc = ownership.repair_player_ownership(
                            self.db, calc_conn=calc_conn, opta_players_path=p_pl, opta_lineups_path=p_lu, scratch_dir=Path(td),
                        )
                finally:
                    self.db.execute("RESET ROLE")
            finally:
                stop_worker.set()
                t_calc.join(timeout=10)

            self.assertEqual(worker_errors, [], f"Concurrent calculator.PLAYER_SQL hit errors: {worker_errors}")
            self.assertEqual(res_conc["status"], "ok", res_conc)
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM ops.panna_sync_state WHERE release_tag='_ownership_agg_pending'").fetchone()[0],
                0,
            )

    # ------------------------------------------------------------------
    # 6. PN-71 P0 regression: Pass 6 DELETE MUST NOT silently drop rows
    #    under concurrent UPDATE / calculator.PLAYER_SQL EPQ ctid drift!
    # ------------------------------------------------------------------
    def test_pn71_pass6_concurrent_update_epq_zero_stranded_rows(self):
        import threading
        import time
        from vega import calculator
        from vega.panna import ownership

        self._reset_data()
        seed = self._seed_pitchapi_world()
        with self.db.transaction():
            t_h = self._mk_team("EPQ Home", "ENG", "ot_epq_h", pitch_key="t_epq_h")
            t_o = self._mk_team("EPQ Opp", "ENG", "ot_epq_o", pitch_key="t_epq_o")
            m1 = self._mk_match(seed["ed_epl"], 2025, date(2025, 10, 1), t_h, t_o, pitch_key="m_epq_1", opta_key="om_epq_1")
            p_live = self._mk_player("EPQ Live", date(1998, 3, 1), "ENG", pitch_key="p_epq_live")
            p_dup = self._mk_player("EPQ Dup", date(1998, 3, 1), "ENG", opta_key="op_epq_dup")
            self.db.execute("UPDATE core.players SET merged_into=%s WHERE id=%s", (p_live, p_dup))
            self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,9)", (m1, t_h, p_live))
            # Core has 90 min while agg starts at 80 min so calculator.PLAYER_SQL genuinely updates and moves ctid!
            self.db.execute("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played, touches) VALUES (2025,%s,%s,%s,90,42)", (m1, t_h, p_live))
            self.db.execute(
                "INSERT INTO agg.player_season_stats(player_id, team_id, competition_season_id, season_id, appearances, starts, minutes) VALUES (%s,%s,%s,2025,1,1,80),(%s,%s,%s,2025,1,1,80)",
                (p_live, t_h, seed["ed_epl"], p_dup, t_h, seed["ed_epl"]),
            )
            with self.db.cursor() as cur:
                ownership._record_agg_pending_tx(
                    cur, "p6-epq-ctid-test",
                    pids={p_live, p_dup},
                    eds={seed["ed_epl"]},
                    mids={m1},
                    seasons={2025},
                    recent={(2025, m1)},
                    pid_seasons={(p_live, 2025)},
                    pid_mids={(p_live, m1)},
                )

        with tempfile.TemporaryDirectory() as td, \
                psycopg.connect(DSN, autocommit=True) as collect_conn, \
                psycopg.connect(DSN, autocommit=True) as calc_conn, \
                psycopg.connect(DSN, autocommit=False) as blocker_conn:
            collect_conn.execute("SET ROLE vega_collect")
            calc_conn.execute("SET ROLE vega_calc")
            blocker_conn.execute("SET ROLE vega_calc")

            p_pl = _write_parquet(Path(td), "bio.parquet", {"player_id": ["unused"], "player_name": ["Unused"], "first_name": ["Unused"], "last_name": ["Ex"], "dob": ["1990-01-01"]})
            p_lu = _write_parquet(Path(td), "lu.parquet", self._empty_lu())

            # Hold uncommitted UPDATE + calculator.PLAYER_SQL moving ctid on BOTH p_dup and p_live!
            blocker_conn.execute(
                calculator.PLAYER_SQL,
                {"cs": seed["ed_epl"], "sid": 2025, "all": True, "players": [], "teams": []},
            )
            blocker_conn.execute(
                "UPDATE agg.player_season_stats SET minutes = 95 WHERE player_id = %s AND competition_season_id = %s",
                (p_dup, seed["ed_epl"]),
            )

            res_holder: dict = {}
            err_holder: list[Exception] = []

            def _run_pass6():
                try:
                    res_holder["res"] = ownership.repair_player_ownership(
                        collect_conn, calc_conn=calc_conn, opta_players_path=p_pl, opta_lineups_path=p_lu, scratch_dir=Path(td),
                    )
                except Exception as exc:
                    err_holder.append(exc)

            t_p6 = threading.Thread(target=_run_pass6, daemon=True)
            t_p6.start()
            try:
                # Wait deterministically until Pass 6 blocks on LockRows for agg.player_season_stats!
                deadline = time.monotonic() + 10.0
                blocked = False
                while time.monotonic() < deadline and t_p6.is_alive():
                    row = self.db.execute(
                        """SELECT 1 FROM pg_stat_activity
                           WHERE datname = current_database()
                             AND wait_event_type = 'Lock'
                             AND query ILIKE '%player_season_stats%'"""
                    ).fetchone()
                    if row is not None:
                        blocked = True
                        break
                    time.sleep(0.02)
                self.assertTrue(blocked, "Expected Pass 6 to block on agg.player_season_stats row lock held by blocker_conn")
                # Commit blocker_conn so EPQ sees the moved ctid on BOTH p_dup and p_live!
                blocker_conn.commit()
            finally:
                try:
                    blocker_conn.rollback()
                except Exception:
                    pass
                t_p6.join(timeout=15)

            self.assertEqual(err_holder, [], f"Pass 6 raised unexpected error: {err_holder}")
            self.assertEqual(res_holder["res"]["status"], "ok", res_holder)
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM ops.panna_sync_state WHERE release_tag='_ownership_agg_pending'").fetchone()[0],
                0,
            )
            remaining = self.db.execute(
                "SELECT player_id, minutes FROM agg.player_season_stats WHERE competition_season_id=%s ORDER BY player_id",
                (seed["ed_epl"],),
            ).fetchall()
            self.assertEqual(
                remaining,
                [],
                f"PN-71 P0: Pass 6 MUST delete ALL stale/merged rows even when concurrent UPDATE/PLAYER_SQL moves ctid (got stranded {remaining})",
            )

    # ------------------------------------------------------------------
    # 7. PN-69 P1 regression: Pass 1 PO_vs_PO cross-identity split +
    #    same-run Pass 3 merge MUST NOT wipe protected CONFLICTING_FIRST_Z_GRADE!
    # ------------------------------------------------------------------
    def test_pn69_po_vs_po_split_plus_same_run_pass3_retains_conflicting_first_z(self):
        from vega.panna import ownership

        self._reset_data()
        seed = self._seed_pitchapi_world()
        pq_lu = self._empty_lu()
        run_id = self._mk_power_run(2025, "p2c_p1_split_pass3")

        with self.db.transaction():
            t_h = self._mk_team("SplitP3 Home", "ENG", "ot_sp3_h", pitch_key="t_sp3_h")
            t_o = self._mk_team("SplitP3 Opp", "ENG", "ot_sp3_o", pitch_key="t_sp3_o")
            # Hijacked PO_vs_PO pair: p_c (loser in Pass 3) + p_d (survivor in Pass 3, has TM anchor + more facts)
            p_c = self._mk_player(
                "Target Victim", date(1999, 5, 5), "ENG",
                pitch_key="p_sp3_c", opta_key="op_sp3_kh", pa_names=("Target Victim",),
            )
            p_d = self._mk_player(
                "Target Victim", date(1999, 5, 5), "ENG",
                pitch_key="p_sp3_d", opta_key="op_sp3_kv",
                tm_key="990301", tm_name="Target Victim", tm_dob=date(1999, 5, 5),
                pa_names=("Target Victim",),
            )
            # Adoption target for hijacker k_h (already has its own published first_z=1.90 on m_kh!)
            p_adopt = self._mk_player(
                "Hijacker Old", date(1992, 1, 1), "ENG",
                pitch_key="p_sp3_adopt", pa_names=("Hijacker Old",),
            )

            # 3 shared attested PitchAPI matches on shirt #10 -> triggers Pass 1 PO_vs_PO detach AND same-run Pass 3 merge (p_c -> p_d)!
            for k in range(3):
                m = self._mk_match(seed["ed_epl"], 2025, date(2025, 10, 1 + k), t_h, t_o, pitch_key=f"m_sp3_sh_{k}", opta_key=f"om_sp3_sh_{k}")
                self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m, t_h, m, t_o))
                for pid in (p_c, p_d):
                    self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,10)", (m, t_h, pid))
                    self.db.execute("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_h, pid))
                self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_h, p_d))
                _emit_lineup_match(pq_lu, f"om_sp3_sh_{k}", "ot_sp3_h", "ot_sp3_o", [("op_sp3_kv", "Target Victim", 10, True, 90)])

            # 1 k_h-only Opta match m_kh where Pass 1 splits (p_c -> p_adopt) AND both hold differing first_z (0.40 vs 1.90)!
            m_kh = self._mk_match(seed["ed_epl"], 2025, date(2025, 10, 20), t_h, t_o, opta_key="om_sp3_kh_only", source="opta")
            self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m_kh, t_h, m_kh, t_o))
            self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,7)", (m_kh, t_h, p_c))
            self.db.execute("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m_kh, t_h, p_c))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m_kh, t_h, p_c))
            _emit_lineup_match(pq_lu, "om_sp3_kh_only", "ot_sp3_h", "ot_sp3_o", [("op_sp3_kh", "Hijacker Old", 7, True, 90)])
            self.db.execute(
                "INSERT INTO agg.player_match_grades(season_id, match_id, player_id, award_season, team_id, role, minutes, z, first_z, run_id) VALUES (2025,%s,%s,2025,%s,'midfielder',90,0.40,0.40,%s),(2025,%s,%s,2025,%s,'midfielder',90,1.90,1.90,%s)",
                (m_kh, p_c, t_h, run_id, m_kh, p_adopt, t_h, run_id),
            )

        with tempfile.TemporaryDirectory() as td, psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            p_pl = _write_parquet(
                Path(td), "bio.parquet",
                {
                    "player_id": ["op_sp3_kh", "op_sp3_kv"],
                    "player_name": ["Hijacker Old", "Target Victim"],
                    "first_name": ["Hijacker", "Target"],
                    "last_name": ["Old", "Victim"],
                    "dob": ["1992-01-01", "1999-05-05"],
                    "nationality": ["England", "England"],
                },
            )
            p_lu = _write_parquet(Path(td), "lu.parquet", pq_lu)
            self.db.execute("SET ROLE vega_collect")
            try:
                res = ownership.repair_player_ownership(
                    self.db, calc_conn=calc_conn, opta_players_path=p_pl, opta_lineups_path=p_lu, scratch_dir=Path(td),
                )
            finally:
                self.db.execute("RESET ROLE")

            self.assertEqual(res["hijacks_po_detached"], 1, res)
            self.assertEqual(res["hijacks_adopted_existing"], 1, res)
            self.assertEqual(res["dual_pitchapi_merged"], 1, res)
            self.assertEqual(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_c,)).fetchone()[0], p_d)
            self.assertTrue(
                self.db.execute("SELECT EXISTS (SELECT 1 FROM ops.identity_review WHERE reason='CONFLICTING_FIRST_Z_GRADE')").fetchone()[0],
                "Cross-identity split on m_kh MUST record CONFLICTING_FIRST_Z_GRADE",
            )
            grades_kh = self.db.execute(
                "SELECT player_id, round(first_z::numeric, 2)::float8 FROM agg.player_match_grades WHERE match_id=%s ORDER BY player_id",
                (m_kh,),
            ).fetchall()
            self.assertEqual(
                grades_kh,
                sorted([(p_c, 0.40), (p_adopt, 1.90)]),
                f"PN-69 P1: Step 2b MUST NOT delete p_c's cross-identity protected first_z=0.40 when Pass 3 merges p_c->p_d in the same run: {grades_kh}",
            )

            # Second idempotent run after _ownership_agg_pending was drained MUST STILL preserve BOTH protected grades!
            self.db.execute("SET ROLE vega_collect")
            try:
                res2 = ownership.repair_player_ownership(
                    self.db, calc_conn=calc_conn, opta_players_path=p_pl, opta_lineups_path=p_lu, scratch_dir=Path(td),
                )
            finally:
                self.db.execute("RESET ROLE")
            self.assertEqual(res2["status"], "ok", res2)
            grades_kh_r2 = self.db.execute(
                "SELECT player_id, round(first_z::numeric, 2)::float8 FROM agg.player_match_grades WHERE match_id=%s ORDER BY player_id",
                (m_kh,),
            ).fetchall()
            self.assertEqual(
                grades_kh_r2,
                sorted([(p_c, 0.40), (p_adopt, 1.90)]),
                f"PN-69 P1: Subsequent rerun MUST STILL preserve cross-identity protected first_z while review is pending: {grades_kh_r2}",
            )

    # ------------------------------------------------------------------
    # 8. PN-72 (Phase 2d): opta_fixtures.parquet (match_id, competition)
    #    fallback unblocks 0-provider_id competitions (Salah AFCON),
    #    unions alongside stale core.provider_ids & normalizes slugs,
    #    supports remote discovery with ephemeral cleanup + int match_id,
    #    and fails closed on missing events_Tunisian_Ligue_1.parquet or
    #    corrupt/schema-less/malicious opta_fixtures.parquet!
    # ------------------------------------------------------------------
    def test_pn72_opta_fixtures_comp_fallback_unblocks_zero_provider_id_and_fails_closed(self):
        import shutil
        from vega.panna import ownership
        from vega.panna import sync as panna_sync

        self._reset_data()
        seed = self._seed_pitchapi_world()
        pq_lu = self._empty_lu()

        with self.db.transaction():
            # Competition 1: AFCON PitchAPI row with ZERO opta provider_ids (exact prod comp_id=240 Salah bug!)
            c_afcon_no_opta = self.db.execute(
                "INSERT INTO core.competitions(name, kind, tier) VALUES ('Coupe d’Afrique des nations 2021', 'international', 1) RETURNING id"
            ).fetchone()[0]
            ed_afcon = self.db.execute(
                "INSERT INTO core.competition_seasons(competition_id, season_id) VALUES (%s, 2025) RETURNING id",
                (c_afcon_no_opta,),
            ).fetchone()[0]

            # Competition 2: Copa del Rey with STALE opta provider_id -> fixture fallback MUST union alongside it!
            self.db.execute("INSERT INTO core.countries(code, name_fr) VALUES ('ESP', 'Espagne') ON CONFLICT DO NOTHING")
            c_cdr = self.db.execute(
                "INSERT INTO core.competitions(name, country_code, kind, tier) VALUES ('Coupe du Roi', 'ESP', 'cup', 1) RETURNING id"
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('competition', 'opta', 'Stale_Copa_Key', %s, true)",
                (c_cdr,),
            )
            ed_cdr = self.db.execute(
                "INSERT INTO core.competition_seasons(competition_id, season_id) VALUES (%s, 2025) RETURNING id",
                (c_cdr,),
            ).fetchone()[0]

            # Competition 3: Tunisian Ligue 1 (genuinely absent from opta-latest events_*.parquet -> MUST fail closed!)
            c_tun = self.db.execute(
                "INSERT INTO core.competitions(name, kind, tier) VALUES ('Tunisian Ligue 1', 'league', 3) RETURNING id"
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('competition', 'opta', 'Tunisian_Ligue_1', %s, true)",
                (c_tun,),
            )
            ed_tun = self.db.execute(
                "INSERT INTO core.competition_seasons(competition_id, season_id) VALUES (%s, 2025) RETURNING id",
                (c_tun,),
            ).fetchone()[0]

            # Competition 4: Zero opta provider_ids + NULL/path-traversal competition in opta_fixtures -> MUST fail closed!
            c_bad = self.db.execute(
                "INSERT INTO core.competitions(name, kind, tier) VALUES ('Bad Comp Zero Opta', 'cup', 3) RETURNING id"
            ).fetchone()[0]
            ed_bad = self.db.execute(
                "INSERT INTO core.competition_seasons(competition_id, season_id) VALUES (%s, 2025) RETURNING id",
                (c_bad,),
            ).fetchone()[0]

            # Competition 5: Existing valid core.provider_ids='AFCON' (proves zero regression when opta_fixtures is missing/corrupt!)
            c_afcon_with_opta = self.db.execute(
                "INSERT INTO core.competitions(name, kind, tier) VALUES ('Africa Cup of Nations Linked', 'international', 1) RETURNING id"
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('competition', 'opta', 'AFCON', %s, true)",
                (c_afcon_with_opta,),
            )
            ed_afcon_linked = self.db.execute(
                "INSERT INTO core.competition_seasons(competition_id, season_id) VALUES (%s, 2025) RETURNING id",
                (c_afcon_with_opta,),
            ).fetchone()[0]

            t_liv = self._mk_team("P2D Liverpool", "ENG", "ot_p2d_liv", pitch_key="t_p2d_liv")
            t_opp = self._mk_team("P2D Arsenal", "ENG", "ot_p2d_ars", pitch_key="t_p2d_ars")
            t_egy = self._mk_team("P2D Egypt", "EGY", "ot_p2d_egy", is_national=True)
            t_zim = self._mk_team("P2D Zimbabwe", "ZIM", "ot_p2d_zim", is_national=True)
            p_trez = self._mk_player("Trezeguet P2D", date(1994, 10, 1), "EGY", opta_key="op_p2d_trez")

            def _seed_pair(tag, v_name, v_dob, h_name, h_dob, shirt_v, shirt_h, ed_j, omid_j, ev_ids, day_off):
                pc = self._mk_player(
                    v_name, v_dob, "EGY",
                    pitch_key=f"p_p2d_{tag}_c", opta_key=f"op_p2d_{tag}_kh",
                    tm_key=f"7200{day_off}", tm_name=v_name, tm_dob=v_dob,
                    pa_names=(v_name,),
                )
                pd = self._mk_player(v_name, v_dob, "EGY", opta_key=f"op_p2d_{tag}_kv")
                for k in range(3):
                    m = self._mk_match(
                        seed["ed_epl"], 2025, date(2025, 9, 1 + day_off * 3 + k),
                        t_liv, t_opp, pitch_key=f"m_p2d_{tag}_{k}", opta_key=f"om_p2d_{tag}_{k}",
                    )
                    self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m, t_liv, m, t_opp))
                    for pid in (pc, pd):
                        self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,%s)", (m, t_liv, pid, shirt_v))
                        self.db.execute("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_liv, pid))
                    self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_liv, pd))
                    _emit_lineup_match(pq_lu, f"om_p2d_{tag}_{k}", "ot_p2d_liv", "ot_p2d_ars", [(f"op_p2d_{tag}_kv", v_name, shirt_v, True, 90)])
                # Pure match_actions Opta-owned joint match (needs_ma=True, needs_ev=False, needs_sh=False!)
                mj = self._mk_match(ed_j, 2025, date(2025, 12, 10 + day_off), t_egy, t_zim, opta_key=omid_j, source="opta")
                self.db.execute("INSERT INTO ops.family_provenance(match_id, family, provider) VALUES (%s,'summary','opta'),(%s,'events','opta'),(%s,'shots','opta'),(%s,'lineups','opta'),(%s,'player_stats','opta')", (mj,) * 5)
                self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (mj, t_egy, mj, t_zim))
                self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,false,%s),(2025,%s,%s,%s,true,%s),(2025,%s,%s,%s,true,7)", (mj, t_egy, pc, shirt_h, mj, t_egy, pd, shirt_v, mj, t_egy, p_trez))
                self.db.execute("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,15),(2025,%s,%s,%s,75),(2025,%s,%s,%s,90)", (mj, t_egy, pc, mj, t_egy, pd, mj, t_egy, p_trez))
                self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,15),(2025,%s,%s,%s,75)", (mj, t_egy, pc, mj, t_egy, pd))
                _emit_lineup_match(
                    pq_lu, omid_j, "ot_p2d_egy", "ot_p2d_zim",
                    [(f"op_p2d_{tag}_kh", h_name, shirt_h, False, 15), (f"op_p2d_{tag}_kv", v_name, shirt_v, True, 75), ("op_p2d_trez", "Trezeguet P2D", 7, True, 90)],
                )
                self.db.execute(
                    """INSERT INTO core.match_actions(season_id, match_id, ordinal, event_id, team_id, player_id, type_code, period_code, minute, second, outcome_code, x, y)
                       VALUES (2025,%s,0,%s,%s,%s,1,1,10,5,1,50.0,50.0),
                              (2025,%s,1,%s,%s,%s,1,1,20,10,1,60.0,40.0),
                              (2025,%s,2,%s,%s,%s,1,2,82,12,1,80.0,20.0)""",
                    (mj, ev_ids[0], t_egy, p_trez, mj, ev_ids[1], t_egy, pc, mj, ev_ids[2], t_egy, pc),
                )
                return pc, pd, mj

            p1_c, p1_d, m1 = _seed_pair("af", "Mohamed Salah", date(1992, 6, 15), "Salah Mohsen", date(1998, 9, 1), 11, 9, ed_afcon, "om_p2d_joint_afcon", (72001, 72002, 72003), 0)
            p2_c, p2_d, m2 = _seed_pair("cdr", "Carlos Romero", date(1996, 4, 2), "Cesar Romero", date(1999, 7, 11), 12, 14, ed_cdr, "om_p2d_joint_cdr", (72101, 72102, 72103), 1)
            p3_c, p3_d, m3 = _seed_pair("tun", "Youssef Msakni", date(1990, 10, 28), "Yassine Msakni", date(2001, 3, 5), 15, 16, ed_tun, "om_p2d_joint_tun", (72201, 72202, 72203), 2)
            p4_c, p4_d, m4 = _seed_pair("bad", "Tarek Hamed", date(1988, 10, 24), "Tamer Hamed", date(2000, 8, 9), 17, 18, ed_bad, "om_p2d_joint_bad", (72301, 72302, 72303), 3)
            p5_c, p5_d, m5 = _seed_pair("lnk", "Ahmed Hegazi", date(1991, 1, 25), "Adel Hegazi", date(2002, 2, 14), 19, 20, ed_afcon_linked, "om_p2d_joint_afcon_lnk", (72401, 72402, 72403), 4)

        with tempfile.TemporaryDirectory() as td, psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            td_path = Path(td)
            p_pl = _write_parquet(
                td_path, "opta_players.parquet",
                {
                    "player_id": [
                        "op_p2d_af_kh", "op_p2d_af_kv",
                        "op_p2d_cdr_kh", "op_p2d_cdr_kv",
                        "op_p2d_tun_kh", "op_p2d_tun_kv",
                        "op_p2d_bad_kh", "op_p2d_bad_kv",
                        "op_p2d_lnk_kh", "op_p2d_lnk_kv",
                    ],
                    "player_name": [
                        "Salah Mohsen", "Mohamed Salah",
                        "Cesar Romero", "Carlos Romero",
                        "Yassine Msakni", "Youssef Msakni",
                        "Tamer Hamed", "Tarek Hamed",
                        "Adel Hegazi", "Ahmed Hegazi",
                    ],
                    "first_name": ["Salah", "Mohamed", "Cesar", "Carlos", "Yassine", "Youssef", "Tamer", "Tarek", "Adel", "Ahmed"],
                    "last_name": ["Mohsen", "Salah", "Romero", "Romero", "Msakni", "Msakni", "Hamed", "Hamed", "Hegazi", "Hegazi"],
                    "dob": [
                        "1998-09-01", "1992-06-15",
                        "1999-07-11", "1996-04-02",
                        "2001-03-05", "1990-10-28",
                        "2000-08-09", "1988-10-24",
                        "2002-02-14", "1991-01-25",
                    ],
                    "nationality": ["Egypt"] * 10,
                },
            )
            p_lu = _write_parquet(td_path, "opta_lineups.parquet", pq_lu)

            def _write_actions(dest: Path, fname: str, omids_rows: list[tuple[str, str, int, int, int]]):
                m_col, t_col, p_col, e_col, min_col = [], [], [], [], []
                for omid, tag, e0, e1, e2 in omids_rows:
                    m_col.extend([omid, omid, omid])
                    t_col.extend(["ot_p2d_egy", "ot_p2d_egy", "ot_p2d_egy"])
                    p_col.extend(["op_p2d_trez", f"op_p2d_{tag}_kv", f"op_p2d_{tag}_kh"])
                    e_col.extend([float(e0), float(e1), float(e2)])
                    min_col.extend([10.0, 20.0, 82.0])
                n = len(m_col)
                return _write_parquet(
                    dest, fname,
                    {
                        "match_id": m_col,
                        "team_id": t_col,
                        "player_id": p_col,
                        "event_id": e_col,
                        "type_id": [1.0] * n,
                        "period_id": [1.0] * n,
                        "minute": min_col,
                        "second": [5.0] * n,
                        "outcome": [1.0] * n,
                        "x": [50.0] * n,
                        "y": [50.0] * n,
                        "end_x": [55.0] * n,
                        "end_y": [50.0] * n,
                        "qualifier_json": ["{}"] * n,
                    },
                )

            p_ev_afcon = _write_actions(
                td_path, "events_AFCON.parquet",
                [("om_p2d_joint_afcon", "af", 72001, 72002, 72003), ("om_p2d_joint_afcon_lnk", "lnk", 72401, 72402, 72403)],
            )
            p_ev_cdr = _write_actions(
                td_path, "events_Copa_del_Rey.parquet",
                [("om_p2d_joint_cdr", "cdr", 72101, 72102, 72103)],
            )
            # Deliberately NO events_Tunisian_Ligue_1.parquet!

            # 1. Fail-closed checks when opta_fixtures.parquet is missing / corrupt / lacks 'competition' column:
            #    Pair 5 (linked core.provider_ids='AFCON') MUST still resolve; Pairs 1..4 MUST fail closed without error!
            for bad_case in ("missing", "corrupt", "no_comp_col"):
                sub = td_path / f"case_{bad_case}"
                sub.mkdir()
                shutil.copy2(p_ev_afcon, sub / "events_AFCON.parquet")
                shutil.copy2(p_ev_cdr, sub / "events_Copa_del_Rey.parquet")
                if bad_case == "corrupt":
                    (sub / "opta_fixtures.parquet").write_bytes(b"NOT_A_PARQUET_FILE")
                elif bad_case == "no_comp_col":
                    _write_parquet(sub, "opta_fixtures.parquet", {"match_id": ["om_p2d_joint_afcon"], "season": ["2025"]})
                self.db.execute("SET ROLE vega_collect")
                try:
                    dry_bad = ownership.repair_player_ownership(
                        self.db, calc_conn=calc_conn, opta_players_path=p_pl, opta_lineups_path=p_lu, scratch_dir=sub, dry_run=True,
                    )
                finally:
                    self.db.execute("RESET ROLE")
                self.assertEqual(dry_bad["hijacks_found"], 5, f"{bad_case}: {dry_bad}")
                self.assertEqual(dry_bad["hijacks_joint_resolved_parquet"], 1, f"{bad_case} must keep core.provider_ids AFCON working: {dry_bad}")
                self.assertEqual(dry_bad["hijacks_deferred_joint_facts"], 4, f"{bad_case} must fail closed on 0-provider_id pairs: {dry_bad}")

            # 2. Write opta_fixtures.parquet with AFCON, spaced "Copa del Rey", Tunisian_Ligue_1, and malicious/NULL bad comp!
            p_fx = _write_parquet(
                td_path, "opta_fixtures.parquet",
                {
                    "match_id": ["om_p2d_joint_afcon", "om_p2d_joint_cdr", "om_p2d_joint_tun", "om_p2d_joint_bad", "om_p2d_joint_bad", "om_p2d_joint_bad", "om_p2d_unrelated"],
                    "competition": ["AFCON", " Copa del Rey ", "Tunisian_Ligue_1", "../events_AFCON", None, "   ", "EPL"],
                    "season": ["2025"] * 7,
                },
            )

            # 2a. Remote opta-latest path (allow_remote=True via opta_players_path=None, opta_lineups_path=None):
            #     verifies SINGLE release discovery for joint parquets, ephemeral download cleanup, and fail-closed on absent remote Tunisian_Ligue_1!
            remote_scratch = td_path / "remote_scratch"
            remote_scratch.mkdir()
            remote_assets = [
                {"release_tag": "opta-latest", "name": "opta_players.parquet", "url": "https://fake/opta_players.parquet"},
                {"release_tag": "opta-latest", "name": "opta_lineups.parquet", "url": "https://fake/opta_lineups.parquet"},
                {"release_tag": "opta-latest", "name": "opta_fixtures.parquet", "url": "https://fake/opta_fixtures.parquet"},
                {"release_tag": "opta-latest", "name": "events_AFCON.parquet", "url": "https://fake/events_AFCON.parquet"},
                {"release_tag": "opta-latest", "name": "events_Copa_del_Rey.parquet", "url": "https://fake/events_Copa_del_Rey.parquet"},
                # events_Tunisian_Ligue_1.parquet intentionally absent from opta-latest release assets!
            ]
            local_asset_map = {
                "opta_players.parquet": p_pl,
                "opta_lineups.parquet": p_lu,
                "opta_fixtures.parquet": p_fx,
                "events_AFCON.parquet": p_ev_afcon,
                "events_Copa_del_Rey.parquet": p_ev_cdr,
            }
            discover_calls = [0]
            materialized_names: list[str] = []

            def _fake_discover(token=None, releases=("opta-latest", "fbref-latest", "understat-latest")):
                discover_calls[0] += 1
                return [a for a in remote_assets if a["release_tag"] in releases]

            def _fake_materialize(asset, scratch_dir, token=None):
                materialized_names.append(asset["name"])
                tmp_p = Path(scratch_dir) / f"opta-latest__{asset['name']}.tmp"
                shutil.copy2(local_asset_map[asset["name"]], tmp_p)
                return tmp_p, True

            self.db.execute("SET ROLE vega_collect")
            try:
                with patch.object(ownership, "discover_github_assets", side_effect=_fake_discover), \
                        patch.object(panna_sync, "_materialize_ephemeral", side_effect=_fake_materialize):
                    dry_remote = ownership.repair_player_ownership(
                        self.db, calc_conn=calc_conn, scratch_dir=remote_scratch, dry_run=True,
                    )
            finally:
                self.db.execute("RESET ROLE")

            self.assertEqual(dry_remote["hijacks_found"], 5, dry_remote)
            self.assertEqual(dry_remote["hijacks_joint_resolved_parquet"], 3, f"Remote opta_fixtures fallback MUST unblock AFCON + Copa del Rey + linked AFCON: {dry_remote}")
            self.assertEqual(dry_remote["hijacks_deferred_joint_facts"], 2, f"Tunisian_Ligue_1 + bad comp MUST fail closed: {dry_remote}")
            self.assertIn("opta_fixtures.parquet", materialized_names)
            self.assertIn("events_AFCON.parquet", materialized_names)
            self.assertIn("events_Copa_del_Rey.parquet", materialized_names)
            # 2 calls upfront (opta_players + opta_lineups via _materialize_asset_if_needed) + AT MOST 1 shared call for fixtures + events!
            self.assertLessEqual(discover_calls[0], 3, f"Joint parquets must share opta-latest discovery cache (got {discover_calls[0]} calls)")
            self.assertEqual(list(remote_scratch.iterdir()), [], "All ephemeral downloaded parquets MUST be unlinked after scan")

            # 2b. Verify int64 & double-encoded float64 match_id + weird/NULL/control-char competition handling in _scan_opta_fixtures_comp_codes!
            p_fx_int = td_path / "fx_int.parquet"
            pq.write_table(
                pa.table({
                    "match_id": pa.array([90012345, 90012346, 90012347, 90012348], type=pa.int64()),
                    "competition": pa.array(["AFCON", "DFB-Pokal", "a\nb", "../bad"]),
                }),
                p_fx_int,
            )
            self.assertEqual(
                ownership._scan_opta_fixtures_comp_codes(p_fx_int, {"90012345", "90012346", "90012347", "90012348"}),
                {"90012345": ["AFCON"], "90012346": ["DFB_Pokal"]},
            )
            p_fx_dbl = td_path / "fx_dbl.parquet"
            pq.write_table(
                pa.table({
                    "match_id": pa.array([90012345.0, float("nan")], type=pa.float64()),
                    "competition": pa.array(["Intl_Friendlies", "AFCON"]),
                }),
                p_fx_dbl,
            )
            self.assertEqual(
                ownership._scan_opta_fixtures_comp_codes(p_fx_dbl, {"90012345"}),
                {"90012345": ["Intl_Friendlies"]},
            )

            # 3. Live apply with local scratch_dir (containing opta_fixtures.parquet + events_AFCON + events_Copa_del_Rey):
            self.db.execute("SET ROLE vega_collect")
            try:
                res = ownership.repair_player_ownership(
                    self.db, calc_conn=calc_conn, opta_players_path=p_pl, opta_lineups_path=p_lu, scratch_dir=td_path, dry_run=False,
                )
            finally:
                self.db.execute("RESET ROLE")

            self.assertEqual(res["hijacks_repaired"], 3, res)
            self.assertEqual(res["hijacks_joint_resolved_parquet"], 3, res)
            self.assertEqual(res["hijacks_deferred_joint_facts"], 2, res)

            # Pair 1 (Salah AFCON, 0 opta provider_ids on competition): repaired & exact match_actions attribution!
            h1_pid = self.db.execute("SELECT entity_id FROM core.provider_ids WHERE entity_type='player' AND provider='opta' AND provider_key='op_p2d_af_kh' AND is_current").fetchone()[0]
            self.assertNotEqual(h1_pid, p1_c)
            self.assertEqual(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p1_d,)).fetchone()[0], p1_c)
            self.assertEqual(
                self.db.execute("SELECT event_id, player_id FROM core.match_actions WHERE season_id=2025 AND match_id=%s ORDER BY event_id", (m1,)).fetchall(),
                [(72001, p_trez), (72002, p1_c), (72003, h1_pid)],
            )

            # Pair 2 (Copa del Rey, stale provider_id unioned with normalized "Copa del Rey" -> "Copa_del_Rey"): repaired!
            h2_pid = self.db.execute("SELECT entity_id FROM core.provider_ids WHERE entity_type='player' AND provider='opta' AND provider_key='op_p2d_cdr_kh' AND is_current").fetchone()[0]
            self.assertNotEqual(h2_pid, p2_c)
            self.assertEqual(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p2_d,)).fetchone()[0], p2_c)
            self.assertEqual(
                self.db.execute("SELECT event_id, player_id FROM core.match_actions WHERE season_id=2025 AND match_id=%s ORDER BY event_id", (m2,)).fetchall(),
                [(72101, p_trez), (72102, p2_c), (72103, h2_pid)],
            )

            # Pair 3 (Tunisian_Ligue_1 absent from release assets) & Pair 4 (malicious/NULL comp): strictly fail-closed!
            self.assertIsNone(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p3_d,)).fetchone()[0])
            self.assertIsNone(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p4_d,)).fetchone()[0])
            self.assertEqual(
                self.db.execute("SELECT event_id, player_id FROM core.match_actions WHERE season_id=2025 AND match_id=%s ORDER BY event_id", (m3,)).fetchall(),
                [(72201, p_trez), (72202, p3_c), (72203, p3_c)],
            )
            self.assertEqual(
                self.db.execute("SELECT event_id, player_id FROM core.match_actions WHERE season_id=2025 AND match_id=%s ORDER BY event_id", (m4,)).fetchall(),
                [(72301, p_trez), (72302, p4_c), (72303, p4_c)],
            )
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM ops.identity_review WHERE reason='UNSEPARABLE_JOINT_MATCH_FACTS' AND context LIKE '%missing_actions_parquet%'").fetchone()[0],
                2,
                "Tunisian_Ligue_1 and bad-comp pairs MUST record missing_actions_parquet deferral reviews",
            )


if __name__ == "__main__":
    unittest.main()
