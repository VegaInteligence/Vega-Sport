"""End-to-end PostgreSQL 18.3 regression tests for final tricky-case closure PN-89..PN-92 (GH #372 / VI-196).

Written FIRST (before implementing fixes) per AGENTS.md testing discipline:
  - PN-89: Raw-Parquet-attested `dob_diff > 365` false-merge separation (`repair_false_dob_merges`):
    unmerges true distinct players (Adama Ba / Abdoullah Ba, Artem Dudik / Anton Dudik), moves ONLY
    raw-Parquet-attested loser Opta matches back across all core.* tables + PK-ordered agg.* cleanup,
    rebinds loser Opta key, and NEVER falsely unmerges single-player DOB-typo merges (Luizão) or
    joint co-appearance matches.
  - PN-90: Final 2 deferred Pass 1 joint-facts pairs on dual PitchAPI+Opta (`j_mid in j_pitch`)
    matches where `core.matches.source = 'opta'`, explicit `ops.family_provenance = 'opta'` on
    `summary`/`events`/`shots`, and `0` non-numeric (`s_%`) PitchAPI shots exist; plus fail-closed
    deferral whenever `s_%` shots, non-'opta'/missing provenance, or `source != 'opta'` exist.
  - PN-91: Final `161` `old.minutes_played = 0 AND pms.minutes_played > 0` rows:
    heals `opta_lineup_details.minutes_played` on genuine on-pitch action rows (vetoing contradicting
    `source_player_key`), purges phantom `pms`/`advanced`/`halves` + `agg.*` on bench-card-only
    (`type_code = 17`) and `DeletedEvent`-only (`type_code = 43`) unused subs while preserving bench
    card events/actions (vetoing positive non-card gameplay stats in `opta_player_stats`), and
    prevents recurrence via `load_player_stats` `opta_lineup_details.minutes_played` sync.
  - PN-92: Final `848` `>11` starter team-matches (`415` PitchAPI+Opta + `433` Opta-only) + ingestion
    prevention:
    * `repair_pitchapi_lineup_duplicates`: merges strictly bio/name/shirt-attested duplicate PitchAPI
      players (keeping both `p_*` keys resolving via `api.internal_id` and `Store`), while rejecting
      dual-Opta twins, conflicting TM/Wikidata keys, conflicting DOBs, distinct-shirt co-appearances,
      and 1-match distinct first names.
    * `repair_opta_over11_starters`: prunes stale pre-match PitchAPI `old IS NULL` forecast starters
      on Opta-owned `exact11_fp` matches (demoting rather than deleting if events/shots exist),
      replays Opta-only `OVER11_GHOST_HAS_ACTIONS` matches from raw Parquets (re-attributing hijacked
      pre-Phase-2 actions onto true players before purging ghosts, flipping real `substitution`
      `ev.player_id` bench subs to `is_starter = false`, and failing closed when parquet lacks `omid`).
    * `ingest.py` prevention: `load_lineups` prunes zero-fact stale `old IS NULL` forecast rows and
      normalizes via `LEFT JOIN core.opta_lineup_details`; `load_match_events` flips `formation_place
      IS NULL` `substitution` `ev.player_id` rows on `>11` Opta-only teams.

Run against a disposable local PostgreSQL 18.3 DB:
  VEGA_V2_PANNADATA_E2E_DSN=postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_panna_res_pn89 \\
    PYTHONPATH=backend:backend/tests python3 -m unittest -v test_panna_tricky_closure_pn89_e2e
"""

from contextlib import redirect_stdout
from datetime import date
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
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


def _write_parquet(path: Path, columns: dict[str, list]) -> Path:
    pq.write_table(pa.table(columns), path)
    return path


def _empty_lu_dict() -> dict[str, list]:
    return {
        "match_id": [],
        "team_id": [],
        "team_position": [],
        "player_id": [],
        "player_name": [],
        "position": [],
        "shirt_number": [],
        "is_starter": [],
        "minutes_played": [],
        "sub_on_minute": [],
        "sub_off_minute": [],
        "formation_place": [],
    }


def _append_lu_match(
    lu: dict[str, list],
    omid: str,
    home_tid: str,
    away_tid: str,
    home_players: list[tuple[str, str, int, bool, float, float | None, str]],
    away_players: list[tuple[str, str, int, bool, float, float | None, str]] | None = None,
    *,
    emit_formation_place: bool = True,
) -> None:
    away_players = list(away_players or [])
    hp = list(home_players)
    h_idx = 0
    while len(hp) < 11:
        h_idx += 1
        hp.append((f"op_fill_h_{omid}_{h_idx}", f"Home Filler {h_idx}", 40 + h_idx, True, 90.0, 0.0, "Defender"))
    a_idx = 0
    while len(away_players) < 11:
        a_idx += 1
        away_players.append((f"op_fill_a_{omid}_{a_idx}", f"Away Filler {a_idx}", 40 + a_idx, True, 90.0, 0.0, "Defender"))

    for side_label, tid, plist in (("home", home_tid, hp), ("away", away_tid, away_players)):
        fp_n = 0
        for opid, pname, sh, is_st, mins, sub_on, pos in plist:
            fp_s = ""
            if emit_formation_place and is_st and fp_n < 11:
                fp_n += 1
                fp_s = str(fp_n)
            lu["match_id"].append(omid)
            lu["team_id"].append(tid)
            lu["team_position"].append(side_label)
            lu["player_id"].append(opid)
            lu["player_name"].append(pname)
            lu["position"].append(pos)
            lu["shirt_number"].append(float(sh))
            lu["is_starter"].append(is_st)
            lu["minutes_played"].append(mins)
            lu["sub_on_minute"].append(sub_on)
            lu["sub_off_minute"].append(0.0)
            lu["formation_place"].append(fp_s)


def _is_disposable_test_db_path(path: str) -> bool:
    db_name = (path or "").lstrip("/").lower()
    if not db_name.startswith("vega_v2_"):
        return False
    if db_name in ("vega_v2_dev", "vega_v2_prod", "vega_v2_staging", "vega_v2_local"):
        return False
    return any(tok in db_name for tok in ("test", "e2e", "panna_res", "tmp", "pn89", "ci", "hf_", "verify"))


