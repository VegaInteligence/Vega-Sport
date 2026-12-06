"""End-to-end Round 2 adversarial regression tests for Phase 2 player ownership & Opta writers (GH #341 / VI-188).

Written FIRST (before implementing Round 2 fixes) per AGENTS.md testing discipline.
Covers every Round 2 P0, P1, and P2 finding for ownership.py, ingest.py, __main__.py,
197_phase2_player_ownership_and_redirects.sql, and open_matchday_restore.py:
  1. R2-P0-1: Pass 1 historical Opta key joint-match classification, affirmative opta_player_key
     reclassification, unique review keys, and zero external-table moves during hijack split.
  2. R2-P0-2 + Fable P1 #2 + Astra P2: Pass 2 starters-only substitute guard, affirmative source-key
     protection (AFFIRMATIVE_SOURCE_KEY_CONFLICT), locked live family_provenance gate across ALL shared
     tables, TOCTOU actor race protection, and Opta-owned different-shirt correction.
  3. R2-P0-3: History dedup preserves conflicting non-NULL factual payloads (CONFLICTING_HISTORY_VALUE),
     coalesces NULL payloads on compatible collisions, and generic FK dedup honors partial index predicates.
  4. Fable P1 #1 + Astra Aggregate Recovery + Fable P2: Durable _ownership_agg_pending journal surviving
     mid-run crash/retry, post-purge ops.dirty_scopes re-queue, adopted hijacker scope collection,
     --mode status filtering, and CLI fail-fast without agg DELETE privilege.
  5. Fable P1 #3: Pass 3 merge preserves PitchAPI-origin lineup_players & full player_match_stats when
     P_only loses to PO while keeping Opta xMetrics.
  6. Astra P1 Player Identity, Adoption, Residual Facts, Native Handles, & P2s: Pass 4 slot/raw-app/DOB
     guards, PitchAPI entity_names & locked FOR UPDATE adoption re-verification, FBref/Understat/advanced/
     half-stats merge & previously-merged residual sweep, retired-PitchAPI native handle preservation,
     196 DDL ordering & comment hygiene, deadlock retry + error resilience, and dry-run Pass 3 projection.
  7. Astra P1 Opta Daily Writers: load_events/load_shot_events allow_retired_replay=False default +
     PitchAPI provenance protection when True, and FOR NO KEY UPDATE + exact (omid, vmid) is_current
     verification across load_lineups, load_player_stats (+ team_agg), load_xmetrics (+ team_xg),
     load_shot_aggregates, load_events, and load_shot_events.

Run against disposable local PostgreSQL 18.3:
  VEGA_V2_PANNADATA_E2E_DSN=postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_pannadata_e2e \\
    PYTHONPATH=backend:backend/tests python3 -m unittest -v test_panna_phase2_ownership_r2_e2e
"""

from contextlib import redirect_stdout
from datetime import date, datetime, timezone
import io
import json
import os
from pathlib import Path
import re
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
_write_parquet = _native_mod._write_parquet

DSN = os.environ.get("VEGA_V2_PANNADATA_E2E_DSN")


def _emit_lineup_match(
    pq_lu: dict[str, list],
    omid: str,
    hotid: str,
    aotid: str,
    h_rows: list[tuple[str, str, int, bool, int]],
    *,
    home_extra_subs: int = 0,
):
    """Emit a full >=11-per-side attested match into pq_lu; optionally add explicit substitutes."""
    for opid, pn, sh, st, mins in h_rows:
        pq_lu["match_id"].append(omid)
        pq_lu["team_id"].append(hotid)
        pq_lu["player_id"].append(opid)
        pq_lu["player_name"].append(pn)
        pq_lu["shirt_number"].append(sh)
        pq_lu["is_starter"].append(st)
        pq_lu["minutes_played"].append(mins)
        pq_lu["formation_place"].append(5 if st else None)
    for fi in range(max(0, 11 - len(h_rows))):
        pq_lu["match_id"].append(omid)
        pq_lu["team_id"].append(hotid)
        pq_lu["player_id"].append(f"op_r2_fh_{omid}_{fi}")
        pq_lu["player_name"].append(f"FH{fi}")
        pq_lu["shirt_number"].append(40 + fi)
        pq_lu["is_starter"].append(True)
        pq_lu["minutes_played"].append(90)
        pq_lu["formation_place"].append(fi + 1)
    for si in range(home_extra_subs):
        pq_lu["match_id"].append(omid)
        pq_lu["team_id"].append(hotid)
        pq_lu["player_id"].append(f"op_r2_fsub_{omid}_{si}")
        pq_lu["player_name"].append(f"FSub{si}")
        pq_lu["shirt_number"].append(70 + si)
        pq_lu["is_starter"].append(False)
        pq_lu["minutes_played"].append(12)
        pq_lu["formation_place"].append(None)
    for fi in range(11):
        pq_lu["match_id"].append(omid)
        pq_lu["team_id"].append(aotid)
        pq_lu["player_id"].append(f"op_r2_fa_{omid}_{fi}")
        pq_lu["player_name"].append(f"FA{fi}")
        pq_lu["shirt_number"].append(50 + fi)
        pq_lu["is_starter"].append(True)
        pq_lu["minutes_played"].append(90)
        pq_lu["formation_place"].append(fi + 1)


