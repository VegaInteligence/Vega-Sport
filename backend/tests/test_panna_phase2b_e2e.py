"""End-to-end PostgreSQL 18.3 regression tests for Phase 2b Dry-Run Hardening (PN-63..PN-68).

Written FIRST (before implementing fixes) per AGENTS.md testing discipline.
Covers every defect proven in the read-only production RDS diagnostic (prod_diag_r7_parsed.json):
  1. PN-63: Ordered injective token-subset matching rejecting reversed Arabic patronymic subsets
     (Mohamed Salah vs Salah Mohsen Mohamed Shalabi, Mohamed Ben Ali vs Mohamed Ali Ben Romdhane)
     while preserving Western/Spanish/Portuguese subsets and 3-token East Asian cyclic rotations.
  2. PN-64: Non-abbreviated PitchAPI anchor priority in _anchor_bio_compat so 'Á. Benítez' cannot
     mask tm_ok=False ('Ángel Benítez' vs 'Ariel Luciano Benítez Guillén') while preserving genuine
     independent source contradictions (1C_ANCH_kv / Astra P1-1).
  3. PN-65: Independent PitchAPI-match overlap (pm_kh vs pm_kv) in Pass 1 (homonym tie-breaker for
     Hristo Ivanov, Prince Osei Owusu, Hussein Ali Jasim; wrong-TM homonym override for Gonzalo García;
     same-person dual-Opta routing to Pass 4), Pass 2 fail-closed safety belt (protecting Ali Youssef,
     Saud Zaid Al Bawardi, and sub-threshold homonyms while still purging incompatible-name true Pass 2
     contaminations like A. Talal/Antonio Boršić, A. Ćorić/Aleksa Latković, Ricardo/Rogério Fernandes,
     and 1C_ANCH_kv).
  4. PN-66: Pass 5 1D_DOB_kv contaminated birth_date restoration when k_h.dob IS NULL and stored
     birth_date matches a Pass 2 purged witness k_v.dob (with zero FPs on wrong-TM or clean players).
  5. PN-67: Stage 3a Liga Pro regular round regex split ('Clausura - Round 9' vs '9') + Stage 3b &
     live reconcile_matches knockout AET score-mismatch reconciliation (WC 2022/2026 & UEL 90-min Opta
     vs 120-min PitchAPI post-ET preservation & home_score_90/away_score_90 backfill, idempotent replay).
  6. PN-68: Stage 3c Opta-vs-Opta past unplayed ghost pairs with round_id IS NULL & stale Opta export
     (Magyar Kupa / FA Cup / Chatham Cup / Slovenian Cup), provider_ids alias idempotency on future
     Opta syncs, back-to-back played friendly preservation, and post-Stage-3c unmatched_close_pairs_count.

Run against disposable local PostgreSQL 18.3 (vega_v2_p2b_*):
  VEGA_V2_PANNADATA_E2E_DSN=postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_p2b_test \\
    PYTHONPATH=backend:backend/tests python3 -m unittest -v test_panna_phase2b_e2e
"""

from datetime import date, datetime, timedelta, timezone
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
from test_panna_phase2_ownership_r2_e2e import _emit_lineup_match

_write_parquet = _native_mod._write_parquet

DSN = os.environ.get("VEGA_V2_PANNADATA_E2E_DSN")


class PannaPhase2bNameAndCompatUnitTest(unittest.TestCase):
    """Non-PG contract tests for PN-63 (ordered injective names) and PN-64 (abbreviated PA masking)."""

    def test_pn63_ordered_patronymic_and_cjk_rotations(self):
        from vega.panna.ownership import _names_match_strict
        from vega.panna.reconcile import _player_names_compatible

        # Prod 728 (Mohamed Salah vs Salah Mohsen Mohamed Shalabi) & 25793 (Mohamed Ben Ali vs Mohamed Ali Ben Romdhane)
        self.assertFalse(_player_names_compatible("Mohamed Salah", "Salah Mohsen Mohamed Shalabi", same_shirt=False, allow_skeleton=True))
        self.assertFalse(_player_names_compatible("Mohamed Salah", "Salah Mohsen Mohamed Shalabi", same_shirt=True, allow_skeleton=True))
        self.assertFalse(_names_match_strict("Mohamed Salah", "Salah Mohsen Mohamed Shalabi"))

        self.assertFalse(_player_names_compatible("Mohamed Ben Ali", "Mohamed Ali Ben Romdhane", same_shirt=False, allow_skeleton=True))
        self.assertFalse(_player_names_compatible("Mohamed Ben Ali", "Mohamed Ali Ben Romdhane", same_shirt=True, allow_skeleton=True))
        self.assertFalse(_names_match_strict("Mohamed Ben Ali", "Mohamed Ali Ben Romdhane"))

        # 2-token swaps and 3-token transpositions must be rejected in BOTH functions
        self.assertFalse(_player_names_compatible("Ahmed Hassan", "Hassan Ahmed", same_shirt=True))
        self.assertFalse(_names_match_strict("Ahmed Hassan", "Hassan Ahmed"))
        self.assertFalse(_player_names_compatible("Mohamed Ben Ali", "Mohamed Ali Ben", same_shirt=True))
        self.assertFalse(_names_match_strict("Mohamed Ben Ali", "Mohamed Ali Ben"))
        self.assertFalse(_player_names_compatible("M. Salah", "Salah Mohsen", same_shirt=False))
        self.assertFalse(_player_names_compatible("M. Salah", "Salah Mohsen Mohamed Shalabi", same_shirt=False))

        # Valid order-preserving Western / Spanish / Portuguese / Arabic subsets MUST remain True
        for a, b in (
            ("Mohamed Salah", "Mohamed Salah Hamed Mahrous Ghaly"),
            ("Mohamed Ali Ben Romdhane", "Mohamed Ali Ben Romdhane"),
            ("M. Ben Romdhane", "Mohamed Ali Ben Romdhane"),
            ("Bruno Fernandes", "Bruno Miguel Borges Fernandes"),
            ("L. Díaz", "Luis Díaz Marulanda"),
            ("Ángel Benítez", "Ángel María Benítez Argüello"),
            ("Prince Owusu", "Prince Osei Owusu"),
            ("Diego Palacios", "Diego José Palacios Espinoza"),
            ("Gonzalo García", "Gonzalo García Torres"),
            ("Ali Yousef Musrati", "Ali Youssif Ibrahim Al Musrati"),
            ("Zaid Al Bawardi", "Zaid Majed Zaid Al Bawardi"),
            ("Amine Talal", "Mohamed Amine Talal"),
            ("Frenkie de Jong", "F. de Jong"),
        ):
            self.assertTrue(_names_match_strict(a, b), f"Expected strict match for {a!r} vs {b!r}")

        # Valid 3-token East Asian family-first <-> given-first cyclic rotations MUST remain True
        for a, b in (
            ("Son Heung-Min", "Heung-Min Son"),
            ("H. Son", "Son Heung-Min"),
            ("Kim Min-Jae", "Min-jae Kim"),
            ("M. Kim", "Kim Min-Jae"),
            ("Seol Young-Woo", "Young-woo Seol"),
            ("H. M. Son", "Son Heung-Min"),
        ):
            self.assertTrue(_player_names_compatible(a, b, same_shirt=False, allow_skeleton=True), f"Expected CJK match for {a!r} vs {b!r}")
            self.assertTrue(_names_match_strict(a, b), f"Expected strict CJK match for {a!r} vs {b!r}")

    def test_pn64_abbreviated_pa_name_cannot_mask_tm_mismatch(self):
        from vega.panna.ownership import _anchor_bio_compat

        bios = {
            "kh_ariel": {"full_name": "Ariel Luciano Benítez Guillén", "player_name": "A. Benítez", "dob": None},
            "kv_angel": {"full_name": "Ángel María Benítez Argüello", "player_name": "Á. Benítez", "dob": None},
            "kh_soucek": {"full_name": "Tomas Soucek", "player_name": "T. Soucek", "dob": None},
            "kh_petrovic": {"full_name": "Zvonimir Petrović", "player_name": "Z. Petrović", "dob": None},
        }
        # Prod 9331: pa_names has BOTH abbreviated 'Á. Benítez' and full 'Angel Benitez'
        rec_9331 = {
            "name": "A. Benítez", "dob": None, "pitch_keys": ["p_9331"],
            "tm_name": "Ángel Benítez", "tm_dob": date(1996, 1, 27),
            "pa_names": ["Á. Benítez", "Angel Benitez"],
        }
        self.assertIs(_anchor_bio_compat(rec_9331, "kh_ariel", bios), False)
        self.assertIs(_anchor_bio_compat(rec_9331, "kv_angel", bios), True)

        # Even if ONLY abbreviated 'Á. Benítez' exists in pa_names, it is compatible with TM 'Ángel Benítez'
        # and MUST NOT mask tm_ok=False against 'Ariel Luciano Benítez Guillén'!
        rec_abbrev_only = {
            "name": "A. Benítez", "dob": None, "pitch_keys": ["p_9331b"],
            "tm_name": "Ángel Benítez", "tm_dob": date(1996, 1, 27),
            "pa_names": ["Á. Benítez"],
        }
        self.assertIs(_anchor_bio_compat(rec_abbrev_only, "kh_ariel", bios), False)
        self.assertIs(_anchor_bio_compat(rec_abbrev_only, "kv_angel", bios), True)

        # Astra P1-1 preserved: contradictory TM ('Milan Novotny') vs abbreviated PA ('T. Soucek') MUST stay None!
        rec_conflict_abbrev = {
            "name": "T. Soucek", "dob": None, "pitch_keys": ["p_sou"],
            "tm_name": "Milan Novotny", "tm_dob": None,
            "pa_names": ["T. Soucek"],
        }
        self.assertIsNone(_anchor_bio_compat(rec_conflict_abbrev, "kh_soucek", bios))

        # 1C_ANCH_kv preserved: contradictory full PA ('Zvonimir Petrovic') vs TM ('Filipe Oliveira') MUST stay None!
        rec_49067 = {
            "name": "Z. Petrović", "dob": date(1994, 4, 21), "pitch_keys": ["p_49067"],
            "tm_name": "Filipe Oliveira", "tm_dob": date(1994, 4, 21),
            "pa_names": ["Zvonimir Petrovic"],
        }
        self.assertIsNone(_anchor_bio_compat(rec_49067, "kh_petrovic", bios))

    def test_round2_aet_helpers_and_plural_knockout_regex(self):
        """Round 2 audit unit regressions: P1-2 (asymmetric/mononym/blank names), P1-3 (friendlies & pa_hht), P2-1 (plural regex)."""
        from vega.panna.reconcile import (
            _SAME_DAY_KNOCKOUT_ROUND_RE,
            _aet_scores_compatible,
            _is_aet_knockout_eligible,
            _lineup_players_match_aet,
        )

        # P1-2: Asymmetric Opta full names vs PitchAPI short/mononym names must match in BOTH directions!
        opta_rows = [
            (1, 101, 1, "Alisson Ramses Becker"),
            (1, 102, 10, "Neymar da Silva Santos Júnior"),
            (1, 103, 20, "Vinícius José Paixão de Oliveira Júnior"),
            (1, 104, 5, "Carlos Henrique Casimiro"),
            (1, 105, 7, "Lucas Tolentino Coelho de Lima"),
            (2, 201, 1, "Dominik Livaković"),
            (2, 202, 10, "Luka Modrić"),
            (2, 203, 8, "Mateo Kovačić"),
            (2, 204, 11, "Marcelo Brozović"),
            (2, 205, 4, "Ivan Perišić"),
        ]
        pa_rows = [
            (1, 301, 1, "Alisson"),
            (1, 302, 10, "Neymar"),
            (1, 303, 20, "Vinícius Júnior"),
            (1, 304, 5, "Casemiro"),
            (1, 305, 7, "Lucas"),
            (2, 401, 1, "D. Livaković"),
            (2, 402, 10, "L. Modrić"),
            (2, 403, 8, "M. Kovačić"),
            (2, 404, 11, "M. Brozović"),
            (2, 405, 4, "I. Perišić"),
        ]
        self.assertTrue(_lineup_players_match_aet(opta_rows, pa_rows, 1, 2))
        self.assertTrue(_lineup_players_match_aet(pa_rows, opta_rows, 1, 2))

        # P1-2: Blank/whitespace names MUST NEVER match on shirt number alone!
        blank_rows = [(1, 500 + i, i, "") for i in range(1, 12)] + [(2, 600 + i, i, "   ") for i in range(1, 12)]
        named_rows = [(1, 700 + i, i, f"Home Player {i}") for i in range(1, 12)] + [(2, 800 + i, i, f"Away Player {i}") for i in range(1, 12)]
        self.assertFalse(_lineup_players_match_aet(blank_rows, named_rows, 1, 2))
        self.assertFalse(_lineup_players_match_aet(named_rows, blank_rows, 1, 2))

        # P1-3: International Friendlies are NEVER AET-eligible; PA HT > Opta 90-min is NEVER AET-compatible!
        self.assertFalse(_is_aet_knockout_eligible(None, None, "international", "International Friendlies"))
        self.assertFalse(_is_aet_knockout_eligible(None, None, "international", "Club Friendly"))
        self.assertFalse(_aet_scores_compatible(3, 1, 2, 1, pa_hht=3, pa_aht=0))
        self.assertFalse(_aet_scores_compatible(2, 3, 2, 1, pa_hht=1, pa_aht=2))

        # P2-1: Plural knockout titles MUST be blocked by _SAME_DAY_KNOCKOUT_ROUND_RE while regular Clausura rounds pass!
        for blocked_title in ("Clausura - Playoffs", "Playoffs", "Play-offs", "Quarter-Finals", "Semi-Finals", "Finals"):
            self.assertIsNotNone(_SAME_DAY_KNOCKOUT_ROUND_RE.search(blocked_title), f"Expected blocked: {blocked_title!r}")
        for allowed_title in ("Clausura - Round 9", "Apertura - Round 4", "9", "Torneo Betano - Round 10"):
            self.assertIsNone(_SAME_DAY_KNOCKOUT_ROUND_RE.search(allowed_title), f"Expected allowed: {allowed_title!r}")