@unittest.skipUnless(
    DSN and psycopg is not None and pa is not None and pq is not None,
    "Set VEGA_V2_PANNADATA_E2E_DSN with psycopg+pyarrow installed to run PN-89..PN-92 PG 18.3 E2E",
)
class PannaTrickyClosurePN89E2ETest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        target = urlparse(DSN)
        if target.hostname not in ("localhost", "127.0.0.1", "::1") or not _is_disposable_test_db_path(target.path):
            raise RuntimeError(
                f"Disposable local test DB required (refusing {target.path!r}; expected e.g. /vega_v2_panna_res_*)"
            )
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
        for code in ("ENG", "FRA", "POL", "CZE", "GER", "NGA", "SEN", "MTN", "UKR", "BRA", "ARG", "ISR", "SUI", "POR", "BLR", "BIH", "KAZ"):
            self.db.execute("INSERT INTO core.countries(code) VALUES (%s) ON CONFLICT DO NOTHING", (code,))
        for s_yr in (2021, 2022, 2023, 2024, 2025, 2026):
            self.db.execute("INSERT INTO core.seasons(id, label) VALUES (%s, %s) ON CONFLICT DO NOTHING", (s_yr, f"{s_yr}/{s_yr+1}"))
        return seed

    def _mk_power_run(self, season_id: int, tag: str) -> int:
        return self.db.execute(
            """INSERT INTO agg.power_runs(
                 kind, season_id, method_version, elo_initial, elo_k, elo_home_advantage,
                 regularisation_minutes, eligibility_minutes, total_weight, rate_weight, min_reference_matches, status
               ) VALUES ('players', %s, %s, 1500, 20, 60, 450, 900, 0.5, 0.5, 10, 'published') RETURNING id""",
            (season_id, tag),
        ).fetchone()[0]

    def _mk_team(self, name: str, cc: str, opta_key: str, *, pitch_key: str | None = None, is_national: bool = False) -> int:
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
        wd_key: str | None = None,
        tm_name: str | None = None,
        tm_dob: date | None = None,
        merged_into: int | None = None,
    ) -> int:
        pid = self.db.execute(
            "INSERT INTO core.players(name, birth_date, country_code, merged_into) VALUES (%s, %s, %s, %s) RETURNING id",
            (name, dob, cc, merged_into),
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
            if tm_name or tm_dob is not None:
                self.db.execute(
                    "INSERT INTO core.provider_players(provider, provider_key, name, birth_date, read_on) VALUES ('transfermarkt', %s, %s, %s, '2026-11-28') ON CONFLICT DO NOTHING",
                    (tm_key, tm_name or name, tm_dob),
                )
        if wd_key:
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('player', 'wikidata', %s, %s, true)",
                (wd_key, pid),
            )
        return pid

    def _mk_comp_ed(self, name: str, cc: str, opta_comp: str, season_id: int) -> tuple[int, int]:
        cid = self.db.execute(
            "INSERT INTO core.competitions(name, country_code, kind, tier) VALUES (%s, %s, 'league', 1) RETURNING id",
            (name, cc),
        ).fetchone()[0]
        self.db.execute(
            "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('competition', 'opta', %s, %s, true)",
            (opta_comp, cid),
        )
        ed = self.db.execute(
            "INSERT INTO core.competition_seasons(competition_id, season_id, native_label) VALUES (%s, %s, %s) RETURNING id",
            (cid, season_id, f"{season_id}/{season_id+1}"),
        ).fetchone()[0]
        return cid, ed

    def _mk_match(
        self,
        ed: int,
        season_id: int,
        home_tid: int,
        away_tid: int,
        mdate: date,
        omid: str,
        *,
        source: str = "opta",
        pitch_key: str | None = None,
        families_opta: tuple[str, ...] = ("summary", "lineups", "player_stats", "events", "shots", "advanced_players", "player_halves"),
    ) -> int:
        mid = self.db.execute(
            """INSERT INTO core.matches(competition_season_id, season_id, home_team_id, away_team_id, match_date, status, home_score, away_score, source)
               VALUES (%s, %s, %s, %s, %s, 'finished', 1, 0, %s) RETURNING id""",
            (ed, season_id, home_tid, away_tid, mdate, source),
        ).fetchone()[0]
        self.db.execute(
            "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match', 'opta', %s, %s, true)",
            (omid, mid),
        )
        if pitch_key:
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match', 'pitchapi', %s, %s, true)",
                (pitch_key, mid),
            )
        for fam in families_opta:
            self.db.execute(
                "INSERT INTO ops.family_provenance(match_id, family, provider) VALUES (%s, %s, 'opta') ON CONFLICT (match_id, family) DO UPDATE SET provider = 'opta'",
                (mid, fam),
            )
        self.db.execute(
            "INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (%s,%s,%s,'home',true),(%s,%s,%s,'away',true) ON CONFLICT DO NOTHING",
            (season_id, mid, home_tid, season_id, mid, away_tid),
        )
        return mid

    def _mk_11_starters(
        self,
        sid: int,
        mid: int,
        tid: int,
        prefix: str,
        *,
        emit_fp: bool = True,
        stamp_okey: bool = True,
    ) -> list[tuple[int, str, int]]:
        """Seed 11 active Opta starters in DB and return [(pid, okey, shirt), ...]."""
        out = []
        for idx in range(1, 12):
            okey = f"{prefix}_op_{idx}"
            sh = idx if emit_fp else 0
            pid = self._mk_player(f"{prefix} Starter {idx}", date(1998, 1, idx), "ENG", opta_key=okey)
            self.db.execute(
                "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number, lineup_order) VALUES (%s,%s,%s,%s,true,%s,%s)",
                (sid, mid, tid, pid, sh, idx if emit_fp else None),
            )
            self.db.execute(
                "INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, position, formation_place, minutes_played, opta_player_key) VALUES (%s,%s,%s,%s,%s,%s,90,%s)",
                (sid, mid, tid, pid, "Defender" if emit_fp else None, idx if emit_fp else None, okey if stamp_okey else None),
            )
            out.append((pid, okey, sh))
        return out

    # ------------------------------------------------------------------
    # PN-89: Raw-Parquet-attested dob_diff > 365 false-merge separation
    # ------------------------------------------------------------------
    def test_pn89_false_dob_merges_unmerge_and_zero_fp(self):
        self._reset_data()
        self._seed_world()
        from vega.panna.ownership import repair_false_dob_merges
        from vega.panna.__main__ import main as panna_main

        sid = 2025
        _, ed = self._mk_comp_ed("International Cup", "FRA", "Intl_Cup", sid)
        t_mtn = self._mk_team("Mauritania", "MTN", "ot_mtn", is_national=True)
        t_sun = self._mk_team("Sunderland AFC", "ENG", "ot_sun", pitch_key="t_sun")
        t_opp = self._mk_team("Opponent FC", "FRA", "ot_opp", pitch_key="t_opp")
        t_met = self._mk_team("FC Metalist 1925", "UKR", "ot_met")
        t_bah = self._mk_team("EC Bahia", "BRA", "ot_bah", pitch_key="t_bah")

        # 1. Real false merge #1: Adama Ba (1993-08-27) merged into Abdoullah Ba (2003-07-31)
        p_abdoullah = self._mk_player("Abdoullah Ba", date(2003, 7, 31), "SEN", pitch_key="p_abdoullah", opta_key="op_abdoullah", tm_key="654412")
        p_adama = self._mk_player("Adama Ba", date(1993, 8, 27), None, merged_into=p_abdoullah)

        # 2. Real false merge #2: Artem Dudik (1997-01-02) merged into Anton Dudik (2005-01-10)
        p_anton = self._mk_player("Anton Dudik", date(2005, 1, 10), "UKR", pitch_key="p_anton", opta_key="op_anton", tm_key="1235157")
        p_artem = self._mk_player("A. Dudik", date(1997, 1, 2), "UKR", merged_into=p_anton)

        # 3. Single-player DOB-typo merge: Luizão (1998-02-20 -> 1987-01-03), SAME Opta key op_luizao -> MUST NOT unmerge!
        p_luizao_s = self._mk_player("Luizão", date(1987, 1, 3), "BRA", pitch_key="p_luizao", opta_key="op_luizao", tm_key="381032")
        p_luizao_l = self._mk_player("Luizão", date(1998, 2, 20), "BRA", merged_into=p_luizao_s)

        # Matches:
        # m_sun: Abdoullah Ba's real match (op_abdoullah stamped) -> stays on Abdoullah
        m_sun = self._mk_match(ed, sid, t_sun, t_opp, date(2024, 9, 1), "om_sun", pitch_key="m_sun")
        # m_mtn: Adama Ba's real match wrongly sitting on p_abdoullah with opta_player_key IS NULL -> moves to p_adama!
        m_mtn = self._mk_match(ed, sid, t_mtn, t_opp, date(2024, 9, 10), "om_mtn")
        # m_joint_ba: hypothetical match where BOTH op_abdoullah and op_adama appear in raw lineup -> MUST NOT move!
        m_joint_ba = self._mk_match(ed, sid, t_mtn, t_opp, date(2024, 9, 15), "om_joint_ba")
        # m_met: Artem Dudik's real match sitting on p_anton with opta_player_key IS NULL -> moves to p_artem!
        m_met = self._mk_match(ed, sid, t_met, t_opp, date(2024, 9, 20), "om_met")
        # m_bah: Luizão's match with opta_player_key IS NULL, raw parquet has op_luizao (survivor's own key!) -> stays on p_luizao_s!
        m_bah = self._mk_match(ed, sid, t_bah, t_opp, date(2024, 9, 25), "om_bah")
        # m_third_ok (P1-3): match where raw parquet has op_adama, YET DB row is affirmatively stamped with third key 'op_third_stamped' -> MUST NOT move or overwrite!
        m_third_ok = self._mk_match(ed, sid, t_mtn, t_opp, date(2024, 9, 28), "om_third_ok")

        # Seed DB rows
        for mid, tid, pid, okey_db, mins, goals in (
            (m_sun, t_sun, p_abdoullah, "op_abdoullah", 90, 0),
            (m_mtn, t_mtn, p_abdoullah, None, 80, 1),
            (m_joint_ba, t_mtn, p_abdoullah, None, 90, 0),
            (m_met, t_met, p_anton, None, 75, 1),
            (m_bah, t_bah, p_luizao_s, None, 90, 0),
            (m_third_ok, t_mtn, p_abdoullah, "op_third_stamped", 90, 0),
        ):
            self.db.execute(
                "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (%s,%s,%s,%s,true,7)",
                (sid, mid, tid, pid),
            )
            self.db.execute(
                "INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, position, minutes_played, opta_player_key) VALUES (%s,%s,%s,%s,'Midfielder',%s,%s)",
                (sid, mid, tid, pid, mins, okey_db),
            )
            self.db.execute(
                "INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played, goals, total_shots) VALUES (%s,%s,%s,%s,%s,%s,2)",
                (sid, mid, tid, pid, mins, goals),
            )
            self.db.execute(
                "INSERT INTO core.match_events(season_id, match_id, team_id, seq, event_type, minute, player_id) VALUES (%s,%s,%s,1,'goal',42,%s)",
                (sid, mid, tid, pid),
            )
            self.db.execute(
                "INSERT INTO core.shots(season_id, match_id, team_id, shot_no, player_id, provider_shot_key, minute, x, y, outcome) VALUES (%s,%s,%s,1,%s,%s,42,95.0,34.0,'goal')",
                (sid, mid, tid, pid, f"900{mid}"),
            )
            self.db.execute(
                "INSERT INTO core.match_actions(season_id, match_id, ordinal, team_id, player_id, type_code, minute, event_id, source_player_key) VALUES (%s,%s,1,%s,%s,1,15,%s,%s)",
                (sid, mid, tid, pid, mid * 100 + 1, "op_adama" if mid == m_mtn else ("op_artem" if mid == m_met else okey_db)),
            )

        run_id = self._mk_power_run(sid, "pn89_run")
        self.db.execute(
            "INSERT INTO agg.player_match_grades(season_id, match_id, player_id, award_season, team_id, role, minutes, z, first_z, run_id) VALUES (%s,%s,%s,%s,%s,'midfielder',80,0.5,0.5,%s)",
            (sid, m_mtn, p_abdoullah, sid, t_mtn, run_id),
        )

        with tempfile.TemporaryDirectory(prefix="pn89_") as td:
            td_p = Path(td)
            lu = _empty_lu_dict()
            _append_lu_match(lu, "om_sun", "ot_sun", "ot_opp", [("op_abdoullah", "Abdoullah Ba", 7, True, 90.0, 0.0, "Midfielder")])
            _append_lu_match(lu, "om_mtn", "ot_mtn", "ot_opp", [("op_adama", "Adama Ba", 7, True, 80.0, 0.0, "Midfielder")])
            _append_lu_match(lu, "om_joint_ba", "ot_mtn", "ot_opp", [
                ("op_adama", "Adama Ba", 7, True, 90.0, 0.0, "Midfielder"),
                ("op_abdoullah", "Abdoullah Ba", 8, True, 90.0, 0.0, "Midfielder"),
            ])
            _append_lu_match(lu, "om_met", "ot_met", "ot_opp", [("op_artem", "Artem Dudik", 7, True, 75.0, 0.0, "Striker")])
            _append_lu_match(lu, "om_bah", "ot_bah", "ot_opp", [("op_luizao", "Luizão", 7, True, 90.0, 0.0, "Defender")])
            _append_lu_match(lu, "om_third_ok", "ot_mtn", "ot_opp", [("op_adama", "Adama Ba", 7, True, 90.0, 0.0, "Midfielder")])
            lu_path = _write_parquet(td_p / "opta_lineups.parquet", lu)
            pl_path = _write_parquet(td_p / "opta_players.parquet", {
                "player_id": ["op_abdoullah", "op_adama", "op_anton", "op_artem", "op_luizao"],
                "player_name": ["A. Ba", "Adama Ba", "A. Dudik", "A. Dudik", "Luizão"],
                "first_name": ["Abdoullah", "Adama", "Anton", "Artem", "Luiz"],
                "last_name": ["Ba", "Ba", "Dudik", "Dudik", "Palhares"],
                "dob": ["2003-07-31", "1993-08-27", "2005-01-10", "1997-01-02", "1998-02-20"],
                "nationality": ["Senegal", "Mauritania", "Ukraine", "Ukraine", "Brazil"],
            })

            dry = repair_false_dob_merges(
                self.db, opta_lineups_path=lu_path, opta_players_path=pl_path, calc_conn=self.db, dry_run=True,
            )
            self.assertEqual(dry["status"], "ok")
            self.assertEqual(dry["pairs_unmerged"], 2, dry)
            self.assertEqual(dry["matches_moved"], 2, dry)

            # Live via CLI under real split production roles (vega_collect + vega_calc)!
            from psycopg.conninfo import make_conninfo
            collect_dsn = make_conninfo(DSN, options="-c role=vega_collect")
            calc_dsn = make_conninfo(DSN, options="-c role=vega_calc")
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = panna_main([
                    "--mode", "repair-false-dob-merges",
                    "--database-url", collect_dsn,
                    "--calc-database-url", calc_dsn,
                    "--opta-lineups", str(lu_path),
                    "--opta-players", str(pl_path),
                ])
            self.assertEqual(rc, 0, buf.getvalue())
            live = json.loads(buf.getvalue())
            self.assertEqual(live["pairs_unmerged"], 2, live)
            self.assertEqual(live["matches_moved"], 2, live)
            self.assertEqual(live["agg_rows_deleted"], 1, live)

            # Verify Adama Ba & Artem Dudik restored; Luizão untouched!
            self.assertIsNone(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_adama,)).fetchone()[0])
            self.assertIsNone(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_artem,)).fetchone()[0])
            self.assertEqual(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_luizao_l,)).fetchone()[0], p_luizao_s)

            # Verify Opta keys bound cleanly without touching survivor keys
            self.assertEqual(
                self.db.execute("SELECT provider_key FROM core.provider_ids WHERE entity_type='player' AND entity_id=%s AND provider='opta' AND is_current", (p_adama,)).fetchone()[0],
                "op_adama",
            )
            self.assertEqual(
                self.db.execute("SELECT provider_key FROM core.provider_ids WHERE entity_type='player' AND entity_id=%s AND provider='opta' AND is_current", (p_abdoullah,)).fetchone()[0],
                "op_abdoullah",
            )
            self.assertEqual(
                self.db.execute("SELECT provider_key FROM core.provider_ids WHERE entity_type='player' AND entity_id=%s AND provider='opta' AND is_current", (p_artem,)).fetchone()[0],
                "op_artem",
            )

            # Verify m_mtn moved 100% to p_adama across ALL tables, m_sun stayed on p_abdoullah, m_joint_ba stayed untouched!
            for tbl in ("lineup_players", "opta_lineup_details", "player_match_stats", "match_events", "shots", "match_actions"):
                self.assertEqual(self.db.execute(f"SELECT player_id FROM core.{tbl} WHERE match_id=%s", (m_mtn,)).fetchone()[0], p_adama, tbl)
                self.assertEqual(self.db.execute(f"SELECT player_id FROM core.{tbl} WHERE match_id=%s", (m_sun,)).fetchone()[0], p_abdoullah, tbl)
                self.assertEqual(self.db.execute(f"SELECT player_id FROM core.{tbl} WHERE match_id=%s", (m_joint_ba,)).fetchone()[0], p_abdoullah, tbl)
                self.assertEqual(self.db.execute(f"SELECT player_id FROM core.{tbl} WHERE match_id=%s", (m_met,)).fetchone()[0], p_artem, tbl)
                self.assertEqual(self.db.execute(f"SELECT player_id FROM core.{tbl} WHERE match_id=%s", (m_bah,)).fetchone()[0], p_luizao_s, tbl)
                self.assertEqual(self.db.execute(f"SELECT player_id FROM core.{tbl} WHERE match_id=%s", (m_third_ok,)).fetchone()[0], p_abdoullah, tbl)

            self.assertEqual(
                self.db.execute("SELECT opta_player_key FROM core.opta_lineup_details WHERE match_id=%s AND player_id=%s", (m_third_ok, p_abdoullah)).fetchone()[0],
                "op_third_stamped",
            )

            self.assertEqual(
                self.db.execute("SELECT opta_player_key FROM core.opta_lineup_details WHERE match_id=%s AND player_id=%s", (m_mtn, p_adama)).fetchone()[0],
                "op_adama",
            )
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM agg.player_match_grades WHERE match_id=%s AND player_id=%s", (m_mtn, p_abdoullah)).fetchone()[0],
                0,
            )
            # Zero competition_season dirty scopes!
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM ops.dirty_scopes WHERE scope_kind = 'competition_season'").fetchone()[0],
                0,
            )

            # Idempotent rerun -> 0
            rerun = repair_false_dob_merges(
                self.db, opta_lineups_path=lu_path, opta_players_path=pl_path, calc_conn=self.db, dry_run=False,
            )
            self.assertEqual(rerun["pairs_unmerged"], 0, rerun)
            self.assertEqual(rerun["matches_moved"], 0, rerun)

    # ------------------------------------------------------------------
    # PN-90: Final 2 deferred Pass 1 joint-facts pairs on dual-linked Opta-owned matches
    # ------------------------------------------------------------------
    def test_pn90_dual_linked_opta_owned_joint_matches_and_guards(self):
        self._reset_data()
        self._seed_world()
        from vega.panna.ownership import repair_player_ownership

        sid = 2025
        _, ed = self._mk_comp_ed("1. Liga", "CZE", "Czech_Liga", sid)
        t_cb = self._mk_team("SK Dynamo České Budějovice", "CZE", "ot_cb", pitch_key="t_cb")
        t_opp = self._mk_team("AC Sparta Praha", "CZE", "ot_spa", pitch_key="t_spa")

        # Pair 1 (should SUCCEED!): Adediran (c_pid, holds hijacked k_h=op_coudek) + dup Adediran (d_pid, holds k_v=op_adediran)
        c_pid = self._mk_player("Quadri Adebayo Adediran", None, "NGA", pitch_key="p_adediran", opta_key="op_coudek")
        d_pid = self._mk_player("Q. Adediran", date(2000, 10, 10), "NGA", opta_key="op_adediran")
        # Existing PitchAPI Čoudek (already on 1 joint match -> Pass 3 should coalesce!)
        p_coudek_pa = self._mk_player("Ondřej Čoudek", None, "CZE", pitch_key="p_coudek", tm_key="931383", tm_name="Ondřej Čoudek", tm_dob=date(2004, 10, 25))

        # Pair 2 (MUST DEFER!): dual-linked match where core.shots has a PitchAPI 's_999' shot!
        c_guard = self._mk_player("Guard Canon", date(1999, 5, 5), "POL", pitch_key="p_gcanon", opta_key="op_gkh")
        d_guard = self._mk_player("G. Canon", date(1999, 5, 5), "POL", opta_key="op_gkv")

        # 3 qualifying Adediran/Čoudek dual-linked Opta-owned matches (m1 has ev + numeric sh + ma on c_pid!)
        m1 = self._mk_match(ed, sid, t_cb, t_opp, date(2024, 8, 10), "om_cz1", source="opta", pitch_key="m_cz1")
        m2 = self._mk_match(ed, sid, t_cb, t_opp, date(2024, 8, 17), "om_cz2", source="opta", pitch_key="m_cz2")
        m3 = self._mk_match(ed, sid, t_cb, t_opp, date(2024, 8, 24), "om_cz3", source="opta", pitch_key="m_cz3")

        # 3 qualifying Guard matches where mg1 has a PitchAPI 's_999' shot -> MUST defer!
        mg1 = self._mk_match(ed, sid, t_cb, t_opp, date(2024, 9, 1), "om_g1", source="opta", pitch_key="m_g1")
        mg2 = self._mk_match(ed, sid, t_cb, t_opp, date(2024, 9, 8), "om_g2", source="opta", pitch_key="m_g2")
        mg3 = self._mk_match(ed, sid, t_cb, t_opp, date(2024, 9, 15), "om_g3", source="opta", pitch_key="m_g3")

        for m in (m1, m2, m3):
            # c_pid holds shirt 9 (Adediran's PitchAPI shirt) + Opta hijacked k_h row; d_pid holds shirt 9 Opta k_v!
            self.db.execute(
                "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (%s,%s,%s,%s,true,9),(%s,%s,%s,%s,true,9)",
                (sid, m, t_cb, c_pid, sid, m, t_cb, d_pid),
            )
            self.db.execute(
                "INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, position, minutes_played, opta_player_key) VALUES (%s,%s,%s,%s,'Defender',90,'op_coudek'),(%s,%s,%s,%s,'Striker',90,'op_adediran')",
                (sid, m, t_cb, c_pid, sid, m, t_cb, d_pid),
            )
            self.db.execute(
                "INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played, total_shots) VALUES (%s,%s,%s,%s,90,1),(%s,%s,%s,%s,90,2)",
                (sid, m, t_cb, c_pid, sid, m, t_cb, d_pid),
            )
        # m1 has Opta event + numeric Opta shot + match_actions mixed on c_pid (one belonging to op_coudek, one to op_adediran!)
        self.db.execute(
            "INSERT INTO core.match_events(season_id, match_id, team_id, seq, event_type, minute, player_id) VALUES (%s,%s,%s,1,'yellow_card',31,%s),(%s,%s,%s,2,'goal',55,%s)",
            (sid, m1, t_cb, c_pid, sid, m1, t_cb, c_pid),
        )
        self.db.execute(
            "INSERT INTO core.shots(season_id, match_id, team_id, shot_no, player_id, provider_shot_key, minute, x, y, outcome) VALUES (%s,%s,%s,1,%s,'11001',30,90.0,34.0,'saved'),(%s,%s,%s,2,%s,'11002',55,96.0,34.0,'goal')",
            (sid, m1, t_cb, c_pid, sid, m1, t_cb, c_pid),
        )
        self.db.execute(
            "INSERT INTO core.match_actions(season_id, match_id, ordinal, team_id, player_id, type_code, minute, event_id, source_player_key) VALUES (%s,%s,1,%s,%s,1,12,5001,'op_coudek'),(%s,%s,2,%s,%s,1,40,5002,'op_adediran')",
            (sid, m1, t_cb, c_pid, sid, m1, t_cb, c_pid),
        )

        # Guard pair rows
        for m in (mg1, mg2, mg3):
            self.db.execute(
                "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (%s,%s,%s,%s,true,10),(%s,%s,%s,%s,true,10)",
                (sid, m, t_cb, c_guard, sid, m, t_cb, d_guard),
            )
            self.db.execute(
                "INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, position, minutes_played, opta_player_key) VALUES (%s,%s,%s,%s,'Defender',90,'op_gkh'),(%s,%s,%s,%s,'Striker',90,'op_gkv')",
                (sid, m, t_cb, c_guard, sid, m, t_cb, d_guard),
            )
        # PitchAPI shot 's_999' on mg1 -> MUST defer!
        self.db.execute(
            "INSERT INTO core.shots(season_id, match_id, team_id, shot_no, player_id, provider_shot_key, minute, x, y, outcome) VALUES (%s,%s,%s,1,%s,'s_999',20,90.0,34.0,'saved')",
            (sid, mg1, t_cb, c_guard),
        )

        with tempfile.TemporaryDirectory(prefix="pn90_") as td:
            td_p = Path(td)
            lu = _empty_lu_dict()
            for om in ("om_cz1", "om_cz2", "om_cz3"):
                _append_lu_match(lu, om, "ot_cb", "ot_spa", [
                    ("op_coudek", "O. Čoudek", 22, True, 90.0, 0.0, "Defender"),
                    ("op_adediran", "Q. Adediran", 9, True, 90.0, 0.0, "Striker"),
                ])
            for om in ("om_g1", "om_g2", "om_g3"):
                _append_lu_match(lu, om, "ot_cb", "ot_spa", [
                    ("op_gkh", "Guard Hijacker", 15, True, 90.0, 0.0, "Defender"),
                    ("op_gkv", "Guard Canon", 10, True, 90.0, 0.0, "Striker"),
                ])
            lu_path = _write_parquet(td_p / "opta_lineups.parquet", lu)
            pl_path = _write_parquet(td_p / "opta_players.parquet", {
                "player_id": ["op_coudek", "op_adediran", "op_gkh", "op_gkv"],
                "player_name": ["O. Čoudek", "Q. Adediran", "G. Hijacker", "G. Canon"],
                "first_name": ["Ondřej", "Quadri", "Guard", "Guard"],
                "last_name": ["Čoudek", "Adediran", "Hijacker", "Canon"],
                "dob": ["2004-10-25", "2000-10-10", "1995-01-01", "1999-05-05"],
                "nationality": ["Czechia", "Nigeria", "Poland", "Poland"],
            })
            _write_parquet(td_p / "opta_events.parquet", {
                "match_id": ["om_cz1", "om_cz1"],
                "team_id": ["ot_cb", "ot_cb"],
                "player_id": ["op_coudek", "op_adediran"],
                "related_player_id": [None, None],
                "event_type": ["yellow_card", "goal"],
                "minute": [31.0, 55.0],
                "period_id": [1, 2],
                "is_own_goal": [False, False],
                "is_penalty": [False, False],
            })
            _write_parquet(td_p / "opta_shot_events.parquet", {
                "match_id": ["om_cz1", "om_cz1"],
                "team_id": ["ot_cb", "ot_cb"],
                "player_id": ["op_coudek", "op_adediran"],
                "event_id": [11001, 11002],
                "minute": [30.0, 55.0],
                "x": [85.7, 91.4],
                "y": [50.0, 50.0],
                "type_id": [15, 16],
                "is_goal": [False, True],
                "is_own_goal": [False, False],
                "situation": ["OpenPlay", "OpenPlay"],
                "body_part": ["RightFoot", "RightFoot"],
            })
            _write_parquet(td_p / "events_Czech_Liga.parquet", {
                "match_id": ["om_cz1", "om_cz1"],
                "team_id": ["ot_cb", "ot_cb"],
                "player_id": ["op_coudek", "op_adediran"],
                "event_id": [5001, 5002],
                "type_id": [1, 1],
                "period_id": [1, 1],
                "minute": [12, 40],
                "second": [0, 0],
                "outcome": [1, 1],
                "x": [40.0, 60.0],
                "y": [50.0, 50.0],
            })
            ps_path = _write_parquet(td_p / "opta_player_stats.parquet", {
                "match_id": ["om_cz1", "om_cz1"],
                "team_id": ["ot_cb", "ot_cb"],
                "player_id": ["op_coudek", "op_adediran"],
                "minsPlayed": [90.0, 90.0],
                "touches": [55.0, 42.0],
            })

            res = repair_player_ownership(
                self.db,
                opta_players_path=pl_path,
                opta_lineups_path=lu_path,
                opta_player_stats_path=ps_path,
                scratch_dir=td_p,
                calc_conn=self.db,
                dry_run=False,
            )
            self.assertEqual(res["status"], "ok", res)
            self.assertEqual(res["hijacks_repaired"], 1, res)
            self.assertEqual(res["hijacks_deferred_joint_facts"], 1, res)

            # Adediran (c_pid) now owns op_adediran and d_pid merged into c_pid!
            self.assertEqual(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (d_pid,)).fetchone()[0], c_pid)
            self.assertEqual(
                self.db.execute("SELECT provider_key FROM core.provider_ids WHERE entity_type='player' AND entity_id=%s AND provider='opta' AND is_current", (c_pid,)).fetchone()[0],
                "op_adediran",
            )
            # Čoudek (p_coudek_pa) adopted op_coudek and owns his shot (11001), yellow_card (31'), and action (5001)!
            self.assertEqual(
                self.db.execute("SELECT provider_key FROM core.provider_ids WHERE entity_type='player' AND entity_id=%s AND provider='opta' AND is_current", (p_coudek_pa,)).fetchone()[0],
                "op_coudek",
            )
            self.assertEqual(
                self.db.execute("SELECT player_id FROM core.shots WHERE match_id=%s AND provider_shot_key='11001'", (m1,)).fetchone()[0],
                p_coudek_pa,
            )
            self.assertEqual(
                self.db.execute("SELECT player_id FROM core.shots WHERE match_id=%s AND provider_shot_key='11002'", (m1,)).fetchone()[0],
                c_pid,
            )
            self.assertEqual(
                self.db.execute("SELECT player_id FROM core.match_actions WHERE match_id=%s AND event_id=5001", (m1,)).fetchone()[0],
                p_coudek_pa,
            )
            self.assertEqual(
                self.db.execute("SELECT player_id FROM core.match_actions WHERE match_id=%s AND event_id=5002", (m1,)).fetchone()[0],
                c_pid,
            )
            # Guard pair stayed deferred and s_999 shot stayed untouched!
            self.assertIsNone(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (d_guard,)).fetchone()[0])
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM core.shots WHERE match_id=%s AND provider_shot_key='s_999'", (mg1,)).fetchone()[0],
                1,
            )

    # ------------------------------------------------------------------
    # PN-91: Final 161 phantom PMS (on-pitch heals + bench card/DeletedEvent purges + ingest sync)
    # ------------------------------------------------------------------
    def test_pn91_on_pitch_action_heals_bench_card_purges_and_ingest_sync(self):
        self._reset_data()
        self._seed_world()
        from vega.panna.ownership import purge_phantom_pms
        from vega.panna.ingest import load_player_stats

        sid = 2025
        _, ed = self._mk_comp_ed("Conference League", "ENG", "UECL", sid)
        t_h = self._mk_team("Home FC", "ENG", "ot_h91")
        t_a = self._mk_team("Away FC", "ENG", "ot_a91")
        m1 = self._mk_match(ed, sid, t_h, t_a, date(2025, 10, 2), "om_91")
        # Separate match m2 (no NULL source_player_key, so no parquet replay) to verify contradicting source_player_key veto!
        m2 = self._mk_match(ed, sid, t_h, t_a, date(2025, 10, 9), "om_91_m2")

        # 8 players covering all PN-91 branches + Round 1 audit regressions (historical alias, hijacked shot, unused teammate):
        p_played = self._mk_player("Genuine Played", date(2000, 1, 1), "ENG", opta_key="op_gen")
        p_florent = self._mk_player("Florent Ramadani", date(2000, 1, 10), "ENG", opta_key="op_florent")
        p_reshat = self._mk_player("Reshat Ramadani", date(2003, 6, 30), "ENG", opta_key="op_reshat")
        p_hijack = self._mk_player("Hijack Guard", date(2000, 1, 2), "ENG", opta_key="op_hjk")
        p_shot_hijack = self._mk_player("Shot Hijack Guard", date(2000, 1, 7), "ENG", opta_key="op_shjk")
        p_hist_alias = self._mk_player("Historical Alias Player", date(1999, 3, 3), "ENG", opta_key="op_hist_cur")
        self.db.execute(
            "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('player', 'opta', 'op_hist_old', %s, false)",
            (p_hist_alias,),
        )
        p_bench_yc = self._mk_player("Bench Yellow", date(2000, 1, 3), "ENG", opta_key="op_byc")
        p_del_ev = self._mk_player("Deleted Event Sub", date(2000, 1, 4), "ENG", opta_key="op_del")
        p_pos_stat = self._mk_player("Pos Stat Guard", date(2000, 1, 5), "ENG", opta_key="op_pos")
        p_ref = self._mk_player("Ref Played", date(2000, 1, 6), "ENG", opta_key="op_ref91")

        for m_row, pid, okey in (
            (m1, p_played, "op_gen"),
            (m1, p_florent, "op_florent"),
            (m2, p_hijack, "op_hjk"),
            (m2, p_shot_hijack, "op_shjk"),
            (m1, p_bench_yc, "op_byc"),
            (m1, p_del_ev, "op_del"),
            (m1, p_pos_stat, "op_pos"),
        ):
            self.db.execute(
                "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter) VALUES (%s,%s,%s,%s,false)",
                (sid, m_row, t_h, pid),
            )
            self.db.execute(
                "INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, position, minutes_played, sub_on_minute, sub_off_minute, opta_player_key) VALUES (%s,%s,%s,%s,'Substitute',0,0,0,%s)",
                (sid, m_row, t_h, pid, okey),
            )
            self.db.execute(
                "INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played) VALUES (%s,%s,%s,%s,90)",
                (sid, m_row, t_h, pid),
            )

        # Actions & events:
        # p_played: real on-pitch pass (type_code=1) + PlayerOn (19) with attested source_player_key -> MUST HEAL old.minutes_played = 90!
        self.db.execute(
            "INSERT INTO core.match_actions(season_id, match_id, ordinal, team_id, player_id, type_code, minute, event_id, source_player_key) VALUES (%s,%s,1,%s,%s,1,20,9101,'op_gen'),(%s,%s,2,%s,%s,19,20,9102,'op_gen')",
            (sid, m1, t_h, p_played, sid, m1, t_h, p_played),
        )
        # p_florent: pre-Phase-2 hijacked action (source_player_key IS NULL) that ACTUALLY belongs to p_reshat in events_UECL.parquet!
        # Replay MUST move 9103 to p_reshat AND purge Florent's phantom 90-min PMS (NEVER heal Florent to 90!)!
        self.db.execute(
            "INSERT INTO core.match_actions(season_id, match_id, ordinal, team_id, player_id, type_code, minute, event_id, source_player_key) VALUES (%s,%s,3,%s,%s,1,30,9103,NULL)",
            (sid, m1, t_h, p_florent),
        )
        # p_hijack (on m2): on-pitch action with DIFFERENT source_player_key -> MUST VETO heal & purge!
        self.db.execute(
            "INSERT INTO core.match_actions(season_id, match_id, ordinal, team_id, player_id, type_code, minute, event_id, source_player_key) VALUES (%s,%s,4,%s,%s,1,25,9104,'op_OTHER_PLAYER')",
            (sid, m2, t_h, p_hijack),
        )
        # p_shot_hijack (on m2, un-replayed): hijacked core.shots row with ZERO match_actions -> MUST FAIL CLOSED (NEVER heal to 90!)!
        self.db.execute(
            "INSERT INTO core.shots(season_id, match_id, team_id, shot_no, player_id, provider_shot_key, minute, x, y, outcome) VALUES (%s,%s,%s,1,%s,'91009',44,92.0,34.0,'saved')",
            (sid, m2, t_h, p_shot_hijack),
        )
        # p_bench_yc: ONLY card action (type_code=17) + yellow_card event -> MUST PURGE pms & PRESERVE event+action!
        self.db.execute(
            "INSERT INTO core.match_actions(season_id, match_id, ordinal, team_id, player_id, type_code, minute, event_id, source_player_key) VALUES (%s,%s,5,%s,%s,17,75,9105,'op_byc')",
            (sid, m1, t_h, p_bench_yc),
        )
        self.db.execute(
            "INSERT INTO core.match_events(season_id, match_id, team_id, seq, event_type, minute, player_id) VALUES (%s,%s,%s,1,'yellow_card',75,%s)",
            (sid, m1, t_h, p_bench_yc),
        )
        # p_del_ev: ONLY DeletedEvent action (type_code=43) -> MUST PURGE pms!
        self.db.execute(
            "INSERT INTO core.match_actions(season_id, match_id, ordinal, team_id, player_id, type_code, minute, event_id, source_player_key) VALUES (%s,%s,6,%s,%s,43,80,9106,'op_del')",
            (sid, m1, t_h, p_del_ev),
        )
        # p_pos_stat: ONLY DeletedEvent action (type_code=43), YET totalScoringAtt=1 in parquet -> MUST FAIL CLOSED!
        self.db.execute(
            "INSERT INTO core.match_actions(season_id, match_id, ordinal, team_id, player_id, type_code, minute, event_id, source_player_key) VALUES (%s,%s,7,%s,%s,43,81,9107,'op_pos')",
            (sid, m1, t_h, p_pos_stat),
        )

        run_id = self._mk_power_run(sid, "pn91_run")
        for pid in (p_played, p_florent, p_bench_yc, p_del_ev):
            self.db.execute(
                "INSERT INTO agg.player_match_grades(season_id, match_id, player_id, award_season, team_id, role, minutes, z, first_z, run_id) VALUES (%s,%s,%s,%s,%s,'midfielder',90,0.5,0.5,%s)",
                (sid, m1, pid, sid, t_h, run_id),
            )

        with tempfile.TemporaryDirectory(prefix="pn91_") as td:
            td_p = Path(td)
            lu = _empty_lu_dict()
            _append_lu_match(lu, "om_91", "ot_h91", "ot_a91", [
                ("op_ref91", "Ref Played", 1, True, 90.0, 0.0, "Goalkeeper"),
                ("op_reshat", "Reshat Ramadani", 6, True, 90.0, 0.0, "Midfielder"),
                ("op_gen", "Genuine Played", 14, False, 0.0, 0.0, "Substitute"),
                ("op_florent", "Florent Ramadani", 24, False, 0.0, 0.0, "Substitute"),
                ("op_byc", "Bench Yellow", 16, False, 0.0, 0.0, "Substitute"),
                ("op_del", "Deleted Event Sub", 17, False, 0.0, 0.0, "Substitute"),
                ("op_pos", "Pos Stat Guard", 18, False, 0.0, 0.0, "Substitute"),
            ])
            _append_lu_match(lu, "om_91_m2", "ot_h91", "ot_a91", [
                ("op_ref91", "Ref Played", 1, True, 90.0, 0.0, "Goalkeeper"),
                ("op_hjk", "Hijack Guard", 15, False, 0.0, 0.0, "Substitute"),
                ("op_shjk", "Shot Hijack Guard", 19, False, 0.0, 0.0, "Substitute"),
            ])
            lu_path = _write_parquet(td_p / "opta_lineups.parquet", lu)
            ps_path = _write_parquet(td_p / "opta_player_stats.parquet", {
                "match_id": ["om_91"] * 7 + ["om_91_m2"] * 3,
                "team_id": ["ot_h91"] * 10,
                "player_id": ["op_ref91", "op_reshat", "op_gen", "op_florent", "op_byc", "op_del", "op_pos", "op_ref91", "op_hjk", "op_shjk"],
                "minsPlayed": [90.0, 90.0, None, None, None, None, None, 90.0, None, None],
                "touches": [40.0, 60.0, None, None, None, None, None, 40.0, None, None],
                "yellowCard": [0.0, 0.0, None, None, 1.0, None, None, 0.0, None, None],
                "totalScoringAtt": [0.0, 0.0, None, None, None, None, 1.0, 0.0, None, None],
            })
            _write_parquet(td_p / "events_UECL.parquet", {
                "match_id": ["om_91"] * 7,
                "team_id": ["ot_h91"] * 7,
                "player_id": ["op_gen", "op_gen", "op_reshat", "op_byc", "op_del", "op_pos", "op_hist_old"],
                "event_id": [9101, 9102, 9103, 9105, 9106, 9107, 9108],
                "type_id": [1, 19, 1, 17, 43, 43, 1],
                "period_id": [1, 1, 1, 2, 2, 2, 1],
                "minute": [20, 20, 30, 75, 80, 81, 10],
                "second": [0, 0, 0, 0, 0, 0, 0],
                "outcome": [1, 1, 1, 1, 1, 1, 1],
                "x": [50.0] * 7,
                "y": [50.0] * 7,
            })

            # Execute under real split production roles (vega_collect + vega_calc)!
            with psycopg.connect(DSN, autocommit=True) as collect_c, psycopg.connect(DSN, autocommit=True) as calc_c:
                collect_c.execute("SET ROLE vega_collect")
                calc_c.execute("SET ROLE vega_calc")
                dry = purge_phantom_pms(collect_c, ps_path, opta_lineups_path=lu_path, scratch_dir=td_p, calc_conn=calc_c, dry_run=True)
                self.assertEqual(dry["purged"], 3, dry)
                self.assertEqual(dry["healed_on_pitch_actions"], 1, dry)
                self.assertEqual(dry["deferred_has_actions"], 2, dry)

                live = purge_phantom_pms(collect_c, ps_path, opta_lineups_path=lu_path, scratch_dir=td_p, calc_conn=calc_c, dry_run=False)
                self.assertEqual(live["purged"], 3, live)
                self.assertEqual(live["healed_on_pitch_actions"], 1, live)
                self.assertEqual(live["deferred_has_actions"], 2, live)
                self.assertEqual(live["agg_rows_deleted"], 3, live)

            # p_played healed to 90 and PMS+agg preserved!
            self.assertEqual(self.db.execute("SELECT minutes_played FROM core.opta_lineup_details WHERE match_id=%s AND player_id=%s", (m1, p_played)).fetchone()[0], 90)
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.player_match_stats WHERE match_id=%s AND player_id=%s", (m1, p_played)).fetchone()[0], 1)
            self.assertEqual(self.db.execute("SELECT count(*) FROM agg.player_match_grades WHERE match_id=%s AND player_id=%s", (m1, p_played)).fetchone()[0], 1)

            # Historical is_current=false alias action (9108) MUST remain resolved to p_hist_alias (NOT NULL!)
            self.assertEqual(self.db.execute("SELECT player_id FROM core.match_actions WHERE match_id=%s AND event_id=9108", (m1,)).fetchone()[0], p_hist_alias)

            # p_florent: hijacked action 9103 moved to p_reshat, Florent's phantom PMS + agg PURGED, old.minutes_played STILL 0!
            self.assertEqual(self.db.execute("SELECT player_id FROM core.match_actions WHERE match_id=%s AND event_id=9103", (m1,)).fetchone()[0], p_reshat)
            self.assertEqual(self.db.execute("SELECT minutes_played FROM core.opta_lineup_details WHERE match_id=%s AND player_id=%s", (m1, p_florent)).fetchone()[0], 0)
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.player_match_stats WHERE match_id=%s AND player_id=%s", (m1, p_florent)).fetchone()[0], 0)

            # p_hijack (m2), p_shot_hijack (m2), and p_pos_stat (m1) untouched (0% FP — NEVER heal un-replayed shot hijack!)
            self.assertEqual(self.db.execute("SELECT minutes_played FROM core.opta_lineup_details WHERE match_id=%s AND player_id=%s", (m2, p_hijack)).fetchone()[0], 0)
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.player_match_stats WHERE match_id=%s AND player_id=%s", (m2, p_hijack)).fetchone()[0], 1)
            self.assertEqual(self.db.execute("SELECT minutes_played FROM core.opta_lineup_details WHERE match_id=%s AND player_id=%s", (m2, p_shot_hijack)).fetchone()[0], 0)
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.player_match_stats WHERE match_id=%s AND player_id=%s", (m2, p_shot_hijack)).fetchone()[0], 1)
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.player_match_stats WHERE match_id=%s AND player_id=%s", (m1, p_pos_stat)).fetchone()[0], 1)

            # p_bench_yc & p_del_ev PMS + agg purged, bench yellow_card event & action PRESERVED!
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.player_match_stats WHERE match_id=%s AND player_id IN (%s,%s)", (m1, p_bench_yc, p_del_ev)).fetchone()[0], 0)
            self.assertEqual(self.db.execute("SELECT count(*) FROM agg.player_match_grades WHERE match_id=%s AND player_id IN (%s,%s)", (m1, p_bench_yc, p_del_ev)).fetchone()[0], 0)
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.match_events WHERE match_id=%s AND player_id=%s AND event_type='yellow_card'", (m1, p_bench_yc)).fetchone()[0], 1)
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.match_actions WHERE match_id=%s AND player_id=%s AND type_code=17", (m1, p_bench_yc)).fetchone()[0], 1)

            # Preventive ingest test: load_player_stats with minsPlayed=85 heals old.minutes_played=0 for p_ing ONLY,
            # and MUST NOT touch unrelated teammate p_unused_tm who has pre-existing phantom PMS=90 (P2 #3)!
            p_ing = self._mk_player("Ingest Sync Player", date(2001, 2, 2), "ENG", opta_key="op_ingsync")
            p_unused_tm = self._mk_player("Unused Teammate Guard", date(2001, 3, 3), "ENG", opta_key="op_unused_tm")
            self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter) VALUES (%s,%s,%s,%s,true),(%s,%s,%s,%s,false)", (sid, m1, t_h, p_ing, sid, m1, t_h, p_unused_tm))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, position, minutes_played, opta_player_key) VALUES (%s,%s,%s,%s,'Midfielder',0,'op_ingsync'),(%s,%s,%s,%s,'Substitute',0,'op_unused_tm')", (sid, m1, t_h, p_ing, sid, m1, t_h, p_unused_tm))
            self.db.execute("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played) VALUES (%s,%s,%s,%s,90)", (sid, m1, t_h, p_unused_tm))
            ps_ing = _write_parquet(td_p / "ps_ing.parquet", {
                "match_id": ["om_91"],
                "team_id": ["ot_h91"],
                "player_id": ["op_ingsync"],
                "position": ["Midfielder"],
                "minsPlayed": [85.0],
                "touches": [50.0],
            })
            load_player_stats(self.db, ps_ing, {}, set())
            self.assertEqual(
                self.db.execute("SELECT minutes_played FROM core.opta_lineup_details WHERE match_id=%s AND player_id=%s", (m1, p_ing)).fetchone()[0],
                85,
            )
            self.assertEqual(
                self.db.execute("SELECT minutes_played FROM core.opta_lineup_details WHERE match_id=%s AND player_id=%s", (m1, p_unused_tm)).fetchone()[0],
                0,
            )

    # ------------------------------------------------------------------
    # PN-92A: Same-shirt PitchAPI duplicate player merges + strict zero-FP guards
    # ------------------------------------------------------------------
    def test_pn92a_pitchapi_same_shirt_duplicate_merge_and_guards(self):
        self._reset_data()
        self._seed_world()
        from vega.panna.ownership import repair_pitchapi_lineup_duplicates
        from vega.store import Store

        sid = 2025
        _, ed = self._mk_comp_ed("Serie A", "ARG", "Serie_A", sid)
        t_h = self._mk_team("Fiorentina", "ARG", "ot_fio", pitch_key="t_fio")
        t_a = self._mk_team("Opponent", "ARG", "ot_opp92", pitch_key="t_opp92")

        # 2 dual-linked Opta-owned matches with exact 11 formation_place starters
        m1 = self._mk_match(ed, sid, t_h, t_a, date(2025, 8, 20), "om_92a_1", pitch_key="m_92a_1")
        m2 = self._mk_match(ed, sid, t_h, t_a, date(2025, 8, 27), "om_92a_2", pitch_key="m_92a_2")
        m3 = self._mk_match(ed, sid, t_h, t_a, date(2025, 9, 3), "om_92a_3", pitch_key="m_92a_3")

        # 9 shared filler starters per match (slots 3..11) + 2 test slots (1 & 2)
        fillers = []
        for idx in range(3, 12):
            fp = self._mk_player(f"Filler {idx}", date(1997, 1, idx), "ARG", opta_key=f"op_f92_{idx}")
            fillers.append((fp, f"op_f92_{idx}", idx))

        # True Dup #1: Matías Moreno ({pitchapi, tm}) vs M. Moreno ({pitchapi, opta}) on shirt 22 (same DOB) -> MUST MERGE!
        p_moreno_pa = self._mk_player("Matías Moreno", date(2003, 9, 24), "ARG", pitch_key="p_mor_1", tm_key="tm_mor")
        p_moreno_op = self._mk_player("M. Moreno", date(2003, 9, 24), "ARG", pitch_key="p_mor_2", opta_key="op_mor")

        # True Dup #2: Dia Saba ({pitchapi, tm}) vs Diaa Sabi'a ({pitchapi, opta}) transliteration on shirt 91 (2 matches, same DOB) -> MUST MERGE!
        p_saba_pa = self._mk_player("Dia Saba", date(1992, 11, 18), "ISR", pitch_key="p_saba_1", tm_key="tm_saba")
        p_saba_op = self._mk_player("Diaa Sabi'a", date(1992, 11, 18), "ISR", pitch_key="p_saba_2", opta_key="op_saba")

        # Guard #1: Twins Bung Hua Freimann ({pitchapi, opta}) vs Bung Meng Freimann ({pitchapi, opta}) -> BOTH have opta -> NEVER MERGE!
        p_twin1 = self._mk_player("Bung Hua Freimann", None, "SUI", pitch_key="p_tw1", opta_key="op_tw1")
        p_twin2 = self._mk_player("Bung Meng Freimann", None, "SUI", pitch_key="p_tw2", opta_key="op_tw2")

        # Guard #2: Conflicting TM keys -> NEVER MERGE!
        p_tm1 = self._mk_player("Alex Silva", None, "BRA", pitch_key="p_tm1", tm_key="tm_111")
        p_tm2 = self._mk_player("A. Silva", None, "BRA", pitch_key="p_tm2", tm_key="tm_222", opta_key="op_tm2")

        # Guard #3: Conflicting DOBs -> NEVER MERGE!
        p_dob1 = self._mk_player("Miguel Maga", date(1999, 4, 19), "POR", pitch_key="p_dob1")
        p_dob2 = self._mk_player("Maga", date(2002, 11, 16), "BRA", pitch_key="p_dob2", opta_key="op_dob2")

        # Guard #4: Distinct full first names on 1 match (Tolu Ladapo vs Freddie Ladapo) -> NEVER MERGE!
        p_lad1 = self._mk_player("Tolu Ladapo", None, "ENG", pitch_key="p_lad1")
        p_lad2 = self._mk_player("Freddie Ladapo", date(1993, 2, 1), "ENG", pitch_key="p_lad2", opta_key="op_lad2")

        # Guard #5 & #6 (Round 2 P0-1): SINGLE-Opta same-DOB twins (only ONE twin holds an Opta key!) -> NEVER MERGE!
        p_mur1 = self._mk_player("Jacob Murphy", date(1995, 2, 24), "ENG", pitch_key="p_mur1")
        p_mur2 = self._mk_player("Josh Murphy", date(1995, 2, 24), "ENG", pitch_key="p_mur2", opta_key="op_mur2")
        p_frm1 = self._mk_player("Bung Hua Freimann", date(2005, 3, 1), "SUI", pitch_key="p_frm1")
        p_frm2 = self._mk_player("Bung Meng Freimann", date(2005, 3, 1), "SUI", pitch_key="p_frm2", opta_key="op_frm2")

        # Populate m1 & m2: fillers (3..11) + p_moreno_op (fp=1, sh=22) + p_saba_op (fp=2, sh=91) + dup PitchAPI rows (old IS NULL!)
        for m in (m1, m2):
            for fp, fkey, fidx in fillers:
                self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (%s,%s,%s,%s,true,%s)", (sid, m, t_h, fp, fidx))
                self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, position, formation_place, minutes_played, opta_player_key) VALUES (%s,%s,%s,%s,'Defender',%s,90,%s)", (sid, m, t_h, fp, fidx, fkey))
            for pid_op, okey, fp_n, sh, pid_pa in (
                (p_moreno_op, "op_mor", 1, 22, p_moreno_pa),
                (p_saba_op, "op_saba", 2, 91, p_saba_pa),
            ):
                self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (%s,%s,%s,%s,true,%s),(%s,%s,%s,%s,true,%s)", (sid, m, t_h, pid_op, sh, sid, m, t_h, pid_pa, sh))
                self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, position, formation_place, minutes_played, opta_player_key) VALUES (%s,%s,%s,%s,'Defender',%s,90,%s)", (sid, m, t_h, pid_op, fp_n, okey))
                self.db.execute("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played) VALUES (%s,%s,%s,%s,90),(%s,%s,%s,%s,90)", (sid, m, t_h, pid_op, sid, m, t_h, pid_pa))

        # Populate m3 with ALL 6 guard pairs (incl. single-Opta same-DOB twins!) on an exact11_fp match -> ZERO should merge!
        for fp, fkey, fidx in fillers[:5]:
            self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (%s,%s,%s,%s,true,%s)", (sid, m3, t_h, fp, fidx))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, position, formation_place, minutes_played, opta_player_key) VALUES (%s,%s,%s,%s,'Defender',%s,90,%s)", (sid, m3, t_h, fp, fidx, fkey))
        for fp_n, sh, pid_op, okey, pid_pa in (
            (1, 31, p_twin2, "op_tw2", p_twin1),
            (2, 32, p_tm2, "op_tm2", p_tm1),
            (8, 35, p_mur2, "op_mur2", p_mur1),
            (9, 36, p_frm2, "op_frm2", p_frm1),
            (10, 33, p_dob2, "op_dob2", p_dob1),
            (11, 34, p_lad2, "op_lad2", p_lad1),
        ):
            self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (%s,%s,%s,%s,true,%s),(%s,%s,%s,%s,true,%s)", (sid, m3, t_h, pid_op, sh, sid, m3, t_h, pid_pa, sh))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, position, formation_place, minutes_played, opta_player_key) VALUES (%s,%s,%s,%s,'Midfielder',%s,90,%s)", (sid, m3, t_h, pid_op, fp_n, okey))

        # Round 1 audit regression fixtures for PN-92A (P0 #1, P0 #5, P0 #6, P1 #3):
        # 1. Profile metadata coalescing across survivor & loser regardless of merge direction
        self.db.execute("UPDATE core.players SET height_cm = 186, short_name = 'M. Moreno' WHERE id = %s", (p_moreno_pa,))
        self.db.execute("UPDATE core.players SET preferred_foot = 'right' WHERE id = %s", (p_moreno_op,))
        # 2. Colliding agg.player_match_grades with TWO DIFFERENT run_ids (must NOT UniqueViolation; keep earliest first_z!)
        run_a = self._mk_power_run(sid, "pn92a_run_a")
        run_b = self._mk_power_run(sid, "pn92a_run_b")
        self.db.execute(
            """INSERT INTO agg.player_match_grades(season_id, match_id, player_id, award_season, team_id, role, minutes, z, first_z, graded_at, run_id)
               VALUES (%s,%s,%s,%s,%s,'defender',90,0.4,0.25,'2025-08-21T00:00:00Z',%s),
                      (%s,%s,%s,%s,%s,'defender',90,0.8,0.75,'2025-08-22T00:00:00Z',%s)""",
            (sid, m1, p_moreno_pa, sid, t_h, run_a, sid, m1, p_moreno_op, sid, t_h, run_b),
        )
        # 3. Additional agg.* tables referencing both p_moreno_pa and p_moreno_op (round_teams, player_list_editions, player_similar)
        self.db.execute(
            """INSERT INTO agg.league_rounds(competition_season_id, round_key, season_id, label, window_start, window_end, matches, played, excused, last_match_at, status)
               VALUES (%s, 'r1', %s, 'Round 1', '2025-08-19T00:00:00Z', '2025-08-21T00:00:00Z', 1, 1, 0, '2025-08-20T20:00:00Z', 'closed')""",
            (ed, sid),
        )
        self.db.execute(
            """INSERT INTO agg.round_teams(competition_season_id, round_key, slot, line, slot_role, formation, player_id, team_id, match_id, season_id, role, minutes, z)
               VALUES (%s, 'r1', 1, 1, 'cb', '4-3-3', %s, %s, %s, %s, 'defender', 90, 0.5)""",
            (ed, p_moreno_pa, t_h, m1, sid),
        )
        self.db.execute("SELECT agg.refresh_player_list(%s)", (ed,))
        self.assertGreater(self.db.execute("SELECT count(*) FROM agg.player_list_editions WHERE player_id = %s", (p_moreno_pa,)).fetchone()[0], 0)
        calc_run_id = self.db.execute(
            "INSERT INTO agg.calc_runs(kind, model_version, status) VALUES ('similarity', 'v1', 'published') RETURNING id"
        ).fetchone()[0]
        cohort_id = self.db.execute(
            "INSERT INTO agg.cohorts(entity_type, key, label, season_id, universe, calc_run_id) VALUES ('player', 'test_c_key', 'test_c', %s, 'league', %s) RETURNING id",
            (sid, calc_run_id),
        ).fetchone()[0]
        self.db.execute(
            "INSERT INTO agg.player_similar(player_id, season_id, cohort_id, rank, similar_player_id, similarity, calc_run_id) VALUES (%s,%s,%s,1,%s,0.9,%s),(%s,%s,%s,1,%s,0.9,%s)",
            (p_moreno_pa, sid, cohort_id, fillers[0][0], calc_run_id, fillers[0][0], sid, cohort_id, p_moreno_pa, calc_run_id),
        )

        # Run under real split production roles (vega_collect + vega_calc) to verify ZERO InsufficientPrivilege (P0 #1)!
        with psycopg.connect(DSN, autocommit=True) as collect_c, psycopg.connect(DSN, autocommit=True) as calc_c:
            collect_c.execute("SET ROLE vega_collect")
            calc_c.execute("SET ROLE vega_calc")
            dry = repair_pitchapi_lineup_duplicates(collect_c, calc_conn=calc_c, dry_run=True)
            self.assertEqual(dry["pairs_merged"], 2, dry)

            live = repair_pitchapi_lineup_duplicates(collect_c, calc_conn=calc_c, dry_run=False)
            self.assertEqual(live["pairs_merged"], 2, live)

        # Verify m1 & m2 dropped to EXACT 11 starters!
        for m in (m1, m2):
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM core.lineup_players WHERE match_id=%s AND team_id=%s AND is_starter", (m, t_h)).fetchone()[0],
                11,
            )
        # Verify BOTH PitchAPI keys resolve to the SAME active survivor via api.internal_id & Store!
        surv_mor_1 = self.db.execute("SELECT api.internal_id('player', 'p_mor_1')").fetchone()[0]
        surv_mor_2 = self.db.execute("SELECT api.internal_id('player', 'p_mor_2')").fetchone()[0]
        self.assertIsNotNone(surv_mor_1)
        self.assertEqual(surv_mor_1, surv_mor_2)
        loser_mor = p_moreno_op if surv_mor_1 == p_moreno_pa else p_moreno_pa
        store = Store(self.db)
        self.assertEqual(store.resolve("player", "p_mor_1"), surv_mor_1)
        self.assertEqual(store.resolve("player", "p_mor_2"), surv_mor_1)
        # Survivor holds BOTH transfermarkt AND opta keys + coalesced profile metadata!
        provs_mor = {
            r[0] for r in self.db.execute(
                "SELECT provider FROM core.provider_ids WHERE entity_type='player' AND entity_id=%s AND is_current",
                (surv_mor_1,),
            ).fetchall()
        }
        self.assertTrue({"pitchapi", "transfermarkt", "opta"}.issubset(provs_mor), provs_mor)
        h_cm, p_ft, s_nm = self.db.execute(
            "SELECT height_cm, preferred_foot::text, short_name FROM core.players WHERE id = %s",
            (surv_mor_1,),
        ).fetchone()
        self.assertEqual(h_cm, 186)
        self.assertEqual(p_ft, "right")
        self.assertEqual(s_nm, "M. Moreno")
        # Verify ALL agg.* rows for loser were cleanly removed AND survivor kept earliest first_z (0.25) across 2 run_ids!
        self.assertEqual(self.db.execute("SELECT count(*) FROM agg.player_match_grades WHERE player_id = %s", (loser_mor,)).fetchone()[0], 0)
        surv_grade = self.db.execute("SELECT first_z FROM agg.player_match_grades WHERE season_id=%s AND match_id=%s AND player_id=%s", (sid, m1, surv_mor_1)).fetchone()
        self.assertIsNotNone(surv_grade)
        self.assertAlmostEqual(float(surv_grade[0]), 0.25, places=4)
        self.assertEqual(self.db.execute("SELECT count(*) FROM agg.round_teams WHERE player_id = %s", (loser_mor,)).fetchone()[0], 0)
        self.assertEqual(self.db.execute("SELECT count(*) FROM agg.player_list_editions WHERE player_id = %s", (loser_mor,)).fetchone()[0], 0)
        self.assertEqual(self.db.execute("SELECT count(*) FROM agg.player_similar WHERE player_id = %s OR similar_player_id = %s", (loser_mor, loser_mor)).fetchone()[0], 0)

        # Verify ALL 6 guard pairs (incl. single-Opta same-DOB twins!) stayed UNMERGED!
        for p in (p_twin1, p_twin2, p_tm1, p_tm2, p_dob1, p_dob2, p_lad1, p_lad2, p_mur1, p_mur2, p_frm1, p_frm2):
            self.assertIsNone(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p,)).fetchone()[0], p)
        from vega.panna.ownership import _pitchapi_dup_names_compatible
        self.assertFalse(_pitchapi_dup_names_compatible("Hamit Altintop", "Halil Altintop", same_sh=2, same_country_or_null=True, dobs_match_exact=True))
        self.assertFalse(_pitchapi_dup_names_compatible("Jurrien Timber", "Quinten Timber", same_sh=2, same_country_or_null=True, dobs_match_exact=True))
        self.assertFalse(_pitchapi_dup_names_compatible("Daniele Verde", "Davide Verde", same_sh=1, same_country_or_null=True, dobs_match_exact=True))
        self.assertFalse(_pitchapi_dup_names_compatible("Kang-In Lee", "Kang-Hee Lee", same_sh=1, same_country_or_null=True, dobs_match_exact=True))
        self.assertFalse(_pitchapi_dup_names_compatible("Heung-Min Son", "Heung-Jun Son", same_sh=1, same_country_or_null=True, dobs_match_exact=True))
        self.assertFalse(_pitchapi_dup_names_compatible("José Luis García", "José Antonio García", same_sh=2, same_country_or_null=True, dobs_match_exact=True))
        self.assertTrue(_pitchapi_dup_names_compatible("Georgiy Sudakov", "Heorhiy Sudakov", same_sh=1, same_country_or_null=True, dobs_match_exact=True))
        self.assertTrue(_pitchapi_dup_names_compatible("Alex Silva", "Alexander Silva", same_sh=2, same_country_or_null=True, dobs_match_exact=True))
        self.assertTrue(_pitchapi_dup_names_compatible("Aleksandar Mitrovic", "Alexander Mitrovic", same_sh=2, same_country_or_null=True, dobs_match_exact=True))
        self.assertTrue(_pitchapi_dup_names_compatible("Warren Shavy", "Shavy Babicka", same_sh=3, same_country_or_null=True, dobs_match_exact=False))

    # ------------------------------------------------------------------
    # PN-92B: Stale PitchAPI forecast pruning, Opta-only OVER11_GHOST_HAS_ACTIONS replay, & ingest prevention
    # ------------------------------------------------------------------
    def test_pn92b_over11_forecast_prune_opta_replay_and_ingest_prevention(self):
        self._reset_data()
        self._seed_world()
        from vega.panna.reconcile import repair_opta_over11_starters
        from vega.panna.ingest import load_lineups, load_events

        sid = 2025
        _, ed_pa = self._mk_comp_ed("Brasileirão", "BRA", "Brazil_Serie_A", sid)
        _, ed_intl = self._mk_comp_ed("International", "BLR", "International", sid)
        _, ed_bih = self._mk_comp_ed("Bosnian Premier", "BIH", "Bosnian_Premier", sid)

        t_fla = self._mk_team("Flamengo", "BRA", "ot_fla", pitch_key="t_fla")
        t_opp_b = self._mk_team("Palmeiras", "BRA", "ot_pal", pitch_key="t_pal")
        t_blr = self._mk_team("Belarus", "BLR", "ot_blr", is_national=True)
        t_kaz = self._mk_team("Kazakhstan", "KAZ", "ot_kaz", is_national=True)
        t_pos = self._mk_team("HSK Posusje", "BIH", "ot_pos")
        t_sar = self._mk_team("FK Sarajevo", "BIH", "ot_sar")

        # 1. Dual PitchAPI+Opta forecast match (Flamengo pattern + P0 #8 guards):
        #    11 exact fp starters + 1 zero-fact forecast + 1 wrong-player pms-only + 1 event-bearing row
        #    + 1 PitchAPI-only player (no Opta key) with PMS (MUST DEMOTE, NOT delete PMS!)
        #    + 1 player with core.player_heatmaps extra PitchAPI fact (MUST DEMOTE, NOT delete!)
        m_fla = self._mk_match(ed_pa, sid, t_fla, t_opp_b, date(2025, 10, 10), "om_fla", pitch_key="m_fla")
        fla_11 = self._mk_11_starters(sid, m_fla, t_fla, "fla", emit_fp=True, stamp_okey=True)
        p_fc_zero = self._mk_player("Agustín Rossi", date(1995, 8, 21), "ARG", pitch_key="p_rossi", opta_key="op_rossi")
        p_fc_pms = self._mk_player("Gonzalo Plata", date(2000, 11, 1), "BRA", pitch_key="p_plata", opta_key="op_plata")
        p_fc_ev = self._mk_player("Alex Sandro", date(1991, 1, 26), "BRA", pitch_key="p_asandro", opta_key="op_asandro")
        p_fc_nopta = self._mk_player("PitchOnly NoOpta", date(1996, 4, 4), "BRA", pitch_key="p_nopta")
        p_fc_hm = self._mk_player("Heatmap ExtraFact", date(1997, 5, 5), "BRA", pitch_key="p_fchm", opta_key="op_fchm")
        for pid in (p_fc_zero, p_fc_pms, p_fc_ev, p_fc_nopta, p_fc_hm):
            self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (%s,%s,%s,%s,true,99)", (sid, m_fla, t_fla, pid))
        self.db.execute("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played) VALUES (%s,%s,%s,%s,90),(%s,%s,%s,%s,90)", (sid, m_fla, t_fla, p_fc_pms, sid, m_fla, t_fla, p_fc_nopta))
        self.db.execute("INSERT INTO core.match_events(season_id, match_id, team_id, seq, event_type, minute, player_id) VALUES (%s,%s,%s,1,'yellow_card',88,%s)", (sid, m_fla, t_fla, p_fc_ev))
        self.db.execute("INSERT INTO core.player_heatmaps(season_id, match_id, team_id, player_id, actions) VALUES (%s,%s,%s,%s,12)", (sid, m_fla, t_fla, p_fc_hm))

        # 2. Opta-only hijacked ghost with stale match_actions (Belarus / Dawid Błanik pattern!)
        m_blr = self._mk_match(ed_intl, sid, t_blr, t_kaz, date(2025, 6, 5), "om_blr")
        blr_11 = self._mk_11_starters(sid, m_blr, t_blr, "blr", emit_fp=False, stamp_okey=True)
        p_blanik = self._mk_player("Dawid Błanik", date(1997, 4, 15), "POL", opta_key="op_blanik")
        self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (%s,%s,%s,%s,true,0)", (sid, m_blr, t_blr, p_blanik))
        self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played, opta_player_key) VALUES (%s,%s,%s,%s,90,NULL)", (sid, m_blr, t_blr, p_blanik))
        self.db.execute("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played) VALUES (%s,%s,%s,%s,90)", (sid, m_blr, t_blr, p_blanik))
        # Stale pre-Phase-2 action on Błanik that actually belongs to blr_11[0] in events_International.parquet!
        self.db.execute("INSERT INTO core.match_actions(season_id, match_id, ordinal, team_id, player_id, type_code, minute, event_id, source_player_key) VALUES (%s,%s,1,%s,%s,1,14,77001,NULL)", (sid, m_blr, t_blr, p_blanik))

        # 3. Opta-only real substitute marked starter with substitution event (Bosnia / Dario Pavković pattern!)
        m_bih = self._mk_match(ed_bih, sid, t_pos, t_sar, date(2025, 5, 10), "om_bih")
        bih_11 = self._mk_11_starters(sid, m_bih, t_pos, "bih", emit_fp=False, stamp_okey=True)
        p_pavk = self._mk_player("Dario Pavković", date(1994, 6, 1), "BIH", opta_key="op_pavk")
        self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (%s,%s,%s,%s,true,0)", (sid, m_bih, t_pos, p_pavk))
        self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played, opta_player_key) VALUES (%s,%s,%s,%s,31,NULL)", (sid, m_bih, t_pos, p_pavk))
        self.db.execute("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played) VALUES (%s,%s,%s,%s,31)", (sid, m_bih, t_pos, p_pavk))
        self.db.execute("INSERT INTO core.match_events(season_id, match_id, team_id, seq, event_type, minute, player_id, related_player_id) VALUES (%s,%s,%s,1,'substitution',59,%s,%s)", (sid, m_bih, t_pos, p_pavk, bih_11[0][0]))

        # 4. P0 #7 regression: Opta-only hijacked `substitution` event on a Case B ghost!
        #    opta_events.parquet replay MUST re-attribute the sub event to p_real_sub2 and PURGE p_hjk_sub!
        m_bih_hjk = self._mk_match(ed_bih, sid, t_pos, t_sar, date(2025, 5, 17), "om_bih_hjk")
        bih2_11 = self._mk_11_starters(sid, m_bih_hjk, t_pos, "bih2", emit_fp=False, stamp_okey=True)
        p_hjk_sub = self._mk_player("Hijacked Sub Ghost", date(1995, 7, 7), "BIH", opta_key="op_hjk_sub")
        p_real_sub2 = self._mk_player("Real Bench Sub", date(1996, 8, 8), "BIH", opta_key="op_real_sub2")
        self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (%s,%s,%s,%s,true,0),(%s,%s,%s,%s,false,20)", (sid, m_bih_hjk, t_pos, p_hjk_sub, sid, m_bih_hjk, t_pos, p_real_sub2))
        self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played, opta_player_key) VALUES (%s,%s,%s,%s,15,NULL)", (sid, m_bih_hjk, t_pos, p_hjk_sub))
        self.db.execute("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played) VALUES (%s,%s,%s,%s,15)", (sid, m_bih_hjk, t_pos, p_hjk_sub))
        self.db.execute("INSERT INTO core.match_events(season_id, match_id, team_id, seq, event_type, minute, player_id, related_player_id) VALUES (%s,%s,%s,1,'substitution',75,%s,%s)", (sid, m_bih_hjk, t_pos, p_hjk_sub, bih2_11[0][0]))

        # 4b. Round 2 P1-1 regression: Opta-only ghost with DB substitution event when opta_events.parquet LACKS omid!
        #     MUST fail closed to deferred_has_actions (NEVER flip un-replayed DB substitution event!)
        m_bih_noev = self._mk_match(ed_bih, sid, t_pos, t_sar, date(2025, 5, 24), "om_bih_noev")
        bih3_11 = self._mk_11_starters(sid, m_bih_noev, t_pos, "bih3", emit_fp=False, stamp_okey=True)
        p_noev_sub = self._mk_player("Unreplayed Sub Ghost", date(1996, 9, 9), "BIH", opta_key="op_noev_sub")
        self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (%s,%s,%s,%s,true,0)", (sid, m_bih_noev, t_pos, p_noev_sub))
        self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played, opta_player_key) VALUES (%s,%s,%s,%s,10,NULL)", (sid, m_bih_noev, t_pos, p_noev_sub))
        self.db.execute("INSERT INTO core.match_events(season_id, match_id, team_id, seq, event_type, minute, player_id, related_player_id) VALUES (%s,%s,%s,1,'substitution',80,%s,%s)", (sid, m_bih_noev, t_pos, p_noev_sub, bih3_11[0][0]))

        with tempfile.TemporaryDirectory(prefix="pn92b_") as td:
            td_p = Path(td)
            lu = _empty_lu_dict()
            _append_lu_match(lu, "om_fla", "ot_fla", "ot_pal", [(ok, f"Fla {i}", sh, True, 90.0, 0.0, "Defender") for i, (_p, ok, sh) in enumerate(fla_11, 1)], emit_formation_place=True)
            _append_lu_match(lu, "om_blr", "ot_blr", "ot_kaz", [(ok, f"Blr {i}", 0, True, 90.0, 0.0, "") for i, (_p, ok, _sh) in enumerate(blr_11, 1)], emit_formation_place=False)
            _append_lu_match(lu, "om_bih", "ot_pos", "ot_sar", [(ok, f"Bih {i}", 0, True, 90.0, 0.0, "") for i, (_p, ok, _sh) in enumerate(bih_11, 1)], emit_formation_place=False)
            _append_lu_match(lu, "om_bih_hjk", "ot_pos", "ot_sar", [(ok, f"Bih2 {i}", 0, True, 90.0, 0.0, "") for i, (_p, ok, _sh) in enumerate(bih2_11, 1)], emit_formation_place=False)
            _append_lu_match(lu, "om_bih_noev", "ot_pos", "ot_sar", [(ok, f"Bih3 {i}", 0, True, 90.0, 0.0, "") for i, (_p, ok, _sh) in enumerate(bih3_11, 1)], emit_formation_place=False)
            lu_path = _write_parquet(td_p / "opta_lineups.parquet", lu)
            ps_path = _write_parquet(td_p / "opta_player_stats.parquet", {
                "match_id": ["om_fla", "om_blr", "om_bih", "om_bih_hjk", "om_bih_noev"],
                "team_id": ["ot_fla", "ot_blr", "ot_pos", "ot_pos", "ot_pos"],
                "player_id": [fla_11[0][1], blr_11[0][1], bih_11[0][1], bih2_11[0][1], bih3_11[0][1]],
                "minsPlayed": [90.0, 90.0, 90.0, 90.0, 90.0],
                "touches": [40.0, 40.0, 40.0, 40.0, 40.0],
            })
            _write_parquet(td_p / "opta_events.parquet", {
                "match_id": ["om_bih", "om_bih_hjk"],
                "team_id": ["ot_pos", "ot_pos"],
                "player_id": [None, None],
                "assist_player_id": [None, None],
                "player_on_id": ["op_pavk", "op_real_sub2"],
                "player_off_id": [bih_11[0][1], bih2_11[0][1]],
                "event_type": ["substitution", "substitution"],
                "minute": [59.0, 75.0],
                "second": [0.0, 0.0],
            })
            _write_parquet(td_p / "events_International.parquet", {
                "match_id": ["om_blr"],
                "team_id": ["ot_blr"],
                "player_id": [blr_11[0][1]],
                "event_id": [77001],
                "type_id": [1],
                "period_id": [1],
                "minute": [14],
                "second": [0],
                "outcome": [1],
                "x": [45.0],
                "y": [50.0],
            })

            # Run BOTH dry_run=True and dry_run=False under split roles (vega_collect + vega_calc) and assert exact parity!
            with psycopg.connect(DSN, autocommit=True) as collect_c, psycopg.connect(DSN, autocommit=True) as calc_c:
                collect_c.execute("SET ROLE vega_collect")
                calc_c.execute("SET ROLE vega_calc")
                dry = repair_opta_over11_starters(
                    collect_c,
                    opta_lineups_path=lu_path,
                    opta_player_stats_path=ps_path,
                    calc_conn=calc_c,
                    scratch_dir=td_p,
                    dry_run=True,
                )
                self.assertEqual(dry["status"], "ok", dry)
                res = repair_opta_over11_starters(
                    collect_c,
                    opta_lineups_path=lu_path,
                    opta_player_stats_path=ps_path,
                    calc_conn=calc_c,
                    scratch_dir=td_p,
                    dry_run=False,
                )
                self.assertEqual(res["status"], "ok", res)
                for k in (
                    "rows_flipped", "sub_on_event_flipped", "dual_forecasts_demoted",
                    "dual_forecasts_purged", "ghost_rows_purged", "deferred_has_actions",
                    "opta_replayed_matches", "matches_updated",
                ):
                    self.assertEqual(dry[k], res[k], f"dry vs live mismatch on {k}: dry={dry} live={res}")

            # 1. Flamengo: exact 11 starters! p_fc_zero & p_fc_pms purged; p_fc_ev, p_fc_nopta, p_fc_hm DEMOTED (facts PRESERVED)!
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.lineup_players WHERE match_id=%s AND team_id=%s AND is_starter", (m_fla, t_fla)).fetchone()[0], 11)
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.lineup_players WHERE match_id=%s AND player_id IN (%s,%s)", (m_fla, p_fc_zero, p_fc_pms)).fetchone()[0], 0)
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.player_match_stats WHERE match_id=%s AND player_id=%s", (m_fla, p_fc_pms)).fetchone()[0], 0)
            self.assertEqual(self.db.execute("SELECT is_starter FROM core.lineup_players WHERE match_id=%s AND player_id=%s", (m_fla, p_fc_ev)).fetchone()[0], False)
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.match_events WHERE match_id=%s AND player_id=%s", (m_fla, p_fc_ev)).fetchone()[0], 1)
            self.assertEqual(self.db.execute("SELECT is_starter FROM core.lineup_players WHERE match_id=%s AND player_id=%s", (m_fla, p_fc_nopta)).fetchone()[0], False)
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.player_match_stats WHERE match_id=%s AND player_id=%s", (m_fla, p_fc_nopta)).fetchone()[0], 1)
            self.assertEqual(self.db.execute("SELECT is_starter FROM core.lineup_players WHERE match_id=%s AND player_id=%s", (m_fla, p_fc_hm)).fetchone()[0], False)
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.player_heatmaps WHERE match_id=%s AND player_id=%s", (m_fla, p_fc_hm)).fetchone()[0], 1)

            # 2. Belarus: exact 11 starters! Action 77001 moved to blr_11[0], Błanik purged!
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.lineup_players WHERE match_id=%s AND team_id=%s AND is_starter", (m_blr, t_blr)).fetchone()[0], 11)
            self.assertEqual(self.db.execute("SELECT player_id FROM core.match_actions WHERE match_id=%s AND event_id=77001", (m_blr,)).fetchone()[0], blr_11[0][0])
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.lineup_players WHERE match_id=%s AND player_id=%s", (m_blr, p_blanik)).fetchone()[0], 0)

            # 3. Bosnia: exact 11 starters! Pavković flipped to is_starter=False and PMS + sub event PRESERVED!
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.lineup_players WHERE match_id=%s AND team_id=%s AND is_starter", (m_bih, t_pos)).fetchone()[0], 11)
            self.assertEqual(self.db.execute("SELECT is_starter FROM core.lineup_players WHERE match_id=%s AND player_id=%s", (m_bih, p_pavk)).fetchone()[0], False)
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.player_match_stats WHERE match_id=%s AND player_id=%s", (m_bih, p_pavk)).fetchone()[0], 1)

            # 4. P0 #7 Hijacked sub ghost: exact 11 starters! Sub event re-attributed to (player_id=OFF bih2_11[0], related_player_id=ON p_real_sub2) per PN-94, p_hjk_sub PURGED!
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.lineup_players WHERE match_id=%s AND team_id=%s AND is_starter", (m_bih_hjk, t_pos)).fetchone()[0], 11)
            self.assertEqual(
                self.db.execute("SELECT player_id, related_player_id FROM core.match_events WHERE match_id=%s AND event_type='substitution'", (m_bih_hjk,)).fetchone(),
                (bih2_11[0][0], p_real_sub2),
            )
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.lineup_players WHERE match_id=%s AND player_id=%s", (m_bih_hjk, p_hjk_sub)).fetchone()[0], 0)
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.player_match_stats WHERE match_id=%s AND player_id=%s", (m_bih_hjk, p_hjk_sub)).fetchone()[0], 0)

            # 4b. P1-1 Un-replayed opta_events guard: m_bih_noev MUST stay untouched & deferred (NOT flipped)!
            self.assertEqual(self.db.execute("SELECT is_starter FROM core.lineup_players WHERE match_id=%s AND player_id=%s", (m_bih_noev, p_noev_sub)).fetchone()[0], True)
            self.assertEqual(res["deferred_has_actions"], 1, res)

            # 5. Permanent ingestion prevention test #1: load_lineups prunes stale PitchAPI pre-match forecast starter,
            #    AND PRESERVES legitimate PitchAPI bench sub `is_starter=false` (P1 #6) + heatmap-bearing starter (P2-2)!
            m_ing_fc = self._mk_match(ed_pa, sid, t_fla, t_opp_b, date(2025, 11, 1), "om_ing_fc", pitch_key="m_ing_fc", families_opta=())
            p_bench_pa = self._mk_player("PitchAPI Bench Sub", date(1998, 9, 9), "BRA", pitch_key="p_bench_pa")
            self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (%s,%s,%s,%s,true,1),(%s,%s,%s,%s,false,23),(%s,%s,%s,%s,true,88)", (sid, m_ing_fc, t_fla, p_fc_zero, sid, m_ing_fc, t_fla, p_bench_pa, sid, m_ing_fc, t_fla, p_fc_hm))
            self.db.execute("INSERT INTO core.player_heatmaps(season_id, match_id, team_id, player_id, actions) VALUES (%s,%s,%s,%s,9)", (sid, m_ing_fc, t_fla, p_fc_hm))
            lu_ing = _empty_lu_dict()
            _append_lu_match(lu_ing, "om_ing_fc", "ot_fla", "ot_pal", [(ok, f"Fla {i}", sh, True, 90.0, 0.0, "Defender") for i, (_p, ok, sh) in enumerate(fla_11, 1)], emit_formation_place=True)
            load_lineups(self.db, _write_parquet(td_p / "lu_ing.parquet", lu_ing), {}, set())
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.lineup_players WHERE match_id=%s AND team_id=%s AND is_starter", (m_ing_fc, t_fla)).fetchone()[0], 11)
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.lineup_players WHERE match_id=%s AND player_id=%s", (m_ing_fc, p_fc_zero)).fetchone()[0], 0)
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.lineup_players WHERE match_id=%s AND player_id=%s AND NOT is_starter", (m_ing_fc, p_bench_pa)).fetchone()[0], 1)
            self.assertEqual(self.db.execute("SELECT is_starter FROM core.lineup_players WHERE match_id=%s AND player_id=%s", (m_ing_fc, p_fc_hm)).fetchone()[0], False)

            # 6. Permanent ingestion prevention test #2 + P1-2 sub_on fan-out guard:
            #    load_events flips Opta-only subbed-on starter AND never drops a team below 11 on duplicate NULL+non-NULL team_id sub events!
            m_ing_sub = self._mk_match(ed_bih, sid, t_pos, t_sar, date(2025, 11, 5), "om_ing_sub")
            sub_11 = self._mk_11_starters(sid, m_ing_sub, t_pos, "sub11", emit_fp=False, stamp_okey=True)
            self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (%s,%s,%s,%s,true,0)", (sid, m_ing_sub, t_pos, p_pavk))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played, opta_player_key) VALUES (%s,%s,%s,%s,20,'op_pavk')", (sid, m_ing_sub, t_pos, p_pavk))
            # Fan-out guard match: 12 starters (10 with fp 1..10, 2 without fp); fp=1 starter has BOTH team_id=t_pos and team_id=NULL sub events,
            # while both fp=NULL starters also have sub events -> flipping both would leave 10 < 11, so MUST NOT flip!
            m_ing_fan = self._mk_match(ed_bih, sid, t_pos, t_sar, date(2025, 11, 8), "om_ing_fan")
            fan_11 = self._mk_11_starters(sid, m_ing_fan, t_pos, "fan11", emit_fp=True, stamp_okey=True)
            self.db.execute("UPDATE core.opta_lineup_details SET formation_place = NULL WHERE match_id=%s AND player_id=%s", (m_ing_fan, fan_11[10][0]))
            self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (%s,%s,%s,%s,true,0)", (sid, m_ing_fan, t_pos, p_pavk))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played, opta_player_key) VALUES (%s,%s,%s,%s,20,'op_pavk')", (sid, m_ing_fan, t_pos, p_pavk))
            ev_ing = _write_parquet(td_p / "ev_ing.parquet", {
                "match_id": ["om_ing_sub", "om_ing_fan", "om_ing_fan", "om_ing_fan", "om_ing_fan"],
                "team_id": ["ot_pos", "ot_pos", None, "ot_pos", "ot_pos"],
                "player_id": [None, None, None, None, None],
                "assist_player_id": [None, None, None, None, None],
                "player_on_id": ["op_pavk", fan_11[0][1], fan_11[0][1], fan_11[10][1], "op_pavk"],
                "player_off_id": [sub_11[0][1], fan_11[1][1], fan_11[1][1], fan_11[2][1], fan_11[3][1]],
                "event_type": ["substitution"] * 5,
                "minute": [70.0, 55.0, 56.0, 60.0, 75.0],
                "second": [0.0] * 5,
            })
            load_events(self.db, ev_ing)
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.lineup_players WHERE match_id=%s AND team_id=%s AND is_starter", (m_ing_sub, t_pos)).fetchone()[0], 11)
            self.assertEqual(self.db.execute("SELECT is_starter FROM core.lineup_players WHERE match_id=%s AND player_id=%s", (m_ing_sub, p_pavk)).fetchone()[0], False)
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.lineup_players WHERE match_id=%s AND team_id=%s AND is_starter", (m_ing_fan, t_pos)).fetchone()[0], 12)

    # ------------------------------------------------------------------
    # PN-93 (GH #374 / PR #373 Codex follow-ups):
    #   (a) ingest.py unresolved match_actions alias protection
    #   (b) _replay_opta_match_facts_from_parquets partial-schema guard
    #   (c) repair_false_dob_merges frozen agg.round_teams + migrated_pm
    # ------------------------------------------------------------------
    def test_pn93_pr373_codex_followups(self):
        self._reset_data()
        self._seed_world()
        from vega.panna.ingest import load_lineups
        from vega.panna.ownership import (
            _AGG_PENDING_TAG,
            _replay_opta_match_facts_from_parquets,
            repair_false_dob_merges,
            repair_player_ownership,
        )
        from vega.panna.reconcile import repair_opta_over11_starters

        sid = 2025
        _, ed = self._mk_comp_ed("Codex League", "FRA", "Codex_League", sid)
        t_h = self._mk_team("Home Codex FC", "FRA", "ot_ch", pitch_key="t_ch")
        t_a = self._mk_team("Away Codex FC", "FRA", "ot_ca", pitch_key="t_ca")

        # --- PN-93a: ingest.py exact11_fp DELETE must NOT delete lp rows backed by unresolved Opta match_actions ---
        m_ing = self._mk_match(ed, sid, t_h, t_a, date(2025, 10, 1), "om_pn93a", pitch_key="m_pn93a", families_opta=())
        xi_a = [
            (self._mk_player(f"XI A {i}", date(1998, 2, i), "FRA", opta_key=f"op_xia_{i}"), f"op_xia_{i}", i)
            for i in range(1, 12)
        ]
        # 4 extra stale PitchAPI starters (old IS NULL):
        #   1) p_act_cur: unresolved match_action matching current Opta key -> PRESERVE & demote is_starter=False
        #   2) p_act_hist: unresolved match_action matching historical (is_current=false) Opta key -> PRESERVE & demote
        #   3) p_act_merged: unresolved match_action matching transitively merged loser's Opta key (2 hops) -> PRESERVE & demote
        #   4) p_zero_fc: truly zero-fact stale forecast -> DELETE
        p_act_cur = self._mk_player("Cur Alias Action", date(1997, 3, 1), "FRA", pitch_key="p_acur", opta_key="op_acur_now")
        p_act_hist = self._mk_player("Hist Alias Action", date(1997, 3, 2), "FRA", pitch_key="p_ahist", opta_key="op_ahist_cur")
        self.db.execute(
            "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('player','opta','op_ahist_old',%s,false)",
            (p_act_hist,),
        )
        p_act_merged = self._mk_player("Merged Root Action", date(1997, 3, 3), "FRA", pitch_key="p_amrg")
        p_mrg_mid = self._mk_player("Merged Hop1", date(1997, 3, 3), "FRA", merged_into=p_act_merged)
        p_mrg_leaf = self._mk_player("Merged Hop2", date(1997, 3, 3), "FRA", merged_into=p_mrg_mid, opta_key="op_amrg_leaf")
        self.assertIsNotNone(p_mrg_leaf)
        p_zero_fc = self._mk_player("Zero Fact Forecast", date(1997, 3, 4), "FRA", pitch_key="p_zfc")

        for pid, sh in ((p_act_cur, 21), (p_act_hist, 22), (p_act_merged, 23), (p_zero_fc, 24)):
            self.db.execute(
                "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (%s,%s,%s,%s,true,%s)",
                (sid, m_ing, t_h, pid, sh),
            )
        for ord_i, skey in enumerate(("op_acur_now", "op_ahist_old", "op_amrg_leaf"), 1):
            self.db.execute(
                """INSERT INTO core.match_actions(season_id, match_id, ordinal, team_id, player_id, type_code, minute, event_id, source_player_key)
                   VALUES (%s,%s,%s,%s,NULL,1,30,%s,%s)""",
                (sid, m_ing, ord_i, t_h, 93000 + ord_i, skey),
            )

        with tempfile.TemporaryDirectory(prefix="pn93_") as td:
            td_p = Path(td)
            lu_a = _empty_lu_dict()
            _append_lu_match(
                lu_a, "om_pn93a", "ot_ch", "ot_ca",
                [(ok, f"XI A {i}", sh, True, 90.0, 0.0, "Defender") for i, (_p, ok, sh) in enumerate(xi_a, 1)],
                emit_formation_place=True,
            )
            load_lineups(self.db, _write_parquet(td_p / "lu_pn93a.parquet", lu_a), {}, set())

            self.assertEqual(
                self.db.execute("SELECT count(*) FROM core.lineup_players WHERE match_id=%s AND team_id=%s AND is_starter", (m_ing, t_h)).fetchone()[0],
                11,
            )
            for label, pid in (("current", p_act_cur), ("historical", p_act_hist), ("merged", p_act_merged)):
                row = self.db.execute(
                    "SELECT is_starter FROM core.lineup_players WHERE match_id=%s AND player_id=%s",
                    (m_ing, pid),
                ).fetchone()
                self.assertIsNotNone(row, f"PN-93a: {label}-alias unresolved match_action player must NOT be deleted")
                self.assertEqual(row[0], False, f"PN-93a: {label}-alias preserved player must be demoted to is_starter=False")
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM core.lineup_players WHERE match_id=%s AND player_id=%s", (m_ing, p_zero_fc)).fetchone()[0],
                0,
                "PN-93a: zero-fact forecast starter must still be pruned",
            )

            # --- PN-93b: _replay_opta_match_facts_from_parquets must reject partial opta_events/actions/shots schemas ---
            m_ev = self._mk_match(ed, sid, t_h, t_a, date(2025, 10, 5), "om_pn93b")
            xi_b = self._mk_11_starters(sid, m_ev, t_h, "pn93b", emit_fp=False, stamp_okey=True)
            p_sub_b = self._mk_player("Real Sub PN93b", date(1999, 5, 5), "FRA", opta_key="op_sub_93b")
            self.db.execute(
                "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (%s,%s,%s,%s,true,0)",
                (sid, m_ev, t_h, p_sub_b),
            )
            self.db.execute(
                "INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played, opta_player_key) VALUES (%s,%s,%s,%s,20,NULL)",
                (sid, m_ev, t_h, p_sub_b),
            )
            self.db.execute(
                "INSERT INTO core.match_events(season_id, match_id, team_id, seq, event_type, minute, player_id, related_player_id) VALUES (%s,%s,%s,1,'goal',65,%s,NULL)",
                (sid, m_ev, t_h, p_sub_b),
            )
            self.db.execute(
                "INSERT INTO core.shots(season_id, match_id, team_id, shot_no, player_id, provider_shot_key, minute, x, y, outcome) VALUES (%s,%s,%s,1,%s,'93101',65,92.0,50.0,'goal')",
                (sid, m_ev, t_h, p_sub_b),
            )
            self.db.execute(
                "INSERT INTO core.match_actions(season_id, match_id, ordinal, team_id, player_id, type_code, minute, event_id, source_player_key) VALUES (%s,%s,1,%s,%s,1,65,93102,'op_sub_93b')",
                (sid, m_ev, t_h, p_sub_b),
            )

            lu_b = _empty_lu_dict()
            _append_lu_match(
                lu_b, "om_pn93b", "ot_ch", "ot_ca",
                [(ok, f"B {i}", 0, True, 90.0, 0.0, "") for i, (_p, ok, _sh) in enumerate(xi_b, 1)],
                emit_formation_place=False,
            )
            lu_b_path = _write_parquet(td_p / "opta_lineups.parquet", lu_b)
            ps_b_path = _write_parquet(td_p / "opta_player_stats.parquet", {
                "match_id": ["om_pn93b"],
                "team_id": ["ot_ch"],
                "player_id": [xi_b[0][1]],
                "minsPlayed": [90.0],
                "touches": [40.0],
            })
            # Partial opta_events.parquet variants missing timing or actor attribution columns:
            partial_ev_cases = [
                ("missing_minute", {"match_id": ["om_pn93b"], "team_id": ["ot_ch"], "event_type": ["goal"], "player_id": [xi_b[0][1]], "related_player_id": [None]}),
                ("missing_player_id", {"match_id": ["om_pn93b"], "team_id": ["ot_ch"], "event_type": ["goal"], "minute": [65.0], "related_player_id": [None]}),
                ("missing_team_id", {"match_id": ["om_pn93b"], "event_type": ["goal"], "minute": [65.0], "player_id": [xi_b[0][1]], "related_player_id": [None]}),
                ("missing_rel_and_sub_cols", {"match_id": ["om_pn93b"], "team_id": ["ot_ch"], "event_type": ["goal"], "minute": [65.0], "player_id": [xi_b[0][1]]}),
                ("only_match_and_type", {"match_id": ["om_pn93b"], "event_type": ["goal"]}),
            ]
            for case_name, ev_dict in partial_ev_cases:
                case_dir = td_p / f"case_{case_name}"
                case_dir.mkdir()
                ev_p = _write_parquet(case_dir / "opta_events.parquet", ev_dict)
                sh_p = _write_parquet(case_dir / "opta_shot_events.parquet", {
                    "match_id": ["om_pn93b"], "player_id": [xi_b[0][1]], "event_id": [93101],
                })  # missing minute & team_id
                _write_parquet(case_dir / "events_Codex_League.parquet", {
                    "match_id": ["om_pn93b"], "player_id": [xi_b[0][1]], "type_id": [1],
                })  # missing team_id, event_id, minute
                rep = _replay_opta_match_facts_from_parquets(
                    self.db, [(sid, m_ev, "om_pn93b")],
                    opta_events_path=ev_p, opta_shot_events_path=sh_p,
                    scratch_dir=case_dir, allow_remote=False, dry_run=False,
                )
                self.assertEqual(rep["replayed_events_mids"], set(), f"PN-93b ({case_name}): partial opta_events must NOT be replayed")
                self.assertEqual(rep["replayed_shots_mids"], set(), f"PN-93b ({case_name}): partial opta_shot_events must NOT be replayed")
                self.assertEqual(rep["replayed_actions_mids"], set(), f"PN-93b ({case_name}): partial events_<comp> must NOT be replayed")
                # Existing DB facts remain 100% intact with player_id=p_sub_b & minute=65!
                self.assertEqual(
                    self.db.execute("SELECT player_id, minute FROM core.match_events WHERE match_id=%s", (m_ev,)).fetchone(),
                    (p_sub_b, 65),
                    f"PN-93b ({case_name}): existing core.match_events must not be corrupted",
                )
            # And end-to-end through repair_opta_over11_starters: partial opta_events.parquet MUST fail closed (deferred)!
            part_dir = td_p / "case_only_match_and_type"
            with psycopg.connect(DSN, autocommit=True) as collect_c, psycopg.connect(DSN, autocommit=True) as calc_c:
                collect_c.execute("SET ROLE vega_collect")
                calc_c.execute("SET ROLE vega_calc")
                r_o11 = repair_opta_over11_starters(
                    collect_c, opta_lineups_path=lu_b_path, opta_player_stats_path=ps_b_path,
                    calc_conn=calc_c, scratch_dir=part_dir, dry_run=False,
                )
                self.assertEqual(r_o11["status"], "ok", r_o11)
                self.assertEqual(r_o11["ghost_rows_purged"], 0, r_o11)
                self.assertGreaterEqual(r_o11["deferred_has_actions"], 1, r_o11)
            self.assertEqual(
                self.db.execute("SELECT is_starter FROM core.lineup_players WHERE match_id=%s AND player_id=%s", (m_ev, p_sub_b)).fetchone()[0],
                True,
                "PN-93b: partial opta_events must not cause player to be purged or flipped",
            )

            # --- PN-93c: repair_false_dob_merges must reparent frozen agg.round_teams + journal migrated_pm ---
            # Pair 1 (inline calc_conn): 1 normal frozen round_team + 1 conflict frozen round_team where loser already has another slot
            p_surv1 = self._mk_player("Surv One", date(2004, 6, 1), "FRA", pitch_key="p_s1", opta_key="op_s1")
            p_los1 = self._mk_player("Loser One", date(1994, 6, 1), "FRA", merged_into=p_surv1)
            m_rt_ok = self._mk_match(ed, sid, t_h, t_a, date(2025, 10, 10), "om_rt_ok")
            m_rt_conf = self._mk_match(ed, sid, t_h, t_a, date(2025, 10, 11), "om_rt_conf")
            # Pair 2 (deferred calc_conn=None -> Pass 6 recovery via migrated_pm journal):
            p_surv2 = self._mk_player("Surv Two", date(2005, 7, 2), "FRA", pitch_key="p_s2", opta_key="op_s2")
            p_los2 = self._mk_player("Loser Two", date(1993, 7, 2), "FRA", merged_into=p_surv2)
            m_rt_def = self._mk_match(ed, sid, t_h, t_a, date(2025, 10, 12), "om_rt_def")

            for mid, pid in ((m_rt_ok, p_surv1), (m_rt_conf, p_surv1), (m_rt_def, p_surv2)):
                self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (%s,%s,%s,%s,true,9)", (sid, mid, t_h, pid))
                self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, position, minutes_played, opta_player_key) VALUES (%s,%s,%s,%s,'Midfielder',90,NULL)", (sid, mid, t_h, pid))
                self.db.execute("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played, goals) VALUES (%s,%s,%s,%s,90,1)", (sid, mid, t_h, pid))

            for rk in ("R1", "R2", "R3"):
                self.db.execute(
                    """INSERT INTO agg.league_rounds(
                         competition_season_id, round_key, season_id, label,
                         window_start, window_end, matches, played, excused, last_match_at, status
                       ) VALUES (%s,%s,%s,%s,'2025-10-10T00:00:00Z','2025-10-12T23:59:59Z',1,1,0,'2025-10-12T20:00:00Z','closed')""",
                    (ed, rk, sid, rk),
                )
            # R1: survivor selected on m_rt_ok -> MUST reparent to p_los1 inline!
            self.db.execute(
                "INSERT INTO agg.round_teams(competition_season_id, round_key, slot, line, slot_role, formation, player_id, team_id, match_id, season_id, role, minutes, z) VALUES (%s,'R1',1,2,'midfielder','4-3-3',%s,%s,%s,%s,'midfielder',90,2.5)",
                (ed, p_surv1, t_h, m_rt_ok, sid),
            )
            # R2: survivor selected on m_rt_conf slot 1, AND p_los1 already occupies slot 2 -> conflict guard MUST skip cleanly!
            self.db.execute(
                "INSERT INTO agg.round_teams(competition_season_id, round_key, slot, line, slot_role, formation, player_id, team_id, match_id, season_id, role, minutes, z) VALUES (%s,'R2',1,2,'midfielder','4-3-3',%s,%s,%s,%s,'midfielder',90,2.1),(%s,'R2',2,2,'midfielder','4-3-3',%s,%s,%s,%s,'midfielder',90,1.9)",
                (ed, p_surv1, t_h, m_rt_conf, sid, ed, p_los1, t_h, m_rt_ok, sid),
            )
            # R3: survivor2 selected on m_rt_def -> deferred to Pass 6 recovery via migrated_pm!
            self.db.execute(
                "INSERT INTO agg.round_teams(competition_season_id, round_key, slot, line, slot_role, formation, player_id, team_id, match_id, season_id, role, minutes, z) VALUES (%s,'R3',1,2,'midfielder','4-3-3',%s,%s,%s,%s,'midfielder',90,2.8)",
                (ed, p_surv2, t_h, m_rt_def, sid),
            )

            lu_c1 = _empty_lu_dict()
            _append_lu_match(lu_c1, "om_rt_ok", "ot_ch", "ot_ca", [("op_los1", "Loser One", 9, True, 90.0, 0.0, "Midfielder")])
            _append_lu_match(lu_c1, "om_rt_conf", "ot_ch", "ot_ca", [("op_los1", "Loser One", 9, True, 90.0, 0.0, "Midfielder")])
            lu_c1_p = _write_parquet(td_p / "lu_c1.parquet", lu_c1)
            pl_c1_p = _write_parquet(td_p / "pl_c1.parquet", {
                "player_id": ["op_s1", "op_los1"],
                "player_name": ["Surv One", "Loser One"],
                "first_name": ["Surv", "Loser"],
                "last_name": ["One", "One"],
                "dob": ["2004-06-01", "1994-06-01"],
                "nationality": ["France", "France"],
            })

            # Scenario 1: live with calc_conn -> inline reparents R1 to p_los1, skips R2 conflict cleanly!
            with psycopg.connect(DSN, autocommit=True) as collect_c, psycopg.connect(DSN, autocommit=True) as calc_c:
                collect_c.execute("SET ROLE vega_collect")
                calc_c.execute("SET ROLE vega_calc")
                r_c1 = repair_false_dob_merges(
                    collect_c, opta_lineups_path=lu_c1_p, opta_players_path=pl_c1_p, calc_conn=calc_c, dry_run=False,
                )
                self.assertEqual(r_c1["status"], "ok", r_c1)
                self.assertEqual(r_c1["pairs_unmerged"], 1, r_c1)
                self.assertEqual(r_c1.get("round_teams_reparented"), 1, r_c1)
            self.assertEqual(
                self.db.execute("SELECT player_id FROM agg.round_teams WHERE competition_season_id=%s AND round_key='R1' AND slot=1", (ed,)).fetchone()[0],
                p_los1,
                "PN-93c: frozen agg.round_teams R1 must be reparented to unmerged loser",
            )
            self.assertEqual(
                self.db.execute("SELECT player_id FROM agg.round_teams WHERE competition_season_id=%s AND round_key='R2' AND slot=1", (ed,)).fetchone()[0],
                p_surv1,
                "PN-93c: conflicting round R2 must not create duplicate loser entry",
            )

            # Scenario 2: live WITHOUT calc_conn (as vega_collect) -> records migrated_pm in _AGG_PENDING_TAG, then Pass 6 reparents R3!
            lu_c2 = _empty_lu_dict()
            _append_lu_match(lu_c2, "om_rt_def", "ot_ch", "ot_ca", [("op_los2", "Loser Two", 9, True, 90.0, 0.0, "Midfielder")])
            lu_c2_p = _write_parquet(td_p / "lu_c2.parquet", lu_c2)
            pl_c2_p = _write_parquet(td_p / "pl_c2.parquet", {
                "player_id": ["op_s2", "op_los2"],
                "player_name": ["Surv Two", "Loser Two"],
                "first_name": ["Surv", "Loser"],
                "last_name": ["Two", "Two"],
                "dob": ["2005-07-02", "1993-07-02"],
                "nationality": ["France", "France"],
            })
            with psycopg.connect(DSN, autocommit=True) as collect_c:
                collect_c.execute("SET ROLE vega_collect")
                r_c2 = repair_false_dob_merges(
                    collect_c, opta_lineups_path=lu_c2_p, opta_players_path=pl_c2_p, calc_conn=None, dry_run=False,
                )
                self.assertEqual(r_c2["status"], "incomplete", r_c2)
            pend_rows = self.db.execute(
                "SELECT checkpoint FROM ops.panna_sync_state WHERE release_tag=%s AND asset_name LIKE 'dob_unmerge:%%'",
                (_AGG_PENDING_TAG,),
            ).fetchall()
            self.assertEqual(len(pend_rows), 1, pend_rows)
            pend_payload = json.loads(pend_rows[0][0])
            self.assertIn([sid, m_rt_def, p_surv2, p_los2], pend_payload.get("migrated_pm") or [], pend_payload)

            # Pass 6 recovery with calc_conn consumes migrated_pm and reparents R3 to p_los2!
            with psycopg.connect(DSN, autocommit=True) as collect_c, psycopg.connect(DSN, autocommit=True) as calc_c:
                collect_c.execute("SET ROLE vega_collect")
                calc_c.execute("SET ROLE vega_calc")
                r_p6 = repair_player_ownership(
                    collect_c, opta_lineups_path=lu_c2_p, opta_players_path=pl_c2_p,
                    calc_conn=calc_c, dry_run=False,
                )
                self.assertEqual(r_p6["status"], "ok", r_p6)
            self.assertEqual(
                self.db.execute("SELECT player_id FROM agg.round_teams WHERE competition_season_id=%s AND round_key='R3' AND slot=1", (ed,)).fetchone()[0],
                p_los2,
                "PN-93c: Pass 6 recovery must consume migrated_pm journal and reparent R3 to p_los2",
            )


if __name__ == "__main__":
    unittest.main()
