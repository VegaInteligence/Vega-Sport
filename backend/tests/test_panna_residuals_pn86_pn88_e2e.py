"""End-to-end PostgreSQL 18.3 regression tests for PannaData residual closure PN-86..PN-88.

Written FIRST (before implementing fixes) per AGENTS.md testing discipline:
  - PN-86: `purge_phantom_pms()` real Opta `minsPlayed=NULL` unused-sub classification
    cross-checked against `opta_player_stats.parquet` (all gameplay stat columns + `touches`)
    and `opta_lineups.parquet` (`minutes_played=0, is_starter=False, sub_on_minute<=0`), with
    0% false positives on partial-stat rows, contradictory lineups, real played matches,
    action/event/shot-bearing rows, and PitchAPI-owned families, plus CLI `--opta-lineups`.
  - PN-87: `repair_opta_over11_starters()` raw `opta_lineups.parquet` + `opta_player_stats.parquet`
    reconciliation for Opta-only `>11` starter team-matches (stale pre-Phase-2 ghost rows on
    `shirt=0` matches, unflipped substitutes, exact-11 `gameStarted=1` fallback, ghost `pms`/
    `agg.*` cleanup, `OVER11_GHOST_HAS_ACTIONS` deferral, PitchAPI lineup/stats preservation,
    fail-closed unattested guards, idempotency, and `repair_phase3_cleanup`/CLI wiring).
  - PN-88: Final 3 deferred Pass 1 joint-facts pairs:
    * Upgrade A (`unused_sub_side`): `37815/212338` (Lubambo Musonda / Louis Musonda on
      `AFCON_Qualifiers` with no actions parquet), symmetric `unused_side=='kv'` with PitchAPI
      provenance guards, and fail-closed bench-card guard (`opta_events` & `opta_player_stats`).
    * Upgrade B (`opta_actions_only_on_pitchapi_match`): `561/211602` (Adediran / Čoudek on
      dual PitchAPI+Opta `Czech_Liga` with existing PitchAPI Čoudek adoption + PitchAPI
      `lineup_players`/`player_match_stats`/`match_events`/`shots` preservation) and
      `15639/212337` (Faßbender / Wolski on dual PitchAPI+Opta `Ekstraklasa`), plus fail-closed
      deferral whenever `has_c_ev` or `has_c_sh` is True on a PitchAPI/non-Opta match.

Run against a disposable local PostgreSQL 18.3 DB (`vega_v2_panna_res_*`, dropped in finally):
  VEGA_V2_PANNADATA_E2E_DSN=postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_panna_res \\
    PYTHONPATH=backend:backend/tests python3 -m unittest -v test_panna_residuals_pn86_pn88_e2e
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
        "player_id": [],
        "player_name": [],
        "position": [],
        "shirt_number": [],
        "is_starter": [],
        "minutes_played": [],
        "sub_on_minute": [],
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
    """Emit a full attested (>=11 per side) raw Opta lineup match."""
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

    for tid, plist in ((home_tid, hp), (away_tid, away_players)):
        fp_n = 0
        for opid, pname, sh, is_st, mins, sub_on, pos in plist:
            fp_s = ""
            if emit_formation_place and is_st and fp_n < 11:
                fp_n += 1
                fp_s = str(fp_n)
            lu["match_id"].append(omid)
            lu["team_id"].append(tid)
            lu["player_id"].append(opid)
            lu["player_name"].append(pname)
            lu["position"].append(pos)
            lu["shirt_number"].append(float(sh))
            lu["is_starter"].append(is_st)
            lu["minutes_played"].append(mins)
            lu["sub_on_minute"].append(sub_on)
            lu["formation_place"].append(fp_s)


@unittest.skipUnless(
    DSN and psycopg is not None and pa is not None and pq is not None,
    "Set VEGA_V2_PANNADATA_E2E_DSN with psycopg+pyarrow installed to run PN-86..PN-88 PG 18.3 E2E",
)
class PannaResidualsPN86PN88E2ETest(unittest.TestCase):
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
        for code in ("ENG", "FRA", "POL", "CZE", "GER", "ZAM", "NGA", "CRO", "TUN", "ZIM"):
            self.db.execute("INSERT INTO core.countries(code) VALUES (%s) ON CONFLICT DO NOTHING", (code,))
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
        tm_name: str | None = None,
        tm_dob: date | None = None,
        pa_names: tuple[str, ...] = (),
    ) -> int:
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
                """INSERT INTO core.provider_players(provider, provider_key, name, birth_date, read_on)
                   VALUES ('transfermarkt', %s, %s, %s, '2026-11-28') ON CONFLICT DO NOTHING""",
                (tm_key, tm_name or name, tm_dob or dob),
            )
        for pn in pa_names:
            self.db.execute(
                """INSERT INTO core.entity_names(entity_type, entity_id, name, normalized, kind, source)
                   VALUES ('player', %s, %s, lower(%s), 'source_spelling', 'pitchapi') ON CONFLICT DO NOTHING""",
                (pid, pn, pn),
            )
        return pid

    def _mk_match(
        self,
        ed_id: int,
        season_id: int,
        mday: date,
        ht: int,
        at: int,
        *,
        pitch_key: str | None = None,
        opta_key: str | None = None,
        source: str = "pitchapi",
    ) -> int:
        mid = self.db.execute(
            """INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source)
               VALUES (%s, %s, %s, 'finished', %s, %s, 2, 1, %s) RETURNING id""",
            (ed_id, season_id, mday, ht, at, source),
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

    # ------------------------------------------------------------------
    # 1. PN-86: purge_phantom_pms real Opta minsPlayed=NULL unused bench sub
    #    classification + zero-FP guards + agg cleanup + CLI --opta-lineups
    # ------------------------------------------------------------------
    def test_pn86_phantom_pms_null_mins_unused_sub_and_zero_fp_guards(self):
        self._reset_data()
        seed = self._seed_world()
        from vega.panna import __main__ as panna_cli
        from vega.panna import ownership

        cs_id = seed["ed_epl"]
        t_h, t_a = seed["t_ars"], seed["t_che"]
        run_id = self._mk_power_run(2025, "pn86_run")

        # Seed 11 candidate cases covering every PN-86 classification branch!
        p_real_other = self._mk_player("Active Teammate", date(1998, 1, 1), "POL", opta_key="op_active_mate")
        p_bielica = self._mk_player("D. Bielica", date(1999, 4, 30), "POL", opta_key="op_bielica")
        p_ljubicic = self._mk_player("M. Ljubicic", date(2002, 2, 28), "CRO", opta_key="op_ljubicic")
        p_touches = self._mk_player("Partial Touches", date(1997, 2, 2), "POL", opta_key="op_part_touches")
        p_gs = self._mk_player("Partial GameStarted", date(1997, 3, 3), "POL", opta_key="op_part_gs")
        p_subon = self._mk_player("Partial SubOn", date(1997, 4, 4), "POL", opta_key="op_part_subon")
        p_card = self._mk_player("Partial BenchCard", date(1997, 5, 5), "POL", opta_key="op_part_card")
        p_pass = self._mk_player("Partial Pass", date(1997, 6, 6), "POL", opta_key="op_part_pass")
        p_lu_st = self._mk_player("Lineup Starter Conflict", date(1997, 7, 7), "POL", opta_key="op_lu_starter")
        p_lu_sub = self._mk_player("Lineup SubOn Conflict", date(1997, 8, 8), "POL", opta_key="op_lu_subon")
        p_lu_min = self._mk_player("Lineup Mins Conflict", date(1997, 9, 9), "POL", opta_key="op_lu_mins")
        p_lu_abs = self._mk_player("Lineup Absent Conflict", date(1997, 10, 10), "POL", opta_key="op_lu_absent")
        p_played = self._mk_player("Real Played Heal", date(1997, 11, 11), "POL", opta_key="op_real_played")
        p_actions = self._mk_player("Actions Bearing Sub", date(1997, 12, 12), "POL", opta_key="op_act_sub")
        p_pitch = self._mk_player("Pitch Owned Sub", date(1996, 1, 1), "POL", opta_key="op_pitch_sub")

        m_clean = self._mk_match(cs_id, 2025, date(2025, 10, 1), t_h, t_a, opta_key="om_pn86_clean", source="opta")
        m_mixed_fam = self._mk_match(cs_id, 2025, date(2025, 10, 2), t_h, t_a, pitch_key="pm_pn86_mix", opta_key="om_pn86_mix", source="opta")
        m_pitch_ps = self._mk_match(cs_id, 2025, date(2025, 10, 3), t_h, t_a, pitch_key="pm_pn86_ps", opta_key="om_pn86_ps", source="pitchapi")

        self.db.execute(
            """INSERT INTO ops.family_provenance(match_id, family, provider)
               VALUES (%s,'player_stats','opta'),(%s,'advanced_players','opta'),(%s,'player_halves','opta'),
                      (%s,'player_stats','opta'),(%s,'advanced_players','pitchapi'),(%s,'player_halves','pitchapi'),
                      (%s,'player_stats','pitchapi')""",
            (m_clean, m_clean, m_clean, m_mixed_fam, m_mixed_fam, m_mixed_fam, m_pitch_ps),
        )

        # Seed phantom candidate rows (old.minutes_played=0 AND pms.minutes_played>0)
        def _seed_cand(mid: int, pid: int, pms_mins: int = 90):
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,0)", (mid, t_h, pid))
            self.db.execute("INSERT INTO core.player_match_stats(season_id,match_id,team_id,player_id,minutes_played,goals) VALUES (2025,%s,%s,%s,%s,0)", (mid, t_h, pid, pms_mins))
            self.db.execute("INSERT INTO core.opta_player_match_extra(season_id,match_id,team_id,player_id) VALUES (2025,%s,%s,%s)", (mid, t_h, pid))
            self.db.execute("INSERT INTO core.opta_player_xmetrics(season_id,match_id,team_id,player_id,xg) VALUES (2025,%s,%s,%s,0.1)", (mid, t_h, pid))
            self.db.execute("INSERT INTO core.player_match_advanced(season_id,match_id,team_id,player_id,passes) VALUES (2025,%s,%s,%s,15)", (mid, t_h, pid))
            self.db.execute("INSERT INTO core.player_match_half_stats(season_id,match_id,team_id,player_id,period,touches) VALUES (2025,%s,%s,%s,'first_half',10)", (mid, t_h, pid))
            self.db.execute(
                """INSERT INTO agg.player_match_grades(season_id,match_id,player_id,award_season,team_id,role,minutes,z,first_z,run_id)
                   VALUES (2025,%s,%s,2025,%s,'midfielder',%s,0.5,0.5,%s)""",
                (mid, pid, t_h, pms_mins, run_id),
            )

        for pid in (p_bielica, p_touches, p_gs, p_subon, p_card, p_pass, p_lu_st, p_lu_sub, p_lu_min, p_lu_abs, p_played, p_actions):
            _seed_cand(m_clean, pid)
        _seed_cand(m_mixed_fam, p_ljubicic)
        _seed_cand(m_pitch_ps, p_pitch)
        self.db.execute(
            "INSERT INTO core.match_actions(season_id,match_id,ordinal,event_id,team_id,player_id,type_code) VALUES (2025,%s,1,98601,%s,%s,1)",
            (m_clean, t_h, p_actions),
        )

        # Build realistic Opta Parquets matching prod 9.63M schema (minsPlayed=NULL, formationPlace=0.0 on unused subs!)
        ps_rows = [
            # Attested active players per match
            ("om_pn86_clean", "op_active_mate", 90.0, 52.0, 1.0, None, None, 35.0, 40.0, 1.0, None, None, 0.0, 5.0),
            ("om_pn86_mix", "op_active_mate", 90.0, 48.0, 1.0, None, None, 30.0, 35.0, 0.0, None, None, 0.0, 5.0),
            ("om_pn86_ps", "op_active_mate", 90.0, 45.0, 1.0, None, None, 28.0, 32.0, 0.0, None, None, 0.0, 5.0),
            # 1. Genuine unused bench subs (exact Bielica / Ljubicic shape: ALL stats NULL/0, formationPlace=0.0!)
            ("om_pn86_clean", "op_bielica", None, None, None, None, None, None, None, None, None, None, 0.0, 0.0),
            ("om_pn86_mix", "op_ljubicic", None, None, None, None, None, None, None, None, None, None, 0.0, 0.0),
            ("om_pn86_ps", "op_pitch_sub", None, None, None, None, None, None, None, None, None, None, 0.0, 0.0),
            ("om_pn86_clean", "op_act_sub", None, None, None, None, None, None, None, None, None, None, 0.0, 0.0),
            # 2. Partial-stat minsPlayed=NULL rows -> MUST ALL BE PRESERVED!
            ("om_pn86_clean", "op_part_touches", None, 4.0, None, None, None, None, None, None, None, None, 0.0, 0.0),
            ("om_pn86_clean", "op_part_gs", None, None, 1.0, None, None, None, None, None, None, None, 0.0, 0.0),
            ("om_pn86_clean", "op_part_subon", None, None, None, 1.0, None, None, None, None, None, None, 0.0, 0.0),
            ("om_pn86_clean", "op_part_card", None, None, None, None, None, None, None, None, None, 1.0, 0.0, 0.0),
            ("om_pn86_clean", "op_part_pass", None, None, None, None, None, 2.0, None, None, None, None, 0.0, 0.0),
            # 3. Lineup-contradicted candidates (0 stats in PS, contradicted in opta_lineups!)
            ("om_pn86_clean", "op_lu_starter", None, None, None, None, None, None, None, None, None, None, 0.0, 0.0),
            ("om_pn86_clean", "op_lu_subon", None, None, None, None, None, None, None, None, None, None, 0.0, 0.0),
            ("om_pn86_clean", "op_lu_mins", None, None, None, None, None, None, None, None, None, None, 0.0, 0.0),
            ("om_pn86_clean", "op_lu_absent", None, None, None, None, None, None, None, None, None, None, 0.0, 0.0),
            # 4. Real played match -> preserved + heal old.minutes_played -> 32!
            ("om_pn86_clean", "op_real_played", 32.0, 18.0, None, 1.0, None, 12.0, 15.0, 1.0, None, None, 0.0, 0.0),
        ]
        ps_cols = [
            "match_id", "player_id", "minsPlayed", "touches", "gameStarted", "totalSubOn",
            "totalSubOff", "accuratePass", "totalPass", "totalScoringAtt", "saves",
            "yellowCard", "winningGoal", "formationPlace",
        ]
        ps_dict = {col: [r[idx] for r in ps_rows] for idx, col in enumerate(ps_cols)}

        lu_rows = [
            ("om_pn86_clean", "op_bielica", 0.0, False, 0.0),
            ("om_pn86_mix", "op_ljubicic", 0.0, False, None),
            ("om_pn86_ps", "op_pitch_sub", 0.0, False, 0.0),
            ("om_pn86_clean", "op_act_sub", 0.0, False, 0.0),
            # Partial-stat rows all look like bench subs in lineups, proving PS stat check alone saves them!
            ("om_pn86_clean", "op_part_touches", 0.0, False, 0.0),
            ("om_pn86_clean", "op_part_gs", 0.0, False, 0.0),
            ("om_pn86_clean", "op_part_subon", 0.0, False, 0.0),
            ("om_pn86_clean", "op_part_card", 0.0, False, 0.0),
            ("om_pn86_clean", "op_part_pass", 0.0, False, 0.0),
            # Contradictory lineups!
            ("om_pn86_clean", "op_lu_starter", 0.0, True, 0.0),
            ("om_pn86_clean", "op_lu_subon", 0.0, False, 88.0),
            ("om_pn86_clean", "op_lu_mins", 12.0, False, 0.0),
            # op_lu_absent deliberately omitted from opta_lineups!
            ("om_pn86_clean", "op_real_played", 0.0, False, 0.0),
        ]
        lu_dict = {
            "match_id": [r[0] for r in lu_rows],
            "player_id": [r[1] for r in lu_rows],
            "minutes_played": [r[2] for r in lu_rows],
            "is_starter": [r[3] for r in lu_rows],
            "sub_on_minute": [r[4] for r in lu_rows],
        }

        with tempfile.TemporaryDirectory() as td:
            p_ps = _write_parquet(Path(td) / "opta_player_stats.parquet", ps_dict)
            p_lu = _write_parquet(Path(td) / "opta_lineups.parquet", lu_dict)

            # 1a. Dry-run MUST project exact counts (2 purged, 1 real played, 1 deferred, 1 pitch owned, 9 skipped_unattested)
            dry = ownership.purge_phantom_pms(
                self.db, p_ps, opta_lineups_path=p_lu, calc_conn=self.db, dry_run=True,
            )
            self.assertEqual(dry["candidates"], 14, dry)
            self.assertEqual(dry["purged"], 2, f"Expected Bielica + Ljubicic purged in dry-run, got {dry}")
            self.assertEqual(dry["preserved_real_played"], 1, dry)
            self.assertEqual(dry["deferred_has_actions"], 1, dry)
            self.assertEqual(dry["skipped_pitch_owned"], 1, dry)
            self.assertEqual(dry["skipped_unattested"], 9, dry)

            # 1b. Live run via CLI `--mode purge-phantom-pms --opta-player-stats ... --opta-lineups ...`
            self.db.execute("DELETE FROM ops.dirty_scopes")
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = panna_cli.main([
                    "--mode", "purge-phantom-pms",
                    "--database-url", DSN,
                    "--calc-database-url", DSN,
                    "--opta-player-stats", str(p_ps),
                    "--opta-lineups", str(p_lu),
                ])
            self.assertEqual(rc, 0, buf.getvalue())
            live = json.loads(buf.getvalue())
            self.assertEqual(live["purged"], 2, live)
            self.assertEqual(live["preserved_real_played"], 1, live)
            self.assertEqual(live["deferred_has_actions"], 1, live)
            self.assertEqual(live["skipped_pitch_owned"], 1, live)
            self.assertEqual(live["skipped_unattested"], 9, live)
            self.assertEqual(live["agg_rows_deleted"], 2, live)

            # Bielica (pure Opta): pms, extra, xmetrics, advanced, half_stats, agg.player_match_grades ALL purged!
            for tbl in ("player_match_stats", "opta_player_match_extra", "opta_player_xmetrics", "player_match_advanced", "player_match_half_stats"):
                self.assertEqual(
                    self.db.execute(f"SELECT count(*) FROM core.{tbl} WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_clean, p_bielica)).fetchone()[0],
                    0, f"Bielica ghost row in core.{tbl} must be purged",
                )
            self.assertEqual(self.db.execute("SELECT count(*) FROM agg.player_match_grades WHERE match_id=%s AND player_id=%s", (m_clean, p_bielica)).fetchone()[0], 0)
            # Bielica's opta_lineup_details (0 min bench record) MUST remain!
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.opta_lineup_details WHERE match_id=%s AND player_id=%s", (m_clean, p_bielica)).fetchone()[0], 1)

            # Ljubicic (mixed fam): pms/extra/xmetrics/agg purged, PitchAPI advanced_players & player_halves PRESERVED!
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.player_match_stats WHERE match_id=%s AND player_id=%s", (m_mixed_fam, p_ljubicic)).fetchone()[0], 0)
            self.assertEqual(self.db.execute("SELECT count(*) FROM agg.player_match_grades WHERE match_id=%s AND player_id=%s", (m_mixed_fam, p_ljubicic)).fetchone()[0], 0)
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.player_match_advanced WHERE match_id=%s AND player_id=%s", (m_mixed_fam, p_ljubicic)).fetchone()[0], 1)
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.player_match_half_stats WHERE match_id=%s AND player_id=%s", (m_mixed_fam, p_ljubicic)).fetchone()[0], 1)

            # Real played match healed to 32 & preserved!
            self.assertEqual(self.db.execute("SELECT minutes_played FROM core.opta_lineup_details WHERE match_id=%s AND player_id=%s", (m_clean, p_played)).fetchone()[0], 32)
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.player_match_stats WHERE match_id=%s AND player_id=%s", (m_clean, p_played)).fetchone()[0], 1)

            # ALL 9 partial-stat & lineup-contradicted rows + actions row + PitchAPI row 100% PRESERVED!
            for pid in (p_touches, p_gs, p_subon, p_card, p_pass, p_lu_st, p_lu_sub, p_lu_min, p_lu_abs, p_actions):
                self.assertEqual(
                    self.db.execute("SELECT count(*) FROM core.player_match_stats WHERE match_id=%s AND player_id=%s", (m_clean, pid)).fetchone()[0],
                    1, f"Non-phantom player_id={pid} MUST be preserved!",
                )
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.player_match_stats WHERE match_id=%s AND player_id=%s", (m_pitch_ps, p_pitch)).fetchone()[0], 1)

            # Scoped dirty_scopes ONLY ('player_season', zero 'competition_season')!
            ds_rows = self.db.execute("SELECT scope_kind::text, player_id, team_id, competition_season_id FROM ops.dirty_scopes ORDER BY player_id").fetchall()
            self.assertEqual(
                ds_rows,
                sorted([("player_season", p_bielica, t_h, cs_id), ("player_season", p_ljubicic, t_h, cs_id)], key=lambda x: x[1]),
                f"Expected player_season scopes only, got {ds_rows}",
            )

            # 1c. Idempotent 2nd run: 0 purged!
            rep2 = ownership.purge_phantom_pms(self.db, p_ps, opta_lineups_path=p_lu, calc_conn=self.db, dry_run=False)
            self.assertEqual(rep2["purged"], 0, rep2)

    # ------------------------------------------------------------------
    # 2. PN-87: repair_opta_over11_starters raw-Parquet reconciliation
    #    (ghost purge, raw sub flip, exact-11 gameStarted=1 fallback,
    #    action deferral, PitchAPI protection, repair_phase3_cleanup CLI)
    # ------------------------------------------------------------------
    def test_pn87_over11_starters_raw_parquet_ghost_purge_game_started_and_guards(self):
        self._reset_data()
        seed = self._seed_world()
        from vega.panna import __main__ as panna_cli
        from vega.panna import reconcile

        cs_id = seed["ed_epl"]
        t_h = self._mk_team("FK Jablonec", "CZE", "ot_pn87_jab")
        t_a = self._mk_team("CS Sfaxien", "TUN", "ot_pn87_sfa")
        run_id = self._mk_power_run(2025, "pn87_run")

        # Create 11 real starters + extra test players
        starters = [
            self._mk_player(f"Real Starter {i}", date(1996, 1, i), "CZE", opta_key=f"op_st_{i}")
            for i in range(1, 12)
        ]
        p_ghost_clean = self._mk_player("Ghost Stale Clean", date(1995, 2, 1), "CZE", opta_key="op_ghost_other_match")
        p_raw_sub = self._mk_player("Raw Unflipped Sub", date(1995, 2, 2), "CZE", opta_key="op_raw_sub")
        p_gs_sub12 = self._mk_player("GameStarted 12th", date(1995, 2, 3), "CZE", opta_key="op_gs_sub12")
        p_ghost_act = self._mk_player("Ghost With Actions", date(1995, 2, 4), "CZE", opta_key="op_ghost_act")
        p_ghost_ps = self._mk_player("Ghost Positive Stats", date(1995, 2, 5), "CZE", opta_key="op_ghost_ps")
        p_ghost_dual = self._mk_player("Dual Opta Ghost", date(1995, 2, 6), "CZE", opta_key="op_ghost_dual")
        p_pitch_only_12 = self._mk_player("Pitch Only 12th", date(1995, 2, 7), "CZE", pitch_key="pa_pn87_only12")

        # Match 1 (Opta-only shirt=0): 11 starters + 1 stale ghost (with pms/extra/xmetrics/adv/agg) + 1 unflipped raw sub!
        m_ghost = self._mk_match(cs_id, 2025, date(2025, 10, 10), t_h, t_a, opta_key="om_pn87_ghost", source="opta")
        # Match 2 (Opta-only): 12 raw normalized starters in opta_lineups -> resolved via exact-11 gameStarted=1!
        m_gs = self._mk_match(cs_id, 2025, date(2025, 10, 12), t_h, t_a, opta_key="om_pn87_gs", source="opta")
        # Match 3 (Opta-only): 11 starters + 1 ghost with match_actions (DEFERRED) + 1 ghost with positive PS stats (SKIPPED)!
        m_guard = self._mk_match(cs_id, 2025, date(2025, 10, 14), t_h, t_a, opta_key="om_pn87_guard", source="opta")
        # Match 4 (PitchAPI-owned lineup, retired pitch key): 12 starters -> MUST NOT BE TOUCHED!
        m_pitch_lu = self._mk_match(cs_id, 2025, date(2025, 10, 16), t_h, t_a, opta_key="om_pn87_pitch", source="pitchapi")
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','pitchapi','pm_pn87_ret',%s,false)", (m_pitch_lu,))
        self.db.execute("INSERT INTO ops.family_provenance(match_id,family,provider) VALUES (%s,'lineups','pitchapi')", (m_pitch_lu,))
        # Match 5 (Dual match: fp(lineups)='opta', fp(player_stats)='pitchapi'): Opta ghost deletes lp/old ONLY (preserves PitchAPI pms!);
        # PitchAPI-only 12th without opta_lineup_details is NOT deleted!
        m_dual = self._mk_match(cs_id, 2025, date(2025, 10, 18), t_h, t_a, pitch_key="pm_pn87_dual", opta_key="om_pn87_dual", source="opta")
        self.db.execute(
            "INSERT INTO ops.family_provenance(match_id,family,provider) VALUES (%s,'lineups','opta'),(%s,'player_stats','pitchapi')",
            (m_dual, m_dual),
        )
        # Match 6 (1/5 upstream anomaly: 12 raw starters, gameStarted=1 count=0 -> fail closed!)
        m_anom = self._mk_match(cs_id, 2025, date(2025, 10, 20), t_h, t_a, opta_key="om_pn87_anom", source="opta")
        # Match 7 (Attested starter has is_starter=False in DB, + 2 extra ghosts = 12 starters -> MUST fail closed, never drop to 10!)
        m_not_st = self._mk_match(cs_id, 2025, date(2025, 10, 22), t_h, t_a, opta_key="om_pn87_notst", source="opta")

        for mid in (m_ghost, m_gs, m_guard, m_pitch_lu, m_dual, m_anom):
            for idx, spid in enumerate(starters):
                self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,true,0)", (mid, t_h, spid))
                self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,position,minutes_played) VALUES (2025,%s,%s,%s,'Midfielder',90)", (mid, t_h, spid))

        for idx, spid in enumerate(starters):
            self.db.execute(
                "INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,%s,0)",
                (m_not_st, t_h, spid, idx < 10),
            )
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,position,minutes_played) VALUES (2025,%s,%s,%s,'Midfielder',90)", (m_not_st, t_h, spid))
        self.db.execute(
            "INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,true,0),(2025,%s,%s,%s,true,0)",
            (m_not_st, t_h, p_ghost_clean, m_not_st, t_h, p_raw_sub),
        )
        self.db.execute(
            "INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,position,minutes_played) VALUES (2025,%s,%s,%s,'Midfielder',90),(2025,%s,%s,%s,'Midfielder',15)",
            (m_not_st, t_h, p_ghost_clean, m_not_st, t_h, p_raw_sub),
        )

        # Match 1 extras: stale ghost + unflipped raw sub (DB has position='Midfielder', sub_on_minute=NULL so SQL pass skips it!)
        self.db.execute("INSERT INTO ops.family_provenance(match_id,family,provider) VALUES (%s,'lineups','opta'),(%s,'player_stats','opta'),(%s,'advanced_players','opta')", (m_ghost, m_ghost, m_ghost))
        self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,true,0),(2025,%s,%s,%s,true,0)", (m_ghost, t_h, p_ghost_clean, m_ghost, t_h, p_raw_sub))
        self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,position,minutes_played) VALUES (2025,%s,%s,%s,'Midfielder',90),(2025,%s,%s,%s,'Midfielder',15)", (m_ghost, t_h, p_ghost_clean, m_ghost, t_h, p_raw_sub))
        self.db.execute("INSERT INTO core.player_match_stats(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,90)", (m_ghost, t_h, p_ghost_clean))
        self.db.execute("INSERT INTO core.opta_player_match_extra(season_id,match_id,team_id,player_id) VALUES (2025,%s,%s,%s)", (m_ghost, t_h, p_ghost_clean))
        self.db.execute("INSERT INTO core.opta_player_xmetrics(season_id,match_id,team_id,player_id,xg) VALUES (2025,%s,%s,%s,0.2)", (m_ghost, t_h, p_ghost_clean))
        self.db.execute("INSERT INTO core.player_match_advanced(season_id,match_id,team_id,player_id,passes) VALUES (2025,%s,%s,%s,22)", (m_ghost, t_h, p_ghost_clean))
        self.db.execute(
            "INSERT INTO agg.player_match_grades(season_id,match_id,player_id,award_season,team_id,role,minutes,z,first_z,run_id) VALUES (2025,%s,%s,2025,%s,'midfielder',90,0.4,0.4,%s)",
            (m_ghost, p_ghost_clean, t_h, run_id),
        )

        # Match 2 extra: 12th player (is_starter=True in raw lineups, gameStarted=NULL in PS!)
        self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,true,12)", (m_gs, t_h, p_gs_sub12))
        self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,position,minutes_played) VALUES (2025,%s,%s,%s,'Midfielder',20)", (m_gs, t_h, p_gs_sub12))

        # Match 3 extras: ghost with actions + ghost with positive PS stats
        self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,true,0),(2025,%s,%s,%s,true,0)", (m_guard, t_h, p_ghost_act, m_guard, t_h, p_ghost_ps))
        self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,position,minutes_played) VALUES (2025,%s,%s,%s,'Midfielder',90),(2025,%s,%s,%s,'Midfielder',45)", (m_guard, t_h, p_ghost_act, m_guard, t_h, p_ghost_ps))
        self.db.execute("INSERT INTO core.match_actions(season_id,match_id,ordinal,event_id,team_id,player_id,type_code) VALUES (2025,%s,1,98701,%s,%s,1)", (m_guard, t_h, p_ghost_act))

        # Match 4 extra: PitchAPI lineup
        self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,true,12)", (m_pitch_lu, t_h, p_ghost_clean))

        # Match 5 extras: Dual match Opta ghost (has opta_lineup_details + PitchAPI pms) + PitchAPI-only player (NO opta_lineup_details)
        self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,true,22),(2025,%s,%s,%s,true,23)", (m_dual, t_h, p_ghost_dual, m_dual, t_h, p_pitch_only_12))
        self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,position,minutes_played) VALUES (2025,%s,%s,%s,'Midfielder',90)", (m_dual, t_h, p_ghost_dual))
        self.db.execute("INSERT INTO core.player_match_stats(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,90)", (m_dual, t_h, p_ghost_dual))

        # Match 6 extra: 12th player in raw lineups, 0 gameStarted=1
        self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,true,12)", (m_anom, t_h, p_gs_sub12))
        self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,position,minutes_played) VALUES (2025,%s,%s,%s,'Midfielder',90)", (m_anom, t_h, p_gs_sub12))

        # Build opta_lineups.parquet & opta_player_stats.parquet
        lu = _empty_lu_dict()
        base_11 = [(f"op_st_{i}", f"Real Starter {i}", 0, True, 90.0, 0.0, "Midfielder") for i in range(1, 12)]
        _append_lu_match(lu, "om_pn87_ghost", "ot_pn87_jab", "ot_pn87_sfa", base_11 + [("op_raw_sub", "Raw Unflipped Sub", 0, False, 15.0, 75.0, "Substitute")])
        _append_lu_match(lu, "om_pn87_gs", "ot_pn87_jab", "ot_pn87_sfa", base_11 + [("op_gs_sub12", "GameStarted 12th", 12, True, 20.0, 0.0, "Midfielder")], emit_formation_place=False)
        _append_lu_match(lu, "om_pn87_guard", "ot_pn87_jab", "ot_pn87_sfa", base_11)
        _append_lu_match(lu, "om_pn87_pitch", "ot_pn87_jab", "ot_pn87_sfa", base_11)
        _append_lu_match(lu, "om_pn87_dual", "ot_pn87_jab", "ot_pn87_sfa", base_11)
        _append_lu_match(lu, "om_pn87_anom", "ot_pn87_jab", "ot_pn87_sfa", base_11 + [("op_gs_sub12", "GameStarted 12th", 12, True, 90.0, 0.0, "Midfielder")], emit_formation_place=False)
        _append_lu_match(lu, "om_pn87_notst", "ot_pn87_jab", "ot_pn87_sfa", base_11 + [("op_raw_sub", "Raw Unflipped Sub", 0, False, 15.0, 75.0, "Substitute")])

        ps_data = {"match_id": [], "team_id": [], "player_id": [], "minsPlayed": [], "touches": [], "gameStarted": []}
        for omid in ("om_pn87_ghost", "om_pn87_gs", "om_pn87_guard", "om_pn87_dual"):
            for i in range(1, 12):
                ps_data["match_id"].append(omid)
                ps_data["team_id"].append("ot_pn87_jab")
                ps_data["player_id"].append(f"op_st_{i}")
                ps_data["minsPlayed"].append(90.0)
                ps_data["touches"].append(40.0)
                ps_data["gameStarted"].append(1.0)
        # On m_gs, 12th player has gameStarted=None (only 11 have gameStarted=1!)
        ps_data["match_id"].append("om_pn87_gs")
        ps_data["team_id"].append("ot_pn87_jab")
        ps_data["player_id"].append("op_gs_sub12")
        ps_data["minsPlayed"].append(20.0)
        ps_data["touches"].append(10.0)
        ps_data["gameStarted"].append(None)
        # On m_guard, p_ghost_ps has positive stats in PS -> MUST NOT BE PURGED!
        ps_data["match_id"].append("om_pn87_guard")
        ps_data["team_id"].append("ot_pn87_jab")
        ps_data["player_id"].append("op_ghost_ps")
        ps_data["minsPlayed"].append(45.0)
        ps_data["touches"].append(25.0)
        ps_data["gameStarted"].append(None)
        # On m_anom, 0 players have gameStarted=1 -> MUST FAIL CLOSED!
        for i in range(1, 12):
            ps_data["match_id"].append("om_pn87_anom")
            ps_data["team_id"].append("ot_pn87_jab")
            ps_data["player_id"].append(f"op_st_{i}")
            ps_data["minsPlayed"].append(90.0)
            ps_data["touches"].append(30.0)
            ps_data["gameStarted"].append(None)

        with tempfile.TemporaryDirectory() as td:
            p_lu = _write_parquet(Path(td) / "opta_lineups.parquet", lu)
            p_ps = _write_parquet(Path(td) / "opta_player_stats.parquet", ps_data)

            # 2a. Dry-run parity
            dry = reconcile.repair_opta_over11_starters(
                self.db, opta_lineups_path=p_lu, opta_player_stats_path=p_ps, calc_conn=self.db, dry_run=True,
            )
            self.assertEqual(dry["rows_flipped"], 2, f"Expected p_raw_sub + p_gs_sub12 flipped in dry-run, got {dry}")
            self.assertEqual(dry["ghost_rows_purged"], 2, f"Expected p_ghost_clean + p_ghost_dual purged in dry-run, got {dry}")
            self.assertEqual(dry["deferred_has_actions"], 1, dry)
            self.assertGreaterEqual(dry["skipped_unattested"], 3, dry)

            # 2b. Live apply via repair_phase3_cleanup CLI (`--mode repair-phase3-cleanup --opta-lineups ... --opta-player-stats ...`)
            self.db.execute("DELETE FROM ops.dirty_scopes")
            rev_before = self.db.execute("SELECT revision FROM core.matches WHERE id=%s", (m_ghost,)).fetchone()[0]
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = panna_cli.main([
                    "--mode", "repair-phase3-cleanup",
                    "--database-url", DSN,
                    "--calc-database-url", DSN,
                    "--opta-lineups", str(p_lu),
                    "--opta-player-stats", str(p_ps),
                ])
            self.assertEqual(rc, 0, buf.getvalue())
            p3_out = json.loads(buf.getvalue())
            ov = p3_out["residual4_over11_starters"]
            self.assertEqual(ov["status"], "ok", ov)
            self.assertEqual(ov["rows_flipped"], 2, ov)
            self.assertEqual(ov["ghost_rows_purged"], 2, ov)
            self.assertEqual(ov["deferred_has_actions"], 1, ov)
            self.assertEqual(ov["agg_rows_deleted"], 1, ov)

            # Match 1: exact 11 starters; p_raw_sub flipped to false; p_ghost_clean completely purged incl. pms/extra/xmetrics/adv/agg!
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.lineup_players WHERE match_id=%s AND team_id=%s AND is_starter", (m_ghost, t_h)).fetchone()[0], 11)
            self.assertFalse(self.db.execute("SELECT is_starter FROM core.lineup_players WHERE match_id=%s AND player_id=%s", (m_ghost, p_raw_sub)).fetchone()[0])
            for tbl in ("lineup_players", "opta_lineup_details", "player_match_stats", "opta_player_match_extra", "opta_player_xmetrics", "player_match_advanced"):
                self.assertEqual(self.db.execute(f"SELECT count(*) FROM core.{tbl} WHERE match_id=%s AND player_id=%s", (m_ghost, p_ghost_clean)).fetchone()[0], 0, tbl)
            self.assertEqual(self.db.execute("SELECT count(*) FROM agg.player_match_grades WHERE match_id=%s AND player_id=%s", (m_ghost, p_ghost_clean)).fetchone()[0], 0)
            self.assertGreater(self.db.execute("SELECT revision FROM core.matches WHERE id=%s", (m_ghost,)).fetchone()[0], rev_before)

            # Match 2 (gameStarted=1): exact 11 starters; 12th flipped to false!
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.lineup_players WHERE match_id=%s AND team_id=%s AND is_starter", (m_gs, t_h)).fetchone()[0], 11)
            self.assertFalse(self.db.execute("SELECT is_starter FROM core.lineup_players WHERE match_id=%s AND player_id=%s", (m_gs, p_gs_sub12)).fetchone()[0])

            # Match 3: action-bearing ghost deferred (review recorded, row kept); positive-PS ghost preserved!
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.lineup_players WHERE match_id=%s AND player_id=%s", (m_guard, p_ghost_act)).fetchone()[0], 1)
            self.assertEqual(self.db.execute("SELECT count(*) FROM ops.identity_review WHERE reason='OVER11_GHOST_HAS_ACTIONS'").fetchone()[0], 1)
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.lineup_players WHERE match_id=%s AND player_id=%s", (m_guard, p_ghost_ps)).fetchone()[0], 1)

            # Match 4: PitchAPI lineup untouched!
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.lineup_players WHERE match_id=%s AND team_id=%s AND is_starter", (m_pitch_lu, t_h)).fetchone()[0], 12)

            # Match 5 (dual): Opta ghost lp/old purged, PitchAPI pms PRESERVED; PitchAPI-only 12th (no old) PRESERVED!
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.lineup_players WHERE match_id=%s AND player_id=%s", (m_dual, p_ghost_dual)).fetchone()[0], 0)
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.player_match_stats WHERE match_id=%s AND player_id=%s", (m_dual, p_ghost_dual)).fetchone()[0], 1, "PitchAPI player_stats MUST be preserved on dual match!")
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.lineup_players WHERE match_id=%s AND player_id=%s", (m_dual, p_pitch_only_12)).fetchone()[0], 1, "PitchAPI-written lineup row lacking opta_lineup_details MUST NOT be deleted!")

            # Match 6 (0 gameStarted=1 anomaly): untouched (12)!
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.lineup_players WHERE match_id=%s AND team_id=%s AND is_starter", (m_anom, t_h)).fetchone()[0], 12)

            # Match 7 (1 attested starter is_starter=False in DB): untouched (12, NEVER dropped to 10)!
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.lineup_players WHERE match_id=%s AND team_id=%s AND is_starter", (m_not_st, t_h)).fetchone()[0], 12)

            # Zero competition_season dirty_scopes!
            self.assertEqual(self.db.execute("SELECT count(*) FROM ops.dirty_scopes WHERE scope_kind='competition_season'").fetchone()[0], 0)

            # 2c. Idempotent 2nd run: 0 flipped, 0 purged!
            ov2 = reconcile.repair_opta_over11_starters(
                self.db, opta_lineups_path=p_lu, opta_player_stats_path=p_ps, calc_conn=self.db, dry_run=False,
            )
            self.assertEqual(ov2["rows_flipped"], 0, ov2)
            self.assertEqual(ov2["ghost_rows_purged"], 0, ov2)

    # ------------------------------------------------------------------
    # 3. PN-88 Upgrade A: `unused_sub_side` (Lubambo/Louis Musonda on
    #    AFCON_Qualifiers without actions parquet + symmetric kv + bench card guard)
    # ------------------------------------------------------------------
    def test_pn88_upgrade_a_unused_sub_side_musonda_and_bench_card_fail_closed(self):
        self._reset_data()
        seed = self._seed_world()
        from vega.panna import ownership

        c_afq = self.db.execute("INSERT INTO core.competitions(name, kind, tier) VALUES ('AFCON Qualifiers', 'international', 1) RETURNING id").fetchone()[0]
        ed_afq = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id) VALUES (%s, 2025) RETURNING id", (c_afq,)).fetchone()[0]
        t_mag = self._mk_team("1. FC Magdeburg", "GER", "ot_pn88_mag", pitch_key="t_pn88_mag")
        t_opp_c = self._mk_team("Hamburger SV", "GER", "ot_pn88_hsv", pitch_key="t_pn88_hsv")
        t_zam = self._mk_team("Zambia", "ZAM", "ot_pn88_zam", is_national=True)
        t_zim = self._mk_team("Zimbabwe", "ZIM", "ot_pn88_zim", is_national=True)

        lu = _empty_lu_dict()

        # Pair 1 (kh unused bench sub — exact 37815/212338 Musonda shape!)
        p_mus_c = self._mk_player(
            "Lubambo Musonda", date(1995, 3, 1), "ZAM",
            pitch_key="p_pn88_lub", opta_key="op_pn88_louis",
            tm_key="333859", tm_name="Lubambo Musonda", tm_dob=date(1995, 3, 1),
            pa_names=("Lubambo Musonda",),
        )
        p_mus_d = self._mk_player("L. Musonda", date(1995, 3, 1), "ZAM", opta_key="op_pn88_lubambo")
        for k in range(3):
            m = self._mk_match(seed["ed_epl"], 2025, date(2025, 8, 1 + k), t_mag, t_opp_c, pitch_key=f"m_mus_{k}", opta_key=f"om_mus_{k}")
            self.db.execute("INSERT INTO core.lineups(season_id,match_id,team_id,side,confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m, t_mag, m, t_opp_c))
            for pid in (p_mus_c, p_mus_d):
                self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,true,8)", (m, t_mag, pid))
                self.db.execute("INSERT INTO core.player_match_stats(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_mag, pid))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_mag, p_mus_d))
            _append_lu_match(lu, f"om_mus_{k}", "ot_pn88_mag", "ot_pn88_hsv", [("op_pn88_lubambo", "Lubambo Musonda", 8, True, 90.0, 0.0, "Midfielder")])

        # AFCON Qualifiers Opta-only joint match (NO events_AFCON_Qualifiers.parquet!)
        m_afq = self._mk_match(ed_afq, 2025, date(2025, 9, 10), t_zam, t_zim, opta_key="om_afq_mus", source="opta")
        self.db.execute("INSERT INTO ops.family_provenance(match_id,family,provider) VALUES (%s,'summary','opta'),(%s,'events','opta'),(%s,'shots','opta'),(%s,'lineups','opta'),(%s,'player_stats','opta')", (m_afq,) * 5)
        self.db.execute("INSERT INTO core.lineups(season_id,match_id,team_id,side,confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m_afq, t_zam, m_afq, t_zim))
        self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,false,24),(2025,%s,%s,%s,true,8)", (m_afq, t_zam, p_mus_c, m_afq, t_zam, p_mus_d))
        self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,position,minutes_played) VALUES (2025,%s,%s,%s,'Substitute',0),(2025,%s,%s,%s,'Striker',13)", (m_afq, t_zam, p_mus_c, m_afq, t_zam, p_mus_d))
        self.db.execute("INSERT INTO core.player_match_stats(season_id,match_id,team_id,player_id,minutes_played,goals) VALUES (2025,%s,%s,%s,13,1)", (m_afq, t_zam, p_mus_c))
        self.db.execute("INSERT INTO core.opta_player_match_extra(season_id,match_id,team_id,player_id) VALUES (2025,%s,%s,%s)", (m_afq, t_zam, p_mus_c))
        self.db.execute("INSERT INTO core.match_actions(season_id,match_id,ordinal,event_id,team_id,player_id,type_code) VALUES (2025,%s,0,88101,%s,%s,1)", (m_afq, t_zam, p_mus_c))
        self.db.execute("INSERT INTO core.match_events(season_id,match_id,team_id,seq,event_type,minute,period,player_id) VALUES (2025,%s,%s,1,'goal',10,'first_half',%s)", (m_afq, t_zam, p_mus_c))
        self.db.execute("INSERT INTO core.shots(season_id,match_id,team_id,shot_no,provider_shot_key,period,minute,player_id,x,y,xg,outcome) VALUES (2025,%s,%s,1,'88101','first_half',10,%s,90.0,34.0,0.4,'goal')", (m_afq, t_zam, p_mus_c))
        _append_lu_match(
            lu, "om_afq_mus", "ot_pn88_zam", "ot_pn88_zim",
            [("op_pn88_lubambo", "L. Musonda", 8, True, 13.0, 0.0, "Striker"), ("op_pn88_louis", "L. Musonda", 24, False, 0.0, 0.0, "Substitute")],
        )

        # Pair 2 (Symmetric: kv unused bench sub, kh played! Both Opta-owned & PitchAPI-events joint matches!)
        p_sym_c = self._mk_player(
            "Sym Victim", date(1996, 4, 4), "ZAM",
            pitch_key="p_pn88_sym", opta_key="op_pn88_sym_kh",
            tm_key="333860", tm_name="Sym Victim", tm_dob=date(1996, 4, 4),
            pa_names=("Sym Victim",),
        )
        p_sym_d = self._mk_player("S. Victim", date(1996, 4, 4), "ZAM", opta_key="op_pn88_sym_kv")
        for k in range(3):
            m = self._mk_match(seed["ed_epl"], 2025, date(2025, 8, 10 + k), t_mag, t_opp_c, pitch_key=f"m_sym_{k}", opta_key=f"om_sym_{k}")
            self.db.execute("INSERT INTO core.lineups(season_id,match_id,team_id,side,confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m, t_mag, m, t_opp_c))
            for pid in (p_sym_c, p_sym_d):
                self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,true,11)", (m, t_mag, pid))
                self.db.execute("INSERT INTO core.player_match_stats(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_mag, pid))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_mag, p_sym_d))
            _append_lu_match(lu, f"om_sym_{k}", "ot_pn88_mag", "ot_pn88_hsv", [("op_pn88_sym_kv", "Sym Victim", 11, True, 90.0, 0.0, "Midfielder")])

        m_sym_opta = self._mk_match(ed_afq, 2025, date(2025, 9, 12), t_zam, t_zim, opta_key="om_afq_sym_opta", source="opta")
        self.db.execute("INSERT INTO ops.family_provenance(match_id,family,provider) VALUES (%s,'summary','opta'),(%s,'events','opta'),(%s,'shots','opta'),(%s,'lineups','opta'),(%s,'player_stats','opta')", (m_sym_opta,) * 5)
        self.db.execute("INSERT INTO core.lineups(season_id,match_id,team_id,side,confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m_sym_opta, t_zam, m_sym_opta, t_zim))
        self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,true,17),(2025,%s,%s,%s,false,11)", (m_sym_opta, t_zam, p_sym_c, m_sym_opta, t_zam, p_sym_d))
        self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,position,minutes_played) VALUES (2025,%s,%s,%s,'Midfielder',90),(2025,%s,%s,%s,'Substitute',0)", (m_sym_opta, t_zam, p_sym_c, m_sym_opta, t_zam, p_sym_d))
        self.db.execute("INSERT INTO core.player_match_stats(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,90)", (m_sym_opta, t_zam, p_sym_c))
        self.db.execute("INSERT INTO core.match_actions(season_id,match_id,ordinal,event_id,team_id,player_id,type_code) VALUES (2025,%s,0,88201,%s,%s,1)", (m_sym_opta, t_zam, p_sym_c))
        self.db.execute("INSERT INTO core.match_events(season_id,match_id,team_id,seq,event_type,minute,period,player_id) VALUES (2025,%s,%s,1,'goal',40,'first_half',%s)", (m_sym_opta, t_zam, p_sym_c))
        self.db.execute("INSERT INTO core.shots(season_id,match_id,team_id,shot_no,provider_shot_key,period,minute,player_id,x,y,xg,outcome) VALUES (2025,%s,%s,1,'88201','first_half',40,%s,88.0,34.0,0.3,'goal')", (m_sym_opta, t_zam, p_sym_c))
        _append_lu_match(
            lu, "om_afq_sym_opta", "ot_pn88_zam", "ot_pn88_zim",
            [("op_pn88_sym_kh", "Sym Hijacker", 17, True, 90.0, 0.0, "Midfielder"), ("op_pn88_sym_kv", "Sym Victim", 11, False, 0.0, 0.0, "Substitute")],
        )

        # Second joint match for Pair 2 where PitchAPI owns events/shots -> match_actions moves to h_pid, PitchAPI events/shots STAY on p_sym_c!
        m_sym_pa = self._mk_match(ed_afq, 2025, date(2025, 9, 14), t_zam, t_zim, pitch_key="pm_afq_sym_pa", opta_key="om_afq_sym_pa", source="pitchapi")
        self.db.execute("INSERT INTO ops.family_provenance(match_id,family,provider) VALUES (%s,'events','pitchapi'),(%s,'shots','pitchapi'),(%s,'lineups','pitchapi'),(%s,'player_stats','pitchapi')", (m_sym_pa,) * 4)
        self.db.execute("INSERT INTO core.lineups(season_id,match_id,team_id,side,confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m_sym_pa, t_zam, m_sym_pa, t_zim))
        self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,false,11),(2025,%s,%s,%s,true,17)", (m_sym_pa, t_zam, p_sym_c, m_sym_pa, t_zam, p_sym_d))
        self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,position,minutes_played) VALUES (2025,%s,%s,%s,'Midfielder',90),(2025,%s,%s,%s,'Substitute',0)", (m_sym_pa, t_zam, p_sym_c, m_sym_pa, t_zam, p_sym_d))
        self.db.execute("INSERT INTO core.match_actions(season_id,match_id,ordinal,event_id,team_id,player_id,type_code) VALUES (2025,%s,0,88251,%s,%s,1)", (m_sym_pa, t_zam, p_sym_c))
        self.db.execute("INSERT INTO core.match_events(season_id,match_id,team_id,seq,event_type,minute,period,player_id) VALUES (2025,%s,%s,1,'yellow_card',55,'second_half',%s)", (m_sym_pa, t_zam, p_sym_c))
        self.db.execute("INSERT INTO core.shots(season_id,match_id,team_id,shot_no,provider_shot_key,period,minute,player_id,x,y,xg,outcome) VALUES (2025,%s,%s,1,'s_pa_88251','second_half',55,%s,85.0,34.0,0.2,'miss')", (m_sym_pa, t_zam, p_sym_c))
        _append_lu_match(
            lu, "om_afq_sym_pa", "ot_pn88_zam", "ot_pn88_zim",
            [("op_pn88_sym_kh", "Sym Hijacker", 17, True, 90.0, 0.0, "Midfielder"), ("op_pn88_sym_kv", "Sym Victim", 11, False, 0.0, 0.0, "Substitute")],
        )

        # Pair 3 (Fail-closed bench yellow card on unused sub in opta_events.parquet -> MUST DEFER!)
        p_bc_c = self._mk_player(
            "Bench Card Victim", date(1997, 5, 5), "ZAM",
            pitch_key="p_pn88_bc", opta_key="op_pn88_bc_kh",
            tm_key="333861", tm_name="Bench Card Victim", tm_dob=date(1997, 5, 5),
            pa_names=("Bench Card Victim",),
        )
        p_bc_d = self._mk_player("B. Victim", date(1997, 5, 5), "ZAM", opta_key="op_pn88_bc_kv")
        for k in range(3):
            m = self._mk_match(seed["ed_epl"], 2025, date(2025, 8, 20 + k), t_mag, t_opp_c, pitch_key=f"m_bc_{k}", opta_key=f"om_bc_{k}")
            self.db.execute("INSERT INTO core.lineups(season_id,match_id,team_id,side,confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m, t_mag, m, t_opp_c))
            for pid in (p_bc_c, p_bc_d):
                self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,true,14)", (m, t_mag, pid))
                self.db.execute("INSERT INTO core.player_match_stats(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_mag, pid))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_mag, p_bc_d))
            _append_lu_match(lu, f"om_bc_{k}", "ot_pn88_mag", "ot_pn88_hsv", [("op_pn88_bc_kv", "Bench Card Victim", 14, True, 90.0, 0.0, "Midfielder")])
        m_bc_j = self._mk_match(ed_afq, 2025, date(2025, 9, 18), t_zam, t_zim, opta_key="om_afq_bc", source="opta")
        self.db.execute("INSERT INTO ops.family_provenance(match_id,family,provider) VALUES (%s,'summary','opta'),(%s,'events','opta'),(%s,'shots','opta'),(%s,'lineups','opta'),(%s,'player_stats','opta')", (m_bc_j,) * 5)
        self.db.execute("INSERT INTO core.lineups(season_id,match_id,team_id,side,confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m_bc_j, t_zam, m_bc_j, t_zim))
        self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,false,25),(2025,%s,%s,%s,true,14)", (m_bc_j, t_zam, p_bc_c, m_bc_j, t_zam, p_bc_d))
        self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,position,minutes_played) VALUES (2025,%s,%s,%s,'Substitute',0),(2025,%s,%s,%s,'Midfielder',90)", (m_bc_j, t_zam, p_bc_c, m_bc_j, t_zam, p_bc_d))
        self.db.execute("INSERT INTO core.match_events(season_id,match_id,team_id,seq,event_type,minute,period,player_id) VALUES (2025,%s,%s,1,'yellow_card',75,'second_half',%s)", (m_bc_j, t_zam, p_bc_c))
        self.db.execute("INSERT INTO core.match_actions(season_id,match_id,ordinal,event_id,team_id,player_id,type_code) VALUES (2025,%s,0,88301,%s,%s,1)", (m_bc_j, t_zam, p_bc_c))
        _append_lu_match(
            lu, "om_afq_bc", "ot_pn88_zam", "ot_pn88_zim",
            [("op_pn88_bc_kv", "Bench Card Victim", 14, True, 90.0, 0.0, "Midfielder"), ("op_pn88_bc_kh", "Bench Card Sub", 25, False, 0.0, 0.0, "Substitute")],
        )

        with tempfile.TemporaryDirectory() as td, psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            td_path = Path(td)
            p_pl = _write_parquet(
                td_path / "opta_players.parquet",
                {
                    "player_id": ["op_pn88_louis", "op_pn88_lubambo", "op_pn88_sym_kh", "op_pn88_sym_kv", "op_pn88_bc_kh", "op_pn88_bc_kv"],
                    "player_name": ["L. Musonda", "L. Musonda", "S. Hijacker", "S. Victim", "B. Sub", "B. Victim"],
                    "first_name": ["Louis", "Sailas Lubambo", "Samuel", "Sym", "Bench", "Bench Card"],
                    "last_name": ["Musonda", "Musonda", "Hijacker", "Victim", "Sub", "Victim"],
                    "dob": ["2001-06-01", "1995-03-01", "1992-01-01", "1996-04-04", "1999-02-02", "1997-05-05"],
                    "nationality": ["Zambia"] * 6,
                },
            )
            p_lu = _write_parquet(td_path / "opta_lineups.parquet", lu)
            p_ps = _write_parquet(
                td_path / "opta_player_stats.parquet",
                {
                    "match_id": ["om_afq_mus", "om_afq_mus", "om_afq_sym_opta", "om_afq_sym_opta", "om_afq_sym_pa", "om_afq_sym_pa", "om_afq_bc", "om_afq_bc"],
                    "player_id": ["op_pn88_lubambo", "op_pn88_louis", "op_pn88_sym_kh", "op_pn88_sym_kv", "op_pn88_sym_kh", "op_pn88_sym_kv", "op_pn88_bc_kv", "op_pn88_bc_kh"],
                    "minsPlayed": [13.0, None, 90.0, None, 90.0, None, 90.0, None],
                    "touches": [12.0, None, 55.0, None, 48.0, None, 45.0, None],
                    "yellowCard": [None, None, None, None, None, None, None, None],
                },
            )
            p_ev = _write_parquet(
                td_path / "opta_events.parquet",
                {
                    "match_id": ["om_afq_mus", "om_afq_sym_opta", "om_afq_bc"],
                    "team_id": ["ot_pn88_zam"] * 3,
                    "event_id": ["ev_mus_1", "ev_sym_1", "ev_bc_1"],
                    "event_type": ["goal", "goal", "yellow_card"],
                    "minute": [10, 40, 75],
                    "second": [0, 0, 0],
                    "player_id": ["op_pn88_lubambo", "op_pn88_sym_kh", "op_pn88_bc_kh"],
                    "assist_player_id": [None, None, None],
                    "player_on_id": [None, None, None],
                    "player_off_id": [None, None, None],
                },
            )

            self.db.execute("SET ROLE vega_collect")
            try:
                dry = ownership.repair_player_ownership(
                    self.db, calc_conn=calc_conn,
                    opta_players_path=p_pl, opta_lineups_path=p_lu, opta_events_path=p_ev,
                    scratch_dir=td_path, dry_run=True,
                )
                self.assertEqual(dry["hijacks_found"], 3, dry)
                self.assertEqual(dry["hijacks_deferred_joint_facts"], 1, f"Only bench-card pair MUST stay deferred, got {dry}")

                res = ownership.repair_player_ownership(
                    self.db, calc_conn=calc_conn,
                    opta_players_path=p_pl, opta_lineups_path=p_lu, opta_events_path=p_ev,
                    scratch_dir=td_path, dry_run=False,
                )
            finally:
                self.db.execute("RESET ROLE")

            self.assertEqual(res["hijacks_repaired"], 2, res)
            self.assertEqual(res["hijacks_deferred_joint_facts"], 1, res)

            # Pair 1 (Musonda): Lubambo (p_mus_c) keeps ALL actions/events/shots/pms; Louis (h_louis) gets ONLY 0-min bench lineup!
            h_louis = self.db.execute("SELECT entity_id FROM core.provider_ids WHERE entity_type='player' AND provider='opta' AND provider_key='op_pn88_louis' AND is_current").fetchone()[0]
            self.assertNotEqual(h_louis, p_mus_c)
            self.assertEqual(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_mus_d,)).fetchone()[0], p_mus_c)
            self.assertEqual(self.db.execute("SELECT player_id FROM core.match_actions WHERE match_id=%s AND event_id=88101", (m_afq,)).fetchone()[0], p_mus_c)
            self.assertEqual(self.db.execute("SELECT player_id FROM core.match_events WHERE match_id=%s AND seq=1", (m_afq,)).fetchone()[0], p_mus_c)
            self.assertEqual(self.db.execute("SELECT player_id FROM core.shots WHERE match_id=%s AND shot_no=1", (m_afq,)).fetchone()[0], p_mus_c)
            self.assertEqual(self.db.execute("SELECT player_id FROM core.player_match_stats WHERE match_id=%s", (m_afq,)).fetchall(), [(p_mus_c,)])
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.opta_player_match_extra WHERE match_id=%s AND player_id=%s", (m_afq, h_louis)).fetchone()[0], 0)
            self.assertEqual(self.db.execute("SELECT shirt_number, is_starter FROM core.lineup_players WHERE match_id=%s AND player_id=%s", (m_afq, h_louis)).fetchone(), (24, False))
            self.assertEqual(self.db.execute("SELECT minutes_played FROM core.opta_lineup_details WHERE match_id=%s AND player_id=%s", (m_afq, h_louis)).fetchone()[0], 0)

            # Pair 2 (Symmetric kv unused):
            h_sym = self.db.execute("SELECT entity_id FROM core.provider_ids WHERE entity_type='player' AND provider='opta' AND provider_key='op_pn88_sym_kh' AND is_current").fetchone()[0]
            # Opta-owned match: actions, events, shots moved to h_sym!
            self.assertEqual(self.db.execute("SELECT player_id FROM core.match_actions WHERE match_id=%s AND event_id=88201", (m_sym_opta,)).fetchone()[0], h_sym)
            self.assertEqual(self.db.execute("SELECT player_id FROM core.match_events WHERE match_id=%s AND seq=1", (m_sym_opta,)).fetchone()[0], h_sym)
            self.assertEqual(self.db.execute("SELECT player_id FROM core.shots WHERE match_id=%s AND shot_no=1", (m_sym_opta,)).fetchone()[0], h_sym)
            # PitchAPI-owned match: match_actions moved to h_sym, PitchAPI events/shots STAYED untouched on p_sym_c!
            self.assertEqual(self.db.execute("SELECT player_id FROM core.match_actions WHERE match_id=%s AND event_id=88251", (m_sym_pa,)).fetchone()[0], h_sym)
            self.assertEqual(self.db.execute("SELECT player_id FROM core.match_events WHERE match_id=%s AND seq=1", (m_sym_pa,)).fetchone()[0], p_sym_c)
            self.assertEqual(self.db.execute("SELECT player_id FROM core.shots WHERE match_id=%s AND shot_no=1", (m_sym_pa,)).fetchone()[0], p_sym_c)

            # Pair 3 (Bench card on unused sub): stayed deferred with 0 mutations!
            self.assertIsNone(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_bc_d,)).fetchone()[0])

    # ------------------------------------------------------------------
    # 4. PN-88 Upgrade B: `opta_actions_only_on_pitchapi_match`
    #    (561/211602 Adediran/Coudek with PitchAPI Coudek adoption +
    #    15639/212337 Fassbender/Wolski + PitchAPI events/shots/lp/pms guard!)
    # ------------------------------------------------------------------
    def test_pn88_upgrade_b_pitchapi_match_actions_only_adediran_coudek_and_fassbender_wolski(self):
        self._reset_data()
        seed = self._seed_world()
        from vega.panna import ownership

        c_cz = self.db.execute("INSERT INTO core.competitions(name, country_code, kind, tier) VALUES ('Czech Liga', 'CZE', 'league', 1) RETURNING id").fetchone()[0]
        ed_cz = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id) VALUES (%s, 2025) RETURNING id", (c_cz,)).fetchone()[0]
        c_pl = self.db.execute("INSERT INTO core.competitions(name, country_code, kind, tier) VALUES ('Ekstraklasa', 'POL', 'league', 1) RETURNING id").fetchone()[0]
        ed_pl = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id) VALUES (%s, 2025) RETURNING id", (c_pl,)).fetchone()[0]
        self.db.execute(
            "INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('competition','opta','Czech_Liga',%s,true),('competition','opta','Ekstraklasa',%s,true)",
            (c_cz, c_pl),
        )

        t_cb = self._mk_team("SK Dynamo Ceske Budejovice", "CZE", "ot_pn88_cb", pitch_key="t_pn88_cb")
        t_sp = self._mk_team("AC Sparta Praha", "CZE", "ot_pn88_sp", pitch_key="t_pn88_sp")
        t_nie = self._mk_team("Bruk-Bet Termalica Nieciecza", "POL", "ot_pn88_nie", pitch_key="t_pn88_nie")
        t_leg = self._mk_team("Legia Warszawa", "POL", "ot_pn88_leg", pitch_key="t_pn88_leg")
        p_third_cz = self._mk_player("Czech Teammate", date(1998, 7, 7), "CZE", opta_key="op_pn88_3rd_cz")
        p_third_pl = self._mk_player("Polish Teammate", date(1998, 8, 8), "POL", opta_key="op_pn88_3rd_pl")
        pos_rw = 85
        pos_cb = 35

        lu = _empty_lu_dict()

        # Pair 1: 561/211602 (Adediran / Coudek) WITH existing PitchAPI Ondrej Coudek (adopted as h_pid!)
        p_ade_c = self._mk_player(
            "Quadri Adebayo Adediran", date(2000, 10, 10), "NGA",
            pitch_key="p_pn88_ade", opta_key="op_pn88_coudek",
            pa_names=("Quadri Adebayo Adediran",),
        )
        p_ade_d = self._mk_player("Q. Adediran", date(2000, 10, 10), "NGA", opta_key="op_pn88_adediran")
        p_coudek_pa = self._mk_player(
            "Ondrej Coudek", date(2004, 10, 25), "CZE",
            pitch_key="p_pn88_coudek_pa",
            pa_names=("Ondrej Coudek",),
        )
        for k in range(3):
            m = self._mk_match(ed_cz, 2025, date(2025, 8, 1 + k), t_cb, t_sp, pitch_key=f"m_cz_q_{k}", opta_key=f"om_cz_q_{k}", source="pitchapi")
            self.db.execute("INSERT INTO core.lineups(season_id,match_id,team_id,side,confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m, t_cb, m, t_sp))
            for pid in (p_ade_c, p_ade_d):
                self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,true,7)", (m, t_cb, pid))
                self.db.execute("INSERT INTO core.player_match_stats(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_cb, pid))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_cb, p_ade_d))
            _append_lu_match(lu, f"om_cz_q_{k}", "ot_pn88_cb", "ot_pn88_sp", [("op_pn88_adediran", "Q. Adediran", 7, True, 90.0, 0.0, "Midfielder")])

        # Dual PitchAPI+Opta joint match 1A: source='pitchapi', PitchAPI owns lineups/player_stats/events/shots!
        m_cz_j1 = self._mk_match(ed_cz, 2025, date(2025, 9, 1), t_cb, t_sp, pitch_key="m_cz_j1_pa", opta_key="om_cz_j1", source="pitchapi")
        # Dual PitchAPI+Opta joint match 1B: source='pitchapi', Opta overwrote lineups/player_stats provenance, PitchAPI owns events/shots,
        # while p_ade_c holds Adediran's PitchAPI shirt #7 + calibrated xG 0.42!
        m_cz_j2 = self._mk_match(ed_cz, 2025, date(2025, 9, 8), t_cb, t_sp, pitch_key="m_cz_j2_pa", opta_key="om_cz_j2", source="pitchapi")
        self.db.execute(
            """INSERT INTO ops.family_provenance(match_id,family,provider)
               VALUES (%s,'lineups','pitchapi'),(%s,'player_stats','pitchapi'),(%s,'events','pitchapi'),(%s,'shots','pitchapi'),
                      (%s,'lineups','opta'),(%s,'player_stats','opta'),(%s,'events','pitchapi'),(%s,'shots','pitchapi')""",
            (m_cz_j1, m_cz_j1, m_cz_j1, m_cz_j1, m_cz_j2, m_cz_j2, m_cz_j2, m_cz_j2),
        )
        for mj, omj, base_ev in ((m_cz_j1, "om_cz_j1", 56100), (m_cz_j2, "om_cz_j2", 56200)):
            self.db.execute("INSERT INTO core.lineups(season_id,match_id,team_id,side,confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (mj, t_cb, mj, t_sp))
            # Adediran (p_ade_c) holds his PitchAPI #7 + calibrated stats; Coudek (p_coudek_pa) holds his PitchAPI #15 + stats; p_ade_d holds Adediran's Opta rows!
            self.db.execute(
                """INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number,position_id)
                   VALUES (2025,%s,%s,%s,true,7,%s),(2025,%s,%s,%s,true,15,%s),(2025,%s,%s,%s,true,7,NULL)""",
                (mj, t_cb, p_ade_c, pos_rw, mj, t_cb, p_coudek_pa, pos_cb, mj, t_cb, p_ade_d),
            )
            self.db.execute(
                """INSERT INTO core.player_match_stats(season_id,match_id,team_id,player_id,minutes_played,accurate_passes,touches,xg)
                   VALUES (2025,%s,%s,%s,87,42,64,0.42),(2025,%s,%s,%s,90,33,51,0.05),(2025,%s,%s,%s,85,38,NULL,0.39)""",
                (mj, t_cb, p_ade_c, mj, t_cb, p_coudek_pa, mj, t_cb, p_ade_d),
            )
            # p_ade_c holds Coudek's Opta lineup/extra rows (from k_h), p_ade_d holds Adediran's Opta lineup/extra rows (from k_v)!
            self.db.execute(
                "INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,position,minutes_played) VALUES (2025,%s,%s,%s,'Defender',90),(2025,%s,%s,%s,'Attacking Midfielder',87)",
                (mj, t_cb, p_ade_c, mj, t_cb, p_ade_d),
            )
            self.db.execute(
                "INSERT INTO core.opta_player_match_extra(season_id,match_id,team_id,player_id) VALUES (2025,%s,%s,%s),(2025,%s,%s,%s)",
                (mj, t_cb, p_ade_c, mj, t_cb, p_ade_d),
            )
            # PitchAPI match_events & shots on p_ade_c (MUST remain 100% untouched!)
            self.db.execute("INSERT INTO core.match_events(season_id,match_id,team_id,seq,event_type,minute,period,player_id) VALUES (2025,%s,%s,1,'goal',25,'first_half',%s)", (mj, t_cb, p_ade_c))
            self.db.execute("INSERT INTO core.shots(season_id,match_id,team_id,shot_no,provider_shot_key,period,minute,player_id,x,y,xg,outcome) VALUES (2025,%s,%s,1,%s,'first_half',25,%s,94.0,34.0,0.42,'goal')", (mj, t_cb, f"s_pa_{base_ev}", p_ade_c))
            # Mixed Opta match_actions on p_ade_c (Coudek + Adediran) + untouched 3rd-party action!
            self.db.execute(
                """INSERT INTO core.match_actions(season_id,match_id,ordinal,event_id,team_id,player_id,type_code,period_code,minute,second,outcome_code)
                   VALUES (2025,%s,0,%s,%s,%s,1,1,5,0,1),
                          (2025,%s,1,%s,%s,%s,1,1,20,0,1),
                          (2025,%s,2,%s,%s,%s,1,2,70,0,1)""",
                (mj, base_ev + 1, t_cb, p_third_cz, mj, base_ev + 2, t_cb, p_ade_c, mj, base_ev + 3, t_cb, p_ade_c),
            )
            _append_lu_match(
                lu, omj, "ot_pn88_cb", "ot_pn88_sp",
                [("op_pn88_adediran", "Q. Adediran", 7, True, 87.0, 0.0, "Attacking Midfielder"), ("op_pn88_coudek", "O. Coudek", 15, True, 90.0, 0.0, "Defender"), ("op_pn88_3rd_cz", "Czech Teammate", 4, True, 90.0, 0.0, "Defender")],
            )

        # Pair 2: 15639/212337 (Fassbender / Wolski) WITHOUT pre-existing PitchAPI Wolski -> new h_pid created!
        p_fas_c = self._mk_player(
            "Morgan Fassbender", date(1998, 10, 18), "GER",
            pitch_key="p_pn88_fas", opta_key="op_pn88_wolski",
            tm_key="346309", tm_name="Morgan Fassbender", tm_dob=date(1998, 10, 18),
            pa_names=("Morgan Fassbender",),
        )
        p_fas_d = self._mk_player("M. Fassbender", date(1998, 10, 18), "GER", opta_key="op_pn88_fassbender")
        for k in range(3):
            m = self._mk_match(ed_pl, 2025, date(2025, 8, 10 + k), t_nie, t_leg, pitch_key=f"m_pl_q_{k}", opta_key=f"om_pl_q_{k}", source="pitchapi")
            self.db.execute("INSERT INTO core.lineups(season_id,match_id,team_id,side,confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m, t_nie, m, t_leg))
            for pid in (p_fas_c, p_fas_d):
                self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,true,7)", (m, t_nie, pid))
                self.db.execute("INSERT INTO core.player_match_stats(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,82)", (m, t_nie, pid))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,82)", (m, t_nie, p_fas_d))
            _append_lu_match(lu, f"om_pl_q_{k}", "ot_pn88_nie", "ot_pn88_leg", [("op_pn88_fassbender", "M. Fassbender", 7, True, 82.0, 0.0, "Striker")])

        m_pl_j = self._mk_match(ed_pl, 2025, date(2025, 9, 15), t_nie, t_leg, pitch_key="m_pl_j_pa", opta_key="om_pl_j", source="pitchapi")
        self.db.execute("INSERT INTO ops.family_provenance(match_id,family,provider) VALUES (%s,'lineups','pitchapi'),(%s,'player_stats','pitchapi'),(%s,'events','pitchapi'),(%s,'shots','pitchapi')", (m_pl_j,) * 4)
        self.db.execute("INSERT INTO core.lineups(season_id,match_id,team_id,side,confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m_pl_j, t_nie, m_pl_j, t_leg))
        self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number,position_id) VALUES (2025,%s,%s,%s,true,7,%s),(2025,%s,%s,%s,true,7,NULL)", (m_pl_j, t_nie, p_fas_c, pos_rw, m_pl_j, t_nie, p_fas_d))
        self.db.execute("INSERT INTO core.player_match_stats(season_id,match_id,team_id,player_id,minutes_played,accurate_passes,touches,xg) VALUES (2025,%s,%s,%s,82,31,55,0.55),(2025,%s,%s,%s,80,29,NULL,0.50)", (m_pl_j, t_nie, p_fas_c, m_pl_j, t_nie, p_fas_d))
        self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,position,minutes_played) VALUES (2025,%s,%s,%s,'Midfielder',68),(2025,%s,%s,%s,'Striker',82)", (m_pl_j, t_nie, p_fas_c, m_pl_j, t_nie, p_fas_d))
        self.db.execute("INSERT INTO core.match_events(season_id,match_id,team_id,seq,event_type,minute,period,player_id) VALUES (2025,%s,%s,1,'goal',30,'first_half',%s)", (m_pl_j, t_nie, p_fas_c))
        self.db.execute("INSERT INTO core.shots(season_id,match_id,team_id,shot_no,provider_shot_key,period,minute,player_id,x,y,xg,outcome) VALUES (2025,%s,%s,1,'s_pl_1','first_half',30,%s,92.0,34.0,0.55,'goal')", (m_pl_j, t_nie, p_fas_c))
        self.db.execute(
            """INSERT INTO core.match_actions(season_id,match_id,ordinal,event_id,team_id,player_id,type_code,period_code,minute,second,outcome_code)
               VALUES (2025,%s,0,15601,%s,%s,1,1,10,0,1),
                      (2025,%s,1,15602,%s,%s,1,1,30,0,1),
                      (2025,%s,2,15603,%s,%s,1,2,60,0,1)""",
            (m_pl_j, t_nie, p_third_pl, m_pl_j, t_nie, p_fas_c, m_pl_j, t_nie, p_fas_c),
        )
        _append_lu_match(
            lu, "om_pl_j", "ot_pn88_nie", "ot_pn88_leg",
            [("op_pn88_fassbender", "M. Fassbender", 7, True, 82.0, 0.0, "Striker"), ("op_pn88_wolski", "M. Wolski", 6, True, 68.0, 0.0, "Midfielder"), ("op_pn88_3rd_pl", "Polish Teammate", 5, True, 90.0, 0.0, "Defender")],
        )

        # Pair 3 (Fail-closed guard: PitchAPI match WITH Opta-owned events `has_c_ev=True` -> MUST STILL DEFER!)
        p_blk_c = self._mk_player(
            "Blocked PA Events Victim", date(1997, 3, 3), "POL",
            pitch_key="p_pn88_blk", opta_key="op_pn88_blk_kh",
            tm_key="346310", tm_name="Blocked PA Events Victim", tm_dob=date(1997, 3, 3),
            pa_names=("Blocked PA Events Victim",),
        )
        p_blk_d = self._mk_player("B. Victim", date(1997, 3, 3), "POL", opta_key="op_pn88_blk_kv")
        for k in range(3):
            m = self._mk_match(ed_pl, 2025, date(2025, 8, 20 + k), t_nie, t_leg, pitch_key=f"m_blk_q_{k}", opta_key=f"om_blk_q_{k}", source="pitchapi")
            self.db.execute("INSERT INTO core.lineups(season_id,match_id,team_id,side,confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m, t_nie, m, t_leg))
            for pid in (p_blk_c, p_blk_d):
                self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,true,19)", (m, t_nie, pid))
                self.db.execute("INSERT INTO core.player_match_stats(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_nie, pid))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_nie, p_blk_d))
            _append_lu_match(lu, f"om_blk_q_{k}", "ot_pn88_nie", "ot_pn88_leg", [("op_pn88_blk_kv", "Blocked PA Events Victim", 19, True, 90.0, 0.0, "Midfielder")])
        m_blk_j = self._mk_match(ed_pl, 2025, date(2025, 9, 22), t_nie, t_leg, pitch_key="m_blk_j_pa", opta_key="om_blk_j", source="pitchapi")
        self.db.execute("INSERT INTO ops.family_provenance(match_id,family,provider) VALUES (%s,'events','opta')", (m_blk_j,))
        self.db.execute("INSERT INTO core.lineups(season_id,match_id,team_id,side,confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m_blk_j, t_nie, m_blk_j, t_leg))
        self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,true,18),(2025,%s,%s,%s,true,19)", (m_blk_j, t_nie, p_blk_c, m_blk_j, t_nie, p_blk_d))
        self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,90),(2025,%s,%s,%s,90)", (m_blk_j, t_nie, p_blk_c, m_blk_j, t_nie, p_blk_d))
        self.db.execute("INSERT INTO core.match_events(season_id,match_id,team_id,seq,event_type,minute,period,player_id) VALUES (2025,%s,%s,1,'goal',50,'second_half',%s)", (m_blk_j, t_nie, p_blk_c))
        self.db.execute("INSERT INTO core.match_actions(season_id,match_id,ordinal,event_id,team_id,player_id,type_code) VALUES (2025,%s,0,15701,%s,%s,1)", (m_blk_j, t_nie, p_blk_c))
        _append_lu_match(lu, "om_blk_j", "ot_pn88_nie", "ot_pn88_leg", [("op_pn88_blk_kv", "Blocked PA Events Victim", 19, True, 90.0, 0.0, "Midfielder"), ("op_pn88_blk_kh", "Other Blk Hijacker", 18, True, 90.0, 0.0, "Midfielder")])

        with tempfile.TemporaryDirectory() as td, psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            td_path = Path(td)
            p_pl = _write_parquet(
                td_path / "opta_players.parquet",
                {
                    "player_id": ["op_pn88_coudek", "op_pn88_adediran", "op_pn88_wolski", "op_pn88_fassbender", "op_pn88_blk_kh", "op_pn88_blk_kv"],
                    "player_name": ["O. Coudek", "Q. Adediran", "M. Wolski", "M. Fassbender", "O. Blk", "B. Victim"],
                    "first_name": ["Ondrej", "Quadri Adebayo", "Maciej", "Morgan", "Other", "Blocked PA Events"],
                    "last_name": ["Coudek", "Adediran", "Wolski", "Fassbender", "Blk", "Victim"],
                    "dob": ["2004-10-25", "2000-10-10", "1997-03-29", "1998-10-18", "1991-01-01", "1997-03-03"],
                    "nationality": ["Czech Republic", "Nigeria", "Poland", "Germany", "Poland", "Poland"],
                },
            )
            p_lu = _write_parquet(td_path / "opta_lineups.parquet", lu)
            _write_parquet(
                td_path / "events_Czech_Liga.parquet",
                {
                    "match_id": ["om_cz_j1"] * 3 + ["om_cz_j2"] * 3,
                    "team_id": ["ot_pn88_cb"] * 6,
                    "player_id": ["op_pn88_3rd_cz", "op_pn88_adediran", "op_pn88_coudek", "op_pn88_3rd_cz", "op_pn88_adediran", "op_pn88_coudek"],
                    "event_id": [56101.0, 56102.0, 56103.0, 56201.0, 56202.0, 56203.0],
                    "type_id": [1.0] * 6,
                    "period_id": [1.0, 1.0, 2.0, 1.0, 1.0, 2.0],
                    "minute": [5.0, 20.0, 70.0, 5.0, 20.0, 70.0],
                    "second": [0.0] * 6,
                    "outcome": [1.0] * 6,
                    "x": [50.0] * 6,
                    "y": [50.0] * 6,
                    "end_x": [60.0] * 6,
                    "end_y": [50.0] * 6,
                    "qualifier_json": ["{}"] * 6,
                },
            )
            _write_parquet(
                td_path / "events_Ekstraklasa.parquet",
                {
                    "match_id": ["om_pl_j"] * 3 + ["om_blk_j"],
                    "team_id": ["ot_pn88_nie"] * 4,
                    "player_id": ["op_pn88_3rd_pl", "op_pn88_fassbender", "op_pn88_wolski", "op_pn88_blk_kh"],
                    "event_id": [15601.0, 15602.0, 15603.0, 15701.0],
                    "type_id": [1.0] * 4,
                    "period_id": [1.0, 1.0, 2.0, 1.0],
                    "minute": [10.0, 30.0, 60.0, 50.0],
                    "second": [0.0] * 4,
                    "outcome": [1.0] * 4,
                    "x": [50.0] * 4,
                    "y": [50.0] * 4,
                    "end_x": [60.0] * 4,
                    "end_y": [50.0] * 4,
                    "qualifier_json": ["{}"] * 4,
                },
            )

            self.db.execute("SET ROLE vega_collect")
            try:
                dry = ownership.repair_player_ownership(
                    self.db, calc_conn=calc_conn,
                    opta_players_path=p_pl, opta_lineups_path=p_lu, scratch_dir=td_path, dry_run=True,
                )
                self.assertEqual(dry["hijacks_found"], 3, dry)
                self.assertEqual(dry["hijacks_deferred_joint_facts"], 1, f"Only has_c_ev PitchAPI pair MUST stay deferred, got {dry}")
                self.assertEqual(dry["hijacks_joint_resolved_parquet"], 2, dry)

                res = ownership.repair_player_ownership(
                    self.db, calc_conn=calc_conn,
                    opta_players_path=p_pl, opta_lineups_path=p_lu, scratch_dir=td_path, dry_run=False,
                )
            finally:
                self.db.execute("RESET ROLE")

            self.assertEqual(res["hijacks_repaired"], 2, res)
            self.assertEqual(res["hijacks_adopted_existing"], 1, res)
            self.assertEqual(res["hijacks_deferred_joint_facts"], 1, res)
            self.assertEqual(res["hijacks_joint_resolved_parquet"], 2, res)

            # Pair 1 (Adediran/Coudek): Coudek key adopted onto existing PitchAPI p_coudek_pa!
            self.assertEqual(
                self.db.execute("SELECT entity_id FROM core.provider_ids WHERE entity_type='player' AND provider='opta' AND provider_key='op_pn88_coudek' AND is_current").fetchone()[0],
                p_coudek_pa,
            )
            self.assertEqual(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_ade_d,)).fetchone()[0], p_ade_c)
            for mj, base_ev in ((m_cz_j1, 56100), (m_cz_j2, 56200)):
                # Exact match_actions split + untouched 3rd party!
                self.assertEqual(
                    self.db.execute("SELECT event_id, player_id FROM core.match_actions WHERE match_id=%s ORDER BY event_id", (mj,)).fetchall(),
                    [(base_ev + 1, p_third_cz), (base_ev + 2, p_ade_c), (base_ev + 3, p_coudek_pa)],
                )
                # PitchAPI match_events, shots, lineup_players (#7 + pos_rw), AND calibrated player_match_stats (xg=0.42) 100% UNTOUCHED on p_ade_c!
                self.assertEqual(self.db.execute("SELECT player_id FROM core.match_events WHERE match_id=%s AND seq=1", (mj,)).fetchone()[0], p_ade_c)
                self.assertEqual(self.db.execute("SELECT player_id, provider_shot_key FROM core.shots WHERE match_id=%s AND shot_no=1", (mj,)).fetchone(), (p_ade_c, f"s_pa_{base_ev}"))
                self.assertEqual(
                    self.db.execute("SELECT shirt_number, position_id FROM core.lineup_players WHERE match_id=%s AND player_id=%s", (mj, p_ade_c)).fetchone(),
                    (7, pos_rw),
                    f"Adediran PitchAPI lineup_players (#7, pos_rw) MUST NOT be clobbered on match {mj}!",
                )
                # PitchAPI lineup_players (#7 + pos_rw) and PitchAPI touches (64) MUST stay on p_ade_c (NEVER moved to p_coudek_pa!).
                # On m_cz_j1 (player_stats='pitchapi'), PitchAPI minutes_played=87 & accurate_passes=42 stay authoritative while Opta xMetrics (xg=0.39) coalesce per Fable P1 #3;
                # on m_cz_j2 (player_stats='opta'), Opta minutes_played=85 & accurate_passes=38 coalesce from p_ade_d per Astra P0-4 while PitchAPI touches=64 stays intact!
                pms_ade = self.db.execute(
                    "SELECT minutes_played, accurate_passes, touches, xg FROM core.player_match_stats WHERE match_id=%s AND player_id=%s",
                    (mj, p_ade_c),
                ).fetchone()
                self.assertEqual(pms_ade[2], 64, f"Adediran PitchAPI touches MUST NOT be lost on match {mj}!")
                self.assertAlmostEqual(pms_ade[3], 0.39, places=2, msg=f"Adediran Opta xMetrics (xg) should coalesce on match {mj}!")
                if mj == m_cz_j1:
                    self.assertEqual((pms_ade[0], pms_ade[1]), (87, 42), "PitchAPI-owned player_stats must preserve minutes & passes on m_cz_j1!")
                else:
                    self.assertEqual((pms_ade[0], pms_ade[1]), (85, 38), "Opta-owned player_stats coalesces Adediran's Opta p_ade_d stats on m_cz_j2!")
                # Coudek's PitchAPI lineup (#15, pos_cb), pms (90, 33, 51, xg=0.05), AND moved Opta lineup_details (Defender, 90) intact!
                self.assertEqual(
                    self.db.execute("SELECT shirt_number, position_id FROM core.lineup_players WHERE match_id=%s AND player_id=%s", (mj, p_coudek_pa)).fetchone(),
                    (15, pos_cb),
                )
                pms_cou = self.db.execute(
                    "SELECT minutes_played, accurate_passes, touches, xg FROM core.player_match_stats WHERE match_id=%s AND player_id=%s",
                    (mj, p_coudek_pa),
                ).fetchone()
                self.assertEqual((pms_cou[0], pms_cou[1], pms_cou[2]), (90, 33, 51))
                self.assertAlmostEqual(pms_cou[3], 0.05, places=2)
                self.assertEqual(
                    self.db.execute("SELECT position, minutes_played FROM core.opta_lineup_details WHERE match_id=%s AND player_id=%s", (mj, p_coudek_pa)).fetchone(),
                    ("Defender", 90),
                )
                self.assertEqual(
                    self.db.execute("SELECT position, minutes_played FROM core.opta_lineup_details WHERE match_id=%s AND player_id=%s", (mj, p_ade_c)).fetchone(),
                    ("Attacking Midfielder", 87),
                )

            # Pair 2 (Fassbender/Wolski): new h_wolski created, match_actions split cleanly, PitchAPI events/shots/lp/pms preserved!
            h_wolski = self.db.execute("SELECT entity_id FROM core.provider_ids WHERE entity_type='player' AND provider='opta' AND provider_key='op_pn88_wolski' AND is_current").fetchone()[0]
            self.assertNotEqual(h_wolski, p_fas_c)
            self.assertEqual(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_fas_d,)).fetchone()[0], p_fas_c)
            self.assertEqual(
                self.db.execute("SELECT event_id, player_id FROM core.match_actions WHERE match_id=%s ORDER BY event_id", (m_pl_j,)).fetchall(),
                [(15601, p_third_pl), (15602, p_fas_c), (15603, h_wolski)],
            )
            self.assertEqual(self.db.execute("SELECT player_id FROM core.match_events WHERE match_id=%s AND seq=1", (m_pl_j,)).fetchone()[0], p_fas_c)
            self.assertEqual(self.db.execute("SELECT player_id FROM core.shots WHERE match_id=%s AND shot_no=1", (m_pl_j,)).fetchone()[0], p_fas_c)
            self.assertEqual(self.db.execute("SELECT shirt_number, position_id FROM core.lineup_players WHERE match_id=%s AND player_id=%s", (m_pl_j, p_fas_c)).fetchone(), (7, pos_rw))
            pms_fas = self.db.execute(
                "SELECT minutes_played, accurate_passes, touches, xg FROM core.player_match_stats WHERE match_id=%s AND player_id=%s",
                (m_pl_j, p_fas_c),
            ).fetchone()
            self.assertEqual((pms_fas[0], pms_fas[1], pms_fas[2]), (82, 31, 55))
            self.assertAlmostEqual(pms_fas[3], 0.50, places=2)
            self.assertEqual(
                self.db.execute("SELECT position, minutes_played FROM core.opta_lineup_details WHERE match_id=%s AND player_id=%s", (m_pl_j, h_wolski)).fetchone(),
                ("Midfielder", 68),
            )
            self.assertEqual(
                self.db.execute("SELECT position, minutes_played FROM core.opta_lineup_details WHERE match_id=%s AND player_id=%s", (m_pl_j, p_fas_c)).fetchone(),
                ("Striker", 82),
            )

            # Pair 3 (PitchAPI match with has_c_ev=True): stayed deferred with 0 mutations!
            self.assertIsNone(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_blk_d,)).fetchone()[0])
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM ops.identity_review WHERE reason='UNSEPARABLE_JOINT_MATCH_FACTS' AND context LIKE '%pitchapi_or_non_opta_match%'").fetchone()[0],
                1,
            )


if __name__ == "__main__":
    unittest.main()