@unittest.skipUnless(
    DSN and psycopg is not None and pa is not None and pq is not None,
    "Set VEGA_V2_PANNADATA_E2E_DSN with psycopg+pyarrow installed to run Phase 2b PG 18.3 E2E",
)
class PannaPhase2bE2ETest(unittest.TestCase):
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

    def _mk_team(self, name: str, cc: str, opta_key: str, *, pitch_key: str | None = None) -> int:
        self.db.execute("INSERT INTO core.countries(code, name_fr) VALUES (%s, %s) ON CONFLICT DO NOTHING", (cc, cc))
        tid = self.db.execute(
            "INSERT INTO core.teams(name, country_code, is_national) VALUES (%s, %s, false) RETURNING id",
            (name, cc),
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
               ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
            (ed_id, sid, mday, kickoff_at, status, htid, atid, hs, as_, hs_ht, as_ht, round_id, source),
        ).fetchone()[0]
        if pitch_key:
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi',%s,%s,true)",
                (pitch_key, mid),
            )
        if opta_key:
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta',%s,%s,true)",
                (opta_key, mid),
            )
        return mid

    def _add_shared_slot(
        self,
        sid: int,
        mid: int,
        tid: int,
        c_pid: int,
        w_pid: int,
        shirt: int,
        *,
        is_starter: bool = True,
        with_stats: bool = True,
    ):
        self.db.execute(
            "INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (%s,%s,%s,'home',true) ON CONFLICT DO NOTHING",
            (sid, mid, tid),
        )
        for pid in (c_pid, w_pid):
            self.db.execute(
                "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                (sid, mid, tid, pid, is_starter, shirt),
            )
            self.db.execute(
                "INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (%s,%s,%s,%s,90) ON CONFLICT DO NOTHING",
                (sid, mid, tid, pid),
            )
            if with_stats:
                self.db.execute(
                    "INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played, touches) VALUES (%s,%s,%s,%s,90,40) ON CONFLICT DO NOTHING",
                    (sid, mid, tid, pid),
                )

    # ------------------------------------------------------------------
    # 1. PN-63 + PN-64 + PN-65: All 9 prod hijack/alias leaks + Pass 2 negative controls
    # ------------------------------------------------------------------
    def test_pn63_pn64_pn65_ownership_hijacks_aliases_and_pass2_safety_belt_e2e(self):
        from vega.panna.ownership import repair_player_ownership

        self._reset_data()
        seed = self._seed_pitchapi_world()
        ed = seed["ed_epl"]
        pq_lu = self._empty_lu()
        bios_rows = {
            "player_id": [], "player_name": [], "first_name": [], "last_name": [],
            "dob": [], "nationality": [], "height_cm": [],
        }

        def add_bio(okey, disp, fn, ln, dob_s, nat="ENG", h=180):
            bios_rows["player_id"].append(okey)
            bios_rows["player_name"].append(disp)
            bios_rows["first_name"].append(fn)
            bios_rows["last_name"].append(ln)
            bios_rows["dob"].append(dob_s)
            bios_rows["nationality"].append(nat)
            bios_rows["height_cm"].append(h)

        with self.db.transaction():
            t_home = self._mk_team("P2B Home FC", "ENG", "ot_p2b_h")
            t_away = self._mk_team("P2B Away FC", "ENG", "ot_p2b_a")
            t_other = self._mk_team("P2B Other FC", "EGY", "ot_p2b_o")
            t_varaz = self._mk_team("P2B Varazdin", "CRO", "ot_p2b_v")

            # --- 1. Prod 728: Mohamed Salah vs Salah Mohsen Mohamed Shalabi (PN-63) ---
            p_salah_c = self._mk_player(
                "Salah Mohsen", date(1992, 6, 15), "EGY",
                pitch_key="p_728", opta_key="ok_728_kh",
                tm_key="148455", tm_name="Mohamed Salah", tm_dob=date(1992, 6, 15),
                pa_names=("Mohamed Salah",), opta_names=("Salah Mohsen",),
            )
            p_salah_w = self._mk_player("Mohamed Salah", None, None, opta_key="ok_728_kv")
            add_bio("ok_728_kh", "Salah Mohsen", "Salah Mohsen Mohamed", "Shalabi", None, "EGY")
            add_bio("ok_728_kv", "Mohamed Salah", "Mohamed", "Salah Hamed Mahrous Ghaly", None, "EGY")

            # --- 2. Prod 25793: Mohamed Ali Ben Romdhane vs Mohamed Ben Ali (PN-63) ---
            p_benr_c = self._mk_player(
                "Mohamed Ali Ben Romdhane", date(1999, 9, 6), "TUN",
                pitch_key="p_25793", opta_key="ok_25793_kh",
                tm_key="577881", tm_name="Mohamed Ali Ben Romdhane", tm_dob=date(1999, 9, 6),
            )
            p_benr_w = self._mk_player("M. Ben Romdhane", date(1999, 9, 6), "TUN", opta_key="ok_25793_kv")
            add_bio("ok_25793_kh", "Mohamed Ben Ali", "Mohamed", "Ben Ali", None, "TUN")
            add_bio("ok_25793_kv", "M. Ben Romdhane", "Mohamed Ali", "Ben Romdhane", "1999-09-06", "TUN")

            # --- 3. Prod 9331: Ángel Benítez vs Ariel Luciano Benítez Guillén (PN-64) ---
            p_beni_c = self._mk_player(
                "A. Benítez", None, "PAR",
                pitch_key="p_9331", opta_key="ok_9331_kh",
                tm_key="933100", tm_name="Ángel Benítez", tm_dob=date(1996, 1, 27),
                pa_names=("Á. Benítez", "Angel Benitez"),
            )
            p_beni_w = self._mk_player("Á. Benítez", None, None, opta_key="ok_9331_kv")
            add_bio("ok_9331_kh", "A. Benítez", "Ariel Luciano", "Benítez Guillén", None, "PAR")
            add_bio("ok_9331_kv", "Á. Benítez", "Ángel María", "Benítez Argüello", None, "PAR")

            # --- 4. Prod 44136: Hristo Ivanov exact homonym (PN-65 Pass 1 tie-breaker) ---
            p_hri_c = self._mk_player(
                "Hristo Ivanov", None, "BUL",
                pitch_key="p_44136", opta_key="ok_44136_kh",
            )
            p_hri_w = self._mk_player("H. Ivanov", None, None, opta_key="ok_44136_kv")
            add_bio("ok_44136_kh", "H. Ivanov", "Hristo", "Biser Ivanov", None, "BUL")
            add_bio("ok_44136_kv", "H. Ivanov", "Hristo", "Ivanov", None, "BUL")

            # --- 5. Prod 30362: Prince Osei Owusu subset name w/ NULL k_h.dob (PN-65 Pass 1 tie-breaker) ---
            p_owu_c = self._mk_player(
                "Prince Osei Owusu", date(1997, 1, 7), "GHA",
                pitch_key="p_30362", opta_key="ok_30362_kh",
                tm_key="207593", tm_name="Prince Owusu", tm_dob=date(1997, 1, 7),
            )
            p_owu_w = self._mk_player("P. Owusu", date(1997, 1, 7), "GER", opta_key="ok_30362_kv")
            add_bio("ok_30362_kh", "P. Owusu", "Prince", "Owusu", None, "GHA")
            add_bio("ok_30362_kv", "P. Owusu", "Prince Osei", "Owusu", "1997-01-07", "GER")

            # --- 6. Prod 11072: Hussein Ali Jasim (PN-65 Pass 1 tie-breaker) ---
            p_hus_c = self._mk_player(
                "Hussein Ali Jasim", date(2002, 3, 1), "IRQ",
                pitch_key="p_11072", opta_key="ok_11072_kh",
                tm_key="110720", tm_name="Hussein Ali", tm_dob=date(2002, 3, 1),
                pa_names=("Hussein Ali",),
            )
            p_hus_w = self._mk_player("Hussein Ali", date(2002, 3, 1), "IRQ", opta_key="ok_11072_kv")
            add_bio("ok_11072_kh", "Hussein Ali Jasim", "Hussein Ali Jasim", "Al Saedi", None, "IRQ")
            add_bio("ok_11072_kv", "Hussein Ali", "Hussein Haydar", "Hussein Ali", "2002-03-01", "IRQ")

            # --- 7. Prod 13713: Gonzalo García wrong BOTH TM (1983) & Opta k_h (1983) vs 2004 k_v (PN-65) ---
            p_gon_c = self._mk_player(
                "Gonzalo García", date(1983, 10, 13), "ESP",
                pitch_key="p_13713", opta_key="ok_13713_kh",
                tm_key="137130", tm_name="Gonzalo García", tm_dob=date(1983, 10, 13),
                pa_names=("Gonzalo García",),
            )
            p_gon_w = self._mk_player("Gonzalo García", date(2004, 3, 24), "ESP", opta_key="ok_13713_kv")
            add_bio("ok_13713_kh", "Gonzalo García", "Gonzalo Manuel", "García García", "1983-10-13", "URU")
            add_bio("ok_13713_kv", "Gonzalo García", "Gonzalo", "García Torres", "2004-03-24", "ESP")

            # --- 8. Prod 4832: Ali Youssef dual-Opta alias -> protected from Pass 2, merged by Pass 4! ---
            p_ali_c = self._mk_player(
                "Ali Youssef", date(2001, 7, 9), "LBY",
                pitch_key="p_4832", opta_key="ok_4832_kh",
                tm_key="483200", tm_name="Ali Youssif", tm_dob=date(2001, 7, 9),
                pa_names=("Ali Yousef Musrati",),
            )
            p_ali_w = self._mk_player("Ali Youssif", date(2001, 7, 9), "LBY", opta_key="ok_4832_kv")
            add_bio("ok_4832_kh", "Ali Youssef", "Ali Youssef", "Ibrahim Al Musrati", None, "LBY")
            add_bio("ok_4832_kv", "Ali Youssif", "Ali Youssif", "Ibrahim Al Musrati", "2001-07-09", "LBY")

            # --- 9. Prod 58004: Saud Zaid Al Bawardi dual-Opta alias (undated) -> protected from Pass 2! ---
            p_zaid_c = self._mk_player(
                "Saud Zaid Al Bawardi", None, "KSA",
                pitch_key="p_58004", opta_key="ok_58004_kh",
                pa_names=("Zaid Al Bawardi",),
            )
            p_zaid_w = self._mk_player("Zaid Al Bawardi", None, None, opta_key="ok_58004_kv")
            add_bio("ok_58004_kh", "Saud Zaid Al Bawardi", "Saud Zaid", "Al Bawardi", None, "KSA")
            add_bio("ok_58004_kv", "Zaid Al Bawardi", "Zaid Majed", "Zaid Al Bawardi", None, "KSA")

            # --- 10. Negative Control A: 1C_ANCH_kv (56663 Anton Munukka w/ stale wrong TM Antonio Reguero, pm_kh>0, pm_kv=0) ---
            p_mun_c = self._mk_player(
                "Anton Munukka", date(1982, 7, 4), "FIN",
                pitch_key="p_56663", opta_key="ok_56663_kh",
                tm_key="566630", tm_name="Antonio Reguero", tm_dob=date(1982, 7, 4),
            )
            p_mun_w = self._mk_player("Antonio Reguero", date(1982, 7, 4), "ESP", opta_key="ok_56663_kv")
            add_bio("ok_56663_kh", "Anton Munukka", "Anton", "Munukka", None, "FIN")
            add_bio("ok_56663_kv", "Antonio Reguero", "Antonio", "Reguero Chapinal", "1982-07-04", "ESP")

            # --- 11. Negative Control B: 48569 A. Talal vs 36962 Antonio Boršić (wpa=True, pm_kv > pm_kh, incompatible name!) ---
            p_tal_c = self._mk_player(
                "A. Talal", date(1996, 6, 5), "MAR",
                pitch_key="p_48569", opta_key="ok_48569_kh",
                tm_key="485690", tm_name="Amine Talal", tm_dob=date(1996, 6, 5),
                pa_names=("Amine Talal",),
            )
            p_tal_w = self._mk_player(
                "Antonio Boršić", None, "CRO",
                pitch_key="p_36962", opta_key="ok_48569_kv",
            )
            add_bio("ok_48569_kh", "A. Talal", "Mohamed Amine", "Talal", "1996-06-05", "MAR")
            add_bio("ok_48569_kv", "Antonio Boršić", "Antonio", "Boršić", None, "CRO")

            # --- 12. Negative Control C: 63161 Ricardo Fernandes vs 211400 Rogério Fernandes (twins, pm_kh=0, pm_kv=1, incompatible name!) ---
            p_ric_c = self._mk_player(
                "Ricardo Fernandes", date(2002, 8, 28), "POR",
                pitch_key="p_63161", opta_key="ok_63161_kh",
                tm_key="631610", tm_name="Ricardo Fernandes", tm_dob=date(2002, 8, 28),
            )
            p_ric_w = self._mk_player("Rogério Fernandes", date(2002, 8, 28), "POR", opta_key="ok_63161_kv")
            add_bio("ok_63161_kh", "Ricardo Fernandes", "Ricardo Vaz Afonso", "Fernandes", "2002-08-28", "POR")
            add_bio("ok_63161_kv", "Rogério Fernandes", "Rogério Vaz Afonso", "Fernandes", "2002-08-28", "POR")

            # --- 13. Negative Control D: Same-person dual-Opta alias with pm_kh=0 (Opta-only cups) & pm_kv=5 (PitchAPI), identical full name + DOB -> Pass 4, NOT Pass 1 split! ---
            p_same_c = self._mk_player(
                "Jonas Lindberg", date(1998, 5, 10), "SWE",
                pitch_key="p_same1", opta_key="ok_same_kh",
                tm_key="980510", tm_name="Jonas Lindberg", tm_dob=date(1998, 5, 10),
                pa_names=("Jonas Lindberg",),
            )
            p_same_w = self._mk_player("Jonas Lindberg", date(1998, 5, 10), "SWE", opta_key="ok_same_kv")
            add_bio("ok_same_kh", "J. Lindberg", "Jonas", "Lindberg", "1998-05-10", "SWE")
            add_bio("ok_same_kv", "J. Lindberg", "Jonas", "Lindberg", "1998-05-10", "SWE")

            # --- 14. Sub-threshold Pass 2 safety belt: 2-match homonym (pm_kh=0, pm_kv=2, below Pass 1 >=3) -> Pass 2 MUST NOT purge! ---
            p_sub_c = self._mk_player("Marko Novak", None, "SVN", pitch_key="p_sub1", opta_key="ok_sub_kh")
            p_sub_w = self._mk_player("M. Novak", None, None, opta_key="ok_sub_kv")
            add_bio("ok_sub_kh", "M. Novak", "Marko", "Ivan Novak", None, "SVN")
            add_bio("ok_sub_kv", "M. Novak", "Marko", "Novak", None, "SVN")

            # Seed 12 PitchAPI+Opta matches (so Gonzalo García has >=10, others have 4-5, sub-threshold has 2)
            base_day = date(2025, 9, 1)
            for k in range(12):
                mid = self._mk_match(
                    ed, 2025, base_day + timedelta(days=k * 3), t_home, t_away,
                    pitch_key=f"m_p2b_pa_{k}", opta_key=f"om_p2b_pa_{k}",
                )
                self.db.execute(
                    "INSERT INTO ops.family_provenance(match_id, family, provider) VALUES (%s, 'lineups', 'opta'), (%s, 'player_stats', 'opta') ON CONFLICT DO NOTHING",
                    (mid, mid),
                )
                h_rows = []
                # Gonzalo García in all 12 PitchAPI matches (shirt 16)
                self._add_shared_slot(2025, mid, t_home, p_gon_c, p_gon_w, 16)
                h_rows.append(("ok_13713_kv", "Gonzalo García", 16, True, 90))

                if k < 5:
                    for cp, wp, kv, disp, sh in (
                        (p_salah_c, p_salah_w, "ok_728_kv", "Mohamed Salah", 11),
                        (p_benr_c, p_benr_w, "ok_25793_kv", "M. Ben Romdhane", 8),
                        (p_beni_c, p_beni_w, "ok_9331_kv", "Á. Benítez", 6),
                        (p_hri_c, p_hri_w, "ok_44136_kv", "H. Ivanov", 14),
                        (p_owu_c, p_owu_w, "ok_30362_kv", "P. Owusu", 9),
                        (p_hus_c, p_hus_w, "ok_11072_kv", "Hussein Ali", 2),
                        (p_same_c, p_same_w, "ok_same_kv", "J. Lindberg", 18),
                    ):
                        self._add_shared_slot(2025, mid, t_home, cp, wp, sh)
                        h_rows.append((kv, disp, sh, True, 90))
                if k < 4:
                    # Ali Youssef: 4 PitchAPI matches on k_v (shirt 5)
                    self._add_shared_slot(2025, mid, t_home, p_ali_c, p_ali_w, 5)
                    h_rows.append(("ok_4832_kv", "Ali Youssif", 5, True, 90))
                elif k == 4:
                    # Ali Youssef: 1 PitchAPI match on k_h (shirt 5, NOT co-listed with k_v)
                    self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,5)", (mid, t_home, p_ali_c))
                    self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (mid, t_home, p_ali_c))
                    h_rows.append(("ok_4832_kh", "Ali Youssef", 5, True, 90))
                if k < 3:
                    # Saud Zaid Al Bawardi: 3 PitchAPI matches on k_v (shirt 1)
                    self._add_shared_slot(2025, mid, t_home, p_zaid_c, p_zaid_w, 1)
                    h_rows.append(("ok_58004_kv", "Zaid Al Bawardi", 1, True, 90))
                elif k < 5:
                    # Saud Zaid Al Bawardi: 2 PitchAPI matches on k_h (shirt 1)
                    self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,1)", (mid, t_home, p_zaid_c))
                    self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (mid, t_home, p_zaid_c))
                    h_rows.append(("ok_58004_kh", "Saud Zaid Al Bawardi", 1, True, 90))
                if k < 2:
                    # Sub-threshold homonym: 2 PitchAPI matches on k_v (shirt 21)
                    self._add_shared_slot(2025, mid, t_home, p_sub_c, p_sub_w, 21)
                    h_rows.append(("ok_sub_kv", "M. Novak", 21, True, 90))
                if k == 10:
                    # Negative Control C (Ricardo vs Rogério Fernandes): 1 PitchAPI contaminated match (pm_kh=0, pm_kv=1)
                    self._add_shared_slot(2025, mid, t_home, p_ric_c, p_ric_w, 19)
                    h_rows.append(("ok_63161_kv", "Rogério Fernandes", 19, True, 90))

                _emit_lineup_match(pq_lu, f"om_p2b_pa_{k}", "ot_p2b_h", "ot_p2b_a", h_rows)

            # Seed Negative Control A (1C_ANCH_kv Munukka): 3 PitchAPI matches on k_h + 3 Opta-only contaminated matches on k_v!
            mun_contam_mids = []
            for k in range(3):
                m_pa_kh = self._mk_match(
                    ed, 2025, date(2025, 10, 20) + timedelta(days=k * 2), t_other, t_away,
                    pitch_key=f"m_p2b_munkh_{k}", opta_key=f"om_p2b_munkh_{k}",
                )
                self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true) ON CONFLICT DO NOTHING", (m_pa_kh, t_other))
                self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,12)", (m_pa_kh, t_other, p_mun_c))
                self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m_pa_kh, t_other, p_mun_c))
                _emit_lineup_match(pq_lu, f"om_p2b_munkh_{k}", "ot_p2b_o", "ot_p2b_a", [("ok_56663_kh", "Anton Munukka", 12, True, 90)])

                m_opt_kv = self._mk_match(
                    ed, 2025, date(2025, 11, 1) + timedelta(days=k * 2), t_other, t_away,
                    opta_key=f"om_p2b_munkv_{k}", source="opta",
                )
                self._add_shared_slot(2025, m_opt_kv, t_other, p_mun_c, p_mun_w, 12)
                _emit_lineup_match(pq_lu, f"om_p2b_munkv_{k}", "ot_p2b_o", "ot_p2b_a", [("ok_56663_kv", "Antonio Reguero", 12, True, 90)])
                mun_contam_mids.append(m_opt_kv)

            # Seed Negative Control B (48569 A. Talal vs Antonio Boršić, wpa=True):
            # 2 PitchAPI matches on Talal's own club (pm_kh=2) + 5 PitchAPI matches contaminated by Boršić (pm_kv=5)!
            tal_contam_mids = []
            for k in range(2):
                m_tkh = self._mk_match(
                    ed, 2025, date(2025, 11, 10) + timedelta(days=k * 2), t_other, t_away,
                    pitch_key=f"m_p2b_tkh_{k}", opta_key=f"om_p2b_tkh_{k}",
                )
                self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true) ON CONFLICT DO NOTHING", (m_tkh, t_other))
                self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,7)", (m_tkh, t_other, p_tal_c))
                self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m_tkh, t_other, p_tal_c))
                _emit_lineup_match(pq_lu, f"om_p2b_tkh_{k}", "ot_p2b_o", "ot_p2b_a", [("ok_48569_kh", "A. Talal", 7, True, 90)])
            for k in range(5):
                m_tkv = self._mk_match(
                    ed, 2025, date(2025, 11, 15) + timedelta(days=k * 2), t_varaz, t_away,
                    pitch_key=f"m_p2b_tkv_{k}", opta_key=f"om_p2b_tkv_{k}",
                )
                self.db.execute(
                    "INSERT INTO ops.family_provenance(match_id, family, provider) VALUES (%s, 'lineups', 'opta'), (%s, 'player_stats', 'opta') ON CONFLICT DO NOTHING",
                    (m_tkv, m_tkv),
                )
                self._add_shared_slot(2025, m_tkv, t_varaz, p_tal_c, p_tal_w, 23)
                _emit_lineup_match(pq_lu, f"om_p2b_tkv_{k}", "ot_p2b_v", "ot_p2b_a", [("ok_48569_kv", "Antonio Boršić", 23, True, 90)])
                tal_contam_mids.append(m_tkv)

            # Seed Opta-only hijacker / cup matches for Salah Mohsen (728 k_h) and Jonas Lindberg (same-person k_h)
            m_kh_only = self._mk_match(ed, 2025, date(2025, 12, 1), t_other, t_away, opta_key="om_p2b_kh_only", source="opta")
            self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true) ON CONFLICT DO NOTHING", (m_kh_only, t_other))
            for pid, sh in ((p_salah_c, 9), (p_same_c, 18)):
                self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,%s)", (m_kh_only, t_other, pid, sh))
                self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m_kh_only, t_other, pid))
            _emit_lineup_match(
                pq_lu, "om_p2b_kh_only", "ot_p2b_o", "ot_p2b_a",
                [("ok_728_kh", "Salah Mohsen", 9, True, 90), ("ok_same_kh", "J. Lindberg", 18, True, 90)],
            )

        with tempfile.TemporaryDirectory() as td, psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            p_pl = _write_parquet(Path(td), "opta_players.parquet", bios_rows)
            p_lu = _write_parquet(Path(td), "opta_lineups.parquet", pq_lu)
            self.db.execute("SET ROLE vega_collect")
            try:
                # 1. Dry-run MUST catch all 7 Pass 1 hijacks, exclude ALL 9 hijacks/aliases + same-person + sub-threshold from Pass 2,
                #    and include ONLY the 3 true Pass 2 contaminated players (Munukka, Talal, Ricardo)!
                dry = repair_player_ownership(
                    self.db, opta_players_path=p_pl, opta_lineups_path=p_lu, calc_conn=calc_conn, dry_run=True,
                )
                dry_hijack_cs = {h["c_pid"] for h in dry["sample_hijacks"]}
                expected_p1 = {p_salah_c, p_benr_c, p_beni_c, p_hri_c, p_owu_c, p_hus_c, p_gon_c}
                self.assertEqual(dry_hijack_cs, expected_p1, f"dry hijacks={dry['sample_hijacks']}")
                self.assertEqual(dry["hijacks_found"], 7, dry)

                dry_contam_cs = {c["contaminated_pid"] for c in dry["sample_contaminated"]}
                for protected_pid in (
                    p_salah_c, p_benr_c, p_beni_c, p_hri_c, p_owu_c, p_hus_c, p_gon_c,
                    p_ali_c, p_zaid_c, p_same_c, p_sub_c,
                ):
                    self.assertNotIn(protected_pid, dry_contam_cs, f"pid={protected_pid} leaked into Pass 2 dry-run!")
                self.assertEqual(dry_contam_cs, {p_mun_c, p_tal_c, p_ric_c}, dry["sample_contaminated"])
                self.assertEqual(dry["dual_opta_aliases_found"], 2, dry)  # Ali Youssef + Jonas Lindberg!

                # 2. Live apply
                res = repair_player_ownership(
                    self.db, opta_players_path=p_pl, opta_lineups_path=p_lu, calc_conn=calc_conn, dry_run=False,
                )
                self.assertEqual(res["status"], "ok", res)
                self.assertEqual(res["hijacks_repaired"], 7, res)
                self.assertEqual(res["dual_opta_aliases_merged"], 2, res)
                # Exactly 3 (Munukka) + 5 (Talal) + 1 (Ricardo) = 9 contaminated rows purged!
                self.assertEqual(res["contaminated_rows_purged"], 9, res)

                self.db.execute("RESET ROLE")
                # Verify all 7 hijacks got their true k_v and kept ALL their PitchAPI match lineups!
                for c_pid, w_pid, exp_kv, exp_name, exp_dob, exp_apps in (
                    (p_salah_c, p_salah_w, "ok_728_kv", "Mohamed Salah", date(1992, 6, 15), 5),
                    (p_benr_c, p_benr_w, "ok_25793_kv", "Mohamed Ali Ben Romdhane", date(1999, 9, 6), 5),
                    (p_beni_c, p_beni_w, "ok_9331_kv", "Angel Benitez", None, 5),
                    (p_hri_c, p_hri_w, "ok_44136_kv", "Hristo Ivanov", None, 5),
                    (p_owu_c, p_owu_w, "ok_30362_kv", "Prince Owusu", date(1997, 1, 7), 5),
                    (p_hus_c, p_hus_w, "ok_11072_kv", "Hussein Ali", date(2002, 3, 1), 5),
                    (p_gon_c, p_gon_w, "ok_13713_kv", "Gonzalo García", date(2004, 3, 24), 12),
                ):
                    cur_ok = self.db.execute(
                        "SELECT provider_key FROM core.provider_ids WHERE entity_type='player' AND provider='opta' AND entity_id=%s AND is_current",
                        (c_pid,),
                    ).fetchone()
                    self.assertEqual(cur_ok, (exp_kv,), f"c_pid={c_pid} expected Opta key {exp_kv}, got {cur_ok}")
                    self.assertEqual(
                        self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (w_pid,)).fetchone()[0],
                        c_pid,
                    )
                    cname, cdob = self.db.execute("SELECT name, birth_date FROM core.players WHERE id=%s", (c_pid,)).fetchone()
                    self.assertEqual(cname, exp_name, f"c_pid={c_pid} name mismatch")
                    if exp_dob is not None:
                        self.assertEqual(cdob, exp_dob, f"c_pid={c_pid} dob mismatch")
                    lp_cnt = self.db.execute("SELECT count(*) FROM core.lineup_players WHERE player_id=%s", (c_pid,)).fetchone()[0]
                    self.assertEqual(lp_cnt, exp_apps, f"c_pid={c_pid} lost appearances!")

                # Verify Gonzalo García's wrong 1983 TM key was detached from p_gon_c onto the 1983 hijacker row + review logged!
                gon_tm_owner = self.db.execute(
                    "SELECT entity_id, is_current FROM core.provider_ids WHERE entity_type='player' AND provider='transfermarkt' AND provider_key='137130'"
                ).fetchone()
                gon_kh_owner = self.db.execute(
                    "SELECT entity_id FROM core.provider_ids WHERE entity_type='player' AND provider='opta' AND provider_key='ok_13713_kh' AND is_current"
                ).fetchone()[0]
                self.assertEqual(gon_tm_owner, (gon_kh_owner, True))
                self.assertNotEqual(gon_kh_owner, p_gon_c)
                self.assertGreaterEqual(
                    self.db.execute("SELECT count(*) FROM ops.identity_review WHERE reason='WRONG_HOMONYM_TM_DETACHED'").fetchone()[0],
                    1,
                )

                # Verify Dual-Opta Aliases (Ali Youssef + Jonas Lindberg) merged into canonical row keeping BOTH Opta keys & all 5/6 apps!
                for c_pid, w_pid, exp_keys, exp_apps in (
                    (p_ali_c, p_ali_w, {"ok_4832_kh", "ok_4832_kv"}, 5),
                    (p_same_c, p_same_w, {"ok_same_kh", "ok_same_kv"}, 6),
                ):
                    self.assertEqual(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (w_pid,)).fetchone()[0], c_pid)
                    keys = {
                        r[0]
                        for r in self.db.execute(
                            "SELECT provider_key FROM core.provider_ids WHERE entity_type='player' AND provider='opta' AND entity_id=%s",
                            (c_pid,),
                        )
                    }
                    self.assertEqual(keys, exp_keys)
                    self.assertEqual(self.db.execute("SELECT count(*) FROM core.lineup_players WHERE player_id=%s", (c_pid,)).fetchone()[0], exp_apps)

                # Verify Saud Zaid Al Bawardi & sub-threshold homonym were NOT purged!
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.lineup_players WHERE player_id=%s", (p_zaid_c,)).fetchone()[0], 5)
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.lineup_players WHERE player_id=%s", (p_sub_c,)).fetchone()[0], 2)

                # Verify TRUE Pass 2 contaminations (Munukka, Talal, Ricardo) WERE cleanly purged while preserving clean matches!
                self.assertEqual(
                    self.db.execute("SELECT count(*) FROM core.lineup_players WHERE player_id=%s AND match_id = ANY(%s)", (p_mun_c, mun_contam_mids)).fetchone()[0],
                    0,
                )
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.lineup_players WHERE player_id=%s", (p_mun_c,)).fetchone()[0], 3)
                self.assertEqual(
                    self.db.execute("SELECT count(*) FROM core.lineup_players WHERE player_id=%s AND match_id = ANY(%s)", (p_tal_c, tal_contam_mids)).fetchone()[0],
                    0,
                )
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.lineup_players WHERE player_id=%s", (p_tal_c,)).fetchone()[0], 2)
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.lineup_players WHERE player_id=%s", (p_ric_c,)).fetchone()[0], 0)

                # 3. Idempotent re-run: 0 further mutations!
                self.db.execute("SET ROLE vega_collect")
                res2 = repair_player_ownership(
                    self.db, opta_players_path=p_pl, opta_lineups_path=p_lu, calc_conn=calc_conn, dry_run=False,
                )
                self.assertEqual(res2["hijacks_repaired"], 0, res2)
                self.assertEqual(res2["contaminated_rows_purged"], 0, res2)
                self.assertEqual(res2["dual_opta_aliases_merged"], 0, res2)
            finally:
                self.db.execute("RESET ROLE")

    # ------------------------------------------------------------------
    # 2. PN-66: Pass 5 1D_DOB_kv contaminated DOB restoration (0 FPs)
    # ------------------------------------------------------------------
    def test_pn66_pass5_1d_dob_restoration_e2e(self):
        from vega.panna.ownership import repair_player_ownership

        self._reset_data()
        seed = self._seed_pitchapi_world()
        ed = seed["ed_epl"]
        pq_lu = self._empty_lu()
        bios_rows = {
            "player_id": [], "player_name": [], "first_name": [], "last_name": [],
            "dob": [], "nationality": [], "height_cm": [],
        }

        def add_bio(okey, disp, fn, ln, dob_s, nat="SUI"):
            bios_rows["player_id"].append(okey)
            bios_rows["player_name"].append(disp)
            bios_rows["first_name"].append(fn)
            bios_rows["last_name"].append(ln)
            bios_rows["dob"].append(dob_s)
            bios_rows["nationality"].append(nat)
            bios_rows["height_cm"].append(180)

        with self.db.transaction():
            t1 = self._mk_team("P2B DOB Home", "SUI", "ot_dob_h")
            t2 = self._mk_team("P2B DOB Away", "SUI", "ot_dob_a")

            # Positive 1 (12409 Dejan Djokic): k_h.dob IS NULL, stored dob=2002-08-01 matches purged witness Kocsis, tm_dob=2000-09-26 -> RESTORE!
            p_djo_c = self._mk_player(
                "D. Djokic", date(2002, 8, 1), "SUI",
                pitch_key="p_12409", opta_key="ok_12409_kh",
                tm_key="124090", tm_name="Dejan Djokic", tm_dob=date(2000, 9, 26),
                pa_names=("Dejan Djokic",),
            )
            p_djo_w = self._mk_player("D. Kocsis", date(2002, 8, 1), "HUN", opta_key="ok_12409_kv")
            add_bio("ok_12409_kh", "D. Djokic", "Dejan", "Djokic", None, "SUI")
            add_bio("ok_12409_kv", "D. Kocsis", "Dominik", "Kocsis", "2002-08-01", "HUN")

            # Negative 1 (1C_ANCH_kv wrong TM): tm='Antonio Reguero' contradicts k_h='Anton Munukka' -> MUST NOT overwrite DOB!
            p_wrongtm_c = self._mk_player(
                "Anton Munukka", date(1982, 7, 4), "FIN",
                pitch_key="p_wtm", opta_key="ok_wtm_kh",
                tm_key="991111", tm_name="Antonio Reguero", tm_dob=date(1985, 5, 5),
                pa_names=("Anton Munukka",),
            )
            p_wrongtm_w = self._mk_player("A. Reguero", date(1982, 7, 4), "ESP", opta_key="ok_wtm_kv")
            add_bio("ok_wtm_kh", "Anton Munukka", "Anton", "Munukka", None, "FIN")
            add_bio("ok_wtm_kv", "A. Reguero", "Antonio", "Reguero", "1982-07-04", "ESP")

            # Negative 2 (Uncontaminated player): k_h.dob IS NULL, tm_dob != birth_date, NO Pass 2 purge -> MUST NOT touch DOB!
            p_clean = self._mk_player(
                "Clean Player", date(1998, 2, 2), "FRA",
                pitch_key="p_clean", opta_key="ok_clean_kh",
                tm_key="992222", tm_name="Clean Player", tm_dob=date(1999, 3, 3),
                pa_names=("Clean Player",),
            )
            add_bio("ok_clean_kh", "Clean Player", "Clean", "Player", None, "FRA")

            # Negative 3 (Witness DOB does NOT match stored birth_date): Pass 2 purges witness (1995-01-01), but c_pid.dob=1997-04-04 -> MUST NOT touch!
            p_nomatch_c = self._mk_player(
                "Other Clean", date(1997, 4, 4), "GER",
                pitch_key="p_nom", opta_key="ok_nom_kh",
                tm_key="993333", tm_name="Other Clean", tm_dob=date(1996, 6, 6),
                pa_names=("Other Clean",),
            )
            p_nomatch_w = self._mk_player("Random Witness", date(1995, 1, 1), "GER", opta_key="ok_nom_kv")
            add_bio("ok_nom_kh", "Other Clean", "Other", "Clean", None, "GER")
            add_bio("ok_nom_kv", "Random Witness", "Random", "Witness", "1995-01-01", "GER")

            # Seed contaminated match (Opta-owned) + clean PitchAPI match for Djokic
            m_contam = self._mk_match(ed, 2025, date(2025, 10, 5), t1, t2, opta_key="om_dob_c", source="opta")
            self._add_shared_slot(2025, m_contam, t1, p_djo_c, p_djo_w, 10)
            self._add_shared_slot(2025, m_contam, t1, p_wrongtm_c, p_wrongtm_w, 1)
            self._add_shared_slot(2025, m_contam, t1, p_nomatch_c, p_nomatch_w, 4)
            _emit_lineup_match(
                pq_lu, "om_dob_c", "ot_dob_h", "ot_dob_a",
                [
                    ("ok_12409_kv", "D. Kocsis", 10, True, 90),
                    ("ok_wtm_kv", "A. Reguero", 1, True, 90),
                    ("ok_nom_kv", "Random Witness", 4, True, 90),
                ],
            )
            m_clean = self._mk_match(ed, 2025, date(2025, 10, 12), t1, t2, pitch_key="m_dob_ok", opta_key="om_dob_ok")
            self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true)", (m_clean, t1))
            for pid, sh in ((p_djo_c, 10), (p_wrongtm_c, 1), (p_nomatch_c, 4)):
                self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,%s)", (m_clean, t1, pid, sh))
                self.db.execute("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played, touches) VALUES (2025,%s,%s,%s,90,45)", (m_clean, t1, pid))
            _emit_lineup_match(
                pq_lu, "om_dob_ok", "ot_dob_h", "ot_dob_a",
                [
                    ("ok_12409_kh", "D. Djokic", 10, True, 90),
                    ("ok_wtm_kh", "Anton Munukka", 1, True, 90),
                    ("ok_nom_kh", "Other Clean", 4, True, 90),
                ],
            )

        with tempfile.TemporaryDirectory() as td, psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            with calc_conn.transaction():
                run_id = calc_conn.execute(
                    """INSERT INTO agg.power_runs(kind, season_id, method_version, elo_initial, elo_k, elo_home_advantage,
                         regularisation_minutes, eligibility_minutes, total_weight, rate_weight, min_reference_matches, status)
                       VALUES ('players', 2025, 'p2b-dob', 1500, 20, 60, 450, 900, 0.5, 0.5, 10, 'published') RETURNING id"""
                ).fetchone()[0]
                calc_conn.execute(
                    """INSERT INTO agg.player_match_grades(season_id, match_id, player_id, award_season, team_id, role, minutes, z, first_z, run_id)
                       VALUES (2025, %s, %s, 2025, %s, 'centre_back', 90, 1.25, 1.25, %s)""",
                    (m_clean, p_djo_c, t1, run_id),
                )
            p_pl = _write_parquet(Path(td), "opta_players.parquet", bios_rows)
            p_lu = _write_parquet(Path(td), "opta_lineups.parquet", pq_lu)
            self.db.execute("SET ROLE vega_collect")
            try:
                dry = repair_player_ownership(
                    self.db, opta_players_path=p_pl, opta_lineups_path=p_lu, calc_conn=calc_conn, dry_run=True,
                )
                self.assertEqual(dry["dobs_repaired"], 1, dry)
                self.assertTrue(
                    any(x["pid"] == p_djo_c and x["kind"] == "dob" and x["new"] == "2000-09-26" for x in dry["sample_profile_fixes"]),
                    dry["sample_profile_fixes"],
                )

                res = repair_player_ownership(
                    self.db, opta_players_path=p_pl, opta_lineups_path=p_lu, calc_conn=calc_conn, dry_run=False,
                )
                self.assertEqual(res["dobs_repaired"], 1, res)
                self.db.execute("RESET ROLE")
                self.assertEqual(self.db.execute("SELECT birth_date FROM core.players WHERE id=%s", (p_djo_c,)).fetchone()[0], date(2000, 9, 26))
                self.assertEqual(self.db.execute("SELECT birth_date FROM core.players WHERE id=%s", (p_wrongtm_c,)).fetchone()[0], date(1982, 7, 4))
                self.assertEqual(self.db.execute("SELECT birth_date FROM core.players WHERE id=%s", (p_clean,)).fetchone()[0], date(1998, 2, 2))
                self.assertEqual(self.db.execute("SELECT birth_date FROM core.players WHERE id=%s", (p_nomatch_c,)).fetchone()[0], date(1997, 4, 4))
                # Unrelated clean match grade first_z preserved!
                self.assertEqual(
                    calc_conn.execute("SELECT count(*) FROM agg.player_match_grades WHERE match_id=%s AND player_id=%s", (m_clean, p_djo_c)).fetchone()[0],
                    1,
                )
            finally:
                self.db.execute("RESET ROLE")

    # ------------------------------------------------------------------
    # 3. PN-67: Stage 3a Liga Pro + Stage 3b & live reconcile_matches AET Knockout
    # ------------------------------------------------------------------
    def test_pn67_stage3a_ligapro_and_stage3b_live_aet_knockout_e2e(self):
        from vega.panna.reconcile import reconcile_matches, repair_duplicate_entities

        self._reset_data()
        seed = self._seed_pitchapi_world()
        with self.db.transaction():
            for cc in ("ARG", "INT", "FRA", "ESP", "CRO", "BRA", "SCO", "POR"):
                self.db.execute("INSERT INTO core.countries(code, name_fr) VALUES (%s, %s) ON CONFLICT DO NOTHING", (cc, cc))
            for sid_s in (2021, 2022, 2023, 2025, 2026):
                self.db.execute("INSERT INTO core.seasons(id, label) VALUES (%s, %s) ON CONFLICT DO NOTHING", (sid_s, f"{sid_s}/{sid_s + 1}"))
                self.db.execute("SELECT core.ensure_season_partitions(%s::smallint)", (sid_s,))
            # --- 2A Liga Pro: 'Clausura - Round 9' vs '9' (both stage='regular') ---
            c_arg = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('Liga Profesional', 'ARG', 'league') RETURNING id").fetchone()[0]
            ed_arg = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id, native_label) VALUES (%s, 2026, '2026') RETURNING id", (c_arg,)).fetchone()[0]
            r_cl9 = self.db.execute("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'Clausura - Round 9', 'regular') RETURNING id", (ed_arg,)).fetchone()[0]
            r_num9 = self.db.execute("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, '9', 'regular') RETURNING id", (ed_arg,)).fetchone()[0]
            r_po = self.db.execute("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'Play-off Final', 'regular') RETURNING id", (ed_arg,)).fetchone()[0]
            r_fin = self.db.execute("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'Final', 'regular') RETURNING id", (ed_arg,)).fetchone()[0]

            t_hur = self._mk_team("CA Huracán", "ARG", "ot_hur", pitch_key="t_hur")
            t_rac = self._mk_team("Racing Club", "ARG", "ot_rac", pitch_key="t_rac")
            t_ban = self._mk_team("CA Banfield", "ARG", "ot_ban", pitch_key="t_ban")
            t_bar = self._mk_team("CA Barracas Central", "ARG", "ot_bar", pitch_key="t_bar")

            ko_lp = datetime(2026, 9, 14, 0, 30, tzinfo=timezone.utc)
            m_lp1 = self._mk_match(ed_arg, 2026, date(2026, 9, 14), t_hur, t_rac, hs=2, as_=1, round_id=r_cl9, kickoff_at=ko_lp, pitch_key="m_lp1")
            m_lp2 = self._mk_match(ed_arg, 2026, date(2026, 9, 14), t_hur, t_rac, hs=2, as_=1, round_id=r_num9, kickoff_at=ko_lp, pitch_key="m_lp2")
            # Negative 2A: Play-off Final vs Final MUST remain blocked even when stage='regular'
            m_po1 = self._mk_match(ed_arg, 2026, date(2026, 12, 14), t_ban, t_bar, hs=1, as_=0, round_id=r_po, kickoff_at=ko_lp, pitch_key="m_po1")
            m_po2 = self._mk_match(ed_arg, 2026, date(2026, 12, 14), t_ban, t_bar, hs=1, as_=0, round_id=r_fin, kickoff_at=ko_lp, pitch_key="m_po2")

            # Seed identical 11+11 starters on m_lp1 & m_lp2 (and on m_po1 & m_po2 so only regex differentiates them!)
            lp_home_ps = [self._mk_player(f"LP Home {i}", None, "ARG") for i in range(11)]
            lp_away_ps = [self._mk_player(f"LP Away {i}", None, "ARG") for i in range(11)]
            for mid, ht, at in ((m_lp1, t_hur, t_rac), (m_lp2, t_hur, t_rac), (m_po1, t_ban, t_bar), (m_po2, t_ban, t_bar)):
                for tid, side, plist in ((ht, "home", lp_home_ps), (at, "away", lp_away_ps)):
                    self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2026,%s,%s,%s,true)", (mid, tid, side))
                    for idx, pid in enumerate(plist, 1):
                        self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2026,%s,%s,%s,true,%s)", (mid, tid, pid, idx))

            # --- 2B Stage 3b: WC 2022 Final (Argentina 3-3 France PA vs 2-2 Opta) + UEL QF 2nd leg (Rangers 3-1 Braga PA vs 2-1 Opta) ---
            c_wc = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('World Cup', 'INT', 'international') RETURNING id").fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('competition','opta','WC',%s,true)", (c_wc,))
            ed_wc22 = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id, native_label) VALUES (%s, 2022, '2022') RETURNING id", (c_wc,)).fetchone()[0]
            r_wc_fin = self.db.execute("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'final', 'final') RETURNING id", (ed_wc22,)).fetchone()[0]
            r_wc_qf = self.db.execute("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, '1/4', 'knockout') RETURNING id", (ed_wc22,)).fetchone()[0]

            t_arg = self._mk_team("Argentina", "ARG", "ot_arg", pitch_key="t_arg")
            t_fra = self._mk_team("France", "FRA", "ot_fra", pitch_key="t_fra")
            t_esp = self._mk_team("Spain", "ESP", "ot_esp", pitch_key="t_esp")
            t_cro = self._mk_team("Croatia", "CRO", "ot_cro", pitch_key="t_cro")
            t_bra = self._mk_team("Brazil", "BRA", "ot_bra", pitch_key="t_bra")

            m_wc_pa = self._mk_match(
                ed_wc22, 2022, date(2022, 12, 18), t_arg, t_fra,
                hs=3, as_=3, round_id=r_wc_fin, kickoff_at=datetime(2022, 12, 18, 15, 0, tzinfo=timezone.utc),
                pitch_key="m_wc_final_pa", source="pitchapi",
            )
            m_wc_op = self._mk_match(
                ed_wc22, 2022, date(2022, 12, 18), t_arg, t_fra,
                hs=2, as_=2, hs_ht=2, as_ht=0, round_id=None,
                opta_key="om_wc_final_op", source="opta",
            )

            # UEL 2-legged QF (Opta 90-min 2-1 is NOT a draw, PA post-ET 3-1!)
            c_uel = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('Europa League', 'INT', 'cup') RETURNING id").fetchone()[0]
            ed_uel = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id, native_label) VALUES (%s, 2021, '2021/2022') RETURNING id", (c_uel,)).fetchone()[0]
            r_uel_qf = self.db.execute("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, '1/4', 'knockout') RETURNING id", (ed_uel,)).fetchone()[0]
            t_ran = self._mk_team("Rangers FC", "SCO", "ot_ran", pitch_key="t_ran")
            t_brg = self._mk_team("Sporting Braga", "POR", "ot_brg", pitch_key="t_brg")
            m_uel_pa = self._mk_match(ed_uel, 2021, date(2022, 4, 14), t_ran, t_brg, hs=3, as_=1, round_id=r_uel_qf, pitch_key="m_uel_pa", source="pitchapi")
            m_uel_op = self._mk_match(ed_uel, 2021, date(2022, 4, 14), t_ran, t_brg, hs=2, as_=1, hs_ht=2, as_ht=0, opta_key="om_uel_op", source="opta")

            # Seed realistic cross-provider differing position_id & accurate_passes + Opta native tables on WC Final & UEL QF!
            wc_h_ps = [self._mk_player(f"Arg Star {i}", None, "ARG") for i in range(11)]
            wc_a_ps = [self._mk_player(f"Fra Star {i}", None, "FRA") for i in range(11)]
            for sid_m, m_pa, m_op, ht, at in ((2022, m_wc_pa, m_wc_op, t_arg, t_fra), (2021, m_uel_pa, m_uel_op, t_ran, t_brg)):
                for mid_x, is_pa_row in ((m_pa, True), (m_op, False)):
                    for tid, side, plist in ((ht, "home", wc_h_ps), (at, "away", wc_a_ps)):
                        self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (%s,%s,%s,%s,true)", (sid_m, mid_x, tid, side))
                        self.db.execute(
                            "INSERT INTO core.team_match_stats(season_id, match_id, team_id, period, total_shots) VALUES (%s,%s,%s,'all',%s)",
                            (sid_m, mid_x, tid, 15 if is_pa_row else 16),
                        )
                        for idx, pid in enumerate(plist, 1):
                            self.db.execute(
                                "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number, position_id, pitch_x, pitch_y) VALUES (%s,%s,%s,%s,true,%s,%s,%s,%s)",
                                (sid_m, mid_x, tid, pid, idx, 83 if is_pa_row else 3, 55.0 if is_pa_row else None, 32.0 if is_pa_row else None),
                            )
                            self.db.execute(
                                "INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played, accurate_passes, xg) VALUES (%s,%s,%s,%s,120,%s,%s)",
                                (sid_m, mid_x, tid, pid, 42 if is_pa_row else 44, None if is_pa_row else 0.45),
                            )
                            if not is_pa_row:
                                self.db.execute(
                                    "INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (%s,%s,%s,%s,120)",
                                    (sid_m, mid_x, tid, pid),
                                )
                self.db.execute(
                    "INSERT INTO core.match_actions(season_id, match_id, ordinal, event_id, type_code, minute, team_id, player_id) VALUES (%s,%s,1,999001,16,108,%s,%s)",
                    (sid_m, m_op, ht, wc_h_ps[0]),
                )

            # Negative 2B-1: Knockout match with 0 lineup overlap -> MUST NOT merge!
            m_nolu_pa = self._mk_match(ed_wc22, 2022, date(2022, 12, 9), t_cro, t_bra, hs=1, as_=1, round_id=r_wc_qf, pitch_key="m_nolu_pa", source="pitchapi")
            m_nolu_op = self._mk_match(ed_wc22, 2022, date(2022, 12, 9), t_cro, t_bra, hs=0, as_=0, hs_ht=0, as_ht=0, opta_key="om_nolu_op", source="opta")

            # Negative 2B-2: Regular league match with differing scores (3-1 vs 2-1, even with identical 11+11 lineups!) -> MUST NOT merge as AET!
            r_epl = self.db.execute("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'Matchday 10', 'regular') RETURNING id", (seed["ed_epl"],)).fetchone()[0]
            m_reg_pa = self._mk_match(seed["ed_epl"], 2025, date(2025, 11, 1), t_hur, t_rac, hs=3, as_=1, round_id=r_epl, pitch_key="m_reg_pa", source="pitchapi")
            m_reg_op = self._mk_match(seed["ed_epl"], 2025, date(2025, 11, 1), t_hur, t_rac, hs=2, as_=1, opta_key="om_reg_op", source="opta")
            for mid_r in (m_reg_pa, m_reg_op):
                for tid, side, plist in ((t_hur, "home", lp_home_ps), (t_rac, "away", lp_away_ps)):
                    self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,%s,true)", (mid_r, tid, side))
                    for idx, pid in enumerate(plist, 1):
                        self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,%s)", (mid_r, tid, pid, idx))

            # Negative 2B-3: Knockout non-monotonic score (PA 1-2 vs Opta 2-2) -> MUST NOT merge!
            m_nm_pa = self._mk_match(ed_wc22, 2022, date(2022, 12, 10), t_esp, t_fra, hs=1, as_=2, round_id=r_wc_qf, pitch_key="m_nm_pa", source="pitchapi")
            m_nm_op = self._mk_match(ed_wc22, 2022, date(2022, 12, 10), t_esp, t_fra, hs=2, as_=2, opta_key="om_nm_op", source="opta")
            for mid_nm in (m_nm_pa, m_nm_op):
                for tid, side, plist in ((t_esp, "home", wc_h_ps), (t_fra, "away", wc_a_ps)):
                    self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2022,%s,%s,%s,true)", (mid_nm, tid, side))
                    for idx, pid in enumerate(plist, 1):
                        self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2022,%s,%s,%s,true,%s)", (mid_nm, tid, pid, idx))

            # --- 2B Live reconcile_matches fixture: WC 2026 Final (Spain 1-0 Argentina PA, Opta arrives with 0-0!) ---
            ed_wc26 = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id, native_label) VALUES (%s, 2025, '2026') RETURNING id", (c_wc,)).fetchone()[0]
            r_wc26_fin = self.db.execute("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'final', 'final') RETURNING id", (ed_wc26,)).fetchone()[0]
            m_live_pa = self._mk_match(
                ed_wc26, 2025, date(2026, 7, 19), t_esp, t_arg,
                hs=1, as_=0, round_id=r_wc26_fin, kickoff_at=datetime(2026, 7, 19, 19, 0, tzinfo=timezone.utc),
                pitch_key="m_wc26_final_pa", source="pitchapi",
            )
            # Live negative: Regular league PitchAPI finished match (2-1) where Opta arrives with 1-1 -> MUST NOT link!
            m_live_reg = self._mk_match(
                seed["ed_epl"], 2025, date(2025, 11, 20), t_ban, t_bar,
                hs=2, as_=1, round_id=r_epl, pitch_key="m_live_reg_pa", source="pitchapi",
            )

        with psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            self.db.execute("SET ROLE vega_collect")
            try:
                dry = repair_duplicate_entities(self.db, calc_conn=calc_conn, dry_run=True)
                self.assertEqual(dry["pitch_dup_matches_found"], 1, dry)
                self.assertEqual(dry["matches_found"], 2, dry)

                res = repair_duplicate_entities(self.db, calc_conn=calc_conn, dry_run=False)
                self.assertEqual(res["pitch_dup_matches_merged"], 1, res)
                self.assertEqual(res["matches_merged"], 2, res)

                self.db.execute("RESET ROLE")
                # 2A assertions
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id = ANY(%s)", ([m_lp1, m_lp2],)).fetchone()[0], 1)
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id = ANY(%s)", ([m_po1, m_po2],)).fetchone()[0], 2)

                # 2B Stage 3b assertions: PitchAPI post-ET scores PRESERVED, 90-min & HT filled, calibrated position_id preserved, Opta actions moved!
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id=%s", (m_wc_op,)).fetchone()[0], 0)
                self.assertEqual(
                    self.db.execute("SELECT home_score, away_score, home_score_90, away_score_90, home_score_ht, away_score_ht FROM core.matches WHERE id=%s", (m_wc_pa,)).fetchone(),
                    (3, 3, 2, 2, 2, 0),
                )
                self.assertEqual(self.db.execute("SELECT match_id FROM core.match_redirects WHERE old_match_id=%s", (m_wc_op,)).fetchone()[0], m_wc_pa)
                self.assertEqual(
                    self.db.execute("SELECT position_id, pitch_x FROM core.lineup_players WHERE season_id=2022 AND match_id=%s AND player_id=%s", (m_wc_pa, wc_h_ps[0])).fetchone(),
                    (83, 55.0),
                )
                self.assertEqual(
                    self.db.execute("SELECT count(*) FROM core.match_actions WHERE season_id=2022 AND match_id=%s", (m_wc_pa,)).fetchone()[0],
                    1,
                )
                self.assertEqual(
                    self.db.execute("SELECT count(*) FROM core.opta_lineup_details WHERE season_id=2022 AND match_id=%s", (m_wc_pa,)).fetchone()[0],
                    22,
                )
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id=%s", (m_uel_op,)).fetchone()[0], 0)
                self.assertEqual(
                    self.db.execute("SELECT home_score, away_score, home_score_90, away_score_90, home_score_ht, away_score_ht FROM core.matches WHERE id=%s", (m_uel_pa,)).fetchone(),
                    (3, 1, 2, 1, 2, 0),
                )
                # Negative 2B controls untouched
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id = ANY(%s)", ([m_nolu_pa, m_nolu_op],)).fetchone()[0], 2)
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id = ANY(%s)", ([m_reg_pa, m_reg_op],)).fetchone()[0], 2)
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id = ANY(%s)", ([m_nm_pa, m_nm_op],)).fetchone()[0], 2)

                # 2B Live reconcile_matches: links WC 2026 AET Final WITHOUT duplicating, preserves 1-0, fills 90=0-0 & HT=0-0,
                # does NOT clobber already-merged WC 2022 Final 3-3 on replay, and does NOT link regular league score mismatch!
                c_epl = self.db.execute("SELECT competition_id FROM core.competition_seasons WHERE id=%s", (seed["ed_epl"],)).fetchone()[0]
                self.db.execute("SET ROLE vega_collect")
                comp_map = {"WC": c_wc, "EPL": c_epl}
                team_map = {"ot_esp": t_esp, "ot_arg": t_arg, "ot_fra": t_fra, "ot_ban": t_ban, "ot_bar": t_bar}
                season_cache = {2021, 2022, 2025, 2026}
                live_fixtures = [
                    {
                        "match_id": "om_wc26_final_live", "season_id": 2025, "season_raw": "2026", "competition": "WC",
                        "match_date": date(2026, 7, 19), "match_status": "Played",
                        "home_team": "Spain", "away_team": "Argentina", "home_team_id": "ot_esp", "away_team_id": "ot_arg",
                        "home_score": 0, "away_score": 0, "home_score_ht": 0, "away_score_ht": 0, "attendance": 82000,
                    },
                    {
                        # Replay of Stage 3b merged WC 2022 Final (Opta 2-2) -> MUST NOT clobber 3-3!
                        "match_id": "om_wc_final_op", "season_id": 2022, "season_raw": "2022", "competition": "WC",
                        "match_date": date(2022, 12, 18), "match_status": "Played",
                        "home_team": "Argentina", "away_team": "France", "home_team_id": "ot_arg", "away_team_id": "ot_fra",
                        "home_score": 2, "away_score": 2, "home_score_ht": 2, "away_score_ht": 0, "attendance": None,
                    },
                    {
                        # Negative live control: regular league score mismatch (2-1 PA vs 1-1 Opta) -> MUST NOT link!
                        "match_id": "om_live_reg_bad", "season_id": 2025, "season_raw": "2025-2026", "competition": "EPL",
                        "match_date": date(2025, 11, 20), "match_status": "Played",
                        "home_team": "CA Banfield", "away_team": "CA Barracas Central", "home_team_id": "ot_ban", "away_team_id": "ot_bar",
                        "home_score": 1, "away_score": 1, "home_score_ht": 0, "away_score_ht": 0, "attendance": None,
                    },
                ]
                with self.db.transaction():
                    linked1, st1 = reconcile_matches(self.db, live_fixtures, comp_map, team_map, season_cache)
                self.assertEqual(linked1["om_wc26_final_live"][0], m_live_pa, st1)
                self.assertNotEqual(linked1["om_live_reg_bad"][0], m_live_reg, "Regular league mismatch must not link as AET")
                self.assertEqual(
                    self.db.execute("SELECT home_score, away_score, home_score_90, away_score_90, home_score_ht, away_score_ht FROM core.matches WHERE id=%s", (m_live_pa,)).fetchone(),
                    (1, 0, 0, 0, 0, 0),
                )
                self.assertEqual(
                    self.db.execute("SELECT home_score, away_score, home_score_90, away_score_90 FROM core.matches WHERE id=%s", (m_wc_pa,)).fetchone(),
                    (3, 3, 2, 2),
                )
                # Replay live reconcile_matches again -> 100% idempotent (0 updates, post-ET scores untouched)!
                with self.db.transaction():
                    _linked2, st2 = reconcile_matches(self.db, live_fixtures[:2], comp_map, team_map, season_cache)
                self.assertEqual(st2["created"], 0, st2)
                self.assertEqual(st2["updated"], 0, st2)
                self.assertEqual(
                    self.db.execute("SELECT home_score, away_score, home_score_90, away_score_90 FROM core.matches WHERE id=%s", (m_live_pa,)).fetchone(),
                    (1, 0, 0, 0),
                )
                self.assertEqual(
                    self.db.execute("SELECT home_score, away_score, home_score_90, away_score_90 FROM core.matches WHERE id=%s", (m_wc_pa,)).fetchone(),
                    (3, 3, 2, 2),
                )
            finally:
                self.db.execute("RESET ROLE")

    # ------------------------------------------------------------------
    # 4. PN-68: Stage 3c Opta-vs-Opta past unplayed ghosts (round_id IS NULL) + sync idempotency
    # ------------------------------------------------------------------
    def test_pn68_stage3c_opta_past_unplayed_ghosts_and_idempotency_e2e(self):
        from vega.panna.reconcile import reconcile_matches, repair_duplicate_entities

        self._reset_data()
        self._seed_pitchapi_world()
        today = date.today()
        with self.db.transaction():
            for cc in ("HUN", "SVN", "INT", "TRI", "GUY"):
                self.db.execute("INSERT INTO core.countries(code, name_fr) VALUES (%s, %s) ON CONFLICT DO NOTHING", (cc, cc))
            for sid_s in (2023, 2025, 2026):
                self.db.execute("INSERT INTO core.seasons(id, label) VALUES (%s, %s) ON CONFLICT DO NOTHING", (sid_s, f"{sid_s}/{sid_s + 1}"))
                self.db.execute("SELECT core.ensure_season_partitions(%s::smallint)", (sid_s,))
            c_mk = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('Magyar Kupa', 'HUN', 'league') RETURNING id").fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('competition','opta','Magyar_Kupa',%s,true)", (c_mk,))
            ed_mk = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id, native_label) VALUES (%s, 2026, '2026-2027') RETURNING id", (c_mk,)).fetchone()[0]

            c_svn = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('Slovenian Cup', 'SVN', 'cup') RETURNING id").fetchone()[0]
            ed_svn = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id, native_label) VALUES (%s, 2026, '2026-2027') RETURNING id", (c_svn,)).fetchone()[0]

            c_fri = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('International Friendlies', 'INT', 'international') RETURNING id").fetchone()[0]
            ed_fri = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id, native_label) VALUES (%s, 2023, '2024') RETURNING id", (c_fri,)).fetchone()[0]

            t1 = self._mk_team("Bőny SE", "HUN", "ot_mk1")
            t2 = self._mk_team("Lébény SE", "HUN", "ot_mk2")
            t3 = self._mk_team("NK Niko Železniki", "SVN", "ot_svn1")
            t4 = self._mk_team("ŠD Polet", "SVN", "ot_svn2")
            t5 = self._mk_team("Recent Cup A", "HUN", "ot_mk3")
            t6 = self._mk_team("Recent Cup B", "HUN", "ot_mk4")
            t7 = self._mk_team("NonEmpty A", "HUN", "ot_mk5")
            t8 = self._mk_team("NonEmpty B", "HUN", "ot_mk6")
            t_tt = self._mk_team("Trinidad and Tobago", "TRI", "ot_tt")
            t_guy = self._mk_team("Guyana", "GUY", "ot_guy")
            p_ev = self._mk_player("Cup Scorer", None, "SVN")

            # Positive 1: Magyar Kupa finished (0 lineup/event facts, score 0-5, round_id=NULL, ko=NULL) vs not_started ghost (dd=1d, 45d past)
            m_mk_f = self._mk_match(ed_mk, 2026, today - timedelta(days=44), t1, t2, status="finished", hs=0, as_=5, opta_key="om_mk_fin", source="opta")
            m_mk_g = self._mk_match(ed_mk, 2026, today - timedelta(days=45), t1, t2, status="not_started", hs=None, as_=None, opta_key="om_mk_ghost", source="opta")

            # Positive 2: Slovenian Cup finished (with events, round_id=NULL) vs not_started ghost (dd=0d, 30d past)
            m_svn_f = self._mk_match(ed_svn, 2026, today - timedelta(days=30), t3, t4, status="finished", hs=1, as_=4, hs_ht=1, as_ht=1, opta_key="om_svn_fin", source="opta")
            m_svn_g = self._mk_match(ed_svn, 2026, today - timedelta(days=30), t3, t4, status="not_started", hs=None, as_=None, opta_key="om_svn_ghost", source="opta")
            self.db.execute("INSERT INTO core.match_events(season_id, match_id, team_id, seq, event_type, minute, player_id) VALUES (2026,%s,%s,1,'goal',12,%s)", (m_svn_f, t3, p_ev))

            # Negative 1: Back-to-back played friendlies (773126/773124 Trinidad & Tobago vs Guyana, both finished w/ facts, dd=2d) -> MUST STAY SEPARATE!
            m_fri1 = self._mk_match(ed_fri, 2023, date(2024, 5, 13), t_tt, t_guy, status="finished", hs=2, as_=1, hs_ht=2, as_ht=0, opta_key="om_fri_1", source="opta")
            m_fri2 = self._mk_match(ed_fri, 2023, date(2024, 5, 15), t_tt, t_guy, status="finished", hs=2, as_=0, hs_ht=0, as_ht=0, opta_key="om_fri_2", source="opta")

            # Negative 2: Recent (3d old) round_id=NULL ghost NOT withdrawn from opta_fixtures -> MUST NOT merge!
            m_rec_f = self._mk_match(ed_mk, 2026, today - timedelta(days=2), t5, t6, status="finished", hs=2, as_=0, opta_key="om_rec_fin", source="opta")
            m_rec_g = self._mk_match(ed_mk, 2026, today - timedelta(days=3), t5, t6, status="not_started", hs=None, as_=None, opta_key="om_rec_ghost", source="opta")

            # Negative 3: Past not_started row WITH a lineup fact (non-empty) -> MUST NOT merge!
            m_ne_f = self._mk_match(ed_mk, 2026, today - timedelta(days=30), t7, t8, status="finished", hs=3, as_=0, opta_key="om_ne_fin", source="opta")
            m_ne_g = self._mk_match(ed_mk, 2026, today - timedelta(days=30), t7, t8, status="not_started", hs=None, as_=None, opta_key="om_ne_ghost", source="opta")
            self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2026,%s,%s,'home',true)", (m_ne_g, t7))
            self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2026,%s,%s,%s,true,9)", (m_ne_g, t7, p_ev))

        with tempfile.TemporaryDirectory() as td, psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            # Stale Opta export STILL carries BOTH om_mk_fin AND om_mk_ghost (ghost_withdrawn=False)!
            stale_fx = _write_parquet(
                Path(td), "opta_fixtures.parquet",
                {
                    "match_id": ["om_mk_fin", "om_mk_ghost", "om_rec_fin", "om_rec_ghost", "om_ne_fin", "om_ne_ghost"],
                    "competition": ["Magyar_Kupa"] * 6,
                    "season": ["2026-2027"] * 6,
                },
            )
            self.db.execute("SET ROLE vega_collect")
            try:
                dry = repair_duplicate_entities(self.db, calc_conn=calc_conn, dry_run=True, opta_fixtures_path=stale_fx)
                self.assertEqual(dry["opta_vs_opta_matches_found"], 2, dry)
                found_dups = {s["dup_mid"] for s in dry["sample_opta_vs_opta_matches"]}
                self.assertEqual(found_dups, {m_mk_g, m_svn_g}, dry["sample_opta_vs_opta_matches"])
                # unmatched_close_pairs_count MUST exclude the 2 Stage 3c pairs (only m_fri1/m_fri2, m_rec, m_ne remain = 3)!
                self.assertEqual(dry["unmatched_close_pairs_count"], 3, dry["unmatched_close_pairs_sample"])

                res = repair_duplicate_entities(self.db, calc_conn=calc_conn, dry_run=False, opta_fixtures_path=stale_fx)
                self.assertEqual(res["opta_vs_opta_matches_merged"], 2, res)

                self.db.execute("RESET ROLE")
                # Positives merged + redirects + ghost Opta key preserved as is_current=false on keeper!
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id = ANY(%s)", ([m_mk_f, m_mk_g],)).fetchone()[0], 1)
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id = ANY(%s)", ([m_svn_f, m_svn_g],)).fetchone()[0], 1)
                self.assertEqual(self.db.execute("SELECT match_id FROM core.match_redirects WHERE old_match_id=%s", (m_mk_g,)).fetchone()[0], m_mk_f)
                self.assertEqual(
                    self.db.execute("SELECT entity_id, is_current FROM core.provider_ids WHERE entity_type='match' AND provider='opta' AND provider_key='om_mk_ghost'").fetchone(),
                    (m_mk_f, False),
                )
                self.assertEqual(
                    self.db.execute("SELECT entity_id, is_current FROM core.provider_ids WHERE entity_type='match' AND provider='opta' AND provider_key='om_mk_fin'").fetchone(),
                    (m_mk_f, True),
                )
                # Negatives strictly preserved!
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id = ANY(%s)", ([m_fri1, m_fri2],)).fetchone()[0], 2)
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id = ANY(%s)", ([m_rec_f, m_rec_g],)).fetchone()[0], 2)
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id = ANY(%s)", ([m_ne_f, m_ne_g],)).fetchone()[0], 2)

                # Idempotency on subsequent Opta sync carrying BOTH om_mk_fin AND stale om_mk_ghost!
                self.db.execute("SET ROLE vega_collect")
                with self.db.transaction():
                    linked_after, st_after = reconcile_matches(
                        self.db,
                        [
                            {
                                "match_id": "om_mk_fin", "season_id": 2026, "season_raw": "2026-2027", "competition": "Magyar_Kupa",
                                "match_date": today - timedelta(days=44), "match_status": "Played",
                                "home_team": "Bőny SE", "away_team": "Lébény SE", "home_team_id": "ot_mk1", "away_team_id": "ot_mk2",
                                "home_score": 0, "away_score": 5, "home_score_ht": None, "away_score_ht": None, "attendance": None,
                            },
                            {
                                "match_id": "om_mk_ghost", "season_id": 2026, "season_raw": "2026-2027", "competition": "Magyar_Kupa",
                                "match_date": today - timedelta(days=45), "match_status": "Fixture",
                                "home_team": "Bőny SE", "away_team": "Lébény SE", "home_team_id": "ot_mk1", "away_team_id": "ot_mk2",
                                "home_score": None, "away_score": None, "home_score_ht": None, "away_score_ht": None, "attendance": None,
                            },
                        ],
                        {"Magyar_Kupa": c_mk},
                        {"ot_mk1": t1, "ot_mk2": t2},
                        {2026},
                    )
                self.assertEqual(st_after["created"], 0, st_after)
                self.assertEqual(st_after["updated"], 0, st_after)
                self.assertEqual(linked_after["om_mk_ghost"][0], m_mk_f)
                self.assertEqual(
                    self.db.execute("SELECT status::text, home_score, away_score FROM core.matches WHERE id=%s", (m_mk_f,)).fetchone(),
                    ("finished", 0, 5),
                )
            finally:
                self.db.execute("RESET ROLE")

    # ------------------------------------------------------------------
    # 5. Round 2 P0-1 + P1-1: PO_vs_PO Mode B veto & Pass 2 false-block fixes
    # ------------------------------------------------------------------
    def test_round2_p0_1_p1_1_po_vs_po_mode_b_and_pass2_false_block_e2e(self):
        from vega.panna.ownership import repair_player_ownership

        self._reset_data()
        seed = self._seed_pitchapi_world()
        ed = seed["ed_epl"]
        pq_lu = self._empty_lu()
        bios_rows = {
            "player_id": [], "player_name": [], "first_name": [], "last_name": [],
            "dob": [], "nationality": [], "height_cm": [],
        }

        def add_bio(okey, disp, fn, ln, dob_s, nat="ESP", h=180):
            bios_rows["player_id"].append(okey)
            bios_rows["player_name"].append(disp)
            bios_rows["first_name"].append(fn)
            bios_rows["last_name"].append(ln)
            bios_rows["dob"].append(dob_s)
            bios_rows["nationality"].append(nat)
            bios_rows["height_cm"].append(h)

        with self.db.transaction():
            t_home = self._mk_team("R2 Home FC", "ESP", "ot_r2_h")
            t_away = self._mk_team("R2 Away FC", "ESP", "ot_r2_a")
            t_other = self._mk_team("R2 Other FC", "ESP", "ot_r2_o")

            # --- P0-1 (REPRO 3A): Two distinct PO_vs_PO homonyms (both have pitch_keys!) ---
            # c_pid has pm_kh=0 (played only Opta-only cup), d_pid plays 6 PitchAPI+Opta matches whose Opta rows contaminated c_pid!
            p_po_c = self._mk_player("Carlos Silva", None, "POR", pitch_key="p_r2_cs_c", opta_key="ok_cs_kh")
            p_po_d = self._mk_player("Carlos Silva", None, "POR", pitch_key="p_r2_cs_d", opta_key="ok_cs_kv")
            add_bio("ok_cs_kh", "C. Silva", "Carlos", "Silva", None, "POR")
            add_bio("ok_cs_kv", "C. Silva", "Carlos", "Silva", None, "POR")

            # --- P1-1 (REPRO 3B-1): Abbreviated PA 'Á. Benítez' + valid TM/k_h 1996 (pm_kh=2) contaminated by Ariel 1999 (pm_kv=4) ---
            p_ab_c = self._mk_player(
                "Á. Benítez", date(1996, 1, 27), "PAR",
                pitch_key="p_r2_ab_c", opta_key="ok_ab_kh",
                tm_key="960127", tm_name="Ángel Benítez", tm_dob=date(1996, 1, 27),
                pa_names=("Á. Benítez",),
            )
            p_ab_w = self._mk_player(
                "Ariel Benítez", date(1999, 5, 5), "PAR",
                pitch_key="p_r2_ab_w", opta_key="ok_ab_kv",
            )
            add_bio("ok_ab_kh", "Á. Benítez", "Ángel", "Benítez", "1996-01-27", "PAR")
            add_bio("ok_ab_kv", "A. Benítez", "Ariel", "Benítez", "1999-05-05", "PAR")

            # --- P1-1 (REPRO 3B-2): Full PA 'David López' + valid TM/k_h 1994 (pm_kh=2) contaminated by homonym 2003 (pm_kv=4) ---
            p_dl_c = self._mk_player(
                "David López", date(1994, 3, 10), "ESP",
                pitch_key="p_r2_dl_c", opta_key="ok_dl_kh",
                tm_key="940310", tm_name="David López", tm_dob=date(1994, 3, 10),
                pa_names=("David López",),
            )
            p_dl_w = self._mk_player(
                "David López", date(2003, 8, 20), "ESP",
                pitch_key="p_r2_dl_w", opta_key="ok_dl_kv",
            )
            add_bio("ok_dl_kh", "David López", "David", "López", "1994-03-10", "ESP")
            add_bio("ok_dl_kv", "David López", "David", "López", "2003-08-20", "ESP")

            # Seed 6 PitchAPI+Opta matches (t_home vs t_away) with contaminated Opta rows
            base_day = date(2025, 10, 1)
            ab_contam_mids, dl_contam_mids = [], []
            for k in range(6):
                mid = self._mk_match(
                    ed, 2025, base_day + timedelta(days=k * 3), t_home, t_away,
                    pitch_key=f"m_r2_pa_{k}", opta_key=f"om_r2_pa_{k}",
                )
                self.db.execute(
                    "INSERT INTO ops.family_provenance(match_id, family, provider) VALUES (%s, 'lineups', 'opta'), (%s, 'player_stats', 'opta') ON CONFLICT DO NOTHING",
                    (mid, mid),
                )
                h_rows = []
                # PO_vs_PO homonym: 6 shared slots on PitchAPI matches (pm_kh=0, pm_kv=6)
                self._add_shared_slot(2025, mid, t_home, p_po_c, p_po_d, 4)
                h_rows.append(("ok_cs_kv", "C. Silva", 4, True, 90))
                if k < 4:
                    self._add_shared_slot(2025, mid, t_home, p_ab_c, p_ab_w, 6)
                    h_rows.append(("ok_ab_kv", "A. Benítez", 6, True, 90))
                    ab_contam_mids.append(mid)
                    self._add_shared_slot(2025, mid, t_home, p_dl_c, p_dl_w, 8)
                    h_rows.append(("ok_dl_kv", "David López", 8, True, 90))
                    dl_contam_mids.append(mid)
                _emit_lineup_match(pq_lu, f"om_r2_pa_{k}", "ot_r2_h", "ot_r2_a", h_rows)

            # Seed 2 clean PitchAPI+Opta matches on t_other for p_ab_c (pm_kh=2) & p_dl_c (pm_kh=2)
            for k in range(2):
                m_cln = self._mk_match(
                    ed, 2025, date(2025, 11, 1) + timedelta(days=k * 3), t_other, t_away,
                    pitch_key=f"m_r2_cln_{k}", opta_key=f"om_r2_cln_{k}",
                )
                self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true) ON CONFLICT DO NOTHING", (m_cln, t_other))
                for pid, sh in ((p_ab_c, 6), (p_dl_c, 8)):
                    self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,%s)", (m_cln, t_other, pid, sh))
                    self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m_cln, t_other, pid))
                _emit_lineup_match(
                    pq_lu, f"om_r2_cln_{k}", "ot_r2_o", "ot_r2_a",
                    [("ok_ab_kh", "Á. Benítez", 6, True, 90), ("ok_dl_kh", "David López", 8, True, 90)],
                )

            # Seed 1 Opta-only cup match for p_po_c's valid ok_cs_kh (so pm_kh=0)
            m_cup = self._mk_match(ed, 2025, date(2025, 11, 20), t_other, t_away, opta_key="om_r2_cup", source="opta")
            self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true) ON CONFLICT DO NOTHING", (m_cup, t_other))
            self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,4)", (m_cup, t_other, p_po_c))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)", (m_cup, t_other, p_po_c))
            _emit_lineup_match(pq_lu, "om_r2_cup", "ot_r2_o", "ot_r2_a", [("ok_cs_kh", "C. Silva", 4, True, 90)])

        with tempfile.TemporaryDirectory() as td, psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            p_pl = _write_parquet(Path(td), "opta_players.parquet", bios_rows)
            p_lu = _write_parquet(Path(td), "opta_lineups.parquet", pq_lu)
            self.db.execute("SET ROLE vega_collect")
            try:
                res = repair_player_ownership(
                    self.db, opta_players_path=p_pl, opta_lineups_path=p_lu, calc_conn=calc_conn, dry_run=False,
                )
                self.assertEqual(res["status"], "ok", res)
                # P0-1: PO_vs_PO homonyms MUST NOT be detached in Pass 1 OR merged in Pass 3!
                self.assertEqual(res["hijacks_found"], 0, res)
                self.assertEqual(res["hijacks_po_detached"], 0, res)
                self.assertEqual(res["dual_pitchapi_merged"], 0, res)
                # P1-1: Both 3B-1 (4 rows) and 3B-2 (4 rows) MUST be purged by Pass 2 (= 8 rows total)!
                self.assertEqual(res["contaminated_rows_purged"], 8, res)

                self.db.execute("RESET ROLE")
                self.assertIsNone(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_po_c,)).fetchone()[0])
                self.assertIsNone(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_po_d,)).fetchone()[0])
                self.assertEqual(
                    self.db.execute("SELECT provider_key FROM core.provider_ids WHERE entity_type='player' AND provider='opta' AND entity_id=%s AND is_current", (p_po_c,)).fetchone(),
                    ("ok_cs_kh",),
                )
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.lineup_players WHERE player_id=%s", (p_ab_c,)).fetchone()[0], 2)
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.lineup_players WHERE player_id=%s AND match_id = ANY(%s)", (p_ab_c, ab_contam_mids)).fetchone()[0], 0)
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.lineup_players WHERE player_id=%s", (p_dl_c,)).fetchone()[0], 2)
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.lineup_players WHERE player_id=%s AND match_id = ANY(%s)", (p_dl_c, dl_contam_mids)).fetchone()[0], 0)
            finally:
                self.db.execute("RESET ROLE")

    # ------------------------------------------------------------------
    # 6. Round 2 P1-2 + P1-3 + P2-1 + P2-2: CRO-BRA AET mononyms, Friendly/non-AET90 live guard, plural regex, 3c pitch key race
    # ------------------------------------------------------------------
    def test_round2_p1_2_p1_3_p2_1_p2_2_aet_crobra_friendly_nonaet_and_3c_lock_e2e(self):
        from vega.panna import reconcile as rec_mod
        from vega.panna.reconcile import reconcile_matches, repair_duplicate_entities

        self._reset_data()
        self._seed_pitchapi_world()
        today = date.today()
        with self.db.transaction():
            for cc in ("ARG", "INT", "CRO", "BRA", "HUN"):
                self.db.execute("INSERT INTO core.countries(code, name_fr) VALUES (%s, %s) ON CONFLICT DO NOTHING", (cc, cc))
            for sid_s in (2022, 2025, 2026):
                self.db.execute("INSERT INTO core.seasons(id, label) VALUES (%s, %s) ON CONFLICT DO NOTHING", (sid_s, f"{sid_s}/{sid_s + 1}"))
                self.db.execute("SELECT core.ensure_season_partitions(%s::smallint)", (sid_s,))

            # --- P2-1: Plural 'Clausura - Playoffs' vs 'Clausura - Round 9' (both stage='regular') MUST NOT merge! ---
            c_arg = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('Liga Profesional', 'ARG', 'league') RETURNING id").fetchone()[0]
            ed_arg = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id, native_label) VALUES (%s, 2026, '2026') RETURNING id", (c_arg,)).fetchone()[0]
            r_cl_po = self.db.execute("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'Clausura - Playoffs', 'regular') RETURNING id", (ed_arg,)).fetchone()[0]
            r_cl_9 = self.db.execute("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'Clausura - Round 9', 'regular') RETURNING id", (ed_arg,)).fetchone()[0]
            t_arg1 = self._mk_team("Arg Club A", "ARG", "ot_r2_a1", pitch_key="t_r2_a1")
            t_arg2 = self._mk_team("Arg Club B", "ARG", "ot_r2_a2", pitch_key="t_r2_a2")
            m_pl1 = self._mk_match(ed_arg, 2026, date(2026, 11, 10), t_arg1, t_arg2, hs=1, as_=0, round_id=r_cl_po, pitch_key="m_pl1")
            m_pl2 = self._mk_match(ed_arg, 2026, date(2026, 11, 10), t_arg1, t_arg2, hs=1, as_=0, round_id=r_cl_9, pitch_key="m_pl2")

            # --- P1-2 (REPRO 3D-CROBRA): WC 2022 QF Croatia 1-1 Brazil (PA) vs 0-0 (Opta) w/ UNMERGED full Opta vs short/mononym PA names! ---
            c_wc = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('World Cup', 'INT', 'international') RETURNING id").fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('competition','opta','WC',%s,true)", (c_wc,))
            ed_wc22 = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id, native_label) VALUES (%s, 2022, '2022') RETURNING id", (c_wc,)).fetchone()[0]
            r_wc_qf = self.db.execute("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, '1/4', 'knockout') RETURNING id", (ed_wc22,)).fetchone()[0]
            t_cro = self._mk_team("Croatia", "CRO", "ot_r2_cro", pitch_key="t_r2_cro")
            t_bra = self._mk_team("Brazil", "BRA", "ot_r2_bra", pitch_key="t_r2_bra")
            m_cb_pa = self._mk_match(ed_wc22, 2022, date(2022, 12, 9), t_cro, t_bra, hs=1, as_=1, round_id=r_wc_qf, pitch_key="m_cb_pa", source="pitchapi")
            m_cb_op = self._mk_match(ed_wc22, 2022, date(2022, 12, 9), t_cro, t_bra, hs=0, as_=0, hs_ht=0, as_ht=0, opta_key="om_cb_op", source="opta")

            cro_pairs = [
                (1, "Dominik Livaković", "D. Livaković"),
                (10, "Luka Modrić", "L. Modrić"),
                (8, "Mateo Kovačić", "M. Kovačić"),
                (11, "Marcelo Brozović", "M. Brozović"),
                (4, "Ivan Perišić", "I. Perišić"),
                (20, "Joško Gvardiol", "J. Gvardiol"),
            ]
            bra_pairs = [
                (1, "Alisson Ramses Becker", "Alisson"),
                (10, "Neymar da Silva Santos Júnior", "Neymar"),
                (20, "Vinícius José Paixão de Oliveira Júnior", "Vinícius Júnior"),
                (5, "Carlos Henrique Casimiro", "Casemiro"),
                (3, "Thiago Emiliano da Silva", "Thiago Silva"),
                (2, "Danilo Luiz da Silva", "Danilo"),
            ]
            for tid, side, pairs in ((t_cro, "home", cro_pairs), (t_bra, "away", bra_pairs)):
                self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2022,%s,%s,%s,true)", (m_cb_pa, tid, side))
                self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2022,%s,%s,%s,true)", (m_cb_op, tid, side))
                for sh, op_name, pa_name in pairs:
                    p_op = self._mk_player(op_name, None, None)
                    p_pa = self._mk_player(pa_name, None, None)
                    self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2022,%s,%s,%s,true,%s)", (m_cb_op, tid, p_op, sh))
                    self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2022,%s,%s,%s,true,%s)", (m_cb_pa, tid, p_pa, sh))

            # --- P1-3 (REPRO 3C-FRIENDLY): International Friendly (PA 2-1, already linked to Opta) receiving Opta 1-1 MUST update to 1-1 & NOT fabricate h90! ---
            c_fri = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('International Friendlies', 'INT', 'international') RETURNING id").fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('competition','opta','FRI',%s,true)", (c_fri,))
            ed_fri = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id, native_label) VALUES (%s, 2025, '2025') RETURNING id", (c_fri,)).fetchone()[0]
            m_fri = self._mk_match(ed_fri, 2025, date(2025, 10, 10), t_cro, t_bra, hs=2, as_=1, pitch_key="m_fri_pa", opta_key="om_fri_live", source="pitchapi")

            # --- P1-3 (REPRO 3C-NONAET90): Already-linked WC QF with explicit home_score_90=3, away_score_90=1 (NOT AET!) receiving Opta 2-1 MUST update to 2-1! ---
            m_nonaet = self._mk_match(ed_wc22, 2022, date(2022, 12, 10), t_bra, t_cro, hs=3, as_=1, round_id=r_wc_qf, pitch_key="m_nonaet_pa", opta_key="om_nonaet_live", source="pitchapi")
            self.db.execute("UPDATE core.matches SET home_score_90=3, away_score_90=1 WHERE id=%s", (m_nonaet,))

            # --- P2-2: Stage 3c Opta ghost concurrently gaining a PitchAPI key before _execute_match_merges lock -> MUST skip! ---
            c_cup = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('R2 Cup', 'HUN', 'cup') RETURNING id").fetchone()[0]
            ed_cup = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id, native_label) VALUES (%s, 2026, '2026') RETURNING id", (c_cup,)).fetchone()[0]
            t_c1 = self._mk_team("Cup R2 A", "HUN", "ot_r2_c1")
            t_c2 = self._mk_team("Cup R2 B", "HUN", "ot_r2_c2")
            m_3c_f = self._mk_match(ed_cup, 2026, today - timedelta(days=30), t_c1, t_c2, status="finished", hs=2, as_=0, opta_key="om_r2_3cf", source="opta")
            m_3c_g = self._mk_match(ed_cup, 2026, today - timedelta(days=30), t_c1, t_c2, status="not_started", hs=None, as_=None, opta_key="om_r2_3cg", source="opta")

        with psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            self.db.execute("SET ROLE vega_collect")
            orig_exec = rec_mod._execute_match_merges
            injected = {"done": False}

            def _raced_exec(conn_arg, agg_arg, pairs, *args, **kwargs):
                if not injected["done"] and any(d == m_3c_g and rule == "opta_vs_opta_superseded_ghost" for d, _c, _s, rule, _dr, _cr in pairs):
                    injected["done"] = True
                    with psycopg.connect(DSN, autocommit=True) as racer:
                        racer.execute(
                            "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi','m_r2_race_pa',%s,true)",
                            (m_3c_g,),
                        )
                return orig_exec(conn_arg, agg_arg, pairs, *args, **kwargs)

            try:
                rec_mod._execute_match_merges = _raced_exec
                res = repair_duplicate_entities(self.db, calc_conn=calc_conn, dry_run=False)
                # P2-1: plural 'Clausura - Playoffs' NOT merged!
                self.assertEqual(res["pitch_dup_matches_merged"], 0, res)
                # P1-2: CRO-BRA AET merged despite unmerged full Opta vs mononym/initial PA names!
                self.assertEqual(res["matches_merged"], 1, res)
                # P2-2: Stage 3c ghost that concurrently gained PitchAPI key was skipped under lock!
                self.assertEqual(res["opta_vs_opta_matches_merged"], 0, res)

                self.db.execute("RESET ROLE")
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id = ANY(%s)", ([m_pl1, m_pl2],)).fetchone()[0], 2)
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id=%s", (m_cb_op,)).fetchone()[0], 0)
                self.assertEqual(
                    self.db.execute("SELECT home_score, away_score, home_score_90, away_score_90 FROM core.matches WHERE id=%s", (m_cb_pa,)).fetchone(),
                    (1, 1, 0, 0),
                )
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id=%s", (m_3c_g,)).fetchone()[0], 1)

                # P1-3 live reconcile_matches checks (3C-FRIENDLY + 3C-NONAET90)
                self.db.execute("SET ROLE vega_collect")
                with self.db.transaction():
                    reconcile_matches(
                        self.db,
                        [
                            {
                                "match_id": "om_fri_live", "season_id": 2025, "season_raw": "2025", "competition": "FRI",
                                "match_date": date(2025, 10, 10), "match_status": "Played",
                                "home_team": "Croatia", "away_team": "Brazil", "home_team_id": "ot_r2_cro", "away_team_id": "ot_r2_bra",
                                "home_score": 1, "away_score": 1, "home_score_ht": 0, "away_score_ht": 1, "attendance": None,
                            },
                            {
                                "match_id": "om_nonaet_live", "season_id": 2022, "season_raw": "2022", "competition": "WC",
                                "match_date": date(2022, 12, 10), "match_status": "Played",
                                "home_team": "Brazil", "away_team": "Croatia", "home_team_id": "ot_r2_bra", "away_team_id": "ot_r2_cro",
                                "home_score": 2, "away_score": 1, "home_score_ht": 1, "away_score_ht": 0, "attendance": None,
                            },
                        ],
                        {"FRI": c_fri, "WC": c_wc},
                        {"ot_r2_cro": t_cro, "ot_r2_bra": t_bra},
                        {2022, 2025},
                    )
                self.assertEqual(
                    self.db.execute("SELECT home_score, away_score, home_score_90, away_score_90 FROM core.matches WHERE id=%s", (m_fri,)).fetchone(),
                    (1, 1, None, None),
                )
                self.assertEqual(
                    self.db.execute("SELECT home_score, away_score FROM core.matches WHERE id=%s", (m_nonaet,)).fetchone(),
                    (2, 1),
                )
            finally:
                rec_mod._execute_match_merges = orig_exec
                self.db.execute("RESET ROLE")


if __name__ == "__main__":
    unittest.main()