@unittest.skipUnless(
    DSN and psycopg is not None and pa is not None and pq is not None,
    "Set VEGA_V2_PANNADATA_E2E_DSN with psycopg+pyarrow installed to run Round 2 ownership E2E",
)
class PannaPhase2OwnershipR2E2ETest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from template_base import is_disposable_local_dsn

        if not is_disposable_local_dsn(DSN):
            raise RuntimeError("Disposable local test database required")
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

    def _mk_team(self, name: str, cc: str, opta_key: str) -> int:
        self.db.execute("INSERT INTO core.countries(code, name_fr) VALUES (%s, %s) ON CONFLICT DO NOTHING", (cc, cc))
        tid = self.db.execute(
            "INSERT INTO core.teams(name, country_code, is_national) VALUES (%s, %s, false) RETURNING id",
            (name, cc),
        ).fetchone()[0]
        self.db.execute(
            "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('team', 'opta', %s, %s, true)",
            (opta_key, tid),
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
        hist_opta_keys: tuple[str, ...] = (),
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
        for hk in hist_opta_keys:
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('player', 'opta', %s, %s, false)",
                (hk, pid),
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

    # ------------------------------------------------------------------
    # 1. R2-P0-1: Pass 1 historical Opta keys + stamped key + external facts
    # ------------------------------------------------------------------
    def test_r2_p0_1_pass1_historical_opta_key_joint_and_external_facts(self):
        from vega.panna.ownership import repair_player_ownership

        self._reset_data()
        seed = self._seed_pitchapi_world()
        pq_lu = self._empty_lu()

        with self.db.transaction():
            t_club = self._mk_team("R2 P01 Club", "ENG", "ot_r2_p01_c")
            t_nat = self._mk_team("R2 P01 Nat", "MLI", "ot_r2_p01_n")
            t_opp = self._mk_team("R2 P01 Opp", "ENG", "ot_r2_p01_o")

            # Pair A: Historical Opta key on victim identifies joint match -> MUST defer!
            p_mam_c = self._mk_player(
                "Mamadou Sangaré", date(2002, 6, 26), "MLI",
                pitch_key="p_r2mamc", opta_key="op_r2_mus",
                tm_key="920101", tm_name="Mamadou Sangaré", tm_dob=date(2002, 6, 26),
                pa_names=("Mamadou Sangaré",),
            )
            p_mam_d = self._mk_player(
                "M. Sangaré", date(2002, 6, 26), "MLI",
                opta_key="op_r2_mam", hist_opta_keys=("op_r2_mam_older",),
            )
            # Pre-seed an unrelated review under raw 'op_r2_mus' to prove unique review key!
            self.db.execute(
                """INSERT INTO ops.identity_review(entity_type, provider, provider_key, provider_name, candidate_entity_ids, reason, status)
                   VALUES ('player', 'opta', 'op_r2_mus', 'Existing Review', ARRAY[%s], 'PREEXISTING_REASON', 'pending')""",
                (p_mam_c,),
            )

            # Pair B: Affirmative opta_player_key <> k_h on kh_only_mid -> treated as joint/ambiguous & deferred!
            p_st_c = self._mk_player(
                "Ahmed Hassan", date(1993, 3, 5), "EGY",
                pitch_key="p_r2ahmc", opta_key="op_r2_st_h",
                tm_key="920102", tm_name="Ahmed Hassan", tm_dob=date(1993, 3, 5),
                pa_names=("Ahmed Hassan",),
            )
            p_st_d = self._mk_player("A. Hassan", date(1993, 3, 5), "EGY", opta_key="op_r2_st_v")

            # Pair C: Clean hijack repair -> Opta facts move, but external fbref/understat/international_goals MUST stay on victim c_pid!
            p_sal_c = self._mk_player(
                "Salah Mohsen", date(1992, 6, 15), "EGY",
                pitch_key="p_r2salc", opta_key="op_r2_moh",
                tm_key="920103", tm_name="Mohamed Salah", tm_dob=date(1992, 6, 15),
                pa_names=("Mohamed Salah",),
            )
            p_sal_d = self._mk_player("Mohamed Salah", date(1992, 6, 15), "EGY", opta_key="op_r2_sal")
            # Pre-seed unrelated review under raw 'op_r2_sal' to verify unique unattested_hijack key
            self.db.execute(
                """INSERT INTO ops.identity_review(entity_type, provider, provider_key, provider_name, candidate_entity_ids, reason, status)
                   VALUES ('player', 'opta', 'op_r2_sal', 'Existing Sal Review', ARRAY[%s], 'PREEXISTING_SAL', 'pending')""",
                (p_sal_c,),
            )

            # 3 attested club matches for all 3 pairs
            for k in range(3):
                m = self.db.execute(
                    "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, %s, 'finished', %s, %s, 2, 0, 'pitchapi') RETURNING id",
                    (seed["ed_epl"], date(2025, 10, 1 + k), t_club, t_opp),
                ).fetchone()[0]
                self.db.execute(
                    "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match', 'opta', %s, %s, true), ('match', 'pitchapi', %s, %s, true)",
                    (f"om_r2_p01_{k}", m, f"m_r2p01_{k}", m),
                )
                self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025, %s, %s, 'home', true), (2025, %s, %s, 'away', true)", (m, t_club, m, t_opp))
                for pid_x, sh_x in ((p_mam_c, 18), (p_mam_d, 18), (p_st_c, 9), (p_st_d, 9), (p_sal_c, 11), (p_sal_d, 11)):
                    self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025, %s, %s, %s, true, %s)", (m, t_club, pid_x, sh_x))
                    self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025, %s, %s, %s, 90)", (m, t_club, pid_x))
                _emit_lineup_match(
                    pq_lu, f"om_r2_p01_{k}", "ot_r2_p01_c", "ot_r2_p01_o",
                    [
                        ("op_r2_mam", "M. Sangaré", 18, True, 90),
                        ("op_r2_st_v", "A. Hassan", 9, True, 90),
                        ("op_r2_sal", "Mohamed Salah", 11, True, 90),
                    ],
                )

            # Pair A joint Mali match where raw parquet uses HISTORICAL key op_r2_mam_older!
            m_mli = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-16', 'finished', %s, %s, 1, 0, 'opta') RETURNING id",
                (seed["ed_epl"], t_nat, t_opp),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match', 'opta', 'om_r2_mli', %s, true)", (m_mli,))
            self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025, %s, %s, 'home', true), (2025, %s, %s, 'away', true)", (m_mli, t_nat, m_mli, t_opp))
            self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025, %s, %s, %s, false, 18), (2025, %s, %s, %s, true, 20)", (m_mli, t_nat, p_mam_c, m_mli, t_nat, p_mam_d))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025, %s, %s, %s, 20), (2025, %s, %s, %s, 90)", (m_mli, t_nat, p_mam_c, m_mli, t_nat, p_mam_d))
            self.db.execute("INSERT INTO core.match_actions(season_id, match_id, ordinal, event_id, player_id) VALUES (2025, %s, 1, 55123, %s)", (m_mli, p_mam_c))
            _emit_lineup_match(
                pq_lu, "om_r2_mli", "ot_r2_p01_n", "ot_r2_p01_o",
                [("op_r2_mus", "M. Sangaré", 18, False, 20), ("op_r2_mam_older", "M. Sangaré", 20, True, 90)],
            )

            # Pair B kh_only match where p_st_c's opta_lineup_details is affirmatively stamped to op_r2_st_v (<> k_h)!
            m_st = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-17', 'finished', %s, %s, 1, 0, 'opta') RETURNING id",
                (seed["ed_epl"], t_nat, t_opp),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match', 'opta', 'om_r2_st', %s, true)", (m_st,))
            self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025, %s, %s, 'home', true), (2025, %s, %s, 'away', true)", (m_st, t_nat, m_st, t_opp))
            self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025, %s, %s, %s, true, 9)", (m_st, t_nat, p_st_c))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played, opta_player_key) VALUES (2025, %s, %s, %s, 90, 'op_r2_st_v')", (m_st, t_nat, p_st_c))
            self.db.execute("INSERT INTO core.match_actions(season_id, match_id, ordinal, event_id, player_id) VALUES (2025, %s, 1, 55124, %s)", (m_st, p_st_c))
            _emit_lineup_match(pq_lu, "om_r2_st", "ot_r2_p01_n", "ot_r2_p01_o", [("op_r2_st_h", "Omar Hassan", 9, True, 90)])

            # Pair C Opta-only kh_only match WITH independent external facts + an unattested old row!
            m_ext = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-18', 'finished', %s, %s, 1, 0, 'opta') RETURNING id",
                (seed["ed_epl"], t_nat, t_opp),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match', 'opta', 'om_r2_ext', %s, true)", (m_ext,))
            self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025, %s, %s, 'home', true), (2025, %s, %s, 'away', true)", (m_ext, t_nat, m_ext, t_opp))
            self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025, %s, %s, %s, true, 17)", (m_ext, t_nat, p_sal_c))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025, %s, %s, %s, 80)", (m_ext, t_nat, p_sal_c))
            self.db.execute("INSERT INTO core.fbref_player_match_stats(season_id, match_id, team_id, player_id, fbref_match_key, goals) VALUES (2025, %s, %s, %s, 'fb_r2_ext', 1)", (m_ext, t_nat, p_sal_c))
            self.db.execute("INSERT INTO core.understat_player_match_stats(season_id, match_id, team_id, player_id, understat_match_key, goals) VALUES (2025, %s, %s, %s, 'us_r2_ext', 1)", (m_ext, t_nat, p_sal_c))
            self.db.execute("INSERT INTO core.fbref_shots(season_id, match_id, shot_no, team_id, player_id, fbref_match_key, minute, xg) VALUES (2025, %s, 1, %s, %s, 'fb_r2_ext', '33', 0.25)", (m_ext, t_nat, p_sal_c))
            self.db.execute("INSERT INTO core.understat_shots(season_id, match_id, shot_no, team_id, player_id, minute, xg) VALUES (2025, %s, 1, %s, %s, 33, 0.28)", (m_ext, t_nat, p_sal_c))
            self.db.execute("INSERT INTO core.international_goals(match_id, position, side, scorer, player_id, minute, own_goal, penalty) VALUES (%s, 1, 'home', 'Mohamed Salah', %s, 33, false, false)", (m_ext, p_sal_c))
            _emit_lineup_match(pq_lu, "om_r2_ext", "ot_r2_p01_n", "ot_r2_p01_o", [("op_r2_moh", "Salah Mohsen", 17, True, 80)])

            # Unattested Opta row on p_sal_c (not in parquet) -> records unique unattested_hijack review key
            m_unatt = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-19', 'finished', %s, %s, 0, 0, 'opta') RETURNING id",
                (seed["ed_epl"], t_nat, t_opp),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025, %s, %s, %s, 45)", (m_unatt, t_nat, p_sal_c))

        with tempfile.TemporaryDirectory() as td:
            p_pl = _write_parquet(
                Path(td), "opta_players.parquet",
                {
                    "player_id": ["op_r2_mus", "op_r2_mam", "op_r2_mam_older", "op_r2_st_h", "op_r2_st_v", "op_r2_moh", "op_r2_sal"],
                    "player_name": ["M. Sangaré", "M. Sangaré", "M. Sangaré", "O. Hassan", "A. Hassan", "Salah Mohsen", "Mohamed Salah"],
                    "first_name": ["Mustapha", "Mamadou", "Mamadou", "Omar", "Ahmed", "Salah", "Mohamed"],
                    "last_name": ["Sangaré", "Sangaré", "Sangaré", "Hassan", "Hassan", "Mohsen", "Salah"],
                    "dob": ["2001-01-01", "2002-06-26", "2002-06-26", "1999-04-04", "1993-03-05", "1998-09-01", "1992-06-15"],
                    "nationality": ["Mali", "Mali", "Mali", "Egypt", "Egypt", "Egypt", "Egypt"],
                },
            )
            p_lu = _write_parquet(Path(td), "opta_lineups.parquet", pq_lu)
            self.db.execute("SET ROLE vega_collect")
            try:
                res = repair_player_ownership(self.db, opta_players_path=p_pl, opta_lineups_path=p_lu, dry_run=False)
                # Pair A deferred due to historical key op_r2_mam_older identifying joint match!
                self.assertIsNone(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_mam_d,)).fetchone()[0])
                self.assertEqual(
                    self.db.execute("SELECT player_id FROM core.match_actions WHERE season_id=2025 AND match_id=%s AND event_id=55123", (m_mli,)).fetchone()[0],
                    p_mam_c,
                )
                # Unique review key preserves preexisting review on raw 'op_r2_mus'
                self.assertEqual(
                    self.db.execute("SELECT reason FROM ops.identity_review WHERE provider_key='op_r2_mus'").fetchone()[0],
                    "PREEXISTING_REASON",
                )
                self.assertEqual(
                    self.db.execute("SELECT reason FROM ops.identity_review WHERE provider_key=%s", (f"joint_facts:op_r2_mus:{p_mam_c}",)).fetchone()[0],
                    "UNSEPARABLE_JOINT_MATCH_FACTS",
                )

                # Pair B deferred due to affirmative opta_player_key <> k_h!
                self.assertIsNone(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_st_d,)).fetchone()[0])
                self.assertEqual(
                    self.db.execute("SELECT player_id FROM core.match_actions WHERE season_id=2025 AND match_id=%s AND event_id=55124", (m_st,)).fetchone()[0],
                    p_st_c,
                )

                # Pair C repaired, Opta row moved to new h_pid, but ALL 5 independent external tables stay on p_sal_c!
                self.assertEqual(res["hijacks_repaired"], 1, res)
                self.assertEqual(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_sal_d,)).fetchone()[0], p_sal_c)
                h_pid = self.db.execute("SELECT entity_id FROM core.provider_ids WHERE entity_type='player' AND provider='opta' AND provider_key='op_r2_moh' AND is_current").fetchone()[0]
                self.assertNotEqual(h_pid, p_sal_c)
                self.assertEqual(self.db.execute("SELECT player_id FROM core.opta_lineup_details WHERE season_id=2025 AND match_id=%s", (m_ext,)).fetchone()[0], h_pid)
                for ext_tbl in ("fbref_player_match_stats", "understat_player_match_stats", "fbref_shots", "understat_shots", "international_goals"):
                    self.assertEqual(
                        self.db.execute(f"SELECT player_id FROM core.{ext_tbl} WHERE match_id=%s", (m_ext,)).fetchone()[0],
                        p_sal_c,
                        f"{ext_tbl} must NOT be stolen onto hijacker during Pass 1 split",
                    )
                # Unique unattested_hijack review key did NOT overwrite preexisting 'op_r2_sal' review
                self.assertEqual(
                    self.db.execute("SELECT reason FROM ops.identity_review WHERE provider_key='op_r2_sal'").fetchone()[0],
                    "PREEXISTING_SAL",
                )
                self.assertEqual(
                    self.db.execute("SELECT reason FROM ops.identity_review WHERE provider_key=%s", (f"unattested_hijack:op_r2_sal:{p_sal_c}",)).fetchone()[0],
                    "UNATTESTED_HIJACK_ROWS",
                )
            finally:
                self.db.execute("RESET ROLE")

    # ------------------------------------------------------------------
    # 2. R2-P0-2 + Fable P1 #2 + Astra P2 different-shirt (Pass 2)
    # ------------------------------------------------------------------
    def test_r2_p0_2_pass2_substitutes_affirmative_key_provenance_race_and_shirt_fix(self):
        from vega.panna import ownership

        self._reset_data()
        seed = self._seed_pitchapi_world()
        pq_lu = self._empty_lu()

        with self.db.transaction():
            t_h = self._mk_team("R2 P02 Home", "FIN", "ot_r2_p02_h")
            t_o = self._mk_team("R2 P02 Opp", "FIN", "ot_r2_p02_o")

            p_aapo = self._mk_player(
                "Aapo Mäenpää", date(1998, 1, 14), "FIN",
                pitch_key="p_r2aapo", opta_key="op_r2_aapo",
                tm_key="920201", tm_name="Aapo Mäenpää", tm_dob=date(1998, 1, 14),
                pa_names=("Aapo Mäenpää",),
            )
            p_niilo = self._mk_player(
                "Niilo Mäenpää", date(1998, 1, 14), "FIN",
                opta_key="op_r2_niilo",
            )
            p_mate = self._mk_player("Teammate P02", date(1999, 5, 5), "FIN", opta_key="op_r2_mate")

            def _mk_m(day: date, omid: str, pitch_key: str | None = None) -> int:
                m = self.db.execute(
                    "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, %s, 'finished', %s, %s, 1, 0, %s) RETURNING id",
                    (seed["ed_epl"], day, t_h, t_o, "pitchapi" if pitch_key else "opta"),
                ).fetchone()[0]
                self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match', 'opta', %s, %s, true)", (omid, m))
                if pitch_key:
                    self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match', 'pitchapi', %s, %s, true)", (pitch_key, m))
                self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025, %s, %s, 'home', true), (2025, %s, %s, 'away', true)", (m, t_h, m, t_o))
                return m

            # 2a) Starters-only Opta roster (11 starters, 0 subs): Aapo is a substitute (is_starter=False) -> MUST NOT purge!
            m_sub = _mk_m(date(2025, 10, 1), "om_r2_p2_sub")
            self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025, %s, %s, %s, false, 8), (2025, %s, %s, %s, true, 8)", (m_sub, t_h, p_aapo, m_sub, t_h, p_niilo))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025, %s, %s, %s, 15), (2025, %s, %s, %s, 75)", (m_sub, t_h, p_aapo, m_sub, t_h, p_niilo))
            self.db.execute("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025, %s, %s, %s, 15), (2025, %s, %s, %s, 75)", (m_sub, t_h, p_aapo, m_sub, t_h, p_niilo))
            _emit_lineup_match(pq_lu, "om_r2_p2_sub", "ot_r2_p02_h", "ot_r2_p02_o", [("op_r2_niilo", "Niilo Mäenpää", 8, True, 75)], home_extra_subs=0)

            # 2b) Full roster WITH subs, Aapo is starter, BUT opta_lineup_details affirmatively stamped to 'op_r2_aapo' -> defer AFFIRMATIVE_SOURCE_KEY_CONFLICT!
            m_stamp = _mk_m(date(2025, 10, 2), "om_r2_p2_stamp")
            self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025, %s, %s, %s, true, 8), (2025, %s, %s, %s, true, 8)", (m_stamp, t_h, p_aapo, m_stamp, t_h, p_niilo))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played, opta_player_key) VALUES (2025, %s, %s, %s, 90, 'op_r2_aapo'), (2025, %s, %s, %s, 90, NULL)", (m_stamp, t_h, p_aapo, m_stamp, t_h, p_niilo))
            self.db.execute("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025, %s, %s, %s, 90), (2025, %s, %s, %s, 90)", (m_stamp, t_h, p_aapo, m_stamp, t_h, p_niilo))
            _emit_lineup_match(pq_lu, "om_r2_p2_stamp", "ot_r2_p02_h", "ot_r2_p02_o", [("op_r2_niilo", "Niilo Mäenpää", 8, True, 90)], home_extra_subs=1)

            # 2c) PitchAPI-owned shared tables on a PitchAPI match -> opta_lineup_details purged, ALL PitchAPI shared tables preserved!
            m_pa = _mk_m(date(2025, 10, 3), "om_r2_p2_pa", pitch_key="m_r2p2pa")
            for fam in ("lineups", "player_stats", "advanced_players", "player_halves", "heatmaps", "network", "events", "shots"):
                self.db.execute("INSERT INTO ops.family_provenance(match_id, family, provider) VALUES (%s, %s, 'pitchapi')", (m_pa, fam))
            for pid_x in (p_aapo, p_niilo):
                self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025, %s, %s, %s, true, 8)", (m_pa, t_h, pid_x))
                self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025, %s, %s, %s, 90)", (m_pa, t_h, pid_x))
                self.db.execute("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025, %s, %s, %s, 90)", (m_pa, t_h, pid_x))
                self.db.execute("INSERT INTO core.player_match_advanced(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025, %s, %s, %s, 90)", (m_pa, t_h, pid_x))
                self.db.execute("INSERT INTO core.player_match_half_stats(season_id, match_id, team_id, player_id, period, minutes_played) VALUES (2025, %s, %s, %s, 'first_half', 45)", (m_pa, t_h, pid_x))
                self.db.execute("INSERT INTO core.player_physical_match(season_id, match_id, team_id, player_id, distance_m, source, as_of) VALUES (2025, %s, %s, %s, 9500, 'pitchapi', '2025-10-03')", (m_pa, t_h, pid_x))
                self.db.execute("INSERT INTO core.player_heatmaps(season_id, match_id, team_id, player_id, actions, cells) VALUES (2025, %s, %s, %s, 10, array_fill(1::smallint, ARRAY[192]))", (m_pa, t_h, pid_x))
                self.db.execute("INSERT INTO core.pass_network_nodes(season_id, match_id, team_id, player_id, passes) VALUES (2025, %s, %s, %s, 20)", (m_pa, t_h, pid_x))
                self.db.execute("INSERT INTO core.pass_network_edges(season_id, match_id, team_id, from_player_id, to_player_id, passes) VALUES (2025, %s, %s, %s, %s, 5)", (m_pa, t_h, pid_x, p_mate))
            self.db.execute("INSERT INTO core.match_events(season_id, match_id, seq, player_id, related_player_id) VALUES (2025, %s, 1, %s, %s)", (m_pa, p_aapo, p_aapo))
            self.db.execute("INSERT INTO core.shots(season_id, match_id, shot_no, player_id, keeper_id) VALUES (2025, %s, 1, %s, %s)", (m_pa, p_aapo, p_aapo))
            _emit_lineup_match(pq_lu, "om_r2_p2_pa", "ot_r2_p02_h", "ot_r2_p02_o", [("op_r2_niilo", "Niilo Mäenpää", 8, True, 90)], home_extra_subs=1)

            # 2d) TOCTOU actor race: starts Opta-owned, flipped to PitchAPI right before FOR KEY SHARE!
            m_race = _mk_m(date(2025, 10, 4), "om_r2_p2_race", pitch_key="m_r2p2rc")
            self.db.execute("INSERT INTO ops.family_provenance(match_id, family, provider) VALUES (%s, 'events', 'opta'), (%s, 'lineups', 'opta')", (m_race, m_race))
            self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025, %s, %s, %s, true, 8), (2025, %s, %s, %s, true, 8)", (m_race, t_h, p_aapo, m_race, t_h, p_niilo))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025, %s, %s, %s, 90), (2025, %s, %s, %s, 90)", (m_race, t_h, p_aapo, m_race, t_h, p_niilo))
            self.db.execute("INSERT INTO core.match_events(season_id, match_id, seq, player_id, related_player_id) VALUES (2025, %s, 1, %s, %s)", (m_race, p_aapo, p_aapo))
            _emit_lineup_match(pq_lu, "om_r2_p2_race", "ot_r2_p02_h", "ot_r2_p02_o", [("op_r2_niilo", "Niilo Mäenpää", 8, True, 90)], home_extra_subs=1)

            # 2e) Different-shirt collision: Aapo is #22 in raw parquet vs #8 in DB on Opta-owned match -> shirt corrected to #22!
            m_shirt = _mk_m(date(2025, 10, 5), "om_r2_p2_sh")
            self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025, %s, %s, %s, true, 8), (2025, %s, %s, %s, true, 8)", (m_shirt, t_h, p_aapo, m_shirt, t_h, p_niilo))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025, %s, %s, %s, 90), (2025, %s, %s, %s, 90)", (m_shirt, t_h, p_aapo, m_shirt, t_h, p_niilo))
            self.db.execute("INSERT INTO core.match_events(season_id, match_id, seq, player_id) VALUES (2025, %s, 1, %s)", (m_shirt, p_aapo))
            _emit_lineup_match(
                pq_lu, "om_r2_p2_sh", "ot_r2_p02_h", "ot_r2_p02_o",
                [("op_r2_niilo", "Niilo Mäenpää", 8, True, 90), ("op_r2_aapo", "Aapo Mäenpää", 22, True, 90)],
            )

            # 2f) Different-shirt on PitchAPI-owned lineups -> MUST NOT overwrite PitchAPI shirt_number!
            m_shirt_pa = _mk_m(date(2025, 10, 6), "om_r2_p2_shpa", pitch_key="m_r2shpa")
            self.db.execute("INSERT INTO ops.family_provenance(match_id, family, provider) VALUES (%s, 'lineups', 'pitchapi')", (m_shirt_pa,))
            self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025, %s, %s, %s, true, 8), (2025, %s, %s, %s, true, 8)", (m_shirt_pa, t_h, p_aapo, m_shirt_pa, t_h, p_niilo))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025, %s, %s, %s, 90), (2025, %s, %s, %s, 90)", (m_shirt_pa, t_h, p_aapo, m_shirt_pa, t_h, p_niilo))
            _emit_lineup_match(
                pq_lu, "om_r2_p2_shpa", "ot_r2_p02_h", "ot_r2_p02_o",
                [("op_r2_niilo", "Niilo Mäenpää", 8, True, 90), ("op_r2_aapo", "Aapo Mäenpää", 22, True, 90)],
            )

        with tempfile.TemporaryDirectory() as td:
            p_pl = _write_parquet(
                Path(td), "opta_players.parquet",
                {
                    "player_id": ["op_r2_aapo", "op_r2_niilo", "op_r2_mate"],
                    "player_name": ["A. Mäenpää", "N. Mäenpää", "Teammate P02"],
                    "first_name": ["Aapo", "Niilo", "Teammate"],
                    "last_name": ["Mäenpää", "Mäenpää", "P02"],
                    "dob": ["1998-01-14", "1998-01-14", "1999-05-05"],
                    "nationality": ["Finland", "Finland", "Finland"],
                },
            )
            p_lu = _write_parquet(Path(td), "opta_lineups.parquet", pq_lu)

            # Hook right BEFORE Pass 2 acquires core.matches FOR KEY SHARE on m_race!
            race_fired = []
            base_conn = self.db

            class _CursorProxy:
                def __init__(self, inner):
                    self._inner = inner
                def __enter__(self):
                    self._inner.__enter__()
                    return self
                def __exit__(self, *a):
                    return self._inner.__exit__(*a)
                def __getattr__(self, k):
                    return getattr(self._inner, k)
                def execute(self, stmt, params=None):
                    if (
                        not race_fired
                        and ("FOR KEY SHARE" in str(stmt) or "FOR NO KEY UPDATE" in str(stmt))
                        and "FROM core.matches" in str(stmt)
                        and params
                        and isinstance(params[0], list)
                        and m_race in params[0]
                    ):
                        race_fired.append(True)
                        with psycopg.connect(DSN, autocommit=True) as writer:
                            writer.execute("SET ROLE vega_collect")
                            with writer.transaction():
                                writer.execute("SELECT id FROM core.matches WHERE id=%s FOR UPDATE", (m_race,))
                                writer.execute("UPDATE ops.family_provenance SET provider='pitchapi' WHERE match_id=%s AND family='events'", (m_race,))
                    return self._inner.execute(stmt, params)

            class _ConnProxy:
                def __getattr__(self, k):
                    return getattr(base_conn, k)
                def cursor(self, *a, **kw):
                    return _CursorProxy(base_conn.cursor(*a, **kw))

            self.db.execute("SET ROLE vega_collect")
            try:
                res = ownership.repair_player_ownership(_ConnProxy(), opta_players_path=p_pl, opta_lineups_path=p_lu, dry_run=False)
                self.assertEqual(race_fired, [True], "TOCTOU race hook must fire before Pass 2 match lock")

                # 2a) Substitute on starters-only Opta roster preserved completely!
                self.assertEqual(
                    self.db.execute("SELECT player_id, minutes_played FROM core.player_match_stats WHERE season_id=2025 AND match_id=%s ORDER BY player_id", (m_sub,)).fetchall(),
                    [(p_aapo, 15), (p_niilo, 75)],
                )
                self.assertEqual(
                    self.db.execute("SELECT count(*) FROM core.opta_lineup_details WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_sub, p_aapo)).fetchone()[0],
                    1,
                )

                # 2b) Affirmative source key preserved + AFFIRMATIVE_SOURCE_KEY_CONFLICT review recorded!
                self.assertEqual(
                    self.db.execute("SELECT player_id, opta_player_key FROM core.opta_lineup_details WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_stamp, p_aapo)).fetchall(),
                    [(p_aapo, "op_r2_aapo")],
                )
                self.assertEqual(
                    self.db.execute("SELECT count(*) FROM core.lineup_players WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_stamp, p_aapo)).fetchone()[0],
                    1,
                )
                self.assertEqual(
                    self.db.execute("SELECT count(*) FROM ops.identity_review WHERE reason='AFFIRMATIVE_SOURCE_KEY_CONFLICT'").fetchone()[0],
                    1,
                )

                # 2c) PitchAPI-owned shared tables ALL preserved (only Opta-native opta_lineup_details purged)!
                self.assertEqual(
                    self.db.execute("SELECT count(*) FROM core.opta_lineup_details WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_pa, p_aapo)).fetchone()[0],
                    0,
                )
                for stbl in (
                    "lineup_players", "player_match_stats", "player_match_advanced",
                    "player_match_half_stats", "player_physical_match", "player_heatmaps", "pass_network_nodes",
                ):
                    self.assertEqual(
                        self.db.execute(f"SELECT count(*) FROM core.{stbl} WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_pa, p_aapo)).fetchone()[0],
                        1,
                        f"PitchAPI-owned {stbl} must NOT be deleted in Pass 2",
                    )
                self.assertEqual(
                    self.db.execute("SELECT count(*) FROM core.pass_network_edges WHERE season_id=2025 AND match_id=%s AND from_player_id=%s", (m_pa, p_aapo)).fetchone()[0],
                    1,
                )
                self.assertEqual(
                    self.db.execute("SELECT player_id, related_player_id FROM core.match_events WHERE season_id=2025 AND match_id=%s", (m_pa,)).fetchall(),
                    [(p_aapo, p_aapo)],
                )
                self.assertEqual(
                    self.db.execute("SELECT player_id, keeper_id FROM core.shots WHERE season_id=2025 AND match_id=%s", (m_pa,)).fetchall(),
                    [(p_aapo, p_aapo)],
                )

                # 2d) TOCTOU actor race: freshly PitchAPI-owned events kept on p_aapo!
                self.assertEqual(
                    self.db.execute("SELECT player_id, related_player_id FROM core.match_events WHERE season_id=2025 AND match_id=%s", (m_race,)).fetchall(),
                    [(p_aapo, p_aapo)],
                )

                # 2e) Opta-owned different-shirt collision corrected from #8 -> #22, actors untouched!
                self.assertEqual(
                    self.db.execute("SELECT shirt_number FROM core.lineup_players WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_shirt, p_aapo)).fetchone()[0],
                    22,
                )
                self.assertEqual(
                    self.db.execute("SELECT player_id FROM core.match_events WHERE season_id=2025 AND match_id=%s", (m_shirt,)).fetchall(),
                    [(p_aapo,)],
                )
                self.assertGreaterEqual(res.get("shirts_corrected", 0), 1, res)

                # 2f) PitchAPI-owned lineups shirt untouched (#8 stays #8)
                self.assertEqual(
                    self.db.execute("SELECT shirt_number FROM core.lineup_players WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_shirt_pa, p_aapo)).fetchone()[0],
                    8,
                )
            finally:
                self.db.execute("RESET ROLE")

    # ------------------------------------------------------------------
    # 3. R2-P0-3: History dedup conflict retention & partial index predicates
    # ------------------------------------------------------------------
    def test_r2_p0_3_history_conflict_preservation_and_generic_partial_index(self):
        from vega.panna.ownership import _merge_generic_fk_table, _merge_history_table_by_key

        self._reset_data()
        seed = self._seed_pitchapi_world()

        with self.db.transaction():
            p_canon = self._mk_player("History Canon", date(1995, 1, 1), "ENG")
            p_dup = self._mk_player("History Dup", date(1995, 1, 1), "ENG")

            # Market values:
            # 1) 2020-01-01 CONFLICT: canon=100 vs dup=999 -> MUST retain 999 on dup + record_review!
            # 2) 2020-06-01 COMPATIBLE + NULL fill: canon=(150, NULL) vs dup=(150, 'Arsenal') -> coalesce & delete dup!
            # 3) 2021-01-01 NON-COLLIDING: dup=200 -> move to canon!
            self.db.execute(
                """INSERT INTO core.player_market_values(player_id, valued_at, value_eur, provider_club, source, as_of) VALUES
                   (%s, '2020-01-01', 100, NULL, 'transfermarkt', '2026-01-01'),
                   (%s, '2020-01-01', 999, NULL, 'transfermarkt', '2026-02-01'),
                   (%s, '2020-06-01', 150, NULL, 'transfermarkt', '2026-01-01'),
                   (%s, '2020-06-01', 150, 'Arsenal', 'transfermarkt', '2026-02-01'),
                   (%s, '2021-01-01', 200, 'Chelsea', 'transfermarkt', '2026-02-01')""",
                (p_canon, p_dup, p_canon, p_dup, p_dup),
            )

            # Contracts: colliding (team_id, start_date) with conflicting end_date -> retain dup!
            self.db.execute(
                """INSERT INTO core.player_contracts(player_id, team_id, start_date, end_date, source, as_of) VALUES
                   (%s, %s, '2023-07-01', '2026-06-30', 'transfermarkt', '2026-01-01'),
                   (%s, %s, '2023-07-01', '2028-06-30', 'transfermarkt', '2026-02-01'),
                   (%s, %s, '2021-07-01', '2023-06-30', 'transfermarkt', '2026-02-01')""",
                (p_canon, seed["t_ars"], p_dup, seed["t_ars"], p_dup, seed["t_che"]),
            )

            # Generic FK table with a PARTIAL unique index WHERE is_active!
            self.db.execute(
                """CREATE TABLE ops.r2_partial_fk_test (
                     id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                     player_id integer NOT NULL REFERENCES core.players(id),
                     slot text NOT NULL,
                     is_active boolean NOT NULL,
                     amount integer,
                     note text
                   )"""
            )
            self.db.execute(
                "CREATE UNIQUE INDEX r2_partial_fk_test_active_uidx ON ops.r2_partial_fk_test(player_id, slot) WHERE is_active"
            )
            self.db.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON ops.r2_partial_fk_test TO vega_collect")
            self.db.execute(
                """INSERT INTO ops.r2_partial_fk_test(player_id, slot, is_active, amount, note) VALUES
                   (%s, 'inactive_slot', false, 10, 'c_inact'),
                   (%s, 'inactive_slot', false, 20, 'd_inact'),
                   (%s, 'conflict_slot', true, 100, 'c_conf'),
                   (%s, 'conflict_slot', true, 999, 'd_conf'),
                   (%s, 'compat_slot', true, 50, NULL),
                   (%s, 'compat_slot', true, 50, 'filled_note'),
                   (%s, 'unique_slot', true, 77, 'only_dup')""",
                (p_canon, p_dup, p_canon, p_dup, p_canon, p_dup, p_dup),
            )

        self.db.execute("SET ROLE vega_collect")
        try:
            with self.db.transaction(), self.db.cursor() as cur:
                cur.execute("SET LOCAL vega.allow_history_delete = 'on'")
                _merge_history_table_by_key(
                    cur, "core", "player_market_values", "player_id", p_dup, p_canon,
                    ("valued_at", "source"),
                    value_cols=("value_eur", "team_id", "provider_club", "absent_since"),
                )
                _merge_history_table_by_key(
                    cur, "core", "player_contracts", "player_id", p_dup, p_canon,
                    ("team_id", "start_date"),
                    value_cols=("end_date", "release_clause_eur", "agent", "end_season_year", "end_season_competition", "superseded_on"),
                )
                _merge_generic_fk_table(cur, "ops", "r2_partial_fk_test", "player_id", p_dup, p_canon)

            # Market values assertions
            mv_canon = self.db.execute(
                "SELECT valued_at, value_eur, provider_club FROM core.player_market_values WHERE player_id=%s ORDER BY valued_at",
                (p_canon,),
            ).fetchall()
            self.assertEqual(
                mv_canon,
                [
                    (date(2020, 1, 1), 100, None),
                    (date(2020, 6, 1), 150, "Arsenal"),
                    (date(2021, 1, 1), 200, "Chelsea"),
                ],
            )
            mv_dup = self.db.execute(
                "SELECT valued_at, value_eur FROM core.player_market_values WHERE player_id=%s",
                (p_dup,),
            ).fetchall()
            self.assertEqual(mv_dup, [(date(2020, 1, 1), 999)])

            # Contracts assertions
            self.assertEqual(
                self.db.execute("SELECT start_date, end_date FROM core.player_contracts WHERE player_id=%s ORDER BY start_date", (p_canon,)).fetchall(),
                [(date(2021, 7, 1), date(2023, 6, 30)), (date(2023, 7, 1), date(2026, 6, 30))],
            )
            self.assertEqual(
                self.db.execute("SELECT start_date, end_date FROM core.player_contracts WHERE player_id=%s", (p_dup,)).fetchall(),
                [(date(2023, 7, 1), date(2028, 6, 30))],
            )

            # Generic partial unique index assertions:
            # - inactive_slot (is_active=False): NOT in partial index -> BOTH rows survive on p_canon!
            inact = self.db.execute(
                "SELECT amount, note FROM ops.r2_partial_fk_test WHERE player_id=%s AND slot='inactive_slot' ORDER BY amount",
                (p_canon,),
            ).fetchall()
            self.assertEqual(inact, [(10, "c_inact"), (20, "d_inact")])
            # - conflict_slot (is_active=True, 100 vs 999): 100 on p_canon, 999 retained on p_dup!
            self.assertEqual(
                self.db.execute("SELECT player_id, amount FROM ops.r2_partial_fk_test WHERE slot='conflict_slot' ORDER BY amount").fetchall(),
                [(p_canon, 100), (p_dup, 999)],
            )
            # - compat_slot: NULL note coalesced onto p_canon, dup deleted!
            self.assertEqual(
                self.db.execute("SELECT player_id, amount, note FROM ops.r2_partial_fk_test WHERE slot='compat_slot'").fetchall(),
                [(p_canon, 50, "filled_note")],
            )
            # - unique_slot: moved to p_canon!
            self.assertEqual(
                self.db.execute("SELECT player_id, amount FROM ops.r2_partial_fk_test WHERE slot='unique_slot'").fetchall(),
                [(p_canon, 77)],
            )
            # CONFLICTING_HISTORY_VALUE review entries recorded!
            reviews = self.db.execute(
                "SELECT provider_key, reason FROM ops.identity_review WHERE reason='CONFLICTING_HISTORY_VALUE' ORDER BY provider_key"
            ).fetchall()
            self.assertEqual(len(reviews), 3, reviews)
        finally:
            self.db.execute("RESET ROLE")
            self.db.execute("DROP TABLE IF EXISTS ops.r2_partial_fk_test")

    # ------------------------------------------------------------------
    # 4. Fable P1 #1 + Astra Aggregate Recovery + Fable P2 adopted scopes + CLI guard
    # ------------------------------------------------------------------
    def test_r2_p1_agg_recovery_dirty_requeue_adopted_scopes_and_cli_guard(self):
        from vega.panna import __main__ as panna_main, ownership

        self._reset_data()
        seed = self._seed_pitchapi_world()
        pq_lu = self._empty_lu()

        with self.db.transaction():
            t_h = self._mk_team("R2 P4 Home", "EGY", "ot_r2_p4_h")
            t_o = self._mk_team("R2 P4 Opp", "EGY", "ot_r2_p4_o")
            c_other = self.db.execute(
                "INSERT INTO core.competitions(name, country_code, kind) VALUES ('R2 Other League', 'EGY', 'league') RETURNING id"
            ).fetchone()[0]
            ed_other = self.db.execute(
                "INSERT INTO core.competition_seasons(competition_id, season_id, native_label) VALUES (%s, 2025, '2025/2026') RETURNING id",
                (c_other,),
            ).fetchone()[0]

            # Pass 1 hijack WITH existing adoption candidate playing ONLY in ed_other!
            p_sal_c = self._mk_player(
                "Salah Mohsen", date(1992, 6, 15), "EGY",
                pitch_key="p_r2agsc", opta_key="op_r2_ag_moh",
                tm_key="920401", tm_name="Mohamed Salah", tm_dob=date(1992, 6, 15),
                pa_names=("Mohamed Salah",),
            )
            p_sal_d = self._mk_player("Mohamed Salah", date(1992, 6, 15), "EGY", opta_key="op_r2_ag_sal")
            p_adopt = self._mk_player(
                "Salah Mohsen", date(1998, 9, 1), "EGY",
                pitch_key="p_r2agado",
                tm_key="920402", tm_name="Salah Mohsen", tm_dob=date(1998, 9, 1),
                pa_names=("Salah Mohsen",),
            )
            m_other = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-20', 'finished', %s, %s, 1, 0, 'pitchapi') RETURNING id",
                (ed_other, t_h, t_o),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025, %s, %s, 'home', true)", (m_other, t_h))
            self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025, %s, %s, %s, true, 9)", (m_other, t_h, p_adopt))

            # Pass 2 absent active player
            p_aapo = self._mk_player(
                "Aapo Mäenpää", date(1998, 1, 14), "FIN",
                pitch_key="p_r2agaap", opta_key="op_r2_ag_aap",
                tm_key="920403", tm_name="Aapo Mäenpää", tm_dob=date(1998, 1, 14),
                pa_names=("Aapo Mäenpää",),
            )
            p_niilo = self._mk_player("Niilo Mäenpää", date(1998, 1, 14), "FIN", opta_key="op_r2_ag_nii")

            # Pass 5 profile-only player (agg grade MUST NOT be purged!)
            p_kim = self._mk_player(
                "Kim Kyeong-Min", date(1996, 11, 15), "KOR",
                pitch_key="p_r2agkim", opta_key="op_r2_ag_kim",
                tm_key="920404", tm_name="Min-jae Kim", tm_dob=date(1996, 11, 15),
                pa_names=("Kim Min-Jae",),
            )

            for k in range(3):
                m = self.db.execute(
                    "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, %s, 'finished', %s, %s, 2, 0, 'opta') RETURNING id",
                    (seed["ed_epl"], date(2025, 10, 1 + k), t_h, t_o),
                ).fetchone()[0]
                self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match', 'opta', %s, %s, true)", (f"om_r2_ag_{k}", m))
                self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025, %s, %s, 'home', true), (2025, %s, %s, 'away', true)", (m, t_h, m, t_o))
                for pid_x, sh_x in ((p_sal_c, 10), (p_sal_d, 10)):
                    self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025, %s, %s, %s, true, %s)", (m, t_h, pid_x, sh_x))
                    self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025, %s, %s, %s, 90)", (m, t_h, pid_x))
                _emit_lineup_match(pq_lu, f"om_r2_ag_{k}", "ot_r2_p4_h", "ot_r2_p4_o", [("op_r2_ag_sal", "Mohamed Salah", 10, True, 90)])

            m_p2 = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-12', 'finished', %s, %s, 1, 0, 'opta') RETURNING id",
                (seed["ed_ucl"], t_h, t_o),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match', 'opta', 'om_r2_ag_p2', %s, true)", (m_p2,))
            self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025, %s, %s, 'home', true), (2025, %s, %s, 'away', true)", (m_p2, t_h, m_p2, t_o))
            for pid_x in (p_aapo, p_niilo):
                self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025, %s, %s, %s, true, 8)", (m_p2, t_h, pid_x))
                self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025, %s, %s, %s, 90)", (m_p2, t_h, pid_x))
            _emit_lineup_match(pq_lu, "om_r2_ag_p2", "ot_r2_p4_h", "ot_r2_p4_o", [("op_r2_ag_nii", "Niilo Mäenpää", 8, True, 90)])

        with psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            with calc_conn.transaction():
                run_id = calc_conn.execute(
                    """INSERT INTO agg.power_runs(kind, season_id, method_version, elo_initial, elo_k, elo_home_advantage,
                         regularisation_minutes, eligibility_minutes, total_weight, rate_weight, min_reference_matches, status)
                       VALUES ('players', 2025, 'r2-agg', 1500, 20, 60, 450, 900, 0.5, 0.5, 10, 'published') RETURNING id"""
                ).fetchone()[0]
                for pid_g, mid_g in ((p_aapo, m_p2), (p_aapo, seed["m_ars_che"]), (p_adopt, m_other), (p_kim, seed["m_ars_che"])):
                    calc_conn.execute(
                        "INSERT INTO agg.player_match_grades(season_id, match_id, player_id, award_season, team_id, role, minutes, z, first_z, run_id) VALUES (2025, %s, %s, 2025, %s, 'centre_back', 90, 1.5, 1.5, %s)",
                        (mid_g, pid_g, seed["t_ars"], run_id),
                    )
                calc_conn.execute(
                    "INSERT INTO agg.player_season_stats(player_id, team_id, competition_season_id, season_id, appearances, starts, minutes) VALUES (%s, %s, %s, 2025, 1, 1, 90)",
                    (p_adopt, seed["t_ars"], ed_other),
                )

            class _SimulatedCrash(Exception):
                pass

            with tempfile.TemporaryDirectory() as td:
                p_pl = _write_parquet(
                    Path(td), "opta_players.parquet",
                    {
                        "player_id": ["op_r2_ag_moh", "op_r2_ag_sal", "op_r2_ag_aap", "op_r2_ag_nii", "op_r2_ag_kim"],
                        "player_name": ["Salah Mohsen", "Mohamed Salah", "A. Mäenpää", "N. Mäenpää", "Kim Min-Jae"],
                        "first_name": ["Salah", "Mohamed", "Aapo", "Niilo", "Min-Jae"],
                        "last_name": ["Mohsen", "Salah", "Mäenpää", "Mäenpää", "Kim"],
                        "dob": ["1998-09-01", "1992-06-15", "1998-01-14", "1998-01-14", "1996-11-15"],
                        "nationality": ["Egypt", "Egypt", "Finland", "Finland", "South Korea"],
                    },
                )
                p_lu = _write_parquet(Path(td), "opta_lineups.parquet", pq_lu)

                self.db.execute("SET ROLE vega_collect")
                try:
                    # Run 1: crash AFTER Passes 1-4 commit, BEFORE Pass 6!
                    with patch.object(ownership, "_sweep_residual_unindexed_refs", side_effect=_SimulatedCrash("crash before Pass 6")):
                        with self.assertRaises(_SimulatedCrash):
                            ownership.repair_player_ownership(self.db, opta_players_path=p_pl, opta_lineups_path=p_lu, calc_conn=calc_conn, dry_run=False)

                    # Durable journal rows MUST exist in ops.panna_sync_state!
                    pending_cnt = self.db.execute(
                        "SELECT count(*) FROM ops.panna_sync_state WHERE release_tag='_ownership_agg_pending' AND status='pending'"
                    ).fetchone()[0]
                    self.assertGreaterEqual(pending_cnt, 2)

                    # CLI --mode status MUST hide _ownership_agg_pending!
                    buf = io.StringIO()
                    with redirect_stdout(buf):
                        rc = panna_main.main(["--mode", "status", "--database-url", DSN])
                    self.assertEqual(rc, 0)
                    status_payload = json.loads(buf.getvalue())
                    self.assertFalse(any(row["release"] == "_ownership_agg_pending" for row in status_payload["sync_state"]), status_payload)

                    # Simulate calculator draining ops.dirty_scopes BEFORE Run 2 (Fable P1 #1!)
                    self.db.execute("DELETE FROM ops.dirty_scopes")

                    # Run 2 (retry: 0 new Pass 1-4 pairs found, MUST recover from journal!):
                    res2 = ownership.repair_player_ownership(self.db, opta_players_path=p_pl, opta_lineups_path=p_lu, calc_conn=calc_conn, dry_run=False)
                    self.assertEqual(res2["hijacks_repaired"], 0, res2)
                    self.assertEqual(res2["contaminated_rows_purged"], 0, res2)
                    # Changed match (m_p2, p_aapo) grade MUST be purged; unrelated survivor matches MUST preserve first_z (Astra P0-10)!
                    self.assertEqual(calc_conn.execute("SELECT count(*) FROM agg.player_match_grades WHERE match_id=%s AND player_id=%s", (m_p2, p_aapo)).fetchone()[0], 0)
                    self.assertEqual(calc_conn.execute("SELECT count(*) FROM agg.player_match_grades WHERE match_id=%s AND player_id=%s", (seed["m_ars_che"], p_aapo)).fetchone()[0], 1)
                    self.assertEqual(calc_conn.execute("SELECT count(*) FROM agg.player_match_grades WHERE match_id=%s AND player_id=%s", (m_other, p_adopt)).fetchone()[0], 1)
                    # Adopted hijacker's season aggregate on ed_other MUST be purged!
                    self.assertEqual(calc_conn.execute("SELECT count(*) FROM agg.player_season_stats WHERE player_id=%s AND competition_season_id=%s", (p_adopt, ed_other)).fetchone()[0], 0)
                    # Pass 5 profile-only p_kim grade MUST remain intact!
                    self.assertEqual(calc_conn.execute("SELECT count(*) FROM agg.player_match_grades WHERE player_id=%s", (p_kim,)).fetchone()[0], 1)
                    # ops.dirty_scopes MUST be re-queued AFTER purge for ed_epl, ed_ucl, AND adopted ed_other!
                    queued_eds = {
                        r[0]
                        for r in self.db.execute("SELECT competition_season_id FROM ops.dirty_scopes WHERE scope_kind='competition_season'").fetchall()
                    }
                    self.assertTrue({seed["ed_epl"], seed["ed_ucl"], ed_other}.issubset(queued_eds), f"Expected all 3 editions queued, got {queued_eds}")
                    # Journal rows cleaned up after purge + re-queue!
                    self.assertEqual(
                        self.db.execute("SELECT count(*) FROM ops.panna_sync_state WHERE release_tag='_ownership_agg_pending'").fetchone()[0],
                        0,
                    )
                finally:
                    self.db.execute("RESET ROLE")

        # CLI fail-fast guard: when primary conn lacks DELETE on agg.player_match_grades (vega_collect) and no calc_url!
        real_connect = psycopg.connect

        def _connect_as_collect(*a, **kw):
            c = real_connect(*a, **kw)
            c.execute("SET ROLE vega_collect")
            return c

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("V2_CALC_DATABASE_URL", None)
            with patch.object(panna_main.psycopg, "connect", side_effect=_connect_as_collect):
                for mode in ("repair-player-ownership", "repair-entities"):
                    buf_err = io.StringIO()
                    try:
                        with redirect_stdout(buf_err):
                            rc_fail = panna_main.main(["--mode", mode, "--database-url", DSN])
                    except SystemExit as exc:
                        rc_fail = exc.code
                        msg = str(exc).lower()
                    else:
                        msg = buf_err.getvalue().lower()
                    self.assertNotEqual(rc_fail, 0, f"Expected non-zero exit for {mode}")
                    self.assertTrue("calc" in msg or "agg" in msg, f"Expected clear calc/agg error for {mode}, got: {msg}")

    # ------------------------------------------------------------------
    # 5. Fable P1 #3: Pass 3 merge preserves PitchAPI lineup & stats
    # ------------------------------------------------------------------
    def test_r2_p1_pass3_merge_preserves_pitchapi_lineup_and_stats(self):
        from vega.panna.ownership import repair_player_ownership

        self._reset_data()
        seed = self._seed_pitchapi_world()
        pq_lu = self._empty_lu()

        with self.db.transaction():
            t_h = self._mk_team("R2 P3 Home", "CZE", "ot_r2_p3_h")
            t_o = self._mk_team("R2 P3 Opp", "CZE", "ot_r2_p3_o")

            # PO survivor (TM-anchored -> higher _surv_rank than P_only loser!)
            p_po = self._mk_player(
                "Daniel Souček", date(1998, 7, 18), "CZE",
                pitch_key="p_r2p3po", opta_key="op_r2_p3_sou",
                tm_key="920501", tm_name="Daniel Souček", tm_dob=date(1998, 7, 18),
                pa_names=("Daniel Souček",),
            )
            # P_only loser (no TM, no Opta -> loses to PO!)
            p_only = self._mk_player(
                "D. Souček", date(1998, 7, 18), "CZE",
                pitch_key="p_r2p3p",
                pa_names=("Daniel Souček",),
            )

            mids = []
            for k in range(3):
                m = self.db.execute(
                    "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, %s, 'finished', %s, %s, 1, 0, 'pitchapi') RETURNING id",
                    (seed["ed_epl"], date(2025, 10, 1 + k), t_h, t_o),
                ).fetchone()[0]
                mids.append(m)
                self.db.execute(
                    "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match', 'pitchapi', %s, %s, true), ('match', 'opta', %s, %s, true)",
                    (f"m_r2p3_{k}", m, f"om_r2_p3_{k}", m),
                )
                self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025, %s, %s, 'home', true), (2025, %s, %s, 'away', true)", (m, t_h, m, t_o))
                prov = "pitchapi" if k < 2 else "opta"
                self.db.execute(
                    "INSERT INTO ops.family_provenance(match_id, family, provider) VALUES (%s, 'lineups', %s), (%s, 'player_stats', %s)",
                    (m, prov, m, prov),
                )
                # P_only holds PitchAPI fine-grained tactical coords & stats
                self.db.execute(
                    "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number, position_id, is_captain, pitch_x, pitch_y, lineup_order) VALUES (2025, %s, %s, %s, true, 14, 7, true, 0.68, 0.25, 6)",
                    (m, t_h, p_only),
                )
                self.db.execute(
                    "INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, position_id, minutes_played, accurate_passes, fantasy_points, xg, xa) VALUES (2025, %s, %s, %s, 7, 90, 55, 8.4, NULL, NULL)",
                    (m, t_h, p_only),
                )
                # PO holds coarse Opta position_id + NULL pitch_x/y + Opta xMetrics
                self.db.execute(
                    "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number, position_id, is_captain, pitch_x, pitch_y, lineup_order) VALUES (2025, %s, %s, %s, true, 14, 3, false, NULL, NULL, 3)",
                    (m, t_h, p_po),
                )
                self.db.execute(
                    "INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, position_id, minutes_played, accurate_passes, fantasy_points, xg, xa) VALUES (2025, %s, %s, %s, 3, 90, 48, NULL, 0.42, 0.19)",
                    (m, t_h, p_po),
                )
                self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025, %s, %s, %s, 90)", (m, t_h, p_po))
                _emit_lineup_match(pq_lu, f"om_r2_p3_{k}", "ot_r2_p3_h", "ot_r2_p3_o", [("op_r2_p3_sou", "D. Souček", 14, True, 90)])

        with tempfile.TemporaryDirectory() as td:
            p_pl = _write_parquet(
                Path(td), "opta_players.parquet",
                {
                    "player_id": ["op_r2_p3_sou"],
                    "player_name": ["D. Souček"],
                    "first_name": ["Daniel"],
                    "last_name": ["Souček"],
                    "dob": ["1998-07-18"],
                    "nationality": ["Czech Republic"],
                },
            )
            p_lu = _write_parquet(Path(td), "opta_lineups.parquet", pq_lu)
            self.db.execute("SET ROLE vega_collect")
            try:
                res = repair_player_ownership(self.db, opta_players_path=p_pl, opta_lineups_path=p_lu, dry_run=False)
                self.assertEqual(res["dual_pitchapi_merged"], 1, res)
                self.assertEqual(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_only,)).fetchone()[0], p_po)

                # Match 0 (PitchAPI-owned): PitchAPI position_id, pitch_x, pitch_y, is_captain, lineup_order, accurate_passes, fantasy_points + Opta xg/xa!
                lp0 = self.db.execute(
                    "SELECT position_id, is_captain, round(pitch_x::numeric, 2)::float8, round(pitch_y::numeric, 2)::float8, lineup_order FROM core.lineup_players WHERE season_id=2025 AND match_id=%s AND player_id=%s",
                    (mids[0], p_po),
                ).fetchone()
                self.assertEqual(lp0, (7, True, 0.68, 0.25, 6))
                pms0 = self.db.execute(
                    "SELECT position_id, accurate_passes, round(fantasy_points::numeric, 1)::float8, round(xg::numeric, 2)::float8, round(xa::numeric, 2)::float8 FROM core.player_match_stats WHERE season_id=2025 AND match_id=%s AND player_id=%s",
                    (mids[0], p_po),
                ).fetchone()
                self.assertEqual(pms0, (7, 55, 8.4, 0.42, 0.19))

                # Match 2 (Opta-owned): PitchAPI pitch_x/y + fantasy_points filled from NULL, Opta accurate_passes=48 & xg=0.42 preserved!
                lp2 = self.db.execute(
                    "SELECT round(pitch_x::numeric, 2)::float8, round(pitch_y::numeric, 2)::float8 FROM core.lineup_players WHERE season_id=2025 AND match_id=%s AND player_id=%s",
                    (mids[2], p_po),
                ).fetchone()
                self.assertEqual(lp2, (0.68, 0.25))
                pms2 = self.db.execute(
                    "SELECT accurate_passes, round(fantasy_points::numeric, 1)::float8, round(xg::numeric, 2)::float8 FROM core.player_match_stats WHERE season_id=2025 AND match_id=%s AND player_id=%s",
                    (mids[2], p_po),
                ).fetchone()
                self.assertEqual(pms2, (48, 8.4, 0.42))
            finally:
                self.db.execute("RESET ROLE")

    # ------------------------------------------------------------------
    # 6. Astra P1 Identity, Adoption, Residual Facts, Native Handles, & P2s
    # ------------------------------------------------------------------
    def test_r2_p1_pass4_guards_adoption_race_residual_facts_native_handles_and_p2s(self):
        from vega.panna import ownership

        self._reset_data()
        seed = self._seed_pitchapi_world()
        pq_lu = self._empty_lu()

        with self.db.transaction():
            t_h = self._mk_team("R2 P6 Home", "POR", "ot_r2_p6_h")
            t_o = self._mk_team("R2 P6 Opp", "POR", "ot_r2_p6_o")

            # 6a) Pass 4 guards:
            # - Undated, NULL is_starter, 0 raw apps homonyms (Twin Example) -> MUST NOT merge!
            p_tw_o = self._mk_player("Twin Example", None, "POR", opta_key="op_r2_tw_o")
            p_tw_po = self._mk_player("Twin Example", None, "POR", pitch_key="p_r2twpo", opta_key="op_r2_tw_po", pa_names=("Twin Example",))
            # - Dated + is_starter=True, but ONLY 1 of 2 keys observed in raw parquet -> MUST NOT merge!
            p_obs_o = self._mk_player("Half Observed", date(1997, 4, 4), "POR", opta_key="op_r2_ho_o")
            p_obs_po = self._mk_player("Half Observed", date(1997, 4, 4), "POR", pitch_key="p_r2hopo", opta_key="op_r2_ho_po", pa_names=("Half Observed",))
            # - Valid Pass 4 alias: DOB on both sides, measured_slots>=3, BOTH keys observed in raw parquet (never co-listed) -> MERGES!
            p_ok_o = self._mk_player("Valid Alias", date(1996, 8, 8), "POR", opta_key="op_r2_va_o")
            p_ok_po = self._mk_player("Valid Alias", date(1996, 8, 8), "POR", pitch_key="p_r2vapo", opta_key="op_r2_va_po", pa_names=("Valid Alias",))

            # 6b) Hijacker adoption tests:
            # - Candidate 1 has contradictory PitchAPI entity_names -> rejected by _find_hijacker_adoption_candidate!
            p_bad_pa = self._mk_player("Salah Mohsen", date(1998, 9, 1), "EGY", pitch_key="p_r2badpa", pa_names=("Separate Real Person",))
            # - Candidate 2 looks valid before lock, then concurrent tx mutates its name+DOB before FOR UPDATE!
            p_race_ad = self._mk_player("Salah Mohsen", date(1998, 9, 1), "EGY", pitch_key="p_r2rcad", pa_names=("Salah Mohsen",))
            p_sal_c = self._mk_player(
                "Salah Mohsen", date(1992, 6, 15), "EGY",
                pitch_key="p_r2p6sc", opta_key="op_r2_p6_moh",
                tm_key="920601", tm_name="Mohamed Salah", tm_dob=date(1992, 6, 15),
                pa_names=("Mohamed Salah",),
            )
            p_sal_d = self._mk_player("Mohamed Salah", date(1992, 6, 15), "EGY", opta_key="op_r2_p6_sal")

            # 6c) Lonely FBref/Understat/advanced/half-stats match on p_sal_d (no lineup_players!)
            m_lonely = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-03-19', 'finished', %s, %s, 1, 0, 'opta') RETURNING id",
                (seed["ed_epl"], t_h, t_o),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.fbref_player_match_stats(season_id, match_id, team_id, player_id, fbref_match_key, goals) VALUES (2025, %s, %s, %s, 'fb_r2_lon', 1)", (m_lonely, t_h, p_sal_d))
            self.db.execute("INSERT INTO core.understat_player_match_stats(season_id, match_id, team_id, player_id, understat_match_key, goals) VALUES (2025, %s, %s, %s, 'us_r2_lon', 1)", (m_lonely, t_h, p_sal_d))
            self.db.execute("INSERT INTO core.player_match_advanced(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025, %s, %s, %s, 90)", (m_lonely, t_h, p_sal_d))
            self.db.execute("INSERT INTO core.player_match_half_stats(season_id, match_id, team_id, player_id, period, minutes_played) VALUES (2025, %s, %s, %s, 'first_half', 45)", (m_lonely, t_h, p_sal_d))

            # Previously merged player (from an earlier run) still holding residual rows across ALL sweep tables!
            p_prev_canon = self._mk_player("Prev Canon", date(1994, 1, 1), "POR")
            p_prev_dup = self.db.execute("INSERT INTO core.players(name, merged_into) VALUES ('Prev Dup', %s) RETURNING id", (p_prev_canon,)).fetchone()[0]
            self.db.execute("INSERT INTO core.fbref_player_match_stats(season_id, match_id, team_id, player_id, fbref_match_key, goals) VALUES (2025, %s, %s, %s, 'fb_r2_prev', 2)", (m_lonely, t_h, p_prev_dup))
            self.db.execute("INSERT INTO core.understat_player_match_stats(season_id, match_id, team_id, player_id, understat_match_key, goals) VALUES (2025, %s, %s, %s, 'us_r2_prev', 2)", (m_lonely, t_h, p_prev_dup))
            self.db.execute("INSERT INTO core.player_match_advanced(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025, %s, %s, %s, 70)", (m_lonely, t_h, p_prev_dup))
            self.db.execute("INSERT INTO core.player_match_half_stats(season_id, match_id, team_id, player_id, period, minutes_played) VALUES (2025, %s, %s, %s, 'second_half', 45)", (m_lonely, t_h, p_prev_dup))
            self.db.execute("INSERT INTO core.player_physical_match(season_id, match_id, team_id, player_id, distance_m, source, as_of) VALUES (2025, %s, %s, %s, 8800, 'opta', '2025-03-19')", (m_lonely, t_h, p_prev_dup))
            self.db.execute("INSERT INTO core.pass_network_nodes(season_id, match_id, team_id, player_id, passes) VALUES (2025, %s, %s, %s, 15)", (m_lonely, t_h, p_prev_dup))
            self.db.execute("INSERT INTO core.pass_network_edges(season_id, match_id, team_id, from_player_id, to_player_id, passes) VALUES (2025, %s, %s, %s, %s, 4)", (m_lonely, t_h, p_prev_dup, p_ok_po))
            self.db.execute("INSERT INTO core.opta_shot_aggregates(season_id, match_id, team_id, player_id, total_shots) VALUES (2025, %s, %s, %s, 3)", (m_lonely, t_h, p_prev_dup))
            self.db.execute("INSERT INTO core.match_events(season_id, match_id, seq, player_id, related_player_id) VALUES (2025, %s, 1, %s, %s)", (m_lonely, p_ok_po, p_prev_dup))
            self.db.execute("INSERT INTO core.fbref_shots(season_id, match_id, shot_no, team_id, player_id, fbref_match_key, minute, xg) VALUES (2025, %s, 1, %s, %s, 'fb_r2_prev', '11', 0.12)", (m_lonely, t_h, p_prev_dup))
            self.db.execute("INSERT INTO core.understat_shots(season_id, match_id, shot_no, team_id, player_id, minute, xg) VALUES (2025, %s, 1, %s, %s, 11, 0.14)", (m_lonely, t_h, p_prev_dup))

            # 6e) PO_vs_PO clean hijack pair for dry-run Pass 3 projection!
            p_lam_c = self._mk_player(
                "João Victor", date(1999, 4, 19), "POR",
                pitch_key="p_r2lamc", opta_key="op_r2_jv",
                tm_key="920602", tm_name="João Lameira", tm_dob=date(1999, 4, 19),
                pa_names=("João Lameira",),
            )
            p_lam_d = self._mk_player(
                "João Lameira", date(1999, 4, 19), "POR",
                pitch_key="p_r2lamd", opta_key="op_r2_lam",
                pa_names=("João Lameira",),
            )

            # Seed 3 shared matches
            for k in range(3):
                m = self.db.execute(
                    "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, %s, 'finished', %s, %s, 2, 0, 'pitchapi') RETURNING id",
                    (seed["ed_epl"], date(2025, 10, 1 + k), t_h, t_o),
                ).fetchone()[0]
                self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match', 'opta', %s, %s, true)", (f"om_r2_p6_{k}", m))
                self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025, %s, %s, 'home', true), (2025, %s, %s, 'away', true)", (m, t_h, m, t_o))
                # Twin Example: is_starter=NULL
                for pid_x in (p_tw_o, p_tw_po):
                    self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025, %s, %s, %s, NULL, 39)", (m, t_h, pid_x))
                # Half Observed & Valid Alias: O has opta_lineup_details + lineup_players, PO has PitchAPI lineup_players (realistic O_vs_PO split!)
                for pid_x, sh_x, add_old in (
                    (p_obs_o, 21, True), (p_obs_po, 21, False),
                    (p_ok_o, 22, True), (p_ok_po, 22, False),
                    (p_sal_c, 10, True), (p_sal_d, 10, True),
                    (p_lam_c, 6, True), (p_lam_d, 6, True),
                ):
                    self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025, %s, %s, %s, true, %s)", (m, t_h, pid_x, sh_x))
                    if add_old:
                        self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025, %s, %s, %s, 90)", (m, t_h, pid_x))
                _emit_lineup_match(
                    pq_lu, f"om_r2_p6_{k}", "ot_r2_p6_h", "ot_r2_p6_o",
                    [
                        ("op_r2_p6_sal", "Mohamed Salah", 10, True, 90),
                        ("op_r2_lam", "João Lameira", 6, True, 90),
                        ("op_r2_ho_o", "Half Observed", 21, True, 90),
                        ("op_r2_va_o", "Valid Alias", 22, True, 90),
                    ],
                )
            # Separate match where Valid Alias's second Opta key op_r2_va_po is observed in raw parquet (never co-listed with op_r2_va_o!)
            m_va_sep = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-10', 'finished', %s, %s, 1, 0, 'opta') RETURNING id",
                (seed["ed_epl"], t_h, t_o),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match', 'opta', 'om_r2_p6_vasep', %s, true)", (m_va_sep,))
            self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025, %s, %s, 'home', true), (2025, %s, %s, 'away', true)", (m_va_sep, t_h, m_va_sep, t_o))
            self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025, %s, %s, %s, true, 22)", (m_va_sep, t_h, p_ok_po))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025, %s, %s, %s, 90)", (m_va_sep, t_h, p_ok_po))
            _emit_lineup_match(pq_lu, "om_r2_p6_vasep", "ot_r2_p6_h", "ot_r2_p6_o", [("op_r2_va_po", "Valid Alias", 22, True, 90)])

            # 6d) Native handle with retired PitchAPI key (is_current=false) -> api.public_id is p_v{native}!
            p_native = self._mk_player("Retired Alias Native", date(1995, 2, 2), "POR")
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('player', 'pitchapi', 'p_r2oldnat', %s, false)", (p_native,))
            p_live_loser = self._mk_player("Current Pitch Record", date(1995, 2, 2), "POR", pitch_key="p_r2livelos")

        # Test 6d native handle preservation
        handle_native = self.db.execute("SELECT api.public_id('player', %s)", (p_native,)).fetchone()[0]
        self.assertTrue(handle_native.startswith("p_v"), handle_native)
        with self.db.transaction(), self.db.cursor() as cur:
            ownership._merge_player_full(cur, p_live_loser, p_native, [])
        self.db.execute("SET ROLE vega_read")
        try:
            self.assertEqual(self.db.execute("SELECT api.internal_id('player', %s)", (handle_native,)).fetchone()[0], p_native)
            self.assertEqual(self.db.execute("SELECT api.internal_id('player', 'p_r2livelos')").fetchone()[0], p_native)
            self.assertIsNone(self.db.execute("SELECT api.internal_id('player', %s)", (f"p_v{p_live_loser:07d}",)).fetchone()[0])
        finally:
            self.db.execute("RESET ROLE")

        # Verify Migration 197 DDL ordering & open_matchday_restore comment!
        sql_197 = (ROOT / "sql" / "197_phase2_player_ownership_and_redirects.sql").read_text()
        self.assertGreater(
            sql_197.index("ALTER TABLE core.opta_lineup_details"),
            sql_197.index("INSERT INTO core.player_native_aliases"),
            "197 must place ALTER TABLE opta_lineup_details AFTER player_native_aliases backfill",
        )
        self.assertIn("i.is_current", sql_197)
        omd_txt = (ROOT / "vega" / "open_matchday_restore.py").read_text()
        self.assertNotIn("opta_player_key text + index on core.opta_lineup_details", omd_txt)

        # Verify _find_hijacker_adoption_candidate excludes p_bad_pa (contradictory PitchAPI entity_name) and returns unique p_race_ad!
        bio_moh = {"full_name": "Salah Mohsen", "player_name": "Salah Mohsen", "dob": date(1998, 9, 1)}
        self.assertEqual(ownership._find_hijacker_adoption_candidate(self.db, bio_moh, {p_sal_c, p_sal_d}), p_race_ad)

        with tempfile.TemporaryDirectory() as td:
            p_pl = _write_parquet(
                Path(td), "opta_players.parquet",
                {
                    "player_id": ["op_r2_tw_o", "op_r2_tw_po", "op_r2_ho_o", "op_r2_ho_po", "op_r2_va_o", "op_r2_va_po", "op_r2_p6_moh", "op_r2_p6_sal", "op_r2_jv", "op_r2_lam"],
                    "player_name": ["Twin Example", "Twin Example", "Half Observed", "Half Observed", "Valid Alias", "Valid Alias", "Salah Mohsen", "Mohamed Salah", "João Victor", "João Lameira"],
                    "first_name": ["Twin", "Twin", "Half", "Half", "Valid", "Valid", "Salah", "Mohamed", "João", "João"],
                    "last_name": ["Example", "Example", "Observed", "Observed", "Alias", "Alias", "Mohsen", "Salah", "Victor", "Lameira"],
                    "dob": [None, None, "1997-04-04", "1997-04-04", "1996-08-08", "1996-08-08", "1998-09-01", "1992-06-15", "1998-07-17", "1999-04-19"],
                    "nationality": ["Portugal"] * 6 + ["Egypt", "Egypt", "Brazil", "Portugal"],
                },
            )
            p_lu = _write_parquet(Path(td), "opta_lineups.parquet", pq_lu)

            self.db.execute("SET ROLE vega_collect")
            try:
                # Dry-run MUST project PO_vs_PO detached Lameira into Pass 3 dual_pitchapi_found!
                dry = ownership.repair_player_ownership(self.db, opta_players_path=p_pl, opta_lineups_path=p_lu, dry_run=True)
                self.assertEqual(dry["po_vs_po_detached_pending_pass3"], 1, dry)
                self.assertGreaterEqual(dry["dual_pitchapi_found"], 1, dry)

                # Race adoption candidate + inject single transient DeadlockDetected on first Pass 1 merge -> MUST retry and succeed!
                orig_find = ownership._find_hijacker_adoption_candidate
                orig_merge = ownership._merge_player_full
                raced = []
                deadlocked_once = []

                def _raced_find(c, b, excl):
                    cand = orig_find(c, b, excl)
                    if cand == p_race_ad and not raced:
                        raced.append(True)
                        with psycopg.connect(DSN, autocommit=True) as other:
                            other.execute("SET ROLE vega_collect")
                            with other.transaction():
                                other.execute("SELECT id FROM core.players WHERE id=%s FOR UPDATE", (p_race_ad,))
                                other.execute("UPDATE core.players SET name='Separate Real Person', birth_date='1980-03-14' WHERE id=%s", (p_race_ad,))
                    return cand

                def _flaky_merge(cur, dup_pid, canon_pid, *a, **kw):
                    if dup_pid == p_sal_d and not deadlocked_once:
                        deadlocked_once.append(True)
                        raise psycopg.errors.DeadlockDetected("simulated transient deadlock")
                    return orig_merge(cur, dup_pid, canon_pid, *a, **kw)

                with psycopg.connect(DSN, autocommit=True) as calc_conn:
                    calc_conn.execute("SET ROLE vega_calc")
                    with patch.object(ownership, "_find_hijacker_adoption_candidate", _raced_find), \
                         patch.object(ownership, "_merge_player_full", _flaky_merge):
                        res = ownership.repair_player_ownership(
                            self.db, opta_players_path=p_pl, opta_lineups_path=p_lu, calc_conn=calc_conn, dry_run=False,
                        )

                self.assertEqual(raced, [True])
                self.assertEqual(deadlocked_once, [True])
                self.assertEqual(res.get("status"), "ok", res)
                self.assertEqual(res.get("pairs_skipped_on_error"), 0, res)

                # 6b) Raced candidate MUST NOT adopt op_r2_p6_moh!
                self.assertFalse(
                    self.db.execute("SELECT EXISTS (SELECT 1 FROM core.provider_ids WHERE provider_key='op_r2_p6_moh' AND entity_id=%s)", (p_race_ad,)).fetchone()[0]
                )
                # 6a) Twin Example & Half Observed stayed separate; Valid Alias merged!
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.players WHERE id = ANY(%s) AND merged_into IS NULL", ([p_tw_o, p_tw_po],)).fetchone()[0], 2)
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.players WHERE id = ANY(%s) AND merged_into IS NULL", ([p_obs_o, p_obs_po],)).fetchone()[0], 2)
                self.assertEqual(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_ok_o,)).fetchone()[0], p_ok_po)

                # 6c) Lonely FBref/Understat/advanced/half-stats followed p_sal_d -> p_sal_c!
                for tbl in ("fbref_player_match_stats", "understat_player_match_stats", "player_match_advanced", "player_match_half_stats"):
                    self.assertEqual(
                        self.db.execute(f"SELECT player_id FROM core.{tbl} WHERE match_id=%s AND player_id = ANY(%s)", (m_lonely, [p_sal_c, p_sal_d])).fetchone()[0],
                        p_sal_c,
                        f"{tbl} must follow merged player {p_sal_d} -> {p_sal_c}",
                    )
                # Previously merged p_prev_dup swept to p_prev_canon across ALL 11 tables!
                for tbl in (
                    "fbref_player_match_stats", "understat_player_match_stats", "player_match_advanced",
                    "player_match_half_stats", "player_physical_match", "pass_network_nodes",
                    "opta_shot_aggregates", "fbref_shots", "understat_shots",
                ):
                    self.assertEqual(
                        self.db.execute(f"SELECT count(*) FROM core.{tbl} WHERE player_id=%s", (p_prev_dup,)).fetchone()[0],
                        0,
                        f"Residual sweep missed {tbl}",
                    )
                    self.assertGreaterEqual(
                        self.db.execute(f"SELECT count(*) FROM core.{tbl} WHERE player_id=%s", (p_prev_canon,)).fetchone()[0],
                        1,
                        f"Residual sweep failed to repoint {tbl} to {p_prev_canon}",
                    )
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.pass_network_edges WHERE from_player_id=%s", (p_prev_dup,)).fetchone()[0], 0)
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.match_events WHERE related_player_id=%s", (p_prev_dup,)).fetchone()[0], 0)

                # 6e) Non-transient DB error on a Pass 3 pair marks status='incomplete' & increments pairs_skipped_on_error without aborting!
                p_err_p = self._mk_player("Poison Pair", date(1995, 5, 5), "POR", pitch_key="p_r2errp", pa_names=("Poison Pair",))
                p_err_po = self._mk_player("Poison Pair", date(1995, 5, 5), "POR", pitch_key="p_r2errpo", opta_key="op_r2_err", pa_names=("Poison Pair",))
                for k in range(3):
                    m = self.db.execute("SELECT entity_id FROM core.provider_ids WHERE provider_key=%s", (f"om_r2_p6_{k}",)).fetchone()[0]
                    for pid_x in (p_err_p, p_err_po):
                        self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025, %s, %s, %s, true, 33)", (m, t_h, pid_x))
                with patch.object(ownership, "_merge_player_full", side_effect=psycopg.errors.CheckViolation("simulated poison error")):
                    res_err = ownership.repair_player_ownership(self.db, opta_players_path=p_pl, opta_lineups_path=p_lu, dry_run=False)
                self.assertEqual(res_err.get("status"), "incomplete", res_err)
                self.assertEqual(res_err.get("pairs_skipped_on_error"), 1, res_err)
            finally:
                self.db.execute("RESET ROLE")

    # ------------------------------------------------------------------
    # 7. Astra P1 Opta Daily Writers (ingest.py)
    # ------------------------------------------------------------------
    def test_r2_p1_opta_daily_writers_retired_and_locked_exact_key(self):
        from vega.panna import ingest

        self._reset_data()
        seed = self._seed_pitchapi_world()
        mid = seed["m_ars_che"]
        mid_psg = seed["m_psg_roma"]
        pid = seed["p_saka"]
        tid = seed["t_ars"]

        with self.db.transaction():
            self.db.execute(
                """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES
                   ('player', 'opta', 'op_r2_saka', %s, true),
                   ('team', 'opta', 'ot_r2_ars', %s, true),
                   ('match', 'opta', 'om_r2_ret_only', %s, false)""",
                (pid, tid, mid_psg),
            )
            self.db.execute(
                """INSERT INTO ops.family_provenance(match_id, family, provider) VALUES
                   (%s, 'events', 'pitchapi'), (%s, 'shots', 'pitchapi')
                   ON CONFLICT (match_id, family) DO UPDATE SET provider='pitchapi'""",
                (mid_psg, mid_psg),
            )
            # An Opta-only empty match with a retired Opta key for explicit allow_retired_replay=True positive check
            m_opta_empty = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-11-27', 'finished', %s, %s, 1, 0, 'opta') RETURNING id",
                (seed["ed_epl"], tid, seed["t_che"]),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.match_coverage(season_id, match_id) VALUES (2025, %s)", (m_opta_empty,))
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match', 'opta', 'om_r2_ret_opta', %s, false)", (m_opta_empty,))

        with tempfile.TemporaryDirectory() as td:
            # 7a) load_events & load_shot_events: default allow_retired_replay=False skips retired keys,
            #     AND even allow_retired_replay=True NEVER writes into PitchAPI-owned families!
            p_ev_ret = _write_parquet(
                Path(td), "ev_ret.parquet",
                {"match_id": ["om_r2_ret_only"], "event_type": ["goal"], "minute": [24], "second": [30], "team_id": ["ot_r2_ars"], "player_id": ["op_r2_saka"]},
            )
            p_sh_ret = _write_parquet(
                Path(td), "sh_ret.parquet",
                {"match_id": ["om_r2_ret_only"], "event_id": ["old_9909"], "minute": [24], "second": [30], "team_id": ["ot_r2_ars"], "player_id": ["op_r2_saka"], "x": [12.0], "y": [13.0]},
            )
            self.assertEqual(ingest.load_events(self.db, p_ev_ret), (1, 0))
            self.assertEqual(ingest.load_shot_events(self.db, p_sh_ret), (1, 0))
            self.assertEqual(ingest.load_events(self.db, p_ev_ret, allow_retired_replay=True), (1, 0))
            self.assertEqual(ingest.load_shot_events(self.db, p_sh_ret, allow_retired_replay=True), (1, 0))
            self.assertEqual(
                self.db.execute("SELECT family::text, provider::text FROM ops.family_provenance WHERE match_id=%s AND family IN ('events', 'shots') ORDER BY 1", (mid_psg,)).fetchall(),
                [("events", "pitchapi"), ("shots", "pitchapi")],
            )
            # Explicit allow_retired_replay=True succeeds on an Opta-only empty match!
            p_ev_op = _write_parquet(
                Path(td), "ev_ret_opta.parquet",
                {"match_id": ["om_r2_ret_opta"], "event_type": ["goal"], "minute": [10], "second": [0], "team_id": ["ot_r2_ars"], "player_id": ["op_r2_saka"]},
            )
            self.assertEqual(ingest.load_events(self.db, p_ev_op), (1, 0))
            self.assertEqual(ingest.load_events(self.db, p_ev_op, allow_retired_replay=True), (1, 1))

            # 7b-1) load_player_stats holds core.matches FOR NO KEY UPDATE BEFORE _copy_upsert (blocks concurrent FOR UPDATE NOWAIT!)
            with self.db.transaction():
                self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match', 'opta', 'om_r2_lock1', %s, true)", (mid,))
            p_stats1 = _write_parquet(
                Path(td), "stats1.parquet",
                {"match_id": ["om_r2_lock1"], "player_id": ["op_r2_saka"], "team_id": ["ot_r2_ars"], "player_name": ["Bukayo Saka"], "minsPlayed": [83], "touches": [45], "totalPass": [41]},
            )
            lock_blocked = []
            real_copy = ingest._copy_upsert

            def _check_parent_lock(c, tbl, *a, **kw):
                if tbl == "player_match_stats" and not lock_blocked:
                    with psycopg.connect(DSN, autocommit=True) as other:
                        try:
                            with other.transaction():
                                other.execute("SELECT id FROM core.matches WHERE id=%s FOR UPDATE NOWAIT", (mid,))
                            lock_blocked.append("ACQUIRED_BUG")
                        except psycopg.errors.LockNotAvailable:
                            lock_blocked.append("BLOCKED_OK")
                return real_copy(c, tbl, *a, **kw)

            with patch.object(ingest, "_copy_upsert", _check_parent_lock):
                ingest.load_player_stats(self.db, p_stats1, {}, set())
            self.assertEqual(lock_blocked, ["BLOCKED_OK"], "load_player_stats MUST hold FOR NO KEY UPDATE on core.matches before _copy_upsert!")

            # 7b-2) Exact (omid, vmid) is_current recheck under lock across ALL 6 daily loaders:
            # Swap om_old -> om_new (BOTH on the SAME mid!) right after map load and before write tx!
            def _swap_key_before_tx(old_key: str, new_key: str):
                with psycopg.connect(DSN, autocommit=True) as other:
                    with other.transaction():
                        other.execute("SELECT id FROM core.matches WHERE id=%s FOR UPDATE", (mid,))
                        other.execute("UPDATE core.provider_ids SET is_current=false WHERE entity_type='match' AND provider='opta' AND provider_key=%s", (old_key,))
                        other.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match', 'opta', %s, %s, true)", (new_key, mid))

            # Clear prior rows on mid
            self.db.execute("DELETE FROM core.player_match_stats WHERE season_id=2025 AND match_id=%s", (mid,))
            self.db.execute("DELETE FROM core.team_match_stats WHERE season_id=2025 AND match_id=%s", (mid,))
            self.db.execute("DELETE FROM core.opta_lineup_details WHERE season_id=2025 AND match_id=%s", (mid,))
            self.db.execute("DELETE FROM core.opta_player_xmetrics WHERE season_id=2025 AND match_id=%s", (mid,))
            self.db.execute("DELETE FROM core.opta_shot_aggregates WHERE season_id=2025 AND match_id=%s", (mid,))
            self.db.execute("DELETE FROM core.match_events WHERE season_id=2025 AND match_id=%s", (mid,))
            self.db.execute("DELETE FROM core.shots WHERE season_id=2025 AND match_id=%s", (mid,))

            # Helper: wrap _opta_effective_match_map / _opta_match_map_with_status to swap key right after returning
            orig_eff = ingest._opta_effective_match_map
            orig_stat = ingest._opta_match_map_with_status

            # 1) load_lineups
            def _swap_eff_lu(c):
                m = orig_eff(c)
                _swap_key_before_tx("om_r2_lock1", "om_r2_cur2")
                return m

            p_lu_swap = _write_parquet(
                Path(td), "lu_swap.parquet",
                {"match_id": ["om_r2_lock1"], "team_id": ["ot_r2_ars"], "player_id": ["op_r2_saka"], "player_name": ["Bukayo Saka"], "team_position": ["home"], "position": ["Forward"], "shirt_number": [7], "is_starter": [True], "minutes_played": [90], "formation_place": [7]},
            )
            with patch.object(ingest, "_opta_effective_match_map", _swap_eff_lu):
                self.assertEqual(ingest.load_lineups(self.db, p_lu_swap, {}, set()), (1, 0))
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.opta_lineup_details WHERE season_id=2025 AND match_id=%s", (mid,)).fetchone()[0], 0)

            # 2) load_player_stats (+ team_agg flush!)
            def _swap_eff_ps(c):
                m = orig_eff(c)
                _swap_key_before_tx("om_r2_cur2", "om_r2_cur3")
                return m

            p_ps_swap = _write_parquet(
                Path(td), "ps_swap.parquet",
                {"match_id": ["om_r2_cur2"], "player_id": ["op_r2_saka"], "team_id": ["ot_r2_ars"], "player_name": ["Bukayo Saka"], "minsPlayed": [83], "touches": [45], "totalPass": [41]},
            )
            with patch.object(ingest, "_opta_effective_match_map", _swap_eff_ps):
                self.assertEqual(ingest.load_player_stats(self.db, p_ps_swap, {}, set()), (1, 0))
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.player_match_stats WHERE season_id=2025 AND match_id=%s", (mid,)).fetchone()[0], 0)
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.team_match_stats WHERE season_id=2025 AND match_id=%s", (mid,)).fetchone()[0], 0)

            # 3) load_xmetrics (+ team_xg flush!)
            def _swap_eff_xm(c):
                m = orig_eff(c)
                _swap_key_before_tx("om_r2_cur3", "om_r2_cur4")
                return m

            p_xm_swap = _write_parquet(
                Path(td), "xm_swap.parquet",
                {"match_id": ["om_r2_cur3"], "player_id": ["op_r2_saka"], "team_id": ["ot_r2_ars"], "xg": [0.77]},
            )
            with patch.object(ingest, "_opta_effective_match_map", _swap_eff_xm):
                self.assertEqual(ingest.load_xmetrics(self.db, p_xm_swap), (1, 0))
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.opta_player_xmetrics WHERE season_id=2025 AND match_id=%s", (mid,)).fetchone()[0], 0)
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.team_match_stats WHERE season_id=2025 AND match_id=%s", (mid,)).fetchone()[0], 0)

            # 4) load_shot_aggregates
            def _swap_eff_sa(c):
                m = orig_eff(c)
                _swap_key_before_tx("om_r2_cur4", "om_r2_cur5")
                return m

            p_sa_swap = _write_parquet(
                Path(td), "sa_swap.parquet",
                {"match_id": ["om_r2_cur4"], "player_id": ["op_r2_saka"], "team_id": ["ot_r2_ars"], "total_shots": [4]},
            )
            with patch.object(ingest, "_opta_effective_match_map", _swap_eff_sa):
                self.assertEqual(ingest.load_shot_aggregates(self.db, p_sa_swap), (1, 0))
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.opta_shot_aggregates WHERE season_id=2025 AND match_id=%s", (mid,)).fetchone()[0], 0)

            # 5) load_events current-key swap
            def _swap_stat_ev(c):
                m, r = orig_stat(c)
                _swap_key_before_tx("om_r2_cur5", "om_r2_cur6")
                return m, r

            p_ev_swap = _write_parquet(
                Path(td), "ev_swap.parquet",
                {"match_id": ["om_r2_cur5"], "event_type": ["goal"], "minute": [30], "second": [0], "team_id": ["ot_r2_ars"], "player_id": ["op_r2_saka"]},
            )
            with patch.object(ingest, "_opta_match_map_with_status", _swap_stat_ev):
                self.assertEqual(ingest.load_events(self.db, p_ev_swap), (1, 0))
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.match_events WHERE season_id=2025 AND match_id=%s", (mid,)).fetchone()[0], 0)

            # 6) load_shot_events current-key swap
            def _swap_stat_sh(c):
                m, r = orig_stat(c)
                _swap_key_before_tx("om_r2_cur6", "om_r2_cur7")
                return m, r

            p_sh_swap = _write_parquet(
                Path(td), "sh_swap.parquet",
                {"match_id": ["om_r2_cur6"], "event_id": ["sh_swap_1"], "minute": [30], "second": [0], "team_id": ["ot_r2_ars"], "player_id": ["op_r2_saka"], "x": [85.0], "y": [45.0]},
            )
            with patch.object(ingest, "_opta_match_map_with_status", _swap_stat_sh):
                self.assertEqual(ingest.load_shot_events(self.db, p_sh_swap), (1, 0))
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.shots WHERE season_id=2025 AND match_id=%s", (mid,)).fetchone()[0], 0)

    # ==================================================================
    # ROUND 3 TEST-FIRST E2E REGRESSIONS (Fable R3 + Astra R3)
    # ==================================================================

    # ------------------------------------------------------------------
    # 8. Fable P0-1 + Astra P0-10 + Fable P1-1:
    #    Pass 6 preserves frozen agg.round_teams / agg.round_season_race,
    #    preserves/migrates agg.player_match_grades.first_z, and bumps
    #    core.matches.updated_at so past seasons fall due in worker.due_seasons!
    # ------------------------------------------------------------------
    def test_r3_p0_pass6_frozen_rounds_first_z_and_past_season_due(self):
        from vega import power, worker
        from vega.panna import ownership

        self._reset_data()
        seed = self._seed_pitchapi_world()
        pq_lu = self._empty_lu()

        with self.db.transaction():
            # Seed a past season (2023) with a finished PitchAPI league match whose updated_at predates its levels calc_run!
            self.db.execute(
                "INSERT INTO core.seasons(id, label) VALUES (2023, '2023/2024') ON CONFLICT DO NOTHING"
            )
            self.db.execute("SELECT core.ensure_season_partitions(2023)")
            c_epl = self.db.execute("SELECT competition_id FROM core.competition_seasons WHERE id=%s", (seed["ed_epl"],)).fetchone()[0]
            ed_2023 = self.db.execute(
                "INSERT INTO core.competition_seasons(competition_id, season_id, native_label) VALUES (%s, 2023, '2023/2024') RETURNING id",
                (c_epl,),
            ).fetchone()[0]
            t_h = self._mk_team("R3 P6 Home", "CZE", "ot_r3_p6_h")
            t_o = self._mk_team("R3 P6 Away", "CZE", "ot_r3_p6_o")

            # Pass 3 merge pair: p_dup (P_only) merges into p_surv (PO)
            p_dup = self._mk_player("Daniel Souček", dob=date(1998, 7, 18), cc="CZE", pitch_key="p_r3p6d", pa_names=["Daniel Souček"])
            p_surv = self._mk_player(
                "Daniel Souček", dob=date(1998, 7, 18), cc="CZE",
                pitch_key="p_r3p6s", opta_key="op_r3_p6_sou",
                tm_key="930601", tm_name="Daniel Souček", tm_dob=date(1998, 7, 18),
                pa_names=["Daniel Souček"],
            )
            # Pass 2 live pair: p_live contaminated on m_p2_bad, plays unrelated m_unrel
            p_live = self._mk_player("Aapo Mäenpää", dob=date(1998, 1, 14), cc="FIN", pitch_key="p_r3p6a", opta_key="op_r3_p6_aapo", pa_names=["Aapo Mäenpää"])
            p_wit = self._mk_player("Niilo Mäenpää", dob=date(1998, 1, 14), cc="FIN", opta_key="op_r3_p6_niilo")

            # 3 colliding matches in 2023 for Pass 3 (past season!) + 1 dup-only match in 2025 + 1 unrelated survivor match in 2025
            past_mids = []
            for k in range(3):
                m = self.db.execute(
                    """INSERT INTO core.matches(competition_season_id, season_id, match_date, kickoff_at, status,
                                                home_team_id, away_team_id, home_score, away_score, source, updated_at)
                       VALUES (%s, 2023, %s, %s, 'finished', %s, %s, 2, 1, 'pitchapi', '2024-06-01T12:00:00Z') RETURNING id""",
                    (ed_2023, date(2023, 10, 1 + k), f"2023-10-0{1 + k}T15:00:00Z", t_h, t_o),
                ).fetchone()[0]
                past_mids.append(m)
                self.db.execute(
                    "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta',%s,%s,true),('match','pitchapi',%s,%s,true)",
                    (f"om_r3_p6_23_{k}", m, f"m_r3p623{k}", m),
                )
                self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2023,%s,%s,'home',true),(2023,%s,%s,'away',true)", (m, t_h, m, t_o))
                self.db.execute(
                    "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2023,%s,%s,%s,true,14),(2023,%s,%s,%s,true,14)",
                    (m, t_h, p_dup, m, t_h, p_surv),
                )
                self.db.execute(
                    "INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played) VALUES (2023,%s,%s,%s,90),(2023,%s,%s,%s,90)",
                    (m, t_h, p_dup, m, t_h, p_surv),
                )
                self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2023,%s,%s,%s,90)", (m, t_h, p_surv))

            # Dup-only match in 2025 -> grade first_z=1.10 MUST migrate p_dup -> p_surv!
            m_dup_only = self.db.execute(
                """INSERT INTO core.matches(competition_season_id, season_id, match_date, kickoff_at, status,
                                            home_team_id, away_team_id, home_score, away_score, source)
                   VALUES (%s, 2025, '2025-10-12', '2025-10-12T15:00:00Z', 'finished', %s, %s, 1, 0, 'pitchapi') RETURNING id""",
                (seed["ed_epl"], t_h, t_o),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true)", (m_dup_only, t_h))
            self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,14)", (m_dup_only, t_h, p_dup))
            self.db.execute("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m_dup_only, t_h, p_dup))

            # Unrelated survivor match in 2025 -> first_z=1.25 MUST survive rebuild!
            m_unrel = seed["m_ars_che"]
            t_ars = seed["t_ars"]
            self.db.execute("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90) ON CONFLICT DO NOTHING", (m_unrel, t_ars, p_surv))

            # Pass 2 contaminated match in 2025 -> grade on (m_p2_bad, p_live) MUST be purged!
            m_p2_bad = self.db.execute(
                """INSERT INTO core.matches(competition_season_id, season_id, match_date, kickoff_at, status,
                                            home_team_id, away_team_id, home_score, away_score, source)
                   VALUES (%s, 2025, '2025-10-14', '2025-10-14T15:00:00Z', 'finished', %s, %s, 2, 0, 'opta') RETURNING id""",
                (seed["ed_epl"], t_h, t_o),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta','om_r3_p6_bad',%s,true)", (m_p2_bad,))
            self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m_p2_bad, t_h, m_p2_bad, t_o))
            for pid_x in (p_live, p_wit):
                self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,8)", (m_p2_bad, t_h, pid_x))
                self.db.execute("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m_p2_bad, t_h, pid_x))
                self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m_p2_bad, t_h, pid_x))
            _emit_lineup_match(pq_lu, "om_r3_p6_bad", "ot_r3_p6_h", "ot_r3_p6_o", [("op_r3_p6_niilo", "Niilo Mäenpää", 8, True, 90)])

        with psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            with calc_conn.transaction():
                # Published levels run for 2023 AFTER 2024-06-01 so 2023 is NOT initially due in worker.due_seasons!
                calc_conn.execute(
                    """INSERT INTO agg.calc_runs(kind, model_version, cohort_definition, status, started_at, finished_at)
                       VALUES ('levels', 'r3-test', 'season:2023', 'published', '2024-07-01T00:00:00Z', '2024-07-01T00:10:00Z')"""
                )
                run_id = calc_conn.execute(
                    """INSERT INTO agg.power_runs(kind, season_id, method_version, elo_initial, elo_k, elo_home_advantage,
                         regularisation_minutes, eligibility_minutes, total_weight, rate_weight, min_reference_matches, status)
                       VALUES ('players', 2025, 'r3-p6', 1500, 20, 60, 450, 900, 0.5, 0.5, 10, 'published') RETURNING id"""
                ).fetchone()[0]
                # Write dup-only match grade (first_z=1.10, z=1.90) and Pass 2 contaminated grade!
                calc_conn.execute(
                    """INSERT INTO agg.player_match_grades(season_id, match_id, player_id, award_season, team_id, role, minutes, z, first_z, run_id)
                       VALUES (2025,%s,%s,2025,%s,'centre_back',90,1.90,1.10,%s),
                              (2025,%s,%s,2025,%s,'centre_back',90,1.40,1.40,%s)""",
                    (m_dup_only, p_dup, t_h, run_id, m_p2_bad, p_live, t_h, run_id),
                )
                # Frozen closed rounds: Team of the Round & Season Race for live survivor p_surv, live p_live, AND merged loser p_dup!
                calc_conn.execute(
                    """INSERT INTO agg.league_rounds(competition_season_id, round_key, season_id, label, window_start, window_end, matches, played, excused, last_match_at, status, closed_at)
                       VALUES (%s,'w:2025-10-07',2025,'MD1','2025-10-07T00:00:00Z','2025-10-13T23:59:59Z',1,1,0,'2025-10-13T20:00:00Z','closed','2025-10-14T00:00:00Z'),
                              (%s,'w:2025-10-14',2025,'MD2','2025-10-14T00:00:00Z','2025-10-20T23:59:59Z',1,1,0,'2025-10-20T20:00:00Z','closed','2025-10-21T00:00:00Z')""",
                    (seed["ed_epl"], seed["ed_epl"]),
                )
                calc_conn.execute(
                    """INSERT INTO agg.round_teams(competition_season_id, round_key, slot, line, slot_role, formation, player_id, team_id, match_id, season_id, role, minutes, z)
                       VALUES (%s,'w:2025-10-07',1,1,'cb','4-3-3',%s,%s,%s,2025,'centre_back',90,2.5),
                              (%s,'w:2025-10-07',2,1,'cb','4-3-3',%s,%s,%s,2025,'centre_back',90,1.4),
                              (%s,'w:2025-10-14',1,1,'cb','4-3-3',%s,%s,%s,2025,'centre_back',90,1.9)""",
                    (seed["ed_epl"], p_surv, t_ars, m_unrel, seed["ed_epl"], p_live, t_h, m_p2_bad, seed["ed_epl"], p_dup, t_h, m_dup_only),
                )
                calc_conn.execute(
                    """INSERT INTO agg.round_season_race(competition_season_id, round_key, rank, player_id, team_id, z, matches, minutes)
                       VALUES (%s,'w:2025-10-07',1,%s,%s,2.5,5,450),
                              (%s,'w:2025-10-07',2,%s,%s,1.4,4,360),
                              (%s,'w:2025-10-14',1,%s,%s,1.9,3,270)""",
                    (seed["ed_epl"], p_surv, t_ars, seed["ed_epl"], p_live, t_h, seed["ed_epl"], p_dup, t_h),
                )
            # Write first_z=1.25 then z=2.50 on unrelated survivor match via real power.write_match_grades (separate tx per call)!
            with calc_conn.transaction():
                power.write_match_grades(calc_conn, 2025, [(2025, m_unrel, p_surv, t_ars, "centre_back", 90, 1.25)], None, run_id)
            with calc_conn.transaction():
                power.write_match_grades(calc_conn, 2025, [(2025, m_unrel, p_surv, t_ars, "centre_back", 90, 2.50)], None, run_id)
            # Ensure dup-only and Pass 2 grades remain seeded alongside the write_match_grades rows
            with calc_conn.transaction():
                calc_conn.execute(
                    """INSERT INTO agg.player_match_grades(season_id, match_id, player_id, award_season, team_id, role, minutes, z, first_z, run_id)
                       VALUES (2025,%s,%s,2025,%s,'centre_back',90,1.90,1.10,%s),
                              (2025,%s,%s,2025,%s,'centre_back',90,1.40,1.40,%s)
                       ON CONFLICT (season_id, match_id, player_id) DO NOTHING""",
                    (m_dup_only, p_dup, t_h, run_id, m_p2_bad, p_live, t_h, run_id),
                )

            now_check = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)
            self.assertNotIn(2023, worker.due_seasons(self.db, now_check), "Past season 2023 should NOT be due before repair")

            with tempfile.TemporaryDirectory() as td:
                p_pl = _write_parquet(
                    Path(td), "opta_players.parquet",
                    {
                        "player_id": ["op_r3_p6_sou", "op_r3_p6_aapo", "op_r3_p6_niilo"],
                        "player_name": ["Daniel Souček", "A. Mäenpää", "N. Mäenpää"],
                        "first_name": ["Daniel", "Aapo", "Niilo"],
                        "last_name": ["Souček", "Mäenpää", "Mäenpää"],
                        "dob": ["1998-07-18", "1998-01-14", "1998-01-14"],
                        "nationality": ["Czech Republic", "Finland", "Finland"],
                    },
                )
                p_lu = _write_parquet(Path(td), "opta_lineups.parquet", pq_lu)

                self.db.execute("SET ROLE vega_collect")
                try:
                    res = ownership.repair_player_ownership(
                        self.db, opta_players_path=p_pl, opta_lineups_path=p_lu, calc_conn=calc_conn, dry_run=False,
                    )
                finally:
                    self.db.execute("RESET ROLE")

            self.assertEqual(res["dual_pitchapi_merged"], 1, res)
            self.assertEqual(res["contaminated_rows_purged"], 1, res)

            # 1. Fable P0-1: Frozen agg.round_teams & agg.round_season_race PRESERVED for live players AND repointed for merged loser!
            self.assertEqual(
                calc_conn.execute("SELECT round_key, slot, player_id FROM agg.round_teams ORDER BY round_key, slot").fetchall(),
                [("w:2025-10-07", 1, p_surv), ("w:2025-10-07", 2, p_live), ("w:2025-10-14", 1, p_surv)],
            )
            self.assertEqual(
                calc_conn.execute("SELECT round_key, rank, player_id FROM agg.round_season_race ORDER BY round_key, rank").fetchall(),
                [("w:2025-10-07", 1, p_surv), ("w:2025-10-07", 2, p_live), ("w:2025-10-14", 1, p_surv)],
            )

            # 2. Astra P0-10: Unrelated survivor match preserves first_z=1.25 across real grade rebuild;
            #    dup-only match migrated first_z=1.10 to p_surv; Pass 2 purged (m_p2_bad, p_live) deleted!
            with calc_conn.transaction():
                power.write_match_grades(calc_conn, 2025, [(2025, m_unrel, p_surv, t_ars, "centre_back", 90, 2.50)], None, run_id)
            unrel_fz, unrel_z = calc_conn.execute(
                "SELECT first_z, z FROM agg.player_match_grades WHERE season_id=2025 AND match_id=%s AND player_id=%s",
                (m_unrel, p_surv),
            ).fetchone()
            self.assertAlmostEqual(unrel_fz, 1.25, places=3, msg="Unrelated survivor match MUST preserve first_z")
            self.assertAlmostEqual(unrel_z, 2.50, places=3)
            mig_row = calc_conn.execute(
                "SELECT first_z FROM agg.player_match_grades WHERE season_id=2025 AND match_id=%s AND player_id=%s",
                (m_dup_only, p_surv),
            ).fetchone()
            self.assertIsNotNone(mig_row, "Dup-only match grade should migrate to survivor preserving first_z")
            self.assertAlmostEqual(mig_row[0], 1.10, places=3)
            self.assertEqual(
                calc_conn.execute("SELECT count(*) FROM agg.player_match_grades WHERE player_id=%s", (p_dup,)).fetchone()[0], 0,
            )
            self.assertEqual(
                calc_conn.execute("SELECT count(*) FROM agg.player_match_grades WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_p2_bad, p_live)).fetchone()[0],
                0,
                "Pass 2 contaminated player-match grade MUST be deleted",
            )

            # 3. Fable P1-1: Past season 2023 finished match updated_at bumped so worker.due_seasons() triggers refresh_daily!
            self.assertIn(2023, worker.due_seasons(self.db, now_check), "Past season 2023 MUST fall due in worker.due_seasons after Pass 6")

    # ------------------------------------------------------------------
    # 9. Astra P0-1, P0-2, P0-3, P0-4, P1-8:
    #    Pass 1 PO_vs_PO detach stamp check + measured starter slots;
    #    Pass 2 NULL is_starter + partial-bench substitute protection,
    #    locked live shirt/team recheck + mutually conflicting FOR NO KEY UPDATE locks,
    #    and explicit ops.family_provenance authority after PitchAPI match key retirement!
    # ------------------------------------------------------------------
    def test_r3_p0_pass1_detach_stamp_slots_and_pass2_partial_bench_locks_provenance(self):
        from vega.panna import ingest, ownership

        self._reset_data()
        seed = self._seed_pitchapi_world()
        pq_lu = self._empty_lu()

        with self.db.transaction():
            t_h = self._mk_team("R3 P12 Home", "FIN", "ot_r3_p12_h")
            t_o = self._mk_team("R3 P12 Away", "FIN", "ot_r3_p12_o")

            # (A) Astra P0-1: PO_vs_PO detach where m0 has affirmative opta_player_key='op_r3_moh' on c -> MUST preserve all 4 Opta tables & review!
            p_det_c = self._mk_player(
                "Salah Mohsen", dob=date(1992, 6, 15), cc="EGY",
                pitch_key="p_r3detc", opta_key="op_r3_moh",
                tm_key="931201", tm_name="Mohamed Salah", tm_dob=date(1992, 6, 15),
                pa_names=["Mohamed Salah"],
            )
            p_det_d = self._mk_player(
                "Mohamed Salah", dob=date(1992, 6, 15), cc="EGY",
                pitch_key="p_r3detd", opta_key="op_r3_sal",
                pa_names=["Mohamed Salah"],
            )
            det_mids = []
            for k in range(3):
                m = self.db.execute(
                    "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, %s, 'finished', %s, %s, 2, 0, 'pitchapi') RETURNING id",
                    (seed["ed_epl"], date(2025, 10, 1 + k), t_h, t_o),
                ).fetchone()[0]
                det_mids.append(m)
                self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta',%s,%s,true),('match','pitchapi',%s,%s,true)", (f"om_r3_det_{k}", m, f"m_r3det{k}", m))
                self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m, t_h, m, t_o))
                for pid_x in (p_det_c, p_det_d):
                    self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,10)", (m, t_h, pid_x))
                    stamp = "op_r3_moh" if (pid_x == p_det_c and k == 0) else None
                    self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played, opta_player_key) VALUES (2025,%s,%s,%s,90,%s)", (m, t_h, pid_x, stamp))
                    if pid_x == p_det_c:
                        self.db.execute("INSERT INTO core.opta_player_xmetrics(season_id, match_id, team_id, player_id, xg) VALUES (2025,%s,%s,%s,0.44)", (m, t_h, pid_x))
                _emit_lineup_match(pq_lu, f"om_r3_det_{k}", "ot_r3_p12_h", "ot_r3_p12_o", [("op_r3_sal", "Mohamed Salah", 10, True, 90)])

            # (B) Astra P1-8: Pass 1 pair with 0 measured starter slots (is_starter IS NULL) -> MUST NOT swap/merge!
            p_null_c = self._mk_player(
                "Null Hijacker", dob=date(1995, 5, 5), cc="FRA",
                pitch_key="p_r3nulc", opta_key="op_r3_nh",
                tm_key="931202", tm_name="Real Victim", tm_dob=date(1995, 5, 5),
                pa_names=["Real Victim"],
            )
            p_null_d = self._mk_player("Real Victim", dob=date(1995, 5, 5), cc="FRA", opta_key="op_r3_nv")
            for k in range(3):
                m = det_mids[k]
                for pid_x in (p_null_c, p_null_d):
                    self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,NULL,19)", (m, t_h, pid_x))
                    self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_h, pid_x))
                pq_lu["match_id"].append(f"om_r3_det_{k}"); pq_lu["team_id"].append("ot_r3_p12_h"); pq_lu["player_id"].append("op_r3_nv")
                pq_lu["player_name"].append("Real Victim"); pq_lu["shirt_number"].append(19); pq_lu["is_starter"].append(True)
                pq_lu["minutes_played"].append(90); pq_lu["formation_place"].append(9)

            # (C) Astra P0-2, P0-3, P0-4: Pass 2 Aapo / Niilo scenarios!
            p_aapo = self._mk_player("Aapo Mäenpää", dob=date(1998, 1, 14), cc="FIN", pitch_key="p_r3aapo", opta_key="op_r3_aapo", pa_names=["Aapo Mäenpää"])
            p_niilo = self._mk_player("Niilo Mäenpää", dob=date(1998, 1, 14), cc="FIN", opta_key="op_r3_niilo")

            # C1: is_starter IS NULL + 15 mins -> MUST survive!
            m_null_st = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s,2025,'2025-10-05','finished',%s,%s,1,0,'opta') RETURNING id",
                (seed["ed_epl"], t_h, t_o),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta','om_r3_nst',%s,true)", (m_null_st,))
            self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m_null_st, t_h, m_null_st, t_o))
            self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,NULL,8),(2025,%s,%s,%s,true,8)", (m_null_st, t_h, p_aapo, m_null_st, t_h, p_niilo))
            self.db.execute("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,15),(2025,%s,%s,%s,75)", (m_null_st, t_h, p_aapo, m_null_st, t_h, p_niilo))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,15),(2025,%s,%s,%s,75)", (m_null_st, t_h, p_aapo, m_null_st, t_h, p_niilo))
            _emit_lineup_match(pq_lu, "om_r3_nst", "ot_r3_p12_h", "ot_r3_p12_o", [("op_r3_niilo", "Niilo Mäenpää", 8, True, 75)])

            # C2: is_starter IS FALSE + 15 mins on PARTIAL BENCH (11 starters + 1 unrelated sub) -> MUST survive!
            m_part_bench = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s,2025,'2025-10-06','finished',%s,%s,1,0,'opta') RETURNING id",
                (seed["ed_epl"], t_h, t_o),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta','om_r3_pbench',%s,true)", (m_part_bench,))
            self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m_part_bench, t_h, m_part_bench, t_o))
            self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,false,8),(2025,%s,%s,%s,true,8)", (m_part_bench, t_h, p_aapo, m_part_bench, t_h, p_niilo))
            self.db.execute("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,15),(2025,%s,%s,%s,75)", (m_part_bench, t_h, p_aapo, m_part_bench, t_h, p_niilo))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,15),(2025,%s,%s,%s,75)", (m_part_bench, t_h, p_aapo, m_part_bench, t_h, p_niilo))
            _emit_lineup_match(
                pq_lu, "om_r3_pbench", "ot_r3_p12_h", "ot_r3_p12_o",
                [("op_r3_niilo", "Niilo Mäenpää", 8, True, 75), ("op_r3_other_sub", "Other Sub", 98, False, 5)],
            )

            # C3 (Astra P0-4): Explicit ops.family_provenance='pitchapi' on events while PitchAPI match key is RETIRED (is_current=false)!
            m_ret_pa = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s,2025,'2025-10-07','finished',%s,%s,2,1,'pitchapi') RETURNING id",
                (seed["ed_epl"], t_h, t_o),
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta','om_r3_retpa',%s,true),('match','pitchapi','m_r3retpa',%s,false)",
                (m_ret_pa, m_ret_pa),
            )
            self.db.execute("INSERT INTO ops.family_provenance(match_id, family, provider) VALUES (%s,'events','pitchapi'),(%s,'lineups','opta')", (m_ret_pa, m_ret_pa))
            self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m_ret_pa, t_h, m_ret_pa, t_o))
            for pid_x in (p_aapo, p_niilo):
                self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,8)", (m_ret_pa, t_h, pid_x))
                self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m_ret_pa, t_h, pid_x))
            self.db.execute("INSERT INTO core.match_events(season_id, match_id, seq, player_id, related_player_id) VALUES (2025,%s,1,%s,%s)", (m_ret_pa, p_aapo, p_aapo))
            _emit_lineup_match(pq_lu, "om_r3_retpa", "ot_r3_p12_h", "ot_r3_p12_o", [("op_r3_niilo", "Niilo Mäenpää", 8, True, 90)])

            # C4 (Astra P0-3): Live shirt fix committed BEFORE lock -> MUST survive; concurrent ingest writer AFTER lock -> MUST block on FOR NO KEY UPDATE!
            m_live_sh = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s,2025,'2025-10-08','finished',%s,%s,2,1,'opta') RETURNING id",
                (seed["ed_epl"], t_h, t_o),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta','om_r3_lsh',%s,true)", (m_live_sh,))
            self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m_live_sh, t_h, m_live_sh, t_o))
            for pid_x in (p_aapo, p_niilo):
                self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,8)", (m_live_sh, t_h, pid_x))
                self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m_live_sh, t_h, pid_x))
            _emit_lineup_match(pq_lu, "om_r3_lsh", "ot_r3_p12_h", "ot_r3_p12_o", [("op_r3_niilo", "Niilo Mäenpää", 8, True, 90)])

            m_lock_blk = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s,2025,'2025-10-09','finished',%s,%s,2,1,'opta') RETURNING id",
                (seed["ed_epl"], t_h, t_o),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta','om_r3_lblk',%s,true)", (m_lock_blk,))
            self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m_lock_blk, t_h, m_lock_blk, t_o))
            for pid_x in (p_aapo, p_niilo):
                self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,8)", (m_lock_blk, t_h, pid_x))
                self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m_lock_blk, t_h, pid_x))
            _emit_lineup_match(pq_lu, "om_r3_lblk", "ot_r3_p12_h", "ot_r3_p12_o", [("op_r3_niilo", "Niilo Mäenpää", 8, True, 90)])

            # (D) Astra P0-4 Pass 3: retired PitchAPI match key + explicit ops.family_provenance='pitchapi' preserves PitchAPI position & stats!
            p_p3_d = self._mk_player("Tomas Holes", dob=date(1993, 3, 31), cc="CZE", pitch_key="p_r3p3d", pa_names=["Tomas Holes"])
            p_p3_c = self._mk_player(
                "Tomas Holes", dob=date(1993, 3, 31), cc="CZE",
                pitch_key="p_r3p3c", opta_key="op_r3_hol",
                tm_key="931203", tm_name="Tomas Holes", tm_dob=date(1993, 3, 31),
                pa_names=["Tomas Holes"],
            )
            p3_mids = []
            for k in range(3):
                m = self.db.execute(
                    "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s,2025,%s,'finished',%s,%s,1,0,'pitchapi') RETURNING id",
                    (seed["ed_epl"], date(2025, 10, 15 + k), t_h, t_o),
                ).fetchone()[0]
                p3_mids.append(m)
                self.db.execute(
                    "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta',%s,%s,true),('match','pitchapi',%s,%s,%s)",
                    (f"om_r3_p3_{k}", m, f"m_r3p3_{k}", m, k > 0),  # k=0 has RETIRED PitchAPI match key!
                )
                self.db.execute("INSERT INTO ops.family_provenance(match_id, family, provider) VALUES (%s,'lineups','pitchapi'),(%s,'player_stats','pitchapi')", (m, m))
                self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true)", (m, t_h))
                self.db.execute(
                    "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number, position_id) VALUES (2025,%s,%s,%s,true,3,7),(2025,%s,%s,%s,true,3,3)",
                    (m, t_h, p_p3_d, m, t_h, p_p3_c),
                )
                self.db.execute(
                    "INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played, position_id, accurate_passes) VALUES (2025,%s,%s,%s,90,7,55),(2025,%s,%s,%s,90,3,48)",
                    (m, t_h, p_p3_d, m, t_h, p_p3_c),
                )
                self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_h, p_p3_c))

        with tempfile.TemporaryDirectory() as td:
            p_pl = _write_parquet(
                Path(td), "opta_players.parquet",
                {
                    "player_id": ["op_r3_moh", "op_r3_sal", "op_r3_nh", "op_r3_nv", "op_r3_aapo", "op_r3_niilo", "op_r3_hol"],
                    "player_name": ["Salah Mohsen", "Mohamed Salah", "Null Hijacker", "Real Victim", "A. Mäenpää", "N. Mäenpää", "Tomas Holes"],
                    "first_name": ["Salah", "Mohamed", "Null", "Real", "Aapo", "Niilo", "Tomas"],
                    "last_name": ["Mohsen", "Salah", "Hijacker", "Victim", "Mäenpää", "Mäenpää", "Holes"],
                    "dob": ["1998-09-01", "1992-06-15", "1999-01-01", "1995-05-05", "1998-01-14", "1998-01-14", "1993-03-31"],
                    "nationality": ["Egypt", "Egypt", "France", "France", "Finland", "Finland", "Czech Republic"],
                },
            )
            p_lu = _write_parquet(Path(td), "opta_lineups.parquet", pq_lu)

            shirt_fix_fired = []
            writer_blocked = []
            base_conn = self.db

            class _CurHook:
                def __init__(self, inner):
                    self._inner = inner
                def __enter__(self):
                    self._inner.__enter__()
                    return self
                def __exit__(self, *a):
                    return self._inner.__exit__(*a)
                def __getattr__(self, k):
                    return getattr(self._inner, k)
                def execute(self, stmt, params=None):
                    s = str(stmt)
                    if (
                        not shirt_fix_fired
                        and "FROM core.matches WHERE id = ANY(%s) ORDER BY id" in s
                        and params and isinstance(params[0], list) and m_live_sh in params[0]
                    ):
                        shirt_fix_fired.append(True)
                        with psycopg.connect(DSN, autocommit=True) as w:
                            with w.transaction():
                                w.execute("SELECT id FROM core.matches WHERE id=%s FOR UPDATE", (m_live_sh,))
                                w.execute("UPDATE core.lineup_players SET shirt_number=22 WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_live_sh, p_aapo))
                    res = self._inner.execute(stmt, params)
                    if (
                        not writer_blocked
                        and "FROM ops.family_provenance WHERE match_id = ANY(%s)" in s
                        and params and isinstance(params[0], list) and m_lock_blk in params[0]
                    ):
                        with psycopg.connect(DSN, autocommit=True) as w:
                            try:
                                with w.transaction():
                                    w.execute("SET LOCAL lock_timeout = '300ms'")
                                    ingest._lock_and_verify_current_opta_matches(w, {("om_r3_lblk", m_lock_blk)})
                                    writer_blocked.append("ENTERED_CONCURRENTLY")
                            except psycopg.errors.LockNotAvailable:
                                writer_blocked.append("BLOCKED_OK")
                    return res

            class _ConnHook:
                def __getattr__(self, k):
                    return getattr(base_conn, k)
                def cursor(self, *a, **kw):
                    return _CurHook(base_conn.cursor(*a, **kw))

            with psycopg.connect(DSN, autocommit=True) as calc_conn:
                calc_conn.execute("SET ROLE vega_calc")
                self.db.execute("SET ROLE vega_collect")
                try:
                    res = ownership.repair_player_ownership(
                        _ConnHook(), opta_players_path=p_pl, opta_lineups_path=p_lu, calc_conn=calc_conn, dry_run=False,
                    )
                finally:
                    self.db.execute("RESET ROLE")

        # Astra P0-1: PO_vs_PO detach preserved affirmatively stamped m0 across Opta tables & opened review, detached m1/m2!
        self.assertEqual(res["hijacks_po_detached"], 1, res)
        self.assertEqual(
            self.db.execute("SELECT opta_player_key FROM core.opta_lineup_details WHERE season_id=2025 AND match_id=%s AND player_id=%s", (det_mids[0], p_det_c)).fetchall(),
            [("op_r3_moh",)],
            "PO_vs_PO detach MUST preserve affirmatively stamped opta_lineup_details row",
        )
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM core.opta_player_xmetrics WHERE season_id=2025 AND match_id=%s AND player_id=%s", (det_mids[0], p_det_c)).fetchone()[0],
            1,
            "PO_vs_PO detach MUST preserve sibling Opta table rows on stamped match",
        )
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM core.opta_lineup_details WHERE season_id=2025 AND match_id=%s AND player_id=%s", (det_mids[1], p_det_c)).fetchone()[0],
            0,
        )
        self.assertTrue(
            self.db.execute("SELECT EXISTS (SELECT 1 FROM ops.identity_review WHERE reason='AFFIRMATIVE_SOURCE_KEY_CONFLICT' AND provider_key LIKE 'detach_stamp_conflict:%%')").fetchone()[0],
        )

        # Astra P1-8: 0 measured starter slots -> NOT swapped/merged!
        self.assertIsNone(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_null_d,)).fetchone()[0])

        # Astra P0-2: is_starter IS NULL AND partial-bench substitute BOTH survived!
        self.assertEqual(
            self.db.execute("SELECT minutes_played FROM core.player_match_stats WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_null_st, p_aapo)).fetchall(),
            [(15,)],
            "Pass 2 MUST preserve is_starter IS NULL with positive minutes",
        )
        self.assertEqual(
            self.db.execute("SELECT minutes_played FROM core.player_match_stats WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_part_bench, p_aapo)).fetchall(),
            [(15,)],
            "Pass 2 MUST preserve substitute on partial-bench Opta export (1 unrelated sub != complete bench)",
        )

        # Astra P0-3: Live shirt fix before lock survived AND concurrent ingest writer blocked by FOR NO KEY UPDATE!
        self.assertTrue(shirt_fix_fired)
        self.assertEqual(
            self.db.execute("SELECT shirt_number FROM core.lineup_players WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_live_sh, p_aapo)).fetchall(),
            [(22,)],
            "Pass 2 MUST re-read live shirt_number under lock and keep corrected shirt 22",
        )
        self.assertEqual(writer_blocked, ["BLOCKED_OK"], "Pass 2 match lock MUST mutually conflict with ingest FOR NO KEY UPDATE")

        # Astra P0-4: Explicit PitchAPI provenance survives retired PitchAPI match key in BOTH Pass 2 and Pass 3!
        self.assertEqual(
            self.db.execute("SELECT player_id, related_player_id FROM core.match_events WHERE season_id=2025 AND match_id=%s", (m_ret_pa,)).fetchall(),
            [(p_aapo, p_aapo)],
            "Pass 2 MUST honor explicit ops.family_provenance='pitchapi' even when match PitchAPI key is is_current=false",
        )
        self.assertEqual(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_p3_d,)).fetchone()[0], p_p3_c)
        self.assertEqual(
            self.db.execute(
                "SELECT lp.position_id, pms.accurate_passes FROM core.lineup_players lp JOIN core.player_match_stats pms USING(season_id, match_id, player_id) WHERE lp.season_id=2025 AND lp.match_id=%s AND lp.player_id=%s",
                (p3_mids[0], p_p3_c),
            ).fetchone(),
            (7, 55),
            "Pass 3 MUST honor explicit ops.family_provenance='pitchapi' even when match PitchAPI key is is_current=false",
        )

    # ------------------------------------------------------------------
    # 10. Astra P0-5, P0-6, P0-7, P1-2 + Fable P1-2:
    #     Pass 3 hijacked-PO Opta bio veto; Pass 3 & Pass 4 locked identity
    #     re-verification under FOR UPDATE; player_fact_observations lineage
    #     preservation; fbref/understat conflict preservation; sibling collision
    #     resolution in _sweep_residual_unindexed_refs!
    # ------------------------------------------------------------------
    def test_r3_p0_pass3_pass4_locked_identity_hijack_po_veto_and_facts_preservation(self):
        from vega.panna import ownership

        self._reset_data()
        seed = self._seed_pitchapi_world()
        pq_lu = self._empty_lu()

        with self.db.transaction():
            t_h = self._mk_team("R3 P34 Home", "MLI", "ot_r3_p34_h")
            t_o = self._mk_team("R3 P34 Away", "MLI", "ot_r3_p34_o")

            # (A) Fable P1-2: Hijacked PO (PA='Mamadou Sangaré', Opta='op_r3_mus' bio 'Mustapha Sangaré', deferred in Pass 1)
            #     + P_only ('Mustapha Sangaré', no Opta key) sharing 3 shirt slots -> Pass 3 MUST NOT fuse them via hijacked Opta bio!
            p_hj_po = self._mk_player(
                "Mustapha Sangaré", dob=None, cc="MLI",
                pitch_key="p_r3hjpo", opta_key="op_r3_mus",
                pa_names=["Mamadou Sangaré"],
            )
            p_hj_o = self._mk_player("Mamadou Sangaré", dob=None, cc="MLI", opta_key="op_r3_mam")
            p_mus_ponly = self._mk_player("Mustapha Sangaré", dob=None, cc="MLI", pitch_key="p_r3musp", pa_names=["Mustapha Sangaré"])

            # (B) Astra P0-5 Pass 3 TOCTOU: p_race3_d mutated right before Pass 3 lock -> MUST abort merge!
            p_race3_d = self._mk_player("Petr Sevcik", dob=date(1994, 5, 2), cc="CZE", pitch_key="p_r3r3d", pa_names=["Petr Sevcik"])
            p_race3_c = self._mk_player(
                "Petr Sevcik", dob=date(1994, 5, 2), cc="CZE",
                pitch_key="p_r3r3c", opta_key="op_r3_r3c",
                tm_key="933401", tm_name="Petr Sevcik", tm_dob=date(1994, 5, 2),
                pa_names=["Petr Sevcik"],
            )

            # (C) Astra P0-5 Pass 4 TOCTOU: p_race4_o mutated right before Pass 4 lock -> MUST abort merge!
            p_race4_o = self._mk_player("Lukas Provod", dob=date(1996, 10, 23), cc="CZE", opta_key="op_r3_r4o")
            p_race4_po = self._mk_player(
                "Lukas Provod", dob=date(1996, 10, 23), cc="CZE",
                pitch_key="p_r3r4po", opta_key="op_r3_r4po",
                tm_key="933402", tm_name="Lukas Provod", tm_dob=date(1996, 10, 23),
                pa_names=["Lukas Provod"],
            )

            # (D) Valid Pass 3 merge for Astra P0-6 (player_fact_observations lineage) & Astra P0-7 (fbref conflicting goals)!
            p_val_d = self._mk_player("Jan Boril", dob=date(1991, 1, 11), cc="CZE", pitch_key="p_r3vald", pa_names=["Jan Boril"])
            p_val_c = self._mk_player(
                "Jan Boril", dob=date(1991, 1, 11), cc="CZE",
                pitch_key="p_r3valc", opta_key="op_r3_valc",
                tm_key="933403", tm_name="Jan Boril", tm_dob=date(1991, 1, 11),
                pa_names=["Jan Boril"],
            )
            self.db.execute(
                """INSERT INTO core.player_fact_observations(source, source_player_id, player_id, source_url, observed_on, preferred_foot)
                   VALUES ('round3', 'canonical', %s, 'https://profile.test/canonical', '2025-01-01', NULL),
                          ('round3', 'independent', %s, 'https://profile.test/independent', '2025-01-01', 'left')""",
                (p_val_c, p_val_d),
            )

            # 3 shared matches
            mids = []
            for k in range(3):
                m = self.db.execute(
                    "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s,2025,%s,'finished',%s,%s,2,1,'pitchapi') RETURNING id",
                    (seed["ed_epl"], date(2025, 10, 1 + k), t_h, t_o),
                ).fetchone()[0]
                mids.append(m)
                self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta',%s,%s,true),('match','pitchapi',%s,%s,true)", (f"om_r3_34_{k}", m, f"m_r334_{k}", m))
                self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m, t_h, m, t_o))
                for pid_x, sh_x, add_o in [
                    (p_hj_po, 18, True), (p_hj_o, 18, True), (p_mus_ponly, 18, False),
                    (p_race3_d, 17, False), (p_race3_c, 17, True),
                    (p_race4_o, 21, True), (p_race4_po, 21, False),
                    (p_val_d, 15, False), (p_val_c, 15, True),
                ]:
                    self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,%s)", (m, t_h, pid_x, sh_x))
                    if add_o:
                        self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_h, pid_x))
                _emit_lineup_match(
                    pq_lu, f"om_r3_34_{k}", "ot_r3_p34_h", "ot_r3_p34_o",
                    [("op_r3_mam", "Mamadou Sangaré", 18, True, 90), ("op_r3_r4o", "Lukas Provod", 21, True, 90)],
                )

            # Separate match for op_r3_r4po so BOTH Pass 4 keys have >= 1 observed raw appearance!
            m_sep = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s,2025,'2025-10-10','finished',%s,%s,1,0,'opta') RETURNING id",
                (seed["ed_epl"], t_h, t_o),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta','om_r3_34_sep',%s,true)", (m_sep,))
            _emit_lineup_match(pq_lu, "om_r3_34_sep", "ot_r3_p34_h", "ot_r3_p34_o", [("op_r3_r4po", "Lukas Provod", 21, True, 90)])

            # Joint match for p_hj_po with match_actions so Pass 1 defers (p_hj_po, p_hj_o)!
            m_jnt = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s,2025,'2025-10-11','finished',%s,%s,1,1,'opta') RETURNING id",
                (seed["ed_epl"], t_h, t_o),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta','om_r3_34_jnt',%s,true)", (m_jnt,))
            self.db.execute("INSERT INTO core.match_actions(season_id, match_id, ordinal, event_id, player_id) VALUES (2025,%s,1,93341,%s)", (m_jnt, p_hj_po))
            _emit_lineup_match(pq_lu, "om_r3_34_jnt", "ot_r3_p34_h", "ot_r3_p34_o", [("op_r3_mus", "Mustapha Sangaré", 18, False, 20), ("op_r3_mam", "Mamadou Sangaré", 20, True, 90)])

            # Astra P0-7: Conflicting FBref goals on valid Pass 3 merge!
            self.db.execute(
                "INSERT INTO core.fbref_player_match_stats(season_id, match_id, player_id, fbref_match_key, goals) VALUES (2025,%s,%s,'r3_fb',1),(2025,%s,%s,'r3_fb',2)",
                (mids[0], p_val_c, mids[0], p_val_d),
            )

            # (E) Astra P1-2: Two already-merged siblings (sib_a, sib_b -> sib_root, initially empty):
            #     compatible FBref (minutes=18 each) AND conflicting Understat (goals=1 vs goals=3)!
            sib_root = self._mk_player("Sibling Root", None, None)
            sib_a = self._mk_player("Sibling A", None, None)
            sib_b = self._mk_player("Sibling B", None, None)
            self.db.execute("UPDATE core.players SET merged_into=%s WHERE id=ANY(%s)", (sib_root, [sib_a, sib_b]))
            for sp in (sib_a, sib_b):
                self.db.execute("INSERT INTO core.fbref_player_match_stats(season_id, match_id, player_id, fbref_match_key, minutes) VALUES (2025,%s,%s,'r3_sib',18)", (mids[0], sp))
            self.db.execute(
                "INSERT INTO core.understat_player_match_stats(season_id, match_id, player_id, understat_match_key, goals) VALUES (2025,%s,%s,'r3_sib_u',1),(2025,%s,%s,'r3_sib_u',3)",
                (mids[0], sib_a, mids[0], sib_b),
            )

        with tempfile.TemporaryDirectory() as td:
            p_pl = _write_parquet(
                Path(td), "opta_players.parquet",
                {
                    "player_id": ["op_r3_mus", "op_r3_mam", "op_r3_r3c", "op_r3_r4o", "op_r3_r4po", "op_r3_valc"],
                    "player_name": ["Mustapha Sangaré", "Mamadou Sangaré", "Petr Sevcik", "Lukas Provod", "Lukas Provod", "Jan Boril"],
                    "first_name": ["Mustapha", "Mamadou", "Petr", "Lukas", "Lukas", "Jan"],
                    "last_name": ["Sangaré", "Sangaré", "Sevcik", "Provod", "Provod", "Boril"],
                    "dob": [None, None, "1994-05-02", "1996-10-23", "1996-10-23", "1991-01-11"],
                    "nationality": ["Mali", "Mali", "Czech Republic", "Czech Republic", "Czech Republic", "Czech Republic"],
                },
            )
            p_lu = _write_parquet(Path(td), "opta_lineups.parquet", pq_lu)

            r3_fired = []
            r4_fired = []
            base_conn = self.db

            class _CurHook34:
                def __init__(self, inner):
                    self._inner = inner
                def __enter__(self):
                    self._inner.__enter__()
                    return self
                def __exit__(self, *a):
                    return self._inner.__exit__(*a)
                def __getattr__(self, k):
                    return getattr(self._inner, k)
                def execute(self, stmt, params=None):
                    s = str(stmt)
                    if "SELECT id, merged_into FROM core.players WHERE id = ANY(%s) ORDER BY id FOR NO KEY UPDATE" in s and params and isinstance(params[0], list):
                        if not r3_fired and sorted(params[0]) == sorted([p_race3_d, p_race3_c]):
                            r3_fired.append(True)
                            with psycopg.connect(DSN, autocommit=True) as w:
                                with w.transaction():
                                    w.execute("UPDATE core.players SET name='Different Person', birth_date='1970-01-01' WHERE id=%s", (p_race3_d,))
                        elif not r4_fired and sorted(params[0]) == sorted([p_race4_o, p_race4_po]):
                            r4_fired.append(True)
                            with psycopg.connect(DSN, autocommit=True) as w:
                                with w.transaction():
                                    w.execute("UPDATE core.players SET name='Different Person', birth_date='1970-03-03' WHERE id=%s", (p_race4_o,))
                    return self._inner.execute(stmt, params)

            class _ConnHook34:
                def __getattr__(self, k):
                    return getattr(base_conn, k)
                def cursor(self, *a, **kw):
                    return _CurHook34(base_conn.cursor(*a, **kw))

            with psycopg.connect(DSN, autocommit=True) as calc_conn:
                calc_conn.execute("SET ROLE vega_calc")
                self.db.execute("SET ROLE vega_collect")
                try:
                    res = ownership.repair_player_ownership(
                        _ConnHook34(), opta_players_path=p_pl, opta_lineups_path=p_lu, calc_conn=calc_conn, dry_run=False,
                    )
                finally:
                    self.db.execute("RESET ROLE")

        # Fable P1-2: Hijacked PO's Opta bio did NOT fuse Mustapha (P_only) into Mamadou (PO)!
        self.assertIsNone(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_mus_ponly,)).fetchone()[0])
        self.assertIsNone(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_hj_po,)).fetchone()[0])

        # Astra P0-5: Both Pass 3 and Pass 4 aborted merge after concurrent name/DOB change!
        self.assertTrue(r3_fired and r4_fired, f"Expected both TOCTOU hooks to fire: r3={r3_fired} r4={r4_fired}")
        self.assertIsNone(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_race3_d,)).fetchone()[0])
        self.assertIsNone(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_race4_o,)).fetchone()[0])

        # Valid Pass 3 merge executed!
        self.assertEqual(res["dual_pitchapi_merged"], 1, res)
        self.assertEqual(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_val_d,)).fetchone()[0], p_val_c)

        # Astra P0-6: Both independent player_fact_observations survived with original lineage!
        self.assertEqual(
            [r[0] for r in self.db.execute("SELECT source_player_id FROM core.player_fact_observations WHERE source='round3' ORDER BY 1").fetchall()],
            ["canonical", "independent"],
        )
        self.assertEqual(
            self.db.execute("SELECT source_url FROM core.player_fact_observations WHERE source='round3' AND preferred_foot='left'").fetchone()[0],
            "https://profile.test/independent",
        )

        # Astra P0-7: Conflicting FBref goals [1, 2] BOTH preserved + review recorded!
        self.assertEqual(
            [r[0] for r in self.db.execute("SELECT goals FROM core.fbref_player_match_stats WHERE season_id=2025 AND match_id=%s AND fbref_match_key='r3_fb' ORDER BY goals", (mids[0],)).fetchall()],
            [1, 2],
        )
        self.assertTrue(
            self.db.execute("SELECT EXISTS (SELECT 1 FROM ops.identity_review WHERE reason='CONFLICTING_EXTERNAL_MATCH_STATS')").fetchone()[0],
        )

        # Astra P1-2: Sibling collision sweep succeeded without 23505 (compatible FBref collapsed cleanly to sib_root; conflicting Understat preserved [1, 3]!)
        self.assertEqual(res["status"], "ok", res)
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM core.fbref_player_match_stats WHERE player_id=ANY(%s)", ([sib_a, sib_b],)).fetchone()[0], 0,
        )
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM core.fbref_player_match_stats WHERE player_id=%s", (sib_root,)).fetchone()[0], 1,
        )
        self.assertEqual(
            [r[0] for r in self.db.execute("SELECT goals FROM core.understat_player_match_stats WHERE season_id=2025 AND match_id=%s AND understat_match_key='r3_sib_u' ORDER BY goals", (mids[0],)).fetchall()],
            [1, 3],
        )

    # ------------------------------------------------------------------
    # 11. Astra P1-4, P1-6, P1-7 + P2s:
    #     Retired replay multi-stream grouping + accurate count; load_player_stats
    #     resource_versions bump; CLI calc-url privilege guard + non-zero exit on
    #     status='incomplete'; migration 197 backfill includes pre-197 PitchAPI-spelling
    #     losers; generic FK (tableoid, ctid) on partitioned tables + ordinary NULLS DISTINCT;
    #     schema-195-safe dry-run preview!
    # ------------------------------------------------------------------
    def test_r3_p1_ingest_retired_replay_etag_cli_calc_guard_migration197_and_p2s(self):
        from psycopg.conninfo import make_conninfo
        from vega.panna import __main__ as panna_main, ingest, ownership, reconcile

        self._reset_data()
        seed = self._seed_pitchapi_world()

        with self.db.transaction():
            t_h = self._mk_team("R3 Misc Home", "ENG", "ot_r3_mh")
            t_o = self._mk_team("R3 Misc Away", "ENG", "ot_r3_mo")
            p_s = self._mk_player("R3 Stats Player", None, None, opta_key="op_r3_stpl")

            # (A) Astra P1-4: Two retired keys mapped to 1 empty Opta-only match!
            m_rep = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, source) VALUES (%s,2025,'2025-11-18','finished',%s,%s,'opta') RETURNING id",
                (seed["ed_epl"], t_h, t_o),
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta','om_r3_h1',%s,false),('match','opta','om_r3_h2',%s,false)",
                (m_rep, m_rep),
            )

            # (B) Match for load_player_stats resource_versions ETag bump (Astra P2)
            m_st = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, source) VALUES (%s,2025,'2025-11-19','finished',%s,%s,'opta') RETURNING id",
                (seed["ed_epl"], t_h, t_o),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta','om_r3_st',%s,true)", (m_st,))

            # (C) Pass 3 pair for CLI --calc-database-url privilege guard & incomplete exit-code tests!
            p_cli_d = self._mk_player("Cli Target", dob=date(1997, 4, 4), cc="CZE", pitch_key="p_r3clid", pa_names=["Cli Target"])
            p_cli_c = self._mk_player(
                "Cli Target", dob=date(1997, 4, 4), cc="CZE",
                pitch_key="p_r3clic", opta_key="op_r3_cli",
                tm_key="931101", tm_name="Cli Target", tm_dob=date(1997, 4, 4),
                pa_names=["Cli Target"],
            )
            for k in range(3):
                m = self.db.execute(
                    "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, source) VALUES (%s,2025,%s,'finished',%s,%s,'pitchapi') RETURNING id",
                    (seed["ed_epl"], date(2025, 11, 1 + k), t_h, t_o),
                ).fetchone()[0]
                self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true)", (m, t_h))
                self.db.execute(
                    "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,11),(2025,%s,%s,%s,true,11)",
                    (m, t_h, p_cli_d, m, t_h, p_cli_c),
                )
                self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_h, p_cli_c))

        with tempfile.TemporaryDirectory() as td:
            # A) Retired replay multi-stream test
            p_rep = _write_parquet(
                Path(td), "replay.parquet",
                {
                    "match_id": ["om_r3_h1", "om_r3_h2"],
                    "event_type": ["goal", "goal"],
                    "event_id": ["om_r3_h1-shot", "om_r3_h2-shot"],
                    "minute": [21, 72],
                    "second": [0, 0],
                    "team_id": ["ot_r3_mh", "ot_r3_mh"],
                    "player_id": ["op_r3_stpl", "op_r3_stpl"],
                    "x": [12.0, 14.0],
                    "y": [13.0, 15.0],
                },
            )
            self.assertEqual(ingest.load_events(self.db, p_rep), (2, 0))
            self.assertEqual(ingest.load_events(self.db, p_rep, allow_retired_replay=True), (2, 2))
            self.assertEqual(
                [r[0] for r in self.db.execute("SELECT minute FROM core.match_events WHERE season_id=2025 AND match_id=%s ORDER BY 1", (m_rep,)).fetchall()],
                [21, 72],
            )
            self.assertEqual(ingest.load_shot_events(self.db, p_rep), (2, 0))
            self.assertEqual(ingest.load_shot_events(self.db, p_rep, allow_retired_replay=True), (2, 2))
            self.assertEqual(
                [r[0] for r in self.db.execute("SELECT minute FROM core.shots WHERE season_id=2025 AND match_id=%s ORDER BY 1", (m_rep,)).fetchall()],
                [21, 72],
            )

            # B) load_player_stats bumps ops.resource_versions('player', p_s)!
            ver_before = self.db.execute(
                "SELECT version FROM ops.resource_versions WHERE resource_kind='player' AND resource_id=%s", (p_s,),
            ).fetchone()
            p_st = _write_parquet(
                Path(td), "st.parquet",
                {"match_id": ["om_r3_st"], "team_id": ["ot_r3_mh"], "player_id": ["op_r3_stpl"], "player_name": ["R3 Stats Player"], "minsPlayed": [90], "touches": [25]},
            )
            self.db.execute("SET ROLE vega_collect")
            try:
                self.assertEqual(ingest.load_player_stats(self.db, p_st, {}, set()), (1, 1))
            finally:
                self.db.execute("RESET ROLE")
            ver_after = self.db.execute(
                "SELECT version FROM ops.resource_versions WHERE resource_kind='player' AND resource_id=%s", (p_s,),
            ).fetchone()
            self.assertIsNotNone(ver_after)
            self.assertGreater(ver_after[0], ver_before[0] if ver_before else 0)

            # C) CLI --calc-database-url privilege check (Astra P1-7) + non-zero exit on status='incomplete' (Astra P2)!
            p_pl_cli = _write_parquet(
                Path(td), "cli_players.parquet",
                {"player_id": ["op_r3_cli"], "player_name": ["Cli Target"], "first_name": ["Cli"], "last_name": ["Target"], "dob": ["1997-04-04"], "nationality": ["Czech Republic"]},
            )
            p_lu_cli = _write_parquet(Path(td), "cli_lineups.parquet", self._empty_lu())

            def _local_asset(kind, scratch, token):
                return (p_pl_cli if kind == "opta_players" else p_lu_cli), False

            dsn_low = make_conninfo(DSN, options="-c role=vega_collect")
            buf_low = io.StringIO()
            with patch.object(ownership, "_materialize_asset_if_needed", side_effect=_local_asset), redirect_stdout(buf_low):
                try:
                    rc_low = panna_main.main(["--database-url", dsn_low, "--calc-database-url", dsn_low, "--mode", "repair-player-ownership", "--scratch", td])
                except SystemExit as exc:
                    rc_low = exc.code
            self.assertNotEqual(rc_low, 0, "Underprivileged --calc-database-url MUST fail fast")
            self.assertIsNone(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_cli_d,)).fetchone()[0], "Underprivileged --calc-database-url MUST abort BEFORE core edits")
            self.assertEqual(self.db.execute("SELECT count(*) FROM ops.panna_sync_state WHERE release_tag='_ownership_agg_pending'").fetchone()[0], 0)

            # Forced DB trigger constraint failure -> status='incomplete', pairs_skipped_on_error=1, CLI exits 1!
            try:
                self.db.execute("CREATE OR REPLACE FUNCTION core.r3_decline_merge() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE check_violation USING MESSAGE='r3 forced'; END $$")
                self.db.execute("CREATE TRIGGER r3_decline_merge_trg BEFORE UPDATE OF merged_into ON core.players FOR EACH ROW WHEN (NEW.merged_into IS NOT NULL AND OLD.merged_into IS NULL) EXECUTE FUNCTION core.r3_decline_merge()")
                buf_inc = io.StringIO()
                with patch.object(ownership, "_materialize_asset_if_needed", side_effect=_local_asset), redirect_stdout(buf_inc):
                    rc_inc = panna_main.main(["--database-url", DSN, "--calc-database-url", DSN, "--mode", "repair-player-ownership", "--scratch", td])
                self.assertEqual(rc_inc, 1, "CLI MUST return exit code 1 when status='incomplete'")
                body = buf_inc.getvalue()
                start = body.rfind("\n{\n")
                payload = json.loads(body[start + 1:] if start >= 0 else body)
                self.assertEqual((payload["status"], payload["pairs_skipped_on_error"]), ("incomplete", 1))
            finally:
                self.db.execute("DROP TRIGGER IF EXISTS r3_decline_merge_trg ON core.players")
                self.db.execute("DROP FUNCTION IF EXISTS core.r3_decline_merge()")

            # D) Astra R5 P1-3: Migration 197 backfill MUST keep always-PitchAPI & indeterminate pre-197 losers out
            #    of core.player_native_aliases (including when sole key moved onto a native root as is_current=true!),
            #    while preserving unambiguous native-to-native pre-197 losers!
            sql_197 = (ROOT / "sql" / "197_phase2_player_ownership_and_redirects.sql").read_text()
            self.assertIn("r.entity_id IN (p.id, p.merged_into)", sql_197, "197 backfill must guard against ANY PitchAPI key on p.id or p.merged_into")
            self.assertIn("e.source = 'pitchapi'", sql_197, "197 backfill must keep indeterminate PitchAPI-named losers out of player_native_aliases")
            with self.db.transaction():
                p_nat_only = self._mk_player("Pre-197 True Native", None, None, opta_key="op_r4_natonly")
                p_nat_canon = self._mk_player("Pre-197 Native Canon", None, None, opta_key="op_r4_natc")
                self.db.execute("UPDATE core.players SET merged_into=%s WHERE id=%s", (p_nat_canon, p_nat_only))
                p_always_pa = self._mk_player("Pre-197 Always PitchAPI", None, None, pitch_key="p_r4alwpa", pa_names=("Pre-197 Always PitchAPI",))
                p_alw_canon = self._mk_player("Pre-197 Always Canon", None, None, pitch_key="p_r4alwc")
                with self.db.cursor() as cur_rb:
                    reconcile._rebind_provider_ids(cur_rb, "player", p_always_pa, p_alw_canon)
                self.db.execute("UPDATE core.players SET merged_into=%s WHERE id=%s", (p_alw_canon, p_always_pa))
                # Extract and execute the exact INSERT INTO core.player_native_aliases statement from 197
                m_ins = re.search(r"INSERT INTO core\.player_native_aliases\(player_id\).*?ON CONFLICT DO NOTHING;", sql_197, re.S)
                self.assertIsNotNone(m_ins)
                self.db.execute(m_ins.group(0))
            self.assertTrue(
                self.db.execute("SELECT EXISTS (SELECT 1 FROM core.player_native_aliases WHERE player_id=%s)", (p_nat_only,)).fetchone()[0],
                "Unambiguous native-to-native pre-197 loser MUST be backfilled",
            )
            self.assertFalse(
                self.db.execute("SELECT EXISTS (SELECT 1 FROM core.player_native_aliases WHERE player_id=%s)", (p_always_pa,)).fetchone()[0],
                "Always-PitchAPI pre-197 loser MUST NOT receive a fabricated native p_v* alias",
            )
            self.assertEqual(self.db.execute("SELECT api.internal_id('player', %s)", (f"p_v{p_nat_only:07d}",)).fetchone()[0], p_nat_canon)
            self.assertIsNone(self.db.execute("SELECT api.internal_id('player', %s)", (f"p_v{p_always_pa:07d}",)).fetchone()[0])

            # E) Astra P2: Generic FK (tableoid, ctid) on partitioned table + ordinary NULLS DISTINCT unique index!
            try:
                p_a = self._mk_player("Part Left", None, None)
                p_b = self._mk_player("Part Right", None, None)
                p_unrel = self._mk_player("Part Unrelated", None, None)
                self.db.execute("CREATE TABLE core.r3_part_test(season_id int not null, player_id int references core.players, slot int, val int, primary key(season_id, player_id, slot)) PARTITION BY LIST(season_id)")
                self.db.execute("CREATE TABLE core.r3_part_c1 PARTITION OF core.r3_part_test FOR VALUES IN (1)")
                self.db.execute("CREATE TABLE core.r3_part_c2 PARTITION OF core.r3_part_test FOR VALUES IN (2)")
                self.db.execute("INSERT INTO core.r3_part_test VALUES (1,%s,1,7),(1,%s,1,NULL),(2,%s,9,77)", (p_a, p_b, p_unrel))
                with self.db.transaction(), self.db.cursor() as cur:
                    ownership._merge_generic_fk_table(cur, "core", "r3_part_test", "player_id", p_a, p_b)
                self.assertEqual(
                    self.db.execute("SELECT player_id, val FROM core.r3_part_test WHERE season_id=2").fetchall(),
                    [(p_unrel, 77)],
                    "Generic FK merge on partitioned table MUST use (tableoid, ctid) and never touch other partitions",
                )
                self.assertEqual(
                    self.db.execute("SELECT player_id, val FROM core.r3_part_test WHERE season_id=1").fetchall(),
                    [(p_b, 7)],
                )

                self.db.execute("CREATE TABLE core.r3_null_test(player_id int references core.players, slot int, active bool, val int)")
                self.db.execute("CREATE UNIQUE INDEX r3_null_test_idx ON core.r3_null_test(player_id, slot) WHERE active")
                self.db.execute("INSERT INTO core.r3_null_test VALUES (%s,NULL,true,7),(%s,NULL,true,19)", (p_a, p_b))
                with self.db.transaction(), self.db.cursor() as cur:
                    ownership._merge_generic_fk_table(cur, "core", "r3_null_test", "player_id", p_a, p_b)
                self.assertEqual(
                    self.db.execute("SELECT player_id, val FROM core.r3_null_test ORDER BY val").fetchall(),
                    [(p_b, 7), (p_b, 19)],
                    "Generic FK merge MUST respect indnullsnotdistinct=false so NULL keys move cleanly onto canon",
                )
            finally:
                self.db.execute("DROP TABLE IF EXISTS core.r3_part_test CASCADE")
                self.db.execute("DROP TABLE IF EXISTS core.r3_null_test CASCADE")

            # F) Astra P2: Schema-195-safe dry-run preview (when opta_lineup_details.opta_player_key does not yet exist)!
            # Run inside a rolled-back transaction after dropping opta_player_key on a temp view/or ALTER rolled back in savepoint?
            # Even better: drop and re-add in finally on the disposable test DB!
            try:
                self.db.execute("ALTER TABLE core.opta_lineup_details DROP COLUMN opta_player_key")
                dry_195 = ownership.repair_player_ownership(
                    self.db, opta_players_path=p_pl_cli, opta_lineups_path=p_lu_cli, scratch_dir=Path(td), dry_run=True,
                )
                self.assertEqual(dry_195["status"], "ok", dry_195)
            finally:
                self.db.execute("ALTER TABLE core.opta_lineup_details ADD COLUMN IF NOT EXISTS opta_player_key text")

    # ==================================================================
    # ROUND 4 ADVERSARIAL E2E REGRESSIONS (Written FIRST per AGENTS.md)
    # ==================================================================

    @staticmethod
    def _hook_conn(conn, *, pre=None):
        """Lightweight psycopg connection wrapper firing `pre(stmt, args)` before cursor.execute."""
        class _Cur:
            def __init__(self, inner):
                self._inner = inner

            def __getattr__(self, k):
                return getattr(self._inner, k)

            def __enter__(self):
                self._inner.__enter__()
                return self

            def __exit__(self, *a):
                return self._inner.__exit__(*a)

            def execute(self, stmt, *args, **kw):
                if pre is not None:
                    pre(str(stmt), args)
                return self._inner.execute(stmt, *args, **kw)

        class _Conn:
            def __init__(self, inner):
                self._inner = inner

            def __getattr__(self, k):
                return getattr(self._inner, k)

            def cursor(self, *a, **kw):
                return _Cur(self._inner.cursor(*a, **kw))

            def execute(self, stmt, *args, **kw):
                if pre is not None:
                    pre(str(stmt), args)
                return self._inner.execute(stmt, *args, **kw)

        return _Conn(conn)

    # ------------------------------------------------------------------
    # 12. Astra R4 P0-1, P0-2, P0-3, P0-5:
    #     - Pass 1 re-measures >= 3 raw-attested slots UNDER lock
    #     - Pass 1 PO_vs_PO detach rebuilds key sets & detach matches UNDER lock
    #     - Pass 2 validates witness stamp/starter/team + unwatched cpid keys UNDER lock
    #     - Pass 2 + Pass 6 preserve first_z on surviving PitchAPI appearances
    # ------------------------------------------------------------------
    def test_r4_p0_1_2_3_5_locked_rechecks_pass1_slots_detach_hist_pass2_witness_and_first_z(self):
        from vega import power
        from vega.panna import ownership

        # --- Sub-case A: Astra P0-1 (Pass 1 must skip if shared shirts vanish before lock) ---
        self._reset_data()
        seed = self._seed_pitchapi_world()
        pq_lu = self._empty_lu()
        with self.db.transaction():
            t_h = self._mk_team("R4 P1 Home", "EGY", "ot_r4_p1_h")
            t_o = self._mk_team("R4 P1 Opp", "EGY", "ot_r4_p1_o")
            p_c = self._mk_player(
                "Salah Mohsen", date(1992, 6, 15), "EGY",
                pitch_key="p_r4p1c", opta_key="op_r4_p1_moh",
                tm_key="940101", tm_name="Mohamed Salah", tm_dob=date(1992, 6, 15),
                pa_names=("Mohamed Salah",),
            )
            p_d = self._mk_player("Mohamed Salah", date(1992, 6, 15), "EGY", opta_key="op_r4_p1_sal")
            m_first = None
            for k in range(3):
                m = self.db.execute(
                    "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, %s, 'finished', %s, %s, 2, 0, 'pitchapi') RETURNING id",
                    (seed["ed_epl"], date(2025, 10, 1 + k), t_h, t_o),
                ).fetchone()[0]
                if m_first is None:
                    m_first = m
                self.db.execute(
                    "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta',%s,%s,true),('match','pitchapi',%s,%s,true)",
                    (f"om_r4_p1_{k}", m, f"m_r4p1_{k}", m),
                )
                self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m, t_h, m, t_o))
                for pid in (p_c, p_d):
                    self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,11)", (m, t_h, pid))
                    self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_h, pid))
                _emit_lineup_match(pq_lu, f"om_r4_p1_{k}", "ot_r4_p1_h", "ot_r4_p1_o", [("op_r4_p1_sal", "Mohamed Salah", 11, True, 90)])

        with tempfile.TemporaryDirectory() as td, psycopg.connect(DSN, autocommit=True) as w_conn, psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            p_pl = _write_parquet(
                Path(td), "opta_players.parquet",
                {
                    "player_id": ["op_r4_p1_sal", "op_r4_p1_moh"],
                    "player_name": ["Mohamed Salah", "Salah Mohsen"],
                    "first_name": ["Mohamed", "Salah"],
                    "last_name": ["Salah", "Mohsen"],
                    "dob": ["1992-06-15", "1998-09-01"],
                    "nationality": ["Egypt", "Egypt"],
                },
            )
            p_lu = _write_parquet(Path(td), "opta_lineups.parquet", pq_lu)
            fired = []

            def _pre_p1(stmt, args):
                if fired or "ORDER BY id FOR NO KEY UPDATE" not in stmt or not args or m_first not in args[0][0]:
                    return
                fired.append(True)
                with w_conn.transaction():
                    mids_d = [r[0] for r in w_conn.execute("SELECT DISTINCT match_id FROM core.lineup_players WHERE player_id=%s ORDER BY 1", (p_d,)).fetchall()]
                    w_conn.execute("SELECT id FROM core.matches WHERE id=ANY(%s) ORDER BY id FOR NO KEY UPDATE", (mids_d,))
                    w_conn.execute("UPDATE core.lineup_players SET shirt_number=77 WHERE player_id=%s", (p_d,))

            self.db.execute("SET ROLE vega_collect")
            try:
                res = ownership.repair_player_ownership(
                    self._hook_conn(self.db, pre=_pre_p1), calc_conn=calc_conn,
                    opta_players_path=p_pl, opta_lineups_path=p_lu, scratch_dir=Path(td),
                )
            finally:
                self.db.execute("RESET ROLE")
            self.assertTrue(fired, "P0-1 hook must fire before Pass 1 match lock")
            self.assertEqual(res["hijacks_repaired"], 0, res)
            self.assertIsNone(
                self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_d,)).fetchone()[0],
                "Astra P0-1: Pass 1 MUST NOT merge when shared slots disappear before lock",
            )

        # --- Sub-case B: Astra P0-2 (Pass 1 PO_vs_PO detach must rebuild historical Opta key sets under lock) ---
        self._reset_data()
        seed = self._seed_pitchapi_world()
        pq_lu = self._empty_lu()
        with self.db.transaction():
            t_h = self._mk_team("R4 Det Home", "EGY", "ot_r4_det_h")
            t_o = self._mk_team("R4 Det Opp", "EGY", "ot_r4_det_o")
            p_c = self._mk_player(
                "Salah Mohsen", date(1992, 6, 15), "EGY",
                pitch_key="p_r4detc", opta_key="op_r4_det_moh",
                tm_key="940201", tm_name="Mohamed Salah", tm_dob=date(1992, 6, 15),
                pa_names=("Mohamed Salah",),
            )
            p_d = self._mk_player(
                "Mohamed Salah", date(1992, 6, 15), "EGY",
                pitch_key="p_r4detd", opta_key="op_r4_det_sal",
                pa_names=("Mohamed Salah",),
            )
            # Historical Opta key starts on p_d, will be moved to p_c concurrently before Pass 1 lock!
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('player','opta','op_r4_hist',%s,false)",
                (p_d,),
            )
            m_det = None
            for k in range(3):
                m = self.db.execute(
                    "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, %s, 'finished', %s, %s, 1, 0, 'pitchapi') RETURNING id",
                    (seed["ed_epl"], date(2025, 10, 10 + k), t_h, t_o),
                ).fetchone()[0]
                if k == 0:
                    m_det = m
                self.db.execute(
                    "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta',%s,%s,true),('match','pitchapi',%s,%s,true)",
                    (f"om_r4_det_{k}", m, f"m_r4det_{k}", m),
                )
                self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m, t_h, m, t_o))
                for pid in (p_c, p_d):
                    self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,11)", (m, t_h, pid))
                    stamp = "op_r4_hist" if (k == 0 and pid == p_c) else ("op_r4_det_sal" if pid == p_d else None)
                    self.db.execute(
                        "INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played, opta_player_key) VALUES (2025,%s,%s,%s,90,%s)",
                        (m, t_h, pid, stamp),
                    )
                self.db.execute("INSERT INTO core.opta_player_xmetrics(season_id, match_id, team_id, player_id, xg) VALUES (2025,%s,%s,%s,0.44)", (m, t_h, p_c))
                extras = [("op_r4_det_sal", "Mohamed Salah", 11, True, 90)]
                if k == 0:
                    extras.append(("op_r4_hist", "Mohamed Salah", 98, False, 15))
                _emit_lineup_match(pq_lu, f"om_r4_det_{k}", "ot_r4_det_h", "ot_r4_det_o", extras)

        with tempfile.TemporaryDirectory() as td, psycopg.connect(DSN, autocommit=True) as w_conn, psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            p_pl = _write_parquet(
                Path(td), "opta_players.parquet",
                {
                    "player_id": ["op_r4_det_sal", "op_r4_det_moh", "op_r4_hist"],
                    "player_name": ["Mohamed Salah", "Salah Mohsen", "Mohamed Salah"],
                    "first_name": ["Mohamed", "Salah", "Mohamed"],
                    "last_name": ["Salah", "Mohsen", "Salah"],
                    "dob": ["1992-06-15", "1998-09-01", "1992-06-15"],
                    "nationality": ["Egypt", "Egypt", "Egypt"],
                },
            )
            p_lu = _write_parquet(Path(td), "opta_lineups.parquet", pq_lu)
            fired_det = []

            def _pre_det(stmt, args):
                if fired_det or "ORDER BY id FOR NO KEY UPDATE" not in stmt or not args or m_det not in args[0][0]:
                    return
                fired_det.append(True)
                with w_conn.transaction():
                    w_conn.execute("SELECT id FROM core.matches WHERE id=%s FOR NO KEY UPDATE", (m_det,))
                    w_conn.execute("SELECT id FROM core.players WHERE id=ANY(%s) ORDER BY id FOR NO KEY UPDATE", (sorted((p_c, p_d)),))
                    w_conn.execute("UPDATE core.provider_ids SET entity_id=%s WHERE entity_type='player' AND provider='opta' AND provider_key='op_r4_hist' AND NOT is_current", (p_c,))

            self.db.execute("SET ROLE vega_collect")
            try:
                ownership.repair_player_ownership(
                    self._hook_conn(self.db, pre=_pre_det), calc_conn=calc_conn,
                    opta_players_path=p_pl, opta_lineups_path=p_lu, scratch_dir=Path(td),
                )
            finally:
                self.db.execute("RESET ROLE")
            self.assertTrue(fired_det, "P0-2 hook must fire before Pass 1 detach lock")
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM core.opta_lineup_details WHERE match_id=%s AND player_id=%s", (m_det, p_c)).fetchone()[0],
                1,
                "Astra P0-2: Pass 1 detach MUST preserve opta_lineup_details stamped with c_pid's newly rebound historical Opta key",
            )
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM core.opta_player_xmetrics WHERE match_id=%s AND player_id=%s", (m_det, p_c)).fetchone()[0],
                1,
                "Astra P0-2: Pass 1 detach MUST preserve opta_player_xmetrics (0.44 xG) attested by c_pid's own historical Opta key",
            )

        # --- Sub-case C: Astra P0-3 (Pass 2 witness contradiction + unwatched key) & P0-5 (first_z preservation) ---
        self._reset_data()
        seed = self._seed_pitchapi_world()
        pq_lu = self._empty_lu()
        with self.db.transaction():
            t_h = self._mk_team("R4 P2 Home", "FIN", "ot_r4_p2_h")
            t_o = self._mk_team("R4 P2 Opp", "FIN", "ot_r4_p2_o")
            p_aapo = self._mk_player("Aapo Halme", date(1998, 5, 22), "FIN", pitch_key="p_r4aapo", opta_key="op_r4_aapo", pa_names=("Aapo Halme",))
            p_niilo = self._mk_player("Niilo Mäenpää", date(1998, 1, 14), "FIN", pitch_key="p_r4niilo", opta_key="op_r4_niilo", pa_names=("Niilo Mäenpää",))
            m_race = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-15', 'finished', %s, %s, 1, 0, 'opta') RETURNING id",
                (seed["ed_epl"], t_h, t_o),
            ).fetchone()[0]
            m_pa = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-18', 'finished', %s, %s, 2, 1, 'pitchapi') RETURNING id",
                (seed["ed_epl"], t_h, t_o),
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta','om_r4_p2_race',%s,true),('match','opta','om_r4_p2_pa',%s,true),('match','pitchapi','m_r4p2_pa',%s,true)",
                (m_race, m_pa, m_pa),
            )
            self.db.execute("INSERT INTO ops.family_provenance(match_id, family, provider) VALUES (%s,'lineups','opta'),(%s,'player_stats','opta'),(%s,'lineups','pitchapi'),(%s,'player_stats','pitchapi')", (m_race, m_race, m_pa, m_pa))
            for m, om in ((m_race, "om_r4_p2_race"), (m_pa, "om_r4_p2_pa")):
                self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m, t_h, m, t_o))
                for pid in (p_aapo, p_niilo):
                    self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,8)", (m, t_h, pid))
                    self.db.execute("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_h, pid))
                    self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_h, pid))
                _emit_lineup_match(pq_lu, om, "ot_r4_p2_h", "ot_r4_p2_o", [("op_r4_niilo", "Niilo Mäenpää", 8, True, 90)])

        with tempfile.TemporaryDirectory() as td, psycopg.connect(DSN, autocommit=True) as w_conn, psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            run_id = calc_conn.execute(
                "INSERT INTO agg.power_runs(kind, season_id, method_version, elo_initial, elo_k, elo_home_advantage, regularisation_minutes, eligibility_minutes, total_weight, rate_weight, min_reference_matches, status) VALUES ('players', 2025, 'r4_p05', 1500, 20, 60, 450, 900, 0.5, 0.5, 10, 'published') RETURNING id"
            ).fetchone()[0]
            with calc_conn.transaction():
                power.write_match_grades(calc_conn, 2025, [(2025, m_pa, p_aapo, t_h, "centre_back", 90, 1.25)], None, run_id)
            with calc_conn.transaction():
                power.write_match_grades(calc_conn, 2025, [(2025, m_pa, p_aapo, t_h, "centre_back", 90, 2.50)], None, run_id)
            self.assertEqual(
                self.db.execute("SELECT first_z, z FROM agg.player_match_grades WHERE match_id=%s AND player_id=%s", (m_pa, p_aapo)).fetchall(),
                [(1.25, 2.50)],
            )
            p_pl = _write_parquet(
                Path(td), "opta_players.parquet",
                {
                    "player_id": ["op_r4_aapo", "op_r4_niilo"],
                    "player_name": ["Aapo Halme", "Niilo Mäenpää"],
                    "first_name": ["Aapo", "Niilo"],
                    "last_name": ["Halme", "Mäenpää"],
                    "dob": ["1998-05-22", "1998-01-14"],
                    "nationality": ["Finland", "Finland"],
                },
            )
            p_lu = _write_parquet(Path(td), "opta_lineups.parquet", pq_lu)
            fired_p2 = []

            def _pre_p2(stmt, args):
                if fired_p2 or "ORDER BY id FOR NO KEY UPDATE" not in stmt or not args or m_race not in args[0][0]:
                    return
                fired_p2.append(True)
                with w_conn.transaction():
                    w_conn.execute("SELECT id FROM core.matches WHERE id=%s FOR NO KEY UPDATE", (m_race,))
                    w_conn.execute("UPDATE core.opta_lineup_details SET opta_player_key='op_r4_third' WHERE match_id=%s AND player_id=%s", (m_race, p_niilo))
                    w_conn.execute("UPDATE core.lineup_players SET is_starter=false WHERE match_id=%s AND player_id=%s", (m_race, p_niilo))

            self.db.execute("SET ROLE vega_collect")
            try:
                ownership.repair_player_ownership(
                    self._hook_conn(self.db, pre=_pre_p2), calc_conn=calc_conn,
                    opta_players_path=p_pl, opta_lineups_path=p_lu, scratch_dir=Path(td),
                )
            finally:
                self.db.execute("RESET ROLE")
            self.assertTrue(fired_p2)
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM core.lineup_players WHERE match_id=%s AND player_id=%s", (m_race, p_aapo)).fetchone()[0],
                1,
                "Astra P0-3: Pass 2 MUST keep candidate lineup when witness stamp/starter status is contradicted under lock",
            )
            self.assertEqual(
                self.db.execute("SELECT minutes_played FROM core.player_match_stats WHERE match_id=%s AND player_id=%s", (m_pa, p_aapo)).fetchone()[0],
                90,
            )
            self.assertEqual(
                self.db.execute("SELECT first_z, z FROM agg.player_match_grades WHERE match_id=%s AND player_id=%s", (m_pa, p_aapo)).fetchall(),
                [(1.25, 2.50)],
                "Astra P0-5: Pass 6 MUST NOT delete grade or erase first_z on surviving PitchAPI appearance",
            )
            with calc_conn.transaction():
                power.write_match_grades(calc_conn, 2025, [(2025, m_pa, p_aapo, t_h, "centre_back", 90, 2.50)], None, run_id)
            self.assertEqual(
                self.db.execute("SELECT first_z, z FROM agg.player_match_grades WHERE match_id=%s AND player_id=%s", (m_pa, p_aapo)).fetchall(),
                [(1.25, 2.50)],
            )

    # ------------------------------------------------------------------
    # 13. Astra R4 P0-4 (Pass 3 both directions), P1-1 (contradictory TM anchor),
    #     & P1-8 (Pass 5 concurrent profile updates survive)
    # ------------------------------------------------------------------
    def test_r4_p0_4_and_p1_1_8_pass3_both_directions_anchor_conflict_and_pass5_race(self):
        from vega.panna import ownership

        # --- Sub-case A: Astra P0-4 (Pass 3 when P_only survives MUST still honor explicit Opta family_provenance) ---
        self._reset_data()
        seed = self._seed_pitchapi_world()
        pq_lu = self._empty_lu()
        with self.db.transaction():
            t_h = self._mk_team("R4 P3 Home", "CZE", "ot_r4_p3_h")
            t_o = self._mk_team("R4 P3 Opp", "CZE", "ot_r4_p3_o")
            # P_only holds TM key -> higher _surv_rank -> P_only SURVIVES and PO LOSES!
            p_only = self._mk_player(
                "Daniel Souček", date(1998, 7, 18), "CZE",
                pitch_key="p_r4p3p",
                tm_key="940301", tm_name="Daniel Souček", tm_dob=date(1998, 7, 18),
                pa_names=("Daniel Souček",),
            )
            p_po = self._mk_player(
                "D. Souček", date(1998, 7, 18), "CZE",
                pitch_key="p_r4p3po", opta_key="op_r4_p3_sou",
                pa_names=("Daniel Souček",),
            )
            mids = []
            for k in range(3):
                m = self.db.execute(
                    "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, %s, 'finished', %s, %s, 1, 0, 'pitchapi') RETURNING id",
                    (seed["ed_epl"], date(2025, 10, 1 + k), t_h, t_o),
                ).fetchone()[0]
                mids.append(m)
                pa_cur = (k < 2)
                self.db.execute(
                    "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi',%s,%s,%s),('match','opta',%s,%s,true)",
                    (f"m_r4p3_{k}", m, pa_cur, f"om_r4_p3_{k}", m),
                )
                self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m, t_h, m, t_o))
                prov = "pitchapi" if k < 2 else "opta"
                self.db.execute("INSERT INTO ops.family_provenance(match_id, family, provider) VALUES (%s,'lineups',%s),(%s,'player_stats',%s)", (m, prov, m, prov))
                self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number, position_id, is_captain, pitch_x, pitch_y, lineup_order) VALUES (2025,%s,%s,%s,true,14,7,true,0.68,0.25,6)", (m, t_h, p_only))
                self.db.execute("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, position_id, minutes_played, accurate_passes, fantasy_points, xg, xa) VALUES (2025,%s,%s,%s,7,90,55,8.4,NULL,NULL)", (m, t_h, p_only))
                self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number, position_id, is_captain, pitch_x, pitch_y, lineup_order) VALUES (2025,%s,%s,%s,true,14,3,false,NULL,NULL,3)", (m, t_h, p_po))
                self.db.execute("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, position_id, minutes_played, accurate_passes, fantasy_points, xg, xa) VALUES (2025,%s,%s,%s,3,90,48,NULL,0.42,0.19)", (m, t_h, p_po))
                self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_h, p_po))
                _emit_lineup_match(pq_lu, f"om_r4_p3_{k}", "ot_r4_p3_h", "ot_r4_p3_o", [("op_r4_p3_sou", "D. Souček", 14, True, 90)])

        with tempfile.TemporaryDirectory() as td:
            p_pl = _write_parquet(
                Path(td), "opta_players.parquet",
                {
                    "player_id": ["op_r4_p3_sou"],
                    "player_name": ["D. Souček"],
                    "first_name": ["Daniel"],
                    "last_name": ["Souček"],
                    "dob": ["1998-07-18"],
                    "nationality": ["Czech Republic"],
                },
            )
            p_lu = _write_parquet(Path(td), "opta_lineups.parquet", pq_lu)
            self.db.execute("SET ROLE vega_collect")
            try:
                res = ownership.repair_player_ownership(self.db, opta_players_path=p_pl, opta_lineups_path=p_lu, scratch_dir=Path(td))
            finally:
                self.db.execute("RESET ROLE")
            self.assertEqual(res["dual_pitchapi_merged"], 1, res)
            self.assertEqual(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_po,)).fetchone()[0], p_only)
            # Match 2 (Opta-owned): Opta's position_id=3 & accurate_passes=48 MUST win even though P_only survived!
            self.assertEqual(
                self.db.execute("SELECT l.position_id, s.accurate_passes FROM core.lineup_players l JOIN core.player_match_stats s USING(season_id, match_id, player_id) WHERE l.match_id=%s AND l.player_id=%s", (mids[2], p_only)).fetchall(),
                [(3, 48)],
                "Astra P0-4: Explicit Opta family ownership MUST choose Opta position_id=3 & accurate_passes=48 even when P_only survives",
            )
            # Match 0 (PitchAPI-owned): PitchAPI position_id=7 & accurate_passes=55 + Opta xg=0.42 preserved!
            self.assertEqual(
                self.db.execute("SELECT l.position_id, s.accurate_passes, round(s.xg::numeric, 2)::float8 FROM core.lineup_players l JOIN core.player_match_stats s USING(season_id, match_id, player_id) WHERE l.match_id=%s AND l.player_id=%s", (mids[0], p_only)).fetchall(),
                [(7, 55, 0.42)],
            )

        # --- Sub-case B: Astra P1-1 (contradictory independent TM full name vetoes merge) & P1-8 (Pass 5 concurrent edits) ---
        self._reset_data()
        seed = self._seed_pitchapi_world()
        pq_lu = self._empty_lu()
        with self.db.transaction():
            t_h = self._mk_team("R4 Id Home", "CZE", "ot_r4_id_h")
            t_o = self._mk_team("R4 Id Opp", "CZE", "ot_r4_id_o")
            p_po = self._mk_player(
                "Daniel Souček", date(1998, 7, 18), "CZE",
                pitch_key="p_r4idpo", opta_key="op_r4_id_sou",
                tm_key="940401", tm_name="Milan Novotny", tm_dob=date(1998, 7, 18),
                pa_names=("Daniel Souček",),
            )
            p_only = self._mk_player("D. Souček", date(1998, 7, 18), "CZE", pitch_key="p_r4idp", pa_names=("Daniel Souček",))
            for k in range(3):
                m = self.db.execute(
                    "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, %s, 'finished', %s, %s, 1, 0, 'pitchapi') RETURNING id",
                    (seed["ed_epl"], date(2025, 10, 1 + k), t_h, t_o),
                ).fetchone()[0]
                self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta',%s,%s,true),('match','pitchapi',%s,%s,true)", (f"om_r4_id_{k}", m, f"m_r4id_{k}", m))
                self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m, t_h, m, t_o))
                for pid in (p_only, p_po):
                    self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,14)", (m, t_h, pid))
                self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_h, p_po))
                _emit_lineup_match(pq_lu, f"om_r4_id_{k}", "ot_r4_id_h", "ot_r4_id_o", [("op_r4_id_sou", "D. Souček", 14, True, 90)])

            # Pass 5a target: soft hyphen player whose live name changes concurrently before UPDATE
            p_sh = self._mk_player("Old\u00ad Spelling", None, None)
            # Pass 5b target: stuck name + wrong DOB player whose live profile changes concurrently before UPDATE
            p_stuck = self._mk_player(
                "Wrong Old Name", date(1995, 1, 1), "FRA",
                pitch_key="p_r4stuck", opta_key="op_r4_stuck",
                tm_key="940402", tm_name="Real Player", tm_dob=date(1997, 5, 5),
                pa_names=("Real Player",),
            )

        with tempfile.TemporaryDirectory() as td, psycopg.connect(DSN, autocommit=True) as w_conn:
            p_pl = _write_parquet(
                Path(td), "opta_players.parquet",
                {
                    "player_id": ["op_r4_id_sou", "op_r4_stuck"],
                    "player_name": ["D. Souček", "Real Player"],
                    "first_name": ["Daniel", "Real"],
                    "last_name": ["Souček", "Player"],
                    "dob": ["1998-07-18", "1997-05-05"],
                    "nationality": ["Czech Republic", "France"],
                },
            )
            p_lu = _write_parquet(Path(td), "opta_lineups.parquet", pq_lu)
            fired_sh, fired_5b = [], []

            def _pre_p5(stmt, args):
                if not fired_sh and "SELECT id, name, merged_into FROM core.players" in stmt and args and p_sh in args[0][0]:
                    fired_sh.append(True)
                    with w_conn.transaction():
                        w_conn.execute("UPDATE core.players SET name='Verified Live Name' WHERE id=%s", (p_sh,))
                elif not fired_sh and "UPDATE core.players SET name = %s" in stmt and args and args[0][-1] == p_sh:
                    fired_sh.append(True)
                    with w_conn.transaction():
                        w_conn.execute("UPDATE core.players SET name='Verified Live Name' WHERE id=%s", (p_sh,))
                if not fired_5b and "FOR NO KEY UPDATE" in stmt and "core.players" in stmt and args and p_stuck in args[0][0]:
                    fired_5b.append(True)
                    with w_conn.transaction():
                        w_conn.execute("UPDATE core.players SET name='Live Corrected Name', birth_date='1999-09-09' WHERE id=%s", (p_stuck,))
                elif not fired_5b and "UPDATE core.players SET name = %s" in stmt and args and args[0][-1] == p_stuck:
                    fired_5b.append(True)
                    with w_conn.transaction():
                        w_conn.execute("UPDATE core.players SET name='Live Corrected Name', birth_date='1999-09-09' WHERE id=%s", (p_stuck,))

            self.db.execute("SET ROLE vega_collect")
            try:
                ownership.repair_player_ownership(
                    self._hook_conn(self.db, pre=_pre_p5),
                    opta_players_path=p_pl, opta_lineups_path=p_lu, scratch_dir=Path(td),
                )
            finally:
                self.db.execute("RESET ROLE")
            self.assertIsNone(
                self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_only,)).fetchone()[0],
                "Astra P1-1: Contradictory Transfermarkt full name MUST veto Pass 3 merge even when PitchAPI spelling matches",
            )
            self.assertEqual(
                self.db.execute("SELECT name FROM core.players WHERE id=%s", (p_sh,)).fetchone()[0],
                "Verified Live Name",
                "Astra P1-8: Pass 5a MUST NOT overwrite newer committed profile name",
            )
            self.assertEqual(
                self.db.execute("SELECT name, birth_date FROM core.players WHERE id=%s", (p_stuck,)).fetchone(),
                ("Live Corrected Name", date(1999, 9, 9)),
                "Astra P1-8: Pass 5b MUST NOT overwrite newer committed name or DOB",
            )

    # ------------------------------------------------------------------
    # 14. Astra R4 P1-3 (Pass 6 vs ingest lock order + deleted edition),
    #     P1-4 (NULL-team pass_network_edges + conflict retention),
    #     P1-5 (edge-only residual sweep invalidation),
    #     P1-6 (frozen round sibling dedup),
    #     P1-7 (match_probable_lineup_players 2026 preservation)
    # ------------------------------------------------------------------
    def test_r4_p1_3_4_5_6_7_deadlock_order_pass_edges_residual_frozen_siblings_agg_scopes(self):
        from vega.panna import ingest, ownership

        # --- Sub-case A: Astra P1-3 (Pass 6 final tx lock order vs load_player_stats — zero 40P01) + deleted edition ---
        self._reset_data()
        seed = self._seed_pitchapi_world()
        with self.db.transaction():
            t_h = self._mk_team("R4 Lock Home", "ENG", "ot_r4_lk_h")
            t_o = self._mk_team("R4 Lock Opp", "ENG", "ot_r4_lk_o")
            m_lk = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-12', 'finished', %s, %s, 1, 0, 'opta') RETURNING id",
                (seed["ed_epl"], t_h, t_o),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta','om_r4_lk',%s,true)", (m_lk,))
            p_lk = self._mk_player("R4 Lock Stat", None, None, opta_key="op_r4_lk_p")
            with self.db.cursor() as cur:
                # Include a non-existent edition 999999 alongside real ed_epl to verify Fable P2 deleted-edition filtering!
                ownership._record_agg_pending_tx(cur, "r4-lock-test", pids=[p_lk], mids=[m_lk], eds=[seed["ed_epl"], 999999], seasons=[2025], pid_seasons=[(p_lk, 2025)])

        with tempfile.TemporaryDirectory() as td, psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            p_pl = _write_parquet(Path(td), "bio.parquet", {"player_id": ["unused"], "player_name": ["Unused"], "first_name": ["Unused"], "last_name": ["Ex"], "dob": ["1990-01-01"]})
            p_lu = _write_parquet(Path(td), "lu.parquet", self._empty_lu())
            p_st = Path(td) / "stats.parquet"
            pq.write_table(pa.Table.from_pylist([{"match_id": "om_r4_lk", "team_id": "ot_r4_lk_h", "player_id": "op_r4_lk_p", "player_name": "R4 Lock Stat", "minsPlayed": 90, "touches": 21}]), p_st)

            locked_ev = threading.Event()
            outcomes: dict = {}
            threads: list[threading.Thread] = []

            def _writer_job():
                try:
                    with psycopg.connect(DSN, autocommit=True) as w_db:
                        w_db.execute("SET deadlock_timeout='150ms'")
                        w_db.execute("SET statement_timeout='5s'")
                        w_db.execute("SET ROLE vega_collect")

                        class _W:
                            def __init__(self, inner):
                                self._i = inner
                            def __getattr__(self, k):
                                return getattr(self._i, k)
                            def execute(self, s, *a, **kw):
                                r = self._i.execute(s, *a, **kw)
                                if "ORDER BY id FOR NO KEY UPDATE" in str(s):
                                    locked_ev.set()
                                return r

                        outcomes["loader"] = ingest.load_player_stats(_W(w_db), p_st, {}, set())
                except psycopg.Error as exc:
                    outcomes["loader_err"] = exc.sqlstate

            def _pre_lock(stmt, args):
                if not threads and "ORDER BY id FOR NO KEY UPDATE" in stmt and args and m_lk in args[0][0]:
                    t = threading.Thread(target=_writer_job)
                    threads.append(t)
                    t.start()
                    self.assertTrue(locked_ev.wait(5), "Writer must acquire match lock")

            self.db.execute("SET deadlock_timeout='150ms'")
            self.db.execute("SET statement_timeout='6s'")
            self.db.execute("SET ROLE vega_collect")
            try:
                res_lk = ownership.repair_player_ownership(
                    self._hook_conn(self.db, pre=_pre_lock), calc_conn=calc_conn,
                    opta_players_path=p_pl, opta_lineups_path=p_lu, scratch_dir=Path(td),
                )
                outcomes["repair"] = res_lk["status"]
            except psycopg.Error as exc:
                outcomes["repair_err"] = exc.sqlstate
            finally:
                self.db.execute("RESET ROLE")
                self.db.execute("RESET deadlock_timeout")
                self.db.execute("RESET statement_timeout")
            for t in threads:
                t.join(10)
            self.assertEqual(len(threads), 1)
            self.assertNotIn("40P01", outcomes.values(), f"Astra P1-3: Pass 6 vs load_player_stats deadlocked: {outcomes}")
            self.assertEqual(outcomes.get("repair"), "ok", outcomes)

        # --- Sub-case B: Astra P1-4 (NULL-team pass_network_edges + conflict) & P1-5 (edge-only invalidation) ---
        self._reset_data()
        seed = self._seed_pitchapi_world()
        with self.db.transaction():
            t_h = self._mk_team("R4 Edge Home", "ENG", "ot_r4_ed_h")
            t_o = self._mk_team("R4 Edge Opp", "ENG", "ot_r4_ed_o")
            m_ed = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-12', 'finished', %s, %s, 1, 0, 'opta') RETURNING id",
                (seed["ed_epl"], t_h, t_o),
            ).fetchone()[0]
            p_recv = self._mk_player("Edge Receiver", None, None)
            p_one = self._mk_player("Edge Single Old", None, None)
            p_r1 = self._mk_player("Edge Root1", None, None)
            p_s1 = self._mk_player("Edge Sib1", None, None)
            p_s2 = self._mk_player("Edge Sib2", None, None)
            p_r2 = self._mk_player("Edge Root2", None, None)
            p_c1 = self._mk_player("Edge Conf1", None, None)
            p_c2 = self._mk_player("Edge Conf2", None, None)
            p_rc = self._mk_player("Edge RootConf", None, None)
            for old, rt, tm, ps in (
                (p_one, p_r1, t_h, 7),
                (p_s1, p_r2, None, 11),
                (p_s2, p_r2, None, 11),
                (p_c1, p_rc, None, 5),
                (p_c2, p_rc, None, 9),
            ):
                self.db.execute("UPDATE core.players SET merged_into=%s WHERE id=%s", (rt, old))
                self.db.execute("INSERT INTO core.pass_network_edges(season_id, match_id, team_id, from_player_id, to_player_id, passes) VALUES (2025,%s,%s,%s,%s,%s)", (m_ed, tm, old, p_recv, ps))

        with tempfile.TemporaryDirectory() as td, psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            p_pl = _write_parquet(Path(td), "bio.parquet", {"player_id": ["unused"], "player_name": ["Unused"], "first_name": ["Unused"], "last_name": ["Ex"], "dob": ["1990-01-01"]})
            p_lu = _write_parquet(Path(td), "lu.parquet", self._empty_lu())
            before_ds = self.db.execute("SELECT count(*) FROM ops.dirty_scopes").fetchone()[0]
            captured: dict = {}
            orig_sweep = ownership._sweep_residual_unindexed_refs

            def _wrap_sweep(*a, **kw):
                out = orig_sweep(*a, **kw)
                captured["out"] = out
                captured["pending"] = self.db.execute("SELECT count(*) FROM ops.panna_sync_state WHERE release_tag=%s", (ownership._AGG_PENDING_TAG,)).fetchone()[0]
                captured["ds"] = self.db.execute("SELECT count(*) FROM ops.dirty_scopes").fetchone()[0]
                return out

            self.db.execute("SET ROLE vega_collect")
            try:
                with patch.object(ownership, "_sweep_residual_unindexed_refs", _wrap_sweep):
                    res_ed = ownership.repair_player_ownership(self.db, calc_conn=calc_conn, opta_players_path=p_pl, opta_lineups_path=p_lu, scratch_dir=Path(td))
            finally:
                self.db.execute("RESET ROLE")
            self.assertEqual(res_ed["status"], "ok", f"Astra P1-4: NULL-team sibling pass edges MUST collapse without 23505: {res_ed}")
            self.assertIn(m_ed, captured["out"]["mids"], "Astra P1-5: edge-only residual sweep MUST return changed match_id")
            self.assertGreater(captured["pending"], 0, "Astra P1-5: edge-only residual sweep MUST journal pending agg cleanup")
            self.assertGreater(captured["ds"], before_ds, "Astra P1-5: edge-only residual sweep MUST queue ops.dirty_scopes")
            self.assertEqual(
                self.db.execute("SELECT from_player_id, passes FROM core.pass_network_edges WHERE match_id=%s AND from_player_id=%s", (m_ed, p_r2)).fetchall(),
                [(p_r2, 11)],
            )
            # Conflicting sibling edges (5 vs 9) must both be preserved (one moved to p_rc, one retained with review)!
            conf_rows = self.db.execute("SELECT passes FROM core.pass_network_edges WHERE match_id=%s AND from_player_id = ANY(%s) ORDER BY 1", (m_ed, [p_c1, p_c2, p_rc])).fetchall()
            self.assertEqual(conf_rows, [(5,), (9,)], "Astra P1-4: conflicting pass_network_edges payload MUST be retained for review")
            self.assertGreaterEqual(
                self.db.execute("SELECT count(*) FROM ops.identity_review WHERE reason='CONFLICTING_PASS_NETWORK_EDGE'").fetchone()[0],
                1,
            )

        # --- Sub-case C: Astra P1-6 (frozen round sibling dedup) & P1-7 (2026 probable lineup survives 2025 repair) ---
        self._reset_data()
        seed = self._seed_pitchapi_world()
        with self.db.transaction():
            t_h = self._mk_team("R4 Scope Home", "ENG", "ot_r4_sc_h")
            t_o = self._mk_team("R4 Scope Opp", "ENG", "ot_r4_sc_o")
            m_25 = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-12', 'finished', %s, %s, 1, 0, 'pitchapi') RETURNING id",
                (seed["ed_epl"], t_h, t_o),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.seasons(id, label) VALUES (2026, '2026/2027') ON CONFLICT DO NOTHING")
            ed_26 = self.db.execute(
                "INSERT INTO core.competition_seasons(competition_id, season_id, native_label) SELECT competition_id, 2026, '2026/2027' FROM core.competition_seasons WHERE id = %s ON CONFLICT (competition_id, season_id) DO UPDATE SET native_label=excluded.native_label RETURNING id",
                (seed["ed_epl"],),
            ).fetchone()[0]
            m_26 = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, source) VALUES (%s, 2026, CURRENT_DATE + 2, 'not_started', %s, %s, 'pitchapi') RETURNING id",
                (ed_26, t_h, t_o),
            ).fetchone()[0]
            p_live = self._mk_player("Live 2026 Starter", None, None, pitch_key="p_r4live")
            p_root = self._mk_player("Frozen Root", None, None, pitch_key="p_r4root")
            p_sib1 = self._mk_player("Frozen Sib1", None, None)
            p_sib2 = self._mk_player("Frozen Sib2", None, None)
            self.db.execute("UPDATE core.players SET merged_into=%s WHERE id = ANY(%s)", (p_root, [p_sib1, p_sib2]))
            rk = "w:2025-10-14"
            self.db.execute("INSERT INTO agg.league_rounds(competition_season_id, round_key, season_id, label, window_start, window_end, matches, played, excused, last_match_at, status, closed_at) VALUES (%s,%s,2025,'W1','2025-10-10','2025-10-14',1,1,0,'2025-10-14','closed',now())", (seed["ed_epl"], rk))
            self.db.execute("INSERT INTO agg.round_teams(competition_season_id, round_key, slot, line, slot_role, formation, player_id, team_id, match_id, season_id, role, minutes, z) VALUES (%s,%s,1,1,'goalkeeper','4-4-2',%s,%s,%s,2025,'goalkeeper',90,2.1),(%s,%s,2,1,'goalkeeper','4-4-2',%s,%s,%s,2025,'goalkeeper',90,2.0)", (seed["ed_epl"], rk, p_sib1, t_h, m_25, seed["ed_epl"], rk, p_sib2, t_h, m_25))
            self.db.execute("INSERT INTO agg.round_season_race(competition_season_id, round_key, rank, player_id, team_id, z, matches, minutes) VALUES (%s,%s,1,%s,%s,2.1,1,90),(%s,%s,2,%s,%s,2.0,1,90)", (seed["ed_epl"], rk, p_sib1, t_h, seed["ed_epl"], rk, p_sib2, t_h))
            self.db.execute("INSERT INTO agg.match_probable_lineups(match_id, season_id, team_id, side, method, computed_at, basis_lineups, basis_from, basis_to) VALUES (%s,2026,%s,'home','probable-v1',now(),3,current_date-14,current_date-7)", (m_26, t_h))
            self.db.execute("INSERT INTO agg.match_probable_lineup_players(match_id, team_id, player_id, role, ord, share) VALUES (%s,%s,%s,'starter',1,1.0)", (m_26, t_h, p_live))
            with self.db.cursor() as cur:
                ownership._record_agg_pending_tx(cur, "r4-scope-test", pids=[p_live, p_root], mids=[m_25], eds=[seed["ed_epl"]], seasons=[2025], pid_seasons=[(p_live, 2025)])

        with tempfile.TemporaryDirectory() as td, psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            p_pl = _write_parquet(Path(td), "bio.parquet", {"player_id": ["unused"], "player_name": ["Unused"], "first_name": ["Unused"], "last_name": ["Ex"], "dob": ["1990-01-01"]})
            p_lu = _write_parquet(Path(td), "lu.parquet", self._empty_lu())
            self.db.execute("SET ROLE vega_collect")
            try:
                res_sc = ownership.repair_player_ownership(self.db, calc_conn=calc_conn, opta_players_path=p_pl, opta_lineups_path=p_lu, scratch_dir=Path(td))
            finally:
                self.db.execute("RESET ROLE")
            self.assertEqual(res_sc["status"], "ok", res_sc)
            for ftbl in ("round_teams", "round_season_race"):
                self.assertEqual(
                    self.db.execute(f"SELECT count(*) FROM agg.{ftbl} WHERE round_key=%s AND player_id=%s", (rk, p_root)).fetchone()[0],
                    1,
                    f"Astra P1-6: Closed agg.{ftbl} MUST NOT assign two slots/ranks to one canonical root",
                )
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM agg.match_probable_lineup_players WHERE match_id=%s AND player_id=%s", (m_26, p_live)).fetchone()[0],
                1,
                "Astra P1-7: Unrelated 2026 predicted starter MUST survive 2025 repair",
            )

    # ------------------------------------------------------------------
    # 15. Astra R4 P1-11 (retired replay key rebind race),
    #     P1-12 (retired replay conflicting observations order-independent),
    #     P2 (_merge_history_table_by_key ordinary nullable UNIQUE),
    #     & Fable P2 (CI pyarrow regex)
    # ------------------------------------------------------------------
    def test_r4_p1_11_12_and_p2_retired_replay_race_order_history_nulls_and_ci(self):
        from vega.panna import ingest, ownership

        self._reset_data()
        seed = self._seed_pitchapi_world()
        with self.db.transaction():
            t_h = self._mk_team("R4 Rep Home", "ENG", "ot_r4_rp_h")
            t_o = self._mk_team("R4 Rep Opp", "ENG", "ot_r4_rp_o")
            p_a = self._mk_player("R4 Scorer", None, None, opta_key="op_r4_rp_p")
            m_src = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-01', 'finished', %s, %s, 1, 0, 'opta') RETURNING id",
                (seed["ed_epl"], t_h, t_o),
            ).fetchone()[0]
            m_dst = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-16', 'finished', %s, %s, 1, 0, 'opta') RETURNING id",
                (seed["ed_epl"], t_h, t_o),
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta','om_r4_h1',%s,false),('match','opta','om_r4_h2',%s,false)",
                (m_src, m_src),
            )

        with tempfile.TemporaryDirectory() as td, psycopg.connect(DSN, autocommit=True) as w_conn:
            # --- P1-11: Retired match keys rebound concurrently before lock -> 0 rows on m_src ---
            rows_p11 = [
                {"match_id": "om_r4_h1", "team_id": "ot_r4_rp_h", "player_id": "op_r4_rp_p", "event_id": "e1", "event_type": "goal", "type_id": 16, "minute": 21, "second": 5, "x": 91.0, "y": 50.0, "xg": 0.35, "is_goal": True, "is_own_goal": False, "is_penalty": False, "is_blocked": False},
                {"match_id": "om_r4_h2", "team_id": "ot_r4_rp_h", "player_id": "op_r4_rp_p", "event_id": "e2", "event_type": "goal", "type_id": 16, "minute": 72, "second": 10, "x": 88.0, "y": 48.0, "xg": 0.25, "is_goal": True, "is_own_goal": False, "is_penalty": False, "is_blocked": False},
            ]
            p_ev = Path(td) / "ev_p11.parquet"
            pq.write_table(pa.Table.from_pylist(rows_p11), p_ev)
            for tbl, loader in (("match_events", ingest.load_events), ("shots", ingest.load_shot_events)):
                w_conn.execute("UPDATE core.provider_ids SET entity_id=%s, is_current=false WHERE entity_type='match' AND provider='opta' AND provider_key = ANY(%s)", (m_src, ["om_r4_h1", "om_r4_h2"]))
                w_conn.execute(f"DELETE FROM core.{tbl} WHERE match_id = ANY(%s)", ([m_src, m_dst],))
                rebound = []

                def _pre_reb(stmt, args, _rebound=rebound):
                    if not _rebound and "ORDER BY id FOR NO KEY UPDATE" in stmt:
                        _rebound.append(True)
                        with w_conn.transaction():
                            w_conn.execute("SELECT id FROM core.matches WHERE id = ANY(%s) ORDER BY id FOR NO KEY UPDATE", (sorted((m_src, m_dst)),))
                            w_conn.execute("UPDATE core.provider_ids SET entity_id=%s WHERE entity_type='match' AND provider='opta' AND provider_key = ANY(%s)", (m_dst, ["om_r4_h1", "om_r4_h2"]))

                self.db.execute("SET ROLE vega_collect")
                try:
                    loader(self._hook_conn(self.db, pre=_pre_reb), p_ev, allow_retired_replay=True)
                finally:
                    self.db.execute("RESET ROLE")
                self.assertTrue(rebound)
                self.assertEqual(
                    self.db.execute(f"SELECT count(*) FROM core.{tbl} WHERE match_id=%s", (m_src,)).fetchone()[0],
                    0,
                    f"Astra P1-11: Retired {tbl} MUST write 0 rows to obsolete match after key rebind",
                )

            # --- P1-12: Conflicting retired observations sharing event_id -> order-independent & recorded in review ---
            w_conn.execute("UPDATE core.provider_ids SET entity_id=%s, is_current=false WHERE entity_type='match' AND provider='opta' AND provider_key = ANY(%s)", (m_src, ["om_r4_h1", "om_r4_h2"]))
            rows_conf = [dict(r, event_id="r4-single-id") for r in rows_p11]
            for tbl, loader in (("match_events", ingest.load_events), ("shots", ingest.load_shot_events)):
                selected = []
                for k, ordered in enumerate((rows_conf, rows_conf[::-1])):
                    w_conn.execute(f"DELETE FROM core.{tbl} WHERE match_id=%s", (m_src,))
                    f_ord = Path(td) / f"{tbl}_ord_{k}.parquet"
                    pq.write_table(pa.Table.from_pylist(ordered), f_ord)
                    self.db.execute("SET ROLE vega_collect")
                    try:
                        loader(self.db, f_ord, allow_retired_replay=True)
                    finally:
                        self.db.execute("RESET ROLE")
                    selected.append(self.db.execute(f"SELECT minute FROM core.{tbl} WHERE match_id=%s ORDER BY 1", (m_src,)).fetchall())
                self.assertEqual(
                    selected[0], selected[1],
                    f"Astra P1-12: Conflicting retired {tbl} MUST NOT depend on Parquet row order ({selected})",
                )
                self.assertEqual(selected[0], [], f"Astra P1-12: Conflicting retired {tbl} should defer instead of guessing minute")

        # --- Astra P2: _merge_history_table_by_key honors ordinary nullable UNIQUE (indnullsnotdistinct=false) ---
        try:
            p_h1 = self._mk_player("R4 Hist A", None, None)
            p_h2 = self._mk_player("R4 Hist B", None, None)
            self.db.execute("CREATE TABLE core.r4_hist_null(player_id int REFERENCES core.players, slot int, val int, UNIQUE(player_id, slot))")
            self.db.execute("INSERT INTO core.r4_hist_null VALUES (%s, NULL, 1), (%s, NULL, 2)", (p_h1, p_h2))
            with self.db.transaction(), self.db.cursor() as cur:
                ownership._merge_history_table_by_key(cur, "core", "r4_hist_null", "player_id", p_h1, p_h2, ("slot",), value_cols=("val",))
            self.assertEqual(
                self.db.execute("SELECT player_id, val FROM core.r4_hist_null ORDER BY val").fetchall(),
                [(p_h2, 1), (p_h2, 2)],
                "Astra P2: _merge_history_table_by_key MUST respect indnullsnotdistinct=false on ordinary nullable UNIQUE keys",
            )
        finally:
            self.db.execute("DROP TABLE IF EXISTS core.r4_hist_null CASCADE")

        # --- Fable P2 / GH #461: dedicated panna-* CI shards install pyarrow for all Phase 2 & PannaData modules ---
        ci_text = (ROOT.parent / ".github" / "workflows" / "ci.yml").read_text()
        self.assertRegex(
            ci_text,
            r"name:\s*PannaData dependencies\s+if:\s*startsWith\(matrix\.part,\s*'panna-'\)\s+run:\s*pip install -r backend/panna/requirements\.txt",
            "CI must install backend/panna/requirements.txt on every panna-* shard",
        )
        sys.path.insert(0, str(ROOT / "ci"))
        import changed_suites as _cs
        for suite in ("test_panna_phase2_ownership_r2_e2e", "test_panna_phase2_reconcile_r2_e2e", "test_pannadata_native_e2e", "test_panna_s1"):
            self.assertTrue(_cs.is_panna_module(suite), f"Fable P2: {suite} MUST route to panna-* shards with pyarrow")

    # ==================================================================
    # ROUND 5 ADVERSARIAL E2E REGRESSIONS (Written FIRST per AGENTS.md)
    # ==================================================================

    # ------------------------------------------------------------------
    # 16. Astra R5 P0-1 (contradictory raw shirts + stale fixture sides),
    #     P0-2 (Pass 2 candidate current key retired before lock),
    #     P0-3 (Pass 3 symmetric Opta native xmetrics & team_id),
    #     & P0-7 (conflicting immutable first_z on player merge)
    # ------------------------------------------------------------------
    def test_r5_p0_1_2_3_7_raw_order_stale_sides_pass2_retired_pass3_opta_team_and_first_z_collision(self):
        from vega.panna import ownership

        # --- Sub-case A: Astra R5 P0-1a (contradictory raw shirts 11 vs 98 defer in BOTH file orders) & P0-1b (stale fixture sides) ---
        self._reset_data()
        seed = self._seed_pitchapi_world()
        pq_lu = self._empty_lu()
        with self.db.transaction():
            t_h = self._mk_team("R5 P1 Home", "EGY", "ot_r5_p1_h")
            t_o = self._mk_team("R5 P1 Opp", "EGY", "ot_r5_p1_o")
            t_rep = self._mk_team("R5 Corrected Club", "EGY", "ot_r5_p1_rep")
            p_c = self._mk_player(
                "Salah Mohsen", date(1992, 6, 15), "EGY",
                pitch_key="p_r5p1c", opta_key="op_r5_p1_moh",
                tm_key="950101", tm_name="Mohamed Salah", tm_dob=date(1992, 6, 15),
                pa_names=("Mohamed Salah",),
            )
            p_d = self._mk_player("Mohamed Salah", date(1992, 6, 15), "EGY", opta_key="op_r5_p1_sal")
            mids_p1 = []
            for k in range(3):
                m = self.db.execute(
                    "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, %s, 'finished', %s, %s, 2, 0, 'pitchapi') RETURNING id",
                    (seed["ed_epl"], date(2025, 10, 1 + k), t_h, t_o),
                ).fetchone()[0]
                mids_p1.append(m)
                self.db.execute(
                    "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta',%s,%s,true),('match','pitchapi',%s,%s,true)",
                    (f"om_r5_p1_{k}", m, f"m_r5p1_{k}", m),
                )
                self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m, t_h, m, t_o))
                for pid in (p_c, p_d):
                    self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,11)", (m, t_h, pid))
                    self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_h, pid))
                _emit_lineup_match(pq_lu, f"om_r5_p1_{k}", "ot_r5_p1_h", "ot_r5_p1_o", [("op_r5_p1_sal", "Mohamed Salah", 11, True, 90)])

        with tempfile.TemporaryDirectory() as td, psycopg.connect(DSN, autocommit=True) as w_conn, psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            p_pl = _write_parquet(
                Path(td), "opta_players.parquet",
                {
                    "player_id": ["op_r5_p1_sal", "op_r5_p1_moh"],
                    "player_name": ["Mohamed Salah", "Salah Mohsen"],
                    "first_name": ["Mohamed", "Salah"],
                    "last_name": ["Salah", "Mohsen"],
                    "dob": ["1992-06-15", "1998-09-01"],
                    "nationality": ["Egypt", "Egypt"],
                },
            )
            p_lu_clean = _write_parquet(Path(td), "lu_clean.parquet", pq_lu)
            raw_rows = pq.read_table(p_lu_clean).to_pylist()
            bad_rows = [dict(r, shirt_number=98) for r in raw_rows if r["player_id"] == "op_r5_p1_sal"]
            self.assertEqual(len(bad_rows), 3)
            # P0-1a: Both Parquet orders (raw+bad and bad+raw) MUST defer!
            for idx, ordered in enumerate((raw_rows + bad_rows, bad_rows + raw_rows)):
                f_conf = Path(td) / f"lu_conf_{idx}.parquet"
                pq.write_table(pa.Table.from_pylist(ordered), f_conf)
                self.db.execute("SET ROLE vega_collect")
                try:
                    res_c = ownership.repair_player_ownership(self.db, calc_conn=calc_conn, opta_players_path=p_pl, opta_lineups_path=f_conf, scratch_dir=Path(td))
                finally:
                    self.db.execute("RESET ROLE")
                self.assertEqual(res_c["hijacks_repaired"], 0, f"Astra R5 P0-1a: contradictory raw shirts MUST defer (order {idx}): {res_c}")
                self.assertIsNone(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_d,)).fetchone()[0])

            # P0-1b: Clean parquet, but concurrent tx changes home_team_id on all 3 matches before lock -> MUST defer!
            fired_side = []

            def _pre_side(stmt, args):
                if fired_side or "FROM core.matches WHERE id = ANY" not in stmt or "ORDER BY id FOR NO KEY UPDATE" not in stmt or not args or not set(mids_p1).issubset(args[0][0]):
                    return
                fired_side.append(True)
                with w_conn.transaction():
                    w_conn.execute("SELECT id FROM core.matches WHERE id = ANY(%s) ORDER BY id FOR NO KEY UPDATE", (mids_p1,))
                    w_conn.execute("UPDATE core.matches SET home_team_id=%s WHERE id = ANY(%s)", (t_rep, mids_p1))

            self.db.execute("SET ROLE vega_collect")
            try:
                res_s = ownership.repair_player_ownership(
                    self._hook_conn(self.db, pre=_pre_side), calc_conn=calc_conn,
                    opta_players_path=p_pl, opta_lineups_path=p_lu_clean, scratch_dir=Path(td),
                )
            finally:
                self.db.execute("RESET ROLE")
            self.assertTrue(fired_side)
            self.assertEqual(res_s["hijacks_repaired"], 0, res_s)
            self.assertIsNone(
                self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_d,)).fetchone()[0],
                "Astra R5 P0-1b: Pass 1 MUST NOT merge when live fixture sides no longer contain raw team",
            )

        # --- Sub-case B: Astra R5 P0-2 (Pass 2 defers when candidate's ONLY current Opta binding is retired before lock) ---
        self._reset_data()
        seed = self._seed_pitchapi_world()
        pq_lu = self._empty_lu()
        with self.db.transaction():
            t_h = self._mk_team("R5 P2 Home", "FIN", "ot_r5_p2_h")
            t_o = self._mk_team("R5 P2 Opp", "FIN", "ot_r5_p2_o")
            p_aapo = self._mk_player("Aapo Halme", date(1998, 5, 22), "FIN", pitch_key="p_r5aapo", opta_key="op_r5_aapo", pa_names=("Aapo Halme",))
            p_niilo = self._mk_player("Niilo Mäenpää", date(1998, 1, 14), "FIN", pitch_key="p_r5niilo", opta_key="op_r5_niilo", pa_names=("Niilo Mäenpää",))
            m_p2 = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-15', 'finished', %s, %s, 1, 0, 'opta') RETURNING id",
                (seed["ed_epl"], t_h, t_o),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta','om_r5_p2',%s,true)", (m_p2,))
            self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m_p2, t_h, m_p2, t_o))
            for pid in (p_aapo, p_niilo):
                self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,8)", (m_p2, t_h, pid))
                self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m_p2, t_h, pid))
            _emit_lineup_match(pq_lu, "om_r5_p2", "ot_r5_p2_h", "ot_r5_p2_o", [("op_r5_niilo", "Niilo Mäenpää", 8, True, 90)])

        with tempfile.TemporaryDirectory() as td, psycopg.connect(DSN, autocommit=True) as w_conn, psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            p_pl = _write_parquet(
                Path(td), "bio.parquet",
                {"player_id": ["op_r5_aapo", "op_r5_niilo"], "player_name": ["Aapo Halme", "Niilo Mäenpää"], "first_name": ["Aapo", "Niilo"], "last_name": ["Halme", "Mäenpää"], "dob": ["1998-05-22", "1998-01-14"], "nationality": ["Finland", "Finland"]},
            )
            p_lu = _write_parquet(Path(td), "lu.parquet", pq_lu)
            fired_ret = []

            def _pre_ret(stmt, args):
                if fired_ret or "FROM core.matches WHERE id = ANY" not in stmt or "ORDER BY id FOR NO KEY UPDATE" not in stmt or not args or m_p2 not in args[0][0]:
                    return
                fired_ret.append(True)
                with w_conn.transaction():
                    w_conn.execute("SELECT id FROM core.players WHERE id=%s FOR NO KEY UPDATE", (p_aapo,))
                    w_conn.execute("UPDATE core.provider_ids SET is_current=false WHERE entity_type='player' AND provider='opta' AND entity_id=%s", (p_aapo,))

            self.db.execute("SET ROLE vega_collect")
            try:
                ownership.repair_player_ownership(
                    self._hook_conn(self.db, pre=_pre_ret), calc_conn=calc_conn,
                    opta_players_path=p_pl, opta_lineups_path=p_lu, scratch_dir=Path(td),
                )
            finally:
                self.db.execute("RESET ROLE")
            self.assertTrue(fired_ret)
            self.assertEqual(
                self.db.execute("SELECT player_id, minutes_played FROM core.opta_lineup_details WHERE player_id=%s AND match_id=%s", (p_aapo, m_p2)).fetchall(),
                [(p_aapo, 90)],
                "Astra R5 P0-2: Pass 2 MUST defer when candidate's expected current Opta binding was retired before lock",
            )

        # --- Sub-case C: Astra R5 P0-3 (P_only survivor keeps verified Opta xG=0.85 & known team_id) & P0-7 (first_z collision) ---
        self._reset_data()
        seed = self._seed_pitchapi_world()
        pq_lu = self._empty_lu()
        with self.db.transaction():
            t_h = self._mk_team("R5 P3 Home", "CZE", "ot_r5_p3_h")
            t_o = self._mk_team("R5 P3 Opp", "CZE", "ot_r5_p3_o")
            p_only = self._mk_player(
                "Daniel Souček", date(1998, 7, 18), "CZE",
                pitch_key="p_r5p3p", tm_key="950301", tm_name="Daniel Souček", tm_dob=date(1998, 7, 18),
                pa_names=("Daniel Souček",),
            )
            p_po = self._mk_player("D. Souček", date(1998, 7, 18), "CZE", pitch_key="p_r5p3po", opta_key="op_r5_p3_sou", pa_names=("Daniel Souček",))
            mids_p3 = []
            for k in range(3):
                m = self.db.execute(
                    "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, %s, 'finished', %s, %s, 1, 0, 'pitchapi') RETURNING id",
                    (seed["ed_epl"], date(2025, 10, 1 + k), t_h, t_o),
                ).fetchone()[0]
                mids_p3.append(m)
                self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta',%s,%s,true),('match','pitchapi',%s,%s,true)", (f"om_r5_p3_{k}", m, f"m_r5p3_{k}", m))
                self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m, t_h, m, t_o))
                prov = "pitchapi" if k < 2 else "opta"
                self.db.execute("INSERT INTO ops.family_provenance(match_id, family, provider) VALUES (%s,'lineups',%s),(%s,'player_stats',%s)", (m, prov, m, prov))
                self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,14),(2025,%s,%s,%s,true,14)", (m, t_h, p_only, m, t_h, p_po))
                # On match 2: P_only has team_id=NULL & stale opta_player_xmetrics.xg=0.15; PO has team_id=t_h & verified xg=0.85!
                self.db.execute("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played, accurate_passes) VALUES (2025,%s,%s,%s,90,55),(2025,%s,%s,%s,90,48)", (m, None if k == 2 else t_h, p_only, m, t_h, p_po))
                self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_h, p_po))
                if k == 2:
                    self.db.execute("INSERT INTO core.opta_player_xmetrics(season_id, match_id, team_id, player_id, xg) VALUES (2025,%s,%s,%s,0.15),(2025,%s,%s,%s,0.85)", (m, t_h, p_only, m, t_h, p_po))
                _emit_lineup_match(pq_lu, f"om_r5_p3_{k}", "ot_r5_p3_h", "ot_r5_p3_o", [("op_r5_p3_sou", "D. Souček", 14, True, 90)])

            # Conflicting earlier first_z=0.80 on loser p_po (2025-11-01) vs 2.50 on survivor p_only (2025-11-15)
            # on a SEPARATE already-merged historical pair (for Pass 6 defense-in-depth) while (p_only, p_po)
            # exercises Pass 3 owner_fields cleanly (and test_r6_* verifies Pass 3 pre-merge deferral on live first_z conflict!).
            p_g_canon = self._mk_player("R5 Grade Canon", date(1995, 3, 3), "ENG", pitch_key="p_r5gc")
            p_g_dup = self._mk_player("R5 Grade Dup", date(1995, 3, 3), "ENG", opta_key="op_r5_gd")
            self.db.execute("UPDATE core.players SET merged_into=%s WHERE id=%s", (p_g_canon, p_g_dup))
            run_id = self.db.execute(
                "INSERT INTO agg.power_runs(kind, season_id, method_version, elo_initial, elo_k, elo_home_advantage, regularisation_minutes, eligibility_minutes, total_weight, rate_weight, min_reference_matches, status) VALUES ('players', 2025, 'r5_grade', 1500, 20, 60, 450, 900, 0.5, 0.5, 10, 'published') RETURNING id"
            ).fetchone()[0]
            for pid_g, val_g, ts_g in ((p_g_dup, 0.80, "2025-11-01"), (p_g_canon, 2.50, "2025-11-15")):
                self.db.execute(
                    "INSERT INTO agg.player_match_grades(season_id, match_id, player_id, award_season, team_id, role, minutes, z, first_z, run_id, graded_at, changed_at) VALUES (2025,%s,%s,2025,%s,'centre_back',90,%s,%s,%s,%s,%s)",
                    (mids_p3[2], pid_g, t_h, val_g, val_g, run_id, ts_g, ts_g),
                )

        with tempfile.TemporaryDirectory() as td, psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            p_pl = _write_parquet(
                Path(td), "bio.parquet",
                {"player_id": ["op_r5_p3_sou"], "player_name": ["D. Souček"], "first_name": ["Daniel"], "last_name": ["Souček"], "dob": ["1998-07-18"], "nationality": ["Czech Republic"]},
            )
            p_lu = _write_parquet(Path(td), "lu.parquet", pq_lu)
            self.db.execute("SET ROLE vega_collect")
            try:
                res_p3 = ownership.repair_player_ownership(self.db, calc_conn=calc_conn, opta_players_path=p_pl, opta_lineups_path=p_lu, scratch_dir=Path(td))
            finally:
                self.db.execute("RESET ROLE")
            self.assertEqual(res_p3["dual_pitchapi_merged"], 1, res_p3)
            self.assertEqual(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_po,)).fetchone()[0], p_only)
            self.assertEqual(
                self.db.execute("SELECT team_id FROM core.player_match_stats WHERE match_id=%s AND player_id=%s", (mids_p3[2], p_only)).fetchone()[0],
                t_h,
                "Astra R5 P0-3: Surviving player_match_stats MUST coalesce known team_id",
            )
            self.assertEqual(
                self.db.execute("SELECT round(xg::numeric, 2)::float8 FROM core.opta_player_xmetrics WHERE match_id=%s AND player_id=%s", (mids_p3[2], p_only)).fetchone()[0],
                0.85,
                "Astra R5 P0-3: Opta-native xmetrics MUST retain verified Opta source value 0.85 when P_only survives",
            )
            # PN-69: On confirmed same-player merges, survivor p_g_canon's published first_z=2.50 wins
            # and loser p_g_dup's redundant duplicate grade row (0.80) is deleted cleanly (cross-identity
            # Pass 1 splits still retain CONFLICTING_FIRST_Z_GRADE protection — verified in test_panna_phase2c_e2e.py).
            grades_after = self.db.execute("SELECT player_id, round(first_z::numeric, 2)::float8 FROM agg.player_match_grades WHERE match_id=%s ORDER BY player_id", (mids_p3[2],)).fetchall()
            self.assertEqual(
                grades_after,
                [(p_g_canon, 2.50)],
                f"PN-69: Same-player merge survivor p_g_canon MUST keep published first_z=2.50 and drop duplicate loser: {grades_after}",
            )
            self.assertFalse(
                self.db.execute("SELECT EXISTS (SELECT 1 FROM ops.identity_review WHERE reason='CONFLICTING_FIRST_Z_GRADE')").fetchone()[0],
                "PN-69: Confirmed same-player merge MUST NOT record CONFLICTING_FIRST_Z_GRADE review",
            )

    # ------------------------------------------------------------------
    # 17. Astra R5 P1-2 (universal lock order dirty_scopes -> resource_versions),
    #     P1-4 (DOB contradiction vetoes Pass 3),
    #     P1-6 (frozen sibling collision review when canon already present),
    #     P1-7 (frozen Team of the Round follows Pass 1 split),
    #     P1-8 (per-player journaled scope on agg.player_returns),
    #     & P1-10 (Wikipedia honours publication metadata survives player merge)
    # ------------------------------------------------------------------
    def test_r5_p1_2_4_6_7_8_10_scope_lock_dob_conflict_frozen_canon_split_returns_and_honours(self):
        from types import SimpleNamespace
        from vega.panna import ownership
        from vega.store import Store

        # --- Sub-case A: Astra R5 P1-2 (dirty_scopes BEFORE resource_versions — zero 40P01 with Store.save_matches) ---
        self._reset_data()
        seed = self._seed_pitchapi_world()
        with self.db.transaction():
            t_h = self._mk_team("R5 SL Home", "ENG", "ot_r5_sl_h")
            t_o = self._mk_team("R5 SL Opp", "ENG", "ot_r5_sl_o")
            m_other = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-12', 'finished', %s, %s, 1, 0, 'opta') RETURNING id",
                (seed["ed_epl"], t_h, t_o),
            ).fetchone()[0]
            p_sl = self._mk_player("R5 SL Player", None, None, opta_key="op_r5_sl")
            with self.db.cursor() as cur:
                ownership._record_agg_pending_tx(cur, "r5-sl", pids=[p_sl], mids=[m_other], eds=[seed["ed_epl"]], seasons=[2025], pid_seasons=[(p_sl, 2025)])

        with tempfile.TemporaryDirectory() as td, psycopg.connect(DSN, autocommit=True) as calc_conn, psycopg.connect(DSN, autocommit=True) as admin_conn:
            calc_conn.execute("SET ROLE vega_calc")
            p_pl = _write_parquet(Path(td), "bio.parquet", {"player_id": ["unused"], "player_name": ["Unused"], "first_name": ["Unused"], "last_name": ["Ex"], "dob": ["1990-01-01"]})
            p_lu = _write_parquet(Path(td), "lu.parquet", self._empty_lu())
            dl_before = admin_conn.execute("SELECT deadlocks FROM pg_stat_database WHERE datname = current_database()").fetchone()[0]
            held_ev = threading.Event()
            go_ev = threading.Event()
            res_sl: dict = {}
            stmt_order: list[str] = []
            threads: list[threading.Thread] = []

            def _store_job():
                try:
                    with psycopg.connect(DSN, autocommit=True) as w_db:
                        w_db.execute("SET deadlock_timeout='100ms'")
                        w_db.execute("SET statement_timeout='8s'")
                        w_db.execute("SET ROLE vega_collect")

                        class _W:
                            def __getattr__(self, k):
                                return getattr(w_db, k)

                            def execute(self, stmt, *a, **kw):
                                r = w_db.execute(stmt, *a, **kw)
                                if "INSERT INTO ops.dirty_scopes" in str(stmt) and a and a[0] and a[0][0] == "competition_season" and not held_ev.is_set():
                                    held_ev.set()
                                    go_ev.wait(6)
                                return r

                        batch = SimpleNamespace(rows={"core.matches": [{"id": "m_ars_che", "attendance": 4421}]}, references=[], unknown_paths=[], coverage="ok")
                        res_sl["store"] = Store(_W()).save_matches(batch, seed["ed_epl"])
                except psycopg.Error as exc:
                    res_sl["store_err"] = exc.sqlstate

            def _pre_sl(stmt, args):
                if "INSERT INTO ops.dirty_scopes" in stmt:
                    stmt_order.append("dirty_scopes")
                    if not threads:
                        t = threading.Thread(target=_store_job)
                        threads.append(t)
                        t.start()
                        self.assertTrue(held_ev.wait(6))
                        go_ev.set()
                elif "INSERT INTO ops.resource_versions" in stmt:
                    stmt_order.append("resource_versions")

            self.db.execute("SET deadlock_timeout='2s'")
            self.db.execute("SET statement_timeout='10s'")
            self.db.execute("SET ROLE vega_collect")
            try:
                res_sl["repair"] = ownership.repair_player_ownership(
                    self._hook_conn(self.db, pre=_pre_sl), calc_conn=calc_conn,
                    opta_players_path=p_pl, opta_lineups_path=p_lu, scratch_dir=Path(td),
                )["status"]
            finally:
                self.db.execute("RESET ROLE")
                self.db.execute("RESET deadlock_timeout")
                self.db.execute("RESET statement_timeout")
            for t in threads:
                t.join(10)
            dl_after = admin_conn.execute("SELECT deadlocks FROM pg_stat_database WHERE datname = current_database()").fetchone()[0]
            self.assertEqual(stmt_order[:2], ["dirty_scopes", "resource_versions"], f"Astra R5 P1-2: ops.dirty_scopes MUST precede ops.resource_versions: {stmt_order}")
            self.assertNotIn("40P01", res_sl.values(), f"Astra R5 P1-2: Store vs Pass 6 deadlocked: {res_sl}")
            self.assertEqual(dl_after - dl_before, 0, f"Astra R5 P1-2: zero PG deadlocks expected, got {dl_after - dl_before}")

        # --- Sub-case B: Astra R5 P1-4 (DOB contradiction vetoes Pass 3) & P1-10 (honours metadata transfers on valid Pass 3) ---
        self._reset_data()
        seed = self._seed_pitchapi_world()
        pq_lu = self._empty_lu()
        with self.db.transaction():
            t_h = self._mk_team("R5 Hon Home", "CZE", "ot_r5_hn_h")
            t_o = self._mk_team("R5 Hon Opp", "CZE", "ot_r5_hn_o")
            # Pair 1: P1-4 DOB contradiction (core 1979-01-01 vs Opta bio 1998-07-18, TM dob NULL, P_only dob NULL) -> MUST NOT MERGE!
            p_dob_po = self._mk_player("Daniel Souček", date(1979, 1, 1), "CZE", pitch_key="p_r5dobpo", opta_key="op_r5_dob", tm_key="950401", tm_name="Daniel Souček", tm_dob=None, pa_names=("Daniel Souček",))
            p_dob_p = self._mk_player("D. Souček", None, "CZE", pitch_key="p_r5dobp", pa_names=("Daniel Souček",))
            # Pair 2: P1-10 Valid Pass 3 merge where loser holds Wikidata + Wikipedia honours publication metadata -> MUST survive!
            p_hon_po = self._mk_player("Lukáš Provod", date(1996, 10, 23), "CZE", pitch_key="p_r5honpo", opta_key="op_r5_hon", tm_key="950402", tm_name="Lukáš Provod", tm_dob=date(1996, 10, 23), pa_names=("Lukáš Provod",))
            p_hon_p = self._mk_player("L. Provod", date(1996, 10, 23), "CZE", pitch_key="p_r5honp", pa_names=("Lukáš Provod",))
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('player','wikidata','Q60001',%s,true)", (p_hon_p,))
            self.db.execute("UPDATE core.players SET honours_source_url='https://en.wikipedia.org/wiki/Lukas_Provod', honours_revision=95, honours_fetched_at=now(), honours_checked_at=now() WHERE id=%s", (p_hon_p,))
            self.db.execute("INSERT INTO core.player_honour_titles(player_id, seq, category, name, team, seasons) VALUES (%s, 1, 'individual', 'Best player', NULL, ARRAY['2025'])", (p_hon_p,))
            for k in range(3):
                m = self.db.execute(
                    "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, %s, 'finished', %s, %s, 1, 0, 'pitchapi') RETURNING id",
                    (seed["ed_epl"], date(2025, 10, 1 + k), t_h, t_o),
                ).fetchone()[0]
                self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta',%s,%s,true),('match','pitchapi',%s,%s,true)", (f"om_r5_hn_{k}", m, f"m_r5hn_{k}", m))
                self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m, t_h, m, t_o))
                for pid, sh in ((p_dob_po, 14), (p_dob_p, 14), (p_hon_po, 17), (p_hon_p, 17)):
                    self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,%s)", (m, t_h, pid, sh))
                for pid in (p_dob_po, p_hon_po):
                    self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_h, pid))
                _emit_lineup_match(pq_lu, f"om_r5_hn_{k}", "ot_r5_hn_h", "ot_r5_hn_o", [("op_r5_dob", "D. Souček", 14, True, 90), ("op_r5_hon", "L. Provod", 17, True, 90)])

        with tempfile.TemporaryDirectory() as td, psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            p_pl = _write_parquet(
                Path(td), "bio.parquet",
                {
                    "player_id": ["op_r5_dob", "op_r5_hon"],
                    "player_name": ["D. Souček", "L. Provod"],
                    "first_name": ["Daniel", "Lukáš"],
                    "last_name": ["Souček", "Provod"],
                    "dob": ["1998-07-18", "1996-10-23"],
                    "nationality": ["Czech Republic", "Czech Republic"],
                },
            )
            p_lu = _write_parquet(Path(td), "lu.parquet", pq_lu)
            self.db.execute("SET ROLE vega_collect")
            try:
                res_hn = ownership.repair_player_ownership(self.db, calc_conn=calc_conn, opta_players_path=p_pl, opta_lineups_path=p_lu, scratch_dir=Path(td))
            finally:
                self.db.execute("RESET ROLE")
            self.assertIsNone(
                self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_dob_p,)).fetchone()[0],
                "Astra R5 P1-4: Unresolved 19-year core/Opta DOB contradiction MUST veto Pass 3 merge",
            )
            self.assertEqual(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_hon_p,)).fetchone()[0], p_hon_po)
            # P1-10: api.player_honours MUST remain published via BOTH old and canonical player handles!
            for handle in ("p_r5honp", "p_r5honpo"):
                hrow = self.db.execute(
                    "SELECT wikidata_id, source_url, revision, fetched_at IS NOT NULL, honours FROM api.player_honours WHERE player_id = api.internal_id('player', %s)",
                    (handle,),
                ).fetchone()
                self.assertIsNotNone(hrow, f"Astra R5 P1-10: api.player_honours MUST return published row via handle {handle}")
                self.assertEqual((hrow[0], hrow[1], hrow[2], hrow[3]), ("Q60001", "https://en.wikipedia.org/wiki/Lukas_Provod", 95, True))

        # --- Sub-case C: Astra R5 P1-6 (frozen canon+siblings collision review), P1-7 (frozen Team of Round follows Pass 1 split), & P1-8 (player_returns per-player scope) ---
        self._reset_data()
        seed = self._seed_pitchapi_world()
        pq_lu = self._empty_lu()
        with self.db.transaction():
            t_h = self._mk_team("R5 Frz Home", "EGY", "ot_r5_fz_h")
            t_o = self._mk_team("R5 Frz Opp", "EGY", "ot_r5_fz_o")
            self.db.execute("INSERT INTO core.seasons(id, label) VALUES (2023, '2023/2024') ON CONFLICT DO NOTHING")
            ed_23 = self.db.execute(
                "INSERT INTO core.competition_seasons(competition_id, season_id, native_label) SELECT competition_id, 2023, '2023/2024' FROM core.competition_seasons WHERE id=%s ON CONFLICT (competition_id, season_id) DO UPDATE SET native_label=excluded.native_label RETURNING id",
                (seed["ed_epl"],),
            ).fetchone()[0]
            m_23 = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2023, '2023-10-10', 'finished', %s, %s, 1, 0, 'opta') RETURNING id", (ed_23, t_h, t_o)).fetchone()[0]
            m_25_ret = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-11-25', 'finished', %s, %s, 1, 0, 'opta') RETURNING id", (seed["ed_epl"], t_h, t_o)).fetchone()[0]

            # P1-6: canon already at slot/rank 3 alongside merged sib1 (1) & sib2 (2)
            p_froot = self._mk_player("Frozen Canon Root", None, None, pitch_key="p_r5froot")
            p_fsib1 = self._mk_player("Frozen Sib A", None, None)
            p_fsib2 = self._mk_player("Frozen Sib B", None, None)
            self.db.execute("UPDATE core.players SET merged_into=%s WHERE id = ANY(%s)", (p_froot, [p_fsib1, p_fsib2]))
            rk6 = "w:2025-10-14"
            self.db.execute("INSERT INTO agg.league_rounds(competition_season_id, round_key, season_id, label, window_start, window_end, matches, played, excused, last_match_at, status, closed_at) VALUES (%s,%s,2025,'W1','2025-10-10','2025-10-14',1,1,0,'2025-10-14','closed',now())", (seed["ed_epl"], rk6))
            for sl_no, pid_f, z_f in ((1, p_fsib1, 1.9), (2, p_fsib2, 1.8), (3, p_froot, 1.8)):
                self.db.execute("INSERT INTO agg.round_teams(competition_season_id, round_key, slot, line, slot_role, formation, player_id, team_id, match_id, season_id, role, minutes, z) VALUES (%s,%s,%s,1,'goalkeeper','4-4-2',%s,%s,%s,2025,'goalkeeper',90,%s)", (seed["ed_epl"], rk6, sl_no, pid_f, t_h, m_25_ret, z_f))
                self.db.execute("INSERT INTO agg.round_season_race(competition_season_id, round_key, rank, player_id, team_id, z, matches, minutes) VALUES (%s,%s,%s,%s,%s,%s,1,90)", (seed["ed_epl"], rk6, sl_no, pid_f, t_h, z_f))

            # P1-8: p_ret_23 repaired ONLY in 2023; p_ret_25 repaired in 2025 -> p_ret_23's 2025 return MUST survive!
            p_ret_23 = self._mk_player("Affected Only 2023", None, None)
            p_ret_25 = self._mk_player("Affected In 2025", None, None)
            self.db.execute("INSERT INTO agg.player_returns(player_id, team_id, absent_from, returned_on, days, matches_missed, matches_back, bucket, usual_minutes, minutes_back) VALUES (%s,%s,'2025-10-25','2025-11-25',31,6,2,'30_59',90,75)", (p_ret_23, t_h))
            with self.db.cursor() as cur:
                ownership._record_agg_pending_tx(cur, "r5-ret-23", pids=[p_ret_23], mids=[m_23], seasons=[2023], pid_seasons=[(p_ret_23, 2023)])
                ownership._record_agg_pending_tx(cur, "r5-ret-25", pids=[p_ret_25], mids=[m_25_ret], seasons=[2025], pid_seasons=[(p_ret_25, 2025)])

            # P1-7: Pass 1 hijack split moving m_split from p_sc -> new hijacker; closed agg.round_teams must follow!
            p_sc = self._mk_player("Salah Mohsen", date(1992, 6, 15), "EGY", pitch_key="p_r5sc", opta_key="op_r5_moh", tm_key="950701", tm_name="Mohamed Salah", tm_dob=date(1992, 6, 15), pa_names=("Mohamed Salah",))
            p_sd = self._mk_player("Mohamed Salah", date(1992, 6, 15), "EGY", opta_key="op_r5_sal")
            for k in range(3):
                m = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, %s, 'finished', %s, %s, 2, 0, 'pitchapi') RETURNING id", (seed["ed_epl"], date(2025, 10, 1 + k), t_h, t_o)).fetchone()[0]
                self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta',%s,%s,true),('match','pitchapi',%s,%s,true)", (f"om_r5_sp_{k}", m, f"m_r5sp_{k}", m))
                self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m, t_h, m, t_o))
                for pid in (p_sc, p_sd):
                    self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,11)", (m, t_h, pid))
                    self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_h, pid))
                _emit_lineup_match(pq_lu, f"om_r5_sp_{k}", "ot_r5_fz_h", "ot_r5_fz_o", [("op_r5_sal", "Mohamed Salah", 11, True, 90)])
            m_split = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-20', 'finished', %s, %s, 1, 0, 'opta') RETURNING id", (seed["ed_epl"], t_h, t_o)).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta','om_r5_split',%s,true)", (m_split,))
            self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m_split, t_h, m_split, t_o))
            self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,9)", (m_split, t_h, p_sc))
            self.db.execute("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,80)", (m_split, t_h, p_sc))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,80)", (m_split, t_h, p_sc))
            _emit_lineup_match(pq_lu, "om_r5_split", "ot_r5_fz_h", "ot_r5_fz_o", [("op_r5_moh", "Salah Mohsen", 9, True, 80)])
            self.db.execute("INSERT INTO agg.league_rounds(competition_season_id, round_key, season_id, label, window_start, window_end, matches, played, excused, last_match_at, status, closed_at) VALUES (%s,'r5split',2025,'R5','2025-10-18','2025-10-21',1,1,0,'2025-10-20','closed',now())", (seed["ed_epl"],))
            self.db.execute("INSERT INTO agg.round_teams(competition_season_id, round_key, slot, line, slot_role, formation, player_id, team_id, match_id, season_id, role, minutes, z) VALUES (%s,'r5split',1,1,'goalkeeper','4-4-2',%s,%s,%s,2025,'goalkeeper',80,2.5)", (seed["ed_epl"], p_sc, t_h, m_split))

        with tempfile.TemporaryDirectory() as td, psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            p_pl = _write_parquet(
                Path(td), "bio.parquet",
                {"player_id": ["op_r5_sal", "op_r5_moh"], "player_name": ["Mohamed Salah", "Salah Mohsen"], "first_name": ["Mohamed", "Salah"], "last_name": ["Salah", "Mohsen"], "dob": ["1992-06-15", "1998-09-01"], "nationality": ["Egypt", "Egypt"]},
            )
            p_lu = _write_parquet(Path(td), "lu.parquet", pq_lu)
            self.db.execute("SET ROLE vega_collect")
            try:
                res_fz = ownership.repair_player_ownership(self.db, calc_conn=calc_conn, opta_players_path=p_pl, opta_lineups_path=p_lu, scratch_dir=Path(td))
            finally:
                self.db.execute("RESET ROLE")
            self.assertEqual(res_fz["status"], "ok", res_fz)
            # P1-6: canon kept (1 row) AND FROZEN_ROUND_SIBLING_COLLISION recorded!
            self.assertEqual(self.db.execute("SELECT slot, player_id FROM agg.round_teams WHERE round_key=%s", (rk6,)).fetchall(), [(3, p_froot)])
            self.assertTrue(
                self.db.execute("SELECT EXISTS (SELECT 1 FROM ops.identity_review WHERE reason='FROZEN_ROUND_SIBLING_COLLISION')").fetchone()[0],
                "Astra R5 P1-6: Removed frozen sibling entries MUST be recorded in ops.identity_review even when canon already occupies round",
            )
            # P1-7: frozen round_teams slot follows Pass 1 split onto new hijacker!
            new_h_pid = self.db.execute("SELECT entity_id FROM core.provider_ids WHERE entity_type='player' AND provider='opta' AND provider_key='op_r5_moh' AND is_current").fetchone()[0]
            self.assertNotEqual(new_h_pid, p_sc)
            self.assertEqual(
                self.db.execute("SELECT player_id FROM agg.round_teams WHERE match_id=%s AND round_key='r5split'", (m_split,)).fetchone()[0],
                new_h_pid,
                "Astra R5 P1-7: Frozen same-match round_teams selection MUST follow Pass 1 split appearance owner",
            )
            # P1-8: p_ret_23's unrelated 2025 return survives!
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM agg.player_returns WHERE player_id=%s", (p_ret_23,)).fetchone()[0],
                1,
                "Astra R5 P1-8: 2025 return for player repaired only in 2023 MUST survive unrelated 2025 journal",
            )

    # ------------------------------------------------------------------
    # 18. Astra R5 P1-3 (197 sole PitchAPI key moved onto native root),
    #     P1-9 (retired replay keyed+unkeyed dedup & deterministic unkeyed shot ordering),
    #     & CLI status filter for _fixture_agg_pending
    # ------------------------------------------------------------------
    def test_r5_p1_3_9_and_cli_migration197_sole_key_retired_replay_mixed_and_status(self):
        from vega.panna import __main__ as panna_main, ingest, reconcile

        self._reset_data()
        seed = self._seed_pitchapi_world()
        with self.db.transaction():
            t_h = self._mk_team("R5 Mix Home", "ENG", "ot_r5_mx_h")
            t_o = self._mk_team("R5 Mix Opp", "ENG", "ot_r5_mx_o")
            self._mk_player("R5 Scorer", None, None, opta_key="op_r5_mx_p")
            m_mx = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-01', 'finished', %s, %s, 1, 0, 'opta') RETURNING id",
                (seed["ed_epl"], t_h, t_o),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta','om_r5_h1',%s,false),('match','opta','om_r5_h2',%s,false)", (m_mx, m_mx))

            # P1-3: always-PitchAPI player with NO entity_names merged via _rebind_provider_ids into a NATIVE (keyless) root
            # so its sole PitchAPI key moves onto root with is_current=true -> 197 MUST NOT backfill p_v{always}!
            p_alw_sole = self._mk_player("Always Sole Key", None, None, pitch_key="p_r5sole1")
            p_nat_root = self._mk_player("Native Target Root", None, None)
            with self.db.cursor() as cur_rb:
                reconcile._rebind_provider_ids(cur_rb, "player", p_alw_sole, p_nat_root)
            self.db.execute("UPDATE core.players SET merged_into=%s WHERE id=%s", (p_nat_root, p_alw_sole))
            sql_197 = (ROOT / "sql" / "197_phase2_player_ownership_and_redirects.sql").read_text()
            m_ins = re.search(r"INSERT INTO core\.player_native_aliases\(player_id\).*?ON CONFLICT DO NOTHING;", sql_197, re.S)
            self.assertIsNotNone(m_ins)
            self.db.execute(m_ins.group(0))

            # CLI status filter: seed both _ownership_agg_pending and _fixture_agg_pending rows
            self.db.execute(
                """INSERT INTO ops.panna_sync_state(release_tag, asset_name, status)
                   VALUES ('_ownership_agg_pending', 'r5-own', 'pending'),
                          ('_fixture_agg_pending', 'r5-fix', 'pending'),
                          ('opta-2025', 'events.parquet', 'ok')
                   ON CONFLICT DO NOTHING"""
            )

        self.assertIsNone(
            self.db.execute("SELECT api.internal_id('player', %s)", (f"p_v{p_alw_sole:07d}",)).fetchone()[0],
            "Astra R5 P1-3: Unissued p_v* MUST stay closed when loser's sole PitchAPI key moved onto native root as is_current=true",
        )

        # CLI --mode status MUST hide BOTH internal pending journal tags!
        buf_st = io.StringIO()
        with redirect_stdout(buf_st):
            rc_st = panna_main.main(["--database-url", DSN, "--mode", "status"])
        self.assertEqual(rc_st, 0)
        st_json = json.loads(buf_st.getvalue())
        rels = {r["release"] for r in st_json["sync_state"]}
        self.assertIn("opta-2025", rels)
        self.assertNotIn("_ownership_agg_pending", rels)
        self.assertNotIn("_fixture_agg_pending", rels, "CLI --mode status MUST filter _fixture_agg_pending")

        # P1-9: Mixed keyed+unkeyed single observation persists ONCE, and unkeyed shots differing in xG keep stable shot_no in both orders!
        with tempfile.TemporaryDirectory() as td:
            r_base = {"match_id": "om_r5_h1", "team_id": "ot_r5_mx_h", "player_id": "op_r5_mx_p", "event_id": "ev_mix_1", "event_type": "goal", "type_id": 16, "minute": 21, "second": 5, "x": 91.0, "y": 50.0, "xg": 0.21, "is_goal": True, "is_own_goal": False, "is_penalty": False, "is_blocked": False}
            s_mixed = dict(r_base, match_id="om_r5_h2", event_id=None)
            for tbl, loader in (("match_events", ingest.load_events), ("shots", ingest.load_shot_events)):
                counts = []
                for idx, ordered in enumerate(([r_base, s_mixed], [s_mixed, r_base])):
                    self.db.execute(f"DELETE FROM core.{tbl} WHERE match_id=%s", (m_mx,))
                    f_m = Path(td) / f"mix_{tbl}_{idx}.parquet"
                    pq.write_table(pa.Table.from_pylist(ordered), f_m)
                    self.db.execute("SET ROLE vega_collect")
                    try:
                        loader(self.db, f_m, allow_retired_replay=True)
                    finally:
                        self.db.execute("RESET ROLE")
                    counts.append(self.db.execute(f"SELECT count(*) FROM core.{tbl} WHERE match_id=%s", (m_mx,)).fetchone()[0])
                self.assertEqual(counts, [1, 1], f"Astra R5 P1-9: keyed+unkeyed identical retired {tbl} MUST persist once: {counts}")

            # Unkeyed shots differing ONLY in xg (0.21 vs 0.71) -> stable shot_no independent of Parquet row order!
            u1 = dict(r_base, event_id=None, xg=0.21)
            u2 = dict(s_mixed, event_id=None, xg=0.71)
            shot_orders = []
            for idx, ordered in enumerate(([u1, u2], [u2, u1])):
                self.db.execute("DELETE FROM core.shots WHERE match_id=%s", (m_mx,))
                f_u = Path(td) / f"unkeyed_{idx}.parquet"
                pq.write_table(pa.Table.from_pylist(ordered), f_u)
                self.db.execute("SET ROLE vega_collect")
                try:
                    ingest.load_shot_events(self.db, f_u, allow_retired_replay=True)
                finally:
                    self.db.execute("RESET ROLE")
                shot_orders.append(self.db.execute("SELECT shot_no, round(xg::numeric, 2)::float8 FROM core.shots WHERE match_id=%s ORDER BY shot_no", (m_mx,)).fetchall())
            self.assertEqual(shot_orders[0], shot_orders[1], f"Astra R5 P1-9: unkeyed shot numbering MUST be order-independent: {shot_orders}")
            self.assertEqual(shot_orders[0], [(1, 0.21), (2, 0.71)])

    # ------------------------------------------------------------------
    # 19. Round 6 (test-first): Claude R6 P1-A (CLI unmerge --scratch/locked),
    #     Claude R6 P1-B (Pass 4 keep_key==kpo Opta ownership),
    #     Astra players.py #1 (Pass 2 DOB contradiction on purge + shirt fix),
    #     & Astra players.py #3 (Pass 3/4 conflicting first_z preflight deferral)
    # ------------------------------------------------------------------
    def test_r6_p1_cli_unmerge_pass4_opta_owner_pass2_dob_and_first_z_deferral(self):
        from vega import power
        from vega.panna import __main__ as panna_main
        from vega.panna import ownership

        # --- Sub-case A: Claude R6 P1-A + Astra fixtures.py + Claude P2 (__main__.py unmerge) ---
        self._reset_data()
        with self.db.transaction():
            p_dup = self._mk_player("Victor Bianchi", date(1997, 8, 8), None)
            p_canon = self._mk_player("Peter Schmidt", date(1991, 4, 4), None)
            self.db.execute("UPDATE core.players SET merged_into=%s, updated_at=now() WHERE id=%s", (p_canon, p_dup))
            self.db.execute(
                """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current)
                   VALUES ('player','opta','r6-canon-opta',%s,true),
                          ('player','opta','r6-loser-opta',%s,false)""",
                (p_canon, p_canon),
            )

        with tempfile.TemporaryDirectory() as td:
            pq.write_table(
                pa.Table.from_pylist([
                    {"player_id": "r6-loser-opta", "player_name": "Victor Bianchi", "dob": "1997-08-08"},
                    {"player_id": "r6-canon-opta", "player_name": "Peter Schmidt", "dob": "1991-04-04"},
                ]),
                Path(td) / "opta_players.parquet",
            )
            # Locked CLI exit code check (Claude R6 P2): holding sync advisory lock MUST exit non-zero!
            with psycopg.connect(DSN, autocommit=True) as locker:
                self.assertTrue(
                    locker.execute("SELECT pg_try_advisory_lock(hashtextextended('vega_v2_panna_sync', 0))").fetchone()[0]
                )
                try:
                    buf_lk = io.StringIO()
                    with redirect_stdout(buf_lk):
                        rc_lk = panna_main.main([
                            "--mode", "unmerge-false-positives", "--since", "1970-01-01",
                            "--database-url", DSN, "--scratch", td,
                        ])
                    self.assertNotEqual(rc_lk, 0, f"Claude R6 P2: locked unmerge MUST exit non-zero: {buf_lk.getvalue()}")
                    self.assertEqual(json.loads(buf_lk.getvalue()).get("status"), "locked")
                finally:
                    locker.execute("SELECT pg_advisory_unlock(hashtextextended('vega_v2_panna_sync', 0))")

            # Normal CLI run with --scratch containing opta_players.parquet MUST detach r6-loser-opta!
            buf_unm = io.StringIO()
            with redirect_stdout(buf_unm):
                rc_unm = panna_main.main([
                    "--mode", "unmerge-false-positives", "--since", "1970-01-01",
                    "--database-url", DSN, "--scratch", td,
                ])
            self.assertEqual(rc_unm, 0, buf_unm.getvalue())
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM core.provider_ids WHERE provider_key='r6-loser-opta' AND entity_id=%s", (p_canon,)).fetchone()[0],
                0,
                "Claude R6 P1-A: CLI unmerge-false-positives MUST pass scratch opta_players.parquet and detach wrong loser Opta key",
            )
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM core.provider_ids WHERE provider_key='r6-canon-opta' AND entity_id=%s", (p_canon,)).fetchone()[0],
                1,
            )

        # --- Sub-case B: Claude R6 P1-B (Pass 4 keep_key == kpo MUST preserve Opta owner on Opta-owned matches & PitchAPI on PitchAPI-owned!) ---
        self._reset_data()
        seed = self._seed_pitchapi_world()
        pq_lu = self._empty_lu()
        with self.db.transaction():
            t_h = self._mk_team("R6 P4 Home", "CZE", "ot_r6_p4_h")
            t_o = self._mk_team("R6 P4 Opp", "CZE", "ot_r6_p4_o")
            p_o = self._mk_player("Lukas Provod", date(1996, 10, 23), "CZE", opta_key="op_r6_p4_o")
            p_po = self._mk_player(
                "Lukas Provod", date(1996, 10, 23), "CZE",
                pitch_key="p_r6p4po", opta_key="op_r6_p4_po",
                tm_key="960101", tm_name="Lukas Provod", tm_dob=date(1996, 10, 23),
                pa_names=("Lukas Provod",),
            )
            opta_owned_mids = []
            for k in range(3):
                m = self.db.execute(
                    "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, %s, 'finished', %s, %s, 2, 1, 'opta') RETURNING id",
                    (seed["ed_epl"], date(2025, 9, 1 + k), t_h, t_o),
                ).fetchone()[0]
                opta_owned_mids.append(m)
                self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta',%s,%s,true),('match','pitchapi',%s,%s,true)", (f"om_r6_p4_o_{k}", m, f"m_r6p4o_{k}", m))
                self.db.execute("INSERT INTO ops.family_provenance(match_id, family, provider) VALUES (%s,'lineups','opta'),(%s,'player_stats','opta')", (m, m))
                self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m, t_h, m, t_o))
                # O_only has authoritative Opta lineup_order=5, accurate_passes=77; PO has stale PitchAPI lineup_order=11, accurate_passes=12
                self.db.execute(
                    "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number, lineup_order) VALUES (2025,%s,%s,%s,true,17,5),(2025,%s,%s,%s,true,17,11)",
                    (m, t_h, p_o, m, t_h, p_po),
                )
                self.db.execute(
                    "INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played, accurate_passes) VALUES (2025,%s,%s,%s,90,77),(2025,%s,%s,%s,90,12)",
                    (m, t_h, p_o, m, t_h, p_po),
                )
                self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_h, p_o))
                _emit_lineup_match(pq_lu, f"om_r6_p4_o_{k}", "ot_r6_p4_h", "ot_r6_p4_o", [("op_r6_p4_o", "Lukas Provod", 17, True, 90)])

            # 4 separate matches for op_r6_p4_po so len(okey_apps[kpo])=4 > len(okey_apps[ko])=3 -> keep_key == kpo!
            for k in range(4):
                m_kpo = self.db.execute(
                    "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, %s, 'finished', %s, %s, 1, 0, 'opta') RETURNING id",
                    (seed["ed_epl"], date(2025, 10, 1 + k), t_h, t_o),
                ).fetchone()[0]
                self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta',%s,%s,true)", (f"om_r6_p4_po_{k}", m_kpo))
                _emit_lineup_match(pq_lu, f"om_r6_p4_po_{k}", "ot_r6_p4_h", "ot_r6_p4_o", [("op_r6_p4_po", "Lukas Provod", 17, True, 90)])

            # 1 PitchAPI-owned match where PO's PitchAPI stats (44) MUST beat O_only's (9)!
            m_pa = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-20', 'finished', %s, %s, 1, 0, 'pitchapi') RETURNING id",
                (seed["ed_epl"], t_h, t_o),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi','m_r6p4pa',%s,true)", (m_pa,))
            self.db.execute("INSERT INTO ops.family_provenance(match_id, family, provider) VALUES (%s,'lineups','pitchapi'),(%s,'player_stats','pitchapi')", (m_pa, m_pa))
            self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true)", (m_pa, t_h))
            self.db.execute(
                "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number, lineup_order) VALUES (2025,%s,%s,%s,true,17,9),(2025,%s,%s,%s,true,17,4)",
                (m_pa, t_h, p_o, m_pa, t_h, p_po),
            )
            self.db.execute(
                "INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played, accurate_passes) VALUES (2025,%s,%s,%s,90,9),(2025,%s,%s,%s,90,44)",
                (m_pa, t_h, p_o, m_pa, t_h, p_po),
            )

        with tempfile.TemporaryDirectory() as td, psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            p_pl = _write_parquet(
                Path(td), "bio.parquet",
                {
                    "player_id": ["op_r6_p4_o", "op_r6_p4_po"],
                    "player_name": ["Lukas Provod", "Lukas Provod"],
                    "first_name": ["Lukas", "Lukas"],
                    "last_name": ["Provod", "Provod"],
                    "dob": ["1996-10-23", "1996-10-23"],
                    "nationality": ["Czech Republic", "Czech Republic"],
                },
            )
            p_lu = _write_parquet(Path(td), "lu.parquet", pq_lu)
            self.db.execute("SET ROLE vega_collect")
            try:
                res_p4 = ownership.repair_player_ownership(self.db, calc_conn=calc_conn, opta_players_path=p_pl, opta_lineups_path=p_lu, scratch_dir=Path(td))
            finally:
                self.db.execute("RESET ROLE")
            self.assertEqual(res_p4["dual_opta_aliases_merged"], 1, res_p4)
            self.assertEqual(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_o,)).fetchone()[0], p_po)
            # Opta-owned match MUST take O_only's authoritative Opta lineup_order=5 & accurate_passes=77 even when keep_key == kpo!
            self.assertEqual(
                self.db.execute(
                    "SELECT lp.lineup_order, pms.accurate_passes FROM core.lineup_players lp JOIN core.player_match_stats pms USING(season_id, match_id, player_id) WHERE lp.match_id=%s AND lp.player_id=%s",
                    (opta_owned_mids[0], p_po),
                ).fetchone(),
                (5, 77),
                "Claude R6 P1-B: Pass 4 keep_key==kpo MUST preserve Opta-owned facts from O_only on Opta-owned matches",
            )
            # PitchAPI-owned match MUST preserve PO's PitchAPI lineup_order=4 & accurate_passes=44!
            self.assertEqual(
                self.db.execute(
                    "SELECT lp.lineup_order, pms.accurate_passes FROM core.lineup_players lp JOIN core.player_match_stats pms USING(season_id, match_id, player_id) WHERE lp.match_id=%s AND lp.player_id=%s",
                    (m_pa, p_po),
                ).fetchone(),
                (4, 44),
            )

        # --- Sub-case C: Astra players.py #1 (Pass 2 core-vs-Opta DOB contradiction defers BOTH purge AND shirt fix!) ---
        self._reset_data()
        seed = self._seed_pitchapi_world()
        pq_lu = self._empty_lu()
        with self.db.transaction():
            t_h = self._mk_team("R6 P2 Home", "FIN", "ot_r6_p2_h")
            t_o = self._mk_team("R6 P2 Opp", "FIN", "ot_r6_p2_o")
            p_aapo = self._mk_player(
                "Aapo Mäenpää", date(1998, 1, 14), "FIN",
                pitch_key="p_r6aapo", opta_key="op_r6_aapo",
                tm_key="960201", tm_name="Aapo Mäenpää", tm_dob=date(1998, 1, 14),
                pa_names=("Aapo Mäenpää",),
            )
            p_niilo = self._mk_player("Niilo Mäenpää", date(1998, 1, 14), "FIN", opta_key="op_r6_niilo")
            m_purge = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-09-10', 'finished', %s, %s, 1, 0, 'opta') RETURNING id",
                (seed["ed_epl"], t_h, t_o),
            ).fetchone()[0]
            m_shirt = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-09-17', 'finished', %s, %s, 1, 0, 'opta') RETURNING id",
                (seed["ed_epl"], t_h, t_o),
            ).fetchone()[0]
            for om, mid in (("om_r6_p2_pu", m_purge), ("om_r6_p2_sh", m_shirt)):
                self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta',%s,%s,true)", (om, mid))
                self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (mid, t_h, mid, t_o))
                for pid in (p_aapo, p_niilo):
                    self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,8)", (mid, t_h, pid))
                    self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (mid, t_h, pid))
            _emit_lineup_match(pq_lu, "om_r6_p2_pu", "ot_r6_p2_h", "ot_r6_p2_o", [("op_r6_niilo", "Niilo Mäenpää", 8, True, 90)])
            _emit_lineup_match(pq_lu, "om_r6_p2_sh", "ot_r6_p2_h", "ot_r6_p2_o", [("op_r6_niilo", "Niilo Mäenpää", 8, True, 90), ("op_r6_aapo", "Aapo Mäenpää", 22, True, 90)])

        with tempfile.TemporaryDirectory() as td, psycopg.connect(DSN, autocommit=True) as w_conn, psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            p_pl = _write_parquet(
                Path(td), "bio.parquet",
                {
                    "player_id": ["op_r6_aapo", "op_r6_niilo"],
                    "player_name": ["Aapo Mäenpää", "Niilo Mäenpää"],
                    "first_name": ["Aapo", "Niilo"],
                    "last_name": ["Mäenpää", "Mäenpää"],
                    "dob": ["1998-01-14", "1998-01-14"],
                    "nationality": ["Finland", "Finland"],
                },
            )
            p_lu = _write_parquet(Path(td), "lu.parquet", pq_lu)
            fired_p2_dob = []

            def _pre_p2_dob(stmt, args):
                if fired_p2_dob or "FROM core.matches WHERE id = ANY" not in stmt or "ORDER BY id FOR NO KEY UPDATE" not in stmt or not args or m_purge not in args[0][0]:
                    return
                fired_p2_dob.append(True)
                with w_conn.transaction():
                    w_conn.execute("SELECT id FROM core.players WHERE id=%s FOR NO KEY UPDATE", (p_aapo,))
                    w_conn.execute("UPDATE core.provider_players SET birth_date=NULL WHERE provider='transfermarkt' AND provider_key='960201'")
                    w_conn.execute("UPDATE core.players SET birth_date='1979-01-01' WHERE id=%s", (p_aapo,))

            self.db.execute("SET ROLE vega_collect")
            try:
                ownership.repair_player_ownership(
                    self._hook_conn(self.db, pre=_pre_p2_dob), calc_conn=calc_conn,
                    opta_players_path=p_pl, opta_lineups_path=p_lu, scratch_dir=Path(td),
                )
            finally:
                self.db.execute("RESET ROLE")
            self.assertTrue(fired_p2_dob)
            self.assertEqual(
                self.db.execute("SELECT minutes_played FROM core.opta_lineup_details WHERE player_id=%s AND match_id=%s", (p_aapo, m_purge)).fetchall(),
                [(90,)],
                "Astra R6 players.py #1: core-vs-Opta DOB contradiction MUST preserve Pass 2 candidate appearance",
            )
            self.assertEqual(
                self.db.execute("SELECT shirt_number FROM core.lineup_players WHERE player_id=%s AND match_id=%s", (p_aapo, m_shirt)).fetchone()[0],
                8,
                "Astra R6 players.py #1: core-vs-Opta DOB contradiction MUST defer Pass 2 shirt correction",
            )

        # --- Sub-case D: Astra players.py #3 (Pass 3 conflicting first_z defers merge so BOTH rows survive award rebuild!) ---
        self._reset_data()
        seed = self._seed_pitchapi_world()
        pq_lu = self._empty_lu()
        with self.db.transaction():
            t_h = self._mk_team("R6 Grade Home", "CZE", "ot_r6_gr_h")
            t_o = self._mk_team("R6 Grade Opp", "CZE", "ot_r6_gr_o")
            p_only = self._mk_player("Daniel Souček", date(1998, 7, 18), "CZE", pitch_key="p_r6grp", pa_names=("Daniel Souček",))
            p_po = self._mk_player(
                "D. Souček", date(1998, 7, 18), "CZE",
                pitch_key="p_r6grpo", opta_key="op_r6_gr_sou",
                tm_key="960301", tm_name="Daniel Souček", tm_dob=date(1998, 7, 18),
                pa_names=("Daniel Souček",),
            )
            gr_mids = []
            for k in range(3):
                m = self.db.execute(
                    "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, %s, 'finished', %s, %s, 1, 0, 'pitchapi') RETURNING id",
                    (seed["ed_epl"], date(2025, 10, 1 + k), t_h, t_o),
                ).fetchone()[0]
                gr_mids.append(m)
                self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta',%s,%s,true),('match','pitchapi',%s,%s,true)", (f"om_r6_gr_{k}", m, f"m_r6gr_{k}", m))
                self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m, t_h, m, t_o))
                for pid in (p_only, p_po):
                    self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,14)", (m, t_h, pid))
                    self.db.execute("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_h, pid))
                self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_h, p_po))
                _emit_lineup_match(pq_lu, f"om_r6_gr_{k}", "ot_r6_gr_h", "ot_r6_gr_o", [("op_r6_gr_sou", "D. Souček", 14, True, 90)])

            run_id = self.db.execute(
                "INSERT INTO agg.power_runs(kind, season_id, method_version, elo_initial, elo_k, elo_home_advantage, regularisation_minutes, eligibility_minutes, total_weight, rate_weight, min_reference_matches, status) VALUES ('players', 2025, 'r6_grade', 1500, 20, 60, 450, 900, 0.5, 0.5, 10, 'published') RETURNING id"
            ).fetchone()[0]
            for pid_g, val_g, ts_g in ((p_only, 0.80, "2025-11-01"), (p_po, 2.50, "2025-11-15")):
                self.db.execute(
                    "INSERT INTO agg.player_match_grades(season_id, match_id, player_id, award_season, team_id, role, minutes, z, first_z, run_id, graded_at, changed_at) VALUES (2025,%s,%s,2025,%s,'centre_back',90,%s,%s,%s,%s,%s)",
                    (gr_mids[2], pid_g, t_h, val_g, val_g, run_id, ts_g, ts_g),
                )

        with tempfile.TemporaryDirectory() as td, psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            p_pl = _write_parquet(
                Path(td), "bio.parquet",
                {"player_id": ["op_r6_gr_sou"], "player_name": ["D. Souček"], "first_name": ["Daniel"], "last_name": ["Souček"], "dob": ["1998-07-18"], "nationality": ["Czech Republic"]},
            )
            p_lu = _write_parquet(Path(td), "lu.parquet", pq_lu)
            self.db.execute("SET ROLE vega_collect")
            try:
                res_gr = ownership.repair_player_ownership(self.db, calc_conn=calc_conn, opta_players_path=p_pl, opta_lineups_path=p_lu, scratch_dir=Path(td))
            finally:
                self.db.execute("RESET ROLE")
            # PN-69: Confirmed same-player Pass 3 merge no longer defers on differing first_z;
            # survivor keeps its published immutable first_z and loser's duplicate grade row is removed cleanly.
            self.assertEqual(res_gr["dual_pitchapi_merged"], 1, f"PN-69: Pass 3 MUST merge confirmed same-player pair: {res_gr}")
            surv_pid = p_po if self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_only,)).fetchone()[0] == p_po else p_only
            loser_pid = p_only if surv_pid == p_po else p_po
            exp_surv_fz = 2.50 if surv_pid == p_po else 0.80
            self.assertEqual(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (loser_pid,)).fetchone()[0], surv_pid)
            self.assertIsNone(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (surv_pid,)).fetchone()[0])
            self.assertFalse(
                self.db.execute("SELECT EXISTS (SELECT 1 FROM ops.identity_review WHERE reason='CONFLICTING_FIRST_Z_GRADE')").fetchone()[0],
                "PN-69: Confirmed same-player Pass 3 merge MUST NOT record CONFLICTING_FIRST_Z_GRADE review",
            )
            # Real award rebuild over active core.player_match_stats preserves survivor's immutable first_z!
            active_grades = [
                (2025, gr_mids[2], int(pid), t_h, "centre_back", 90, 1.99)
                for (pid,) in self.db.execute(
                    """SELECT pms.player_id
                       FROM core.player_match_stats pms
                       JOIN core.players p ON p.id = pms.player_id AND p.merged_into IS NULL
                       WHERE pms.season_id = 2025 AND pms.match_id = %s
                       ORDER BY pms.player_id""",
                    (gr_mids[2],),
                ).fetchall()
            ]
            self.assertEqual(len(active_grades), 1, f"Only survivor MUST remain active for award rebuild: {active_grades}")
            with calc_conn.transaction():
                power.write_match_grades(calc_conn, 2025, active_grades, None, run_id)
            self.assertEqual(
                self.db.execute(
                    "SELECT player_id, round(first_z::numeric, 2)::float8 FROM agg.player_match_grades WHERE match_id=%s ORDER BY player_id",
                    (gr_mids[2],),
                ).fetchall(),
                [(surv_pid, exp_surv_fz)],
                "PN-69: Survivor's immutable first_z MUST survive award rebuild after same-player merge",
            )

    # ------------------------------------------------------------------
    # 20. Round 6 (test-first): Astra players.py #2 (late frozen round review +
    #     agg.player_power_matches match scoping), Astra edges.py #2 & #3
    #     (Pass 1 third-club raw row + adoption collision xG coalescing),
    #     & Astra edges.py #4 (ingest.py retired replay richer unkeyed shot)
    # ------------------------------------------------------------------
    def test_r6_p1_pass6_late_frozen_power_matches_pass1_third_club_adoption_xg_and_richer_unkeyed_shot(self):
        from vega.panna import ingest, ownership

        # --- Sub-case A: Astra players.py #2 (late frozen round review + agg.player_power_matches match scoping) ---
        self._reset_data()
        seed = self._seed_pitchapi_world()
        pq_lu = self._empty_lu()
        with self.db.transaction():
            t_h = self._mk_team("R6 P6 Home", "FIN", "ot_r6_p6_h")
            t_o = self._mk_team("R6 P6 Opp", "FIN", "ot_r6_p6_o")
            p_canon = self._mk_player("R6 Frozen Canon", date(1998, 7, 18), "CZE", pitch_key="p_r6fzc", opta_key="op_r6_fzc", tm_key="960401", tm_name="R6 Frozen Canon", tm_dob=date(1998, 7, 18), pa_names=("R6 Frozen Canon",))
            p_dup = self._mk_player("R6 Frozen Canon", date(1998, 7, 18), "CZE", pitch_key="p_r6fzd", pa_names=("R6 Frozen Canon",))
            p_live = self._mk_player("Aapo Mäenpää", date(1998, 1, 14), "FIN", pitch_key="p_r6live", opta_key="op_r6_live", pa_names=("Aapo Mäenpää",))
            p_wit = self._mk_player("Niilo Mäenpää", date(1998, 1, 14), "FIN", opta_key="op_r6_wit")

            m_merge_list = []
            for k in range(3):
                m = self.db.execute(
                    "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, %s, 'finished', %s, %s, 1, 0, 'pitchapi') RETURNING id",
                    (seed["ed_epl"], date(2025, 9, 1 + k), t_h, t_o),
                ).fetchone()[0]
                m_merge_list.append(m)
                self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta',%s,%s,true),('match','pitchapi',%s,%s,true)", (f"om_r6_fzm_{k}", m, f"m_r6fzm_{k}", m))
                self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m, t_h, m, t_o))
                for pid in (p_canon, p_dup):
                    self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,4)", (m, t_h, pid))
                    self.db.execute("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_h, pid))
                self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_h, p_canon))
                _emit_lineup_match(pq_lu, f"om_r6_fzm_{k}", "ot_r6_p6_h", "ot_r6_p6_o", [("op_r6_fzc", "R6 Frozen Canon", 4, True, 90)])

            m_bad = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-01', 'finished', %s, %s, 1, 0, 'opta') RETURNING id",
                (seed["ed_epl"], t_h, t_o),
            ).fetchone()[0]
            m_other = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-21', 'finished', %s, %s, 2, 0, 'opta') RETURNING id",
                (seed["ed_epl"], t_h, t_o),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta','om_r6_p6_bad',%s,true)", (m_bad,))
            self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m_bad, t_h, m_bad, t_o))
            for pid in (p_live, p_wit):
                self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,8)", (m_bad, t_h, pid))
                self.db.execute("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m_bad, t_h, pid))
                self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m_bad, t_h, pid))
            self.db.execute("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,80)", (m_other, t_h, p_live))
            _emit_lineup_match(pq_lu, "om_r6_p6_bad", "ot_r6_p6_h", "ot_r6_p6_o", [("op_r6_wit", "Niilo Mäenpää", 8, True, 90)])

            run_p6 = self.db.execute(
                "INSERT INTO agg.power_runs(kind, season_id, method_version, elo_initial, elo_k, elo_home_advantage, regularisation_minutes, eligibility_minutes, total_weight, rate_weight, min_reference_matches, status) VALUES ('players', 2025, 'r6_pm', 1500, 20, 60, 450, 900, 0.5, 0.5, 10, 'published') RETURNING id"
            ).fetchone()[0]
            for mid_pm in (m_bad, m_other):
                self.db.execute(
                    "INSERT INTO agg.player_power_matches(season_id, match_id, player_id, team_id, role, minutes, run_id) VALUES (2025,%s,%s,%s,'centre_back',90,%s)",
                    (mid_pm, p_live, t_h, run_p6),
                )

        with tempfile.TemporaryDirectory() as td, psycopg.connect(DSN, autocommit=True) as w_conn, psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            p_pl = _write_parquet(
                Path(td), "bio.parquet",
                {
                    "player_id": ["op_r6_fzc", "op_r6_live", "op_r6_wit"],
                    "player_name": ["R6 Frozen Canon", "Aapo Mäenpää", "Niilo Mäenpää"],
                    "first_name": ["R6 Frozen", "Aapo", "Niilo"],
                    "last_name": ["Canon", "Mäenpää", "Mäenpää"],
                    "dob": ["1998-07-18", "1998-01-14", "1998-01-14"],
                    "nationality": ["Czech Republic", "Finland", "Finland"],
                },
            )
            p_lu = _write_parquet(Path(td), "lu.parquet", pq_lu)
            late_rk = "r6-late-snapshot"
            late_done = []

            class _LateCalc:
                def __getattr__(self, k):
                    return getattr(calc_conn, k)

                def execute(self, stmt, *a, **kw):
                    if not late_done and "CREATE TEMP TABLE _agg_merge_map" in str(stmt):
                        with w_conn.transaction():
                            w_conn.execute(
                                """INSERT INTO agg.league_rounds(competition_season_id, round_key, season_id, label, window_start, window_end, matches, played, excused, last_match_at, status)
                                   VALUES (%s, %s, 2025, 'R6 Late', now(), now(), 1, 1, 0, now(), 'closed')""",
                                (seed["ed_epl"], late_rk),
                            )
                            for pid_r, slot_r in ((p_dup, 1), (p_canon, 2)):
                                w_conn.execute(
                                    """INSERT INTO agg.round_teams(competition_season_id, round_key, slot, line, slot_role, formation, player_id, team_id, match_id, season_id, role, minutes, z)
                                       VALUES (%s, %s, %s, 1, 'cb', '4-3-3', %s, %s, %s, 2025, 'centre_back', 90, 2.1)""",
                                    (seed["ed_epl"], late_rk, slot_r, pid_r, t_h, m_merge_list[0]),
                                )
                        late_done.append(True)
                    return calc_conn.execute(stmt, *a, **kw)

            self.db.execute("SET ROLE vega_collect")
            try:
                res_p6 = ownership.repair_player_ownership(
                    self.db, calc_conn=_LateCalc(), opta_players_path=p_pl, opta_lineups_path=p_lu, scratch_dir=Path(td),
                )
            finally:
                self.db.execute("RESET ROLE")
            self.assertTrue(late_done)
            self.assertEqual(res_p6["dual_pitchapi_merged"], 1, res_p6)
            self.assertEqual(res_p6["contaminated_rows_purged"], 1, res_p6)
            self.assertEqual(
                self.db.execute("SELECT slot, player_id FROM agg.round_teams WHERE round_key=%s ORDER BY slot", (late_rk,)).fetchall(),
                [(2, p_canon)],
            )
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM ops.identity_review WHERE reason='FROZEN_ROUND_SIBLING_COLLISION' AND provider_key LIKE %s", (f"%{late_rk}%",)).fetchone()[0],
                1,
                "Astra R6 players.py #2: late frozen-round displacement MUST record FROZEN_ROUND_SIBLING_COLLISION review",
            )
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM agg.player_power_matches WHERE player_id=%s AND match_id=%s", (p_live, m_bad)).fetchone()[0],
                0,
            )
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM agg.player_power_matches WHERE player_id=%s AND match_id=%s", (p_live, m_other)).fetchone()[0],
                1,
                "Astra R6 players.py #2: unrelated same-season agg.player_power_matches contribution MUST survive",
            )

        # --- Sub-case B: Astra edges.py #2 & #3 (Pass 1 third-club raw row + adoption collision xG) ---
        self._reset_data()
        seed = self._seed_pitchapi_world()
        pq_lu = self._empty_lu()
        with self.db.transaction():
            t_c = self._mk_team("R6 P1 Club", "ENG", "ot_r6_p1_c")
            t_o = self._mk_team("R6 P1 Opp", "ENG", "ot_r6_p1_o")
            t_third = self._mk_team("R6 P1 Third", "EGY", "ot_r6_p1_3")
            t_egy = self._mk_team("R6 P1 Egy", "EGY", "ot_r6_p1_e")
            p_c = self._mk_player(
                "Salah Mohsen", date(1992, 6, 15), "EGY",
                pitch_key="p_r6salc", opta_key="op_r6_moh",
                tm_key="960501", tm_name="Mohamed Salah", tm_dob=date(1992, 6, 15),
                pa_names=("Mohamed Salah",),
            )
            p_d = self._mk_player("Mohamed Salah", date(1992, 6, 15), "EGY", opta_key="op_r6_sal")
            p_adopt = self._mk_player("Salah Mohsen", date(1998, 9, 1), "EGY", pitch_key="p_r6adpt")

            for k in range(3):
                m = self.db.execute(
                    "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, %s, 'finished', %s, %s, 2, 0, 'opta') RETURNING id",
                    (seed["ed_epl"], date(2025, 9, 1 + k), t_c, t_o),
                ).fetchone()[0]
                self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta',%s,%s,true)", (f"om_r6_p1_{k}", m))
                self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m, t_c, m, t_o))
                for pid in (p_c, p_d):
                    self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,11)", (m, t_c, pid))
                    self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_c, pid))
                _emit_lineup_match(pq_lu, f"om_r6_p1_{k}", "ot_r6_p1_c", "ot_r6_p1_o", [("op_r6_sal", "Mohamed Salah", 11, True, 90)])

            # Match m_third: home=t_egy, away=t_o, raw row for op_r6_moh is on NON-PARTICIPATING third club t_third!
            m_third = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-05', 'finished', %s, %s, 1, 0, 'opta') RETURNING id",
                (seed["ed_epl"], t_egy, t_o),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta','om_r6_third',%s,true)", (m_third,))
            self.db.execute("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,80)", (m_third, t_egy, p_c))
            _emit_lineup_match(pq_lu, "om_r6_third", "ot_r6_p1_e", "ot_r6_p1_o", [("op_r6_filler", "Other Striker", 17, True, 90)])
            # Append bogus third-club raw row for op_r6_moh on om_r6_third!
            pq_lu["match_id"].append("om_r6_third")
            pq_lu["team_id"].append("ot_r6_p1_3")
            pq_lu["player_id"].append("op_r6_moh")
            pq_lu["player_name"].append("Salah Mohsen")
            pq_lu["shirt_number"].append(17)
            pq_lu["is_starter"].append(True)
            pq_lu["minutes_played"].append(90)
            pq_lu["formation_place"].append(9)

            # Match m_adopt: participating home=t_egy, op_r6_moh on t_egy, BOTH p_c (xg=0.83) and p_adopt (xg=None) have player_match_stats!
            m_adopt = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-12', 'finished', %s, %s, 2, 0, 'opta') RETURNING id",
                (seed["ed_epl"], t_egy, t_o),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta','om_r6_adopt',%s,true)", (m_adopt,))
            self.db.execute("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played, xg) VALUES (2025,%s,%s,%s,80,0.83),(2025,%s,%s,%s,80,NULL)", (m_adopt, t_egy, p_c, m_adopt, t_egy, p_adopt))
            _emit_lineup_match(pq_lu, "om_r6_adopt", "ot_r6_p1_e", "ot_r6_p1_o", [("op_r6_moh", "Salah Mohsen", 17, True, 90)])

        with tempfile.TemporaryDirectory() as td, psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            p_pl = _write_parquet(
                Path(td), "bio.parquet",
                {
                    "player_id": ["op_r6_sal", "op_r6_moh"],
                    "player_name": ["Mohamed Salah", "Salah Mohsen"],
                    "first_name": ["Mohamed", "Salah"],
                    "last_name": ["Salah", "Mohsen"],
                    "dob": ["1992-06-15", "1998-09-01"],
                    "nationality": ["Egypt", "Egypt"],
                },
            )
            p_lu = _write_parquet(Path(td), "lu.parquet", pq_lu)
            self.db.execute("SET ROLE vega_collect")
            try:
                res_p1 = ownership.repair_player_ownership(self.db, calc_conn=calc_conn, opta_players_path=p_pl, opta_lineups_path=p_lu, scratch_dir=Path(td))
            finally:
                self.db.execute("RESET ROLE")
            self.assertEqual(res_p1["hijacks_repaired"], 1, res_p1)
            self.assertEqual(res_p1["hijacks_adopted_existing"], 1, res_p1)
            self.assertEqual(
                self.db.execute("SELECT entity_id FROM core.provider_ids WHERE entity_type='player' AND provider='opta' AND provider_key='op_r6_moh' AND is_current").fetchone()[0],
                p_adopt,
            )
            self.assertEqual(
                self.db.execute("SELECT player_id, minutes_played FROM core.player_match_stats WHERE match_id=%s", (m_third,)).fetchall(),
                [(p_c, 80)],
                "Astra R6 edges.py #2: raw row on a non-participating third club MUST NOT move participating club appearance",
            )
            self.assertEqual(
                self.db.execute("SELECT round(xg::numeric, 2)::float8 FROM core.player_match_stats WHERE match_id=%s AND player_id=%s", (m_adopt, p_adopt)).fetchone()[0],
                0.83,
                "Astra R6 edges.py #3: adoption collision MUST coalesce complementary xg=0.83 onto adopted owner",
            )

        # --- Sub-case C: Astra edges.py #4 (ingest.py retired replay richer unkeyed shot reconciliation) ---
        self._reset_data()
        seed = self._seed_pitchapi_world()
        with self.db.transaction():
            t_h = self._mk_team("R6 Sh Home", "ENG", "ot_r6_sh_h")
            t_o = self._mk_team("R6 Sh Opp", "ENG", "ot_r6_sh_o")
            self._mk_player("R6 Striker", None, None, opta_key="op_r6_sh_p")
            m_sh = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-01', 'finished', %s, %s, 1, 0, 'opta') RETURNING id",
                (seed["ed_epl"], t_h, t_o),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta','om_r6_sh_1',%s,false),('match','opta','om_r6_sh_2',%s,false)", (m_sh, m_sh))

        with tempfile.TemporaryDirectory() as td:
            k_shot = {"match_id": "om_r6_sh_1", "team_id": "ot_r6_sh_h", "player_id": "op_r6_sh_p", "event_id": "ev_r6_shot1", "type_id": 16, "minute": 42, "second": 10, "x": 88.5, "y": 51.0, "xg": None, "is_goal": True, "is_own_goal": False, "is_blocked": False}
            u_shot = dict(k_shot, match_id="om_r6_sh_2", event_id=None, xg=0.62)
            for idx, ordered in enumerate(([k_shot, u_shot], [u_shot, k_shot])):
                self.db.execute("DELETE FROM core.shots WHERE match_id=%s", (m_sh,))
                f_sh = Path(td) / f"richer_unkeyed_{idx}.parquet"
                pq.write_table(pa.Table.from_pylist(ordered), f_sh)
                self.db.execute("SET ROLE vega_collect")
                try:
                    ingest.load_shot_events(self.db, f_sh, allow_retired_replay=True)
                finally:
                    self.db.execute("RESET ROLE")
                got_sh = self.db.execute("SELECT provider_shot_key, round(xg::numeric, 2)::float8 FROM core.shots WHERE match_id=%s ORDER BY shot_no", (m_sh,)).fetchall()
                self.assertEqual(
                    got_sh,
                    [("ev_r6_shot1", 0.62)],
                    f"Astra R6 edges.py #4: richer unkeyed shot MUST reconcile onto unique keyed shot in order {idx}: {got_sh}",
                )


if __name__ == "__main__":
    unittest.main()
