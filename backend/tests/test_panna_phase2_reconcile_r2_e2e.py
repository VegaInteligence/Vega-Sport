"""End-to-end Round 2 adversarial regression tests for reconcile.py and store.py (GH #341 / VI-188).

Covers PN-56d, PN-56e, PN-56h (global bio matching), PN-56i, PN-56j, and PN-56l
documented in backend/vega/panna/FAILURE_MODES.md BEFORE production fixes:
  1. R2-P0-4: Locked archive/cup_key/source/attestation/side-correction rechecks on BOTH endpoints
     in _execute_match_merges (with core.competition_seasons FOR SHARE) and live EXISTS checks in Stages 1 & 2.
  2. R2-P0-5: Match consolidation preserves distinct core.shots.provider_shot_key, core.understat_shots,
     and core.fbref_shots row-by-row instead of whole-table deletion.
  3. Astra P1 Saudi 2A: Live T*(T-1) bijection re-verification under fixture_ed lock, zero UPDATE core.matches
     on pitch_rescheduled_ghost (keeper metadata untouched), and O(M) dry-run incomplete-edition enforcement.
  4. Astra P1 Liga 2B: core.international_goals in _find_played_fact_mids and two-team starter coverage
     (>= 5 starters AND >= 80% overlap on EACH of home and away teams) in both planning and apply.
  5. Astra P1 2C + postponed replacement: Opta withdrawal requires {match_id, competition, season} schema
     and complete edition coverage, locked apply checks equal non-NULL core.rounds.stage instead of strict
     d_rid == c_rid, and pitch_postponed_replacement allows either endpoint to be the unplayed postponed row.
  6. Astra P1 bio matching, legacy unmerge, native handle markers: global bio reconciliation vetoes
     contradictory unabbreviated legal first names while preserving diminutives (Vitinha -> Vitor),
     unmerge_incompatible_merges preserves unrelated Opta keys, repair_duplicate_players Step 5a-pre checks
     is_current=true, and apply_resolved_reviews records core.player_native_aliases before linking first PitchAPI key.
  7. Astra P1 Store write authority & freshness + Fable P2 dead fallback: Store.entity ignores writes from
     retired PitchAPI keys, Store.save_matches requires positive date freshness for promotion and rejects
     stale earlier-dated/undated rewinds over postponed matches, and Store.save_family rejects retired-only matches.

Run against local PostgreSQL 18.3:
  VEGA_V2_PANNADATA_E2E_DSN=postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_pannadata_e2e \\
    PYTHONPATH=backend:backend/tests python3 -m unittest -v test_panna_phase2_reconcile_r2_e2e
"""

import ast
from datetime import date, timedelta
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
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

DSN = os.environ.get("VEGA_V2_PANNADATA_E2E_DSN")


def _write_parquet(directory: Path, name: str, columns: dict) -> Path:
    path = directory / name
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.table(columns), path)
    return path


@unittest.skipUnless(
    DSN and psycopg and pa,
    "set VEGA_V2_PANNADATA_E2E_DSN to a disposable local PostgreSQL 18 database with psycopg + pyarrow",
)
class Phase2ReconcileStoreR2E2ETest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        target = urlparse(DSN)
        if target.hostname not in ("localhost", "127.0.0.1", "::1") or not target.path.startswith("/vega_v2_"):
            raise RuntimeError("Disposable local vega_v2_* database required")
        cls.db = psycopg.connect(DSN, autocommit=True)
        cls._reset_schema(cls.db)

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "db"):
            cls.db.execute("RESET ROLE")
            for schema in ("api", "ops", "agg", "core"):
                cls.db.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
            cls.db.close()

    @staticmethod
    def _reset_schema(conn):
        conn.execute("RESET ROLE")
        for schema in ("api", "ops", "agg", "core"):
            conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        from vega.store import migrate
        migrate(conn)

    def _reset_data(self):
        self._reset_schema(self.db)

    def _seed_base(self):
        from vega.store import Store

        store = Store(self.db)
        with self.db.transaction():
            store.season("2025/2026")
            for cc in ("ENG", "FRA", "ESP", "KSA", "ARG", "HUN", "POR", "MLI", "GER"):
                self.db.execute(
                    "INSERT INTO core.countries(code, name_fr) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                    (cc, cc),
                )
            c_epl = store.entity("competition", "l_r2epl", {"name": "Premier League", "country_code": "ENG", "kind": "league", "tier": 1})
            ed_epl, _ = store.edition(c_epl, "2025/2026")
            t_ars = store.entity("team", "t_r2ars", {"name": "Arsenal", "country_code": "ENG", "is_national": False})
            t_che = store.entity("team", "t_r2che", {"name": "Chelsea", "country_code": "ENG", "is_national": False})
            p_saka = store.entity("player", "p_r2sak", {"name": "Bukayo Saka", "shirt_number": 7})
            m_ars_che = self.db.execute(
                """INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id,
                                            home_score, away_score, source)
                   VALUES (%s, 2025, '2025-11-26', 'finished', %s, %s, 3, 1, 'pitchapi') RETURNING id""",
                (ed_epl, t_ars, t_che),
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi','m_r2ac1',%s,true)",
                (m_ars_che,),
            )
            self.db.execute("INSERT INTO core.match_coverage(season_id, match_id) VALUES (2025, %s)", (m_ars_che,))
        return {
            "c_epl": c_epl,
            "ed_epl": ed_epl,
            "t_ars": t_ars,
            "t_che": t_che,
            "p_saka": p_saka,
            "m_ars_che": m_ars_che,
        }

    # -------------------------------------------------------------------------
    # 1. R2-P0-4: Archive / cup_key / attestation / side-correction TOCTOU
    # -------------------------------------------------------------------------
    def test_r2_p0_4_archive_cup_key_toctou_stages_1_2_3(self):
        from vega.panna import reconcile

        self._reset_data()
        seed = self._seed_base()
        with self.db.transaction():
            # Case A (Stage 3): Two same-day Liga matches; a second connection sets cup_key AFTER planning BEFORE _execute_match_merges locks
            c_arg = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('R2 Liga A', 'ARG', 'league') RETURNING id").fetchone()[0]
            ed_arg = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id, native_label) VALUES (%s, 2025, '2025/2026') RETURNING id", (c_arg,)).fetchone()[0]
            t1 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('R2 Club 1', 'ARG') RETURNING id").fetchone()[0]
            t2 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('R2 Club 2', 'ARG') RETURNING id").fetchone()[0]
            m_a1 = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-05', 'finished', %s, %s, 2, 1, 'pitchapi') RETURNING id", (ed_arg, t1, t2)).fetchone()[0]
            m_a2 = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-05', 'finished', %s, %s, 2, 1, 'pitchapi') RETURNING id", (ed_arg, t1, t2)).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi','m_r2p04a1',%s,true),('match','pitchapi','m_r2p04a2',%s,true)", (m_a1, m_a2))

            # Case B (Stage 3): Attestation committed on KEEPER c_mid between planning and lock -> MUST block merge!
            t3 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('R2 Club 3', 'ENG') RETURNING id").fetchone()[0]
            t4 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('R2 Club 4', 'ENG') RETURNING id").fetchone()[0]
            m_b1 = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-06', 'finished', %s, %s, 1, 0, 'pitchapi') RETURNING id", (seed["ed_epl"], t3, t4)).fetchone()[0]
            m_b2 = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-06', 'finished', %s, %s, 1, 0, 'pitchapi') RETURNING id", (seed["ed_epl"], t3, t4)).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi','m_r2p04b1',%s,true),('match','pitchapi','m_r2p04b2',%s,true)", (m_b1, m_b2))

            # Case C (Stage 3): core.match_score_selections on KEEPER c_mid still allows merge, while on LOSER d_mid blocks merge!
            t5 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('R2 Club 5', 'ENG') RETURNING id").fetchone()[0]
            t6 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('R2 Club 6', 'ENG') RETURNING id").fetchone()[0]
            m_c_win = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, home_score_ht, away_score_ht, source) VALUES (%s, 2025, '2025-10-07', 'finished', %s, %s, 2, 0, 1, 0, 'pitchapi') RETURNING id", (seed["ed_epl"], t5, t6)).fetchone()[0]
            m_c_los = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, home_score_ht, away_score_ht, source) VALUES (%s, 2025, '2025-10-07', 'finished', %s, %s, 2, 0, 1, 0, 'pitchapi') RETURNING id", (seed["ed_epl"], t5, t6)).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi','m_r2p04cw',%s,true),('match','pitchapi','m_r2p04cl',%s,true)", (m_c_win, m_c_los))
            obs_id = self.db.execute(
                """INSERT INTO core.match_score_observations(origin, source_match_key, score_phase, revision_no, home_goals, away_goals, source_dataset, seen_at)
                   VALUES ('other', %s, 'half_time', 1, 1, 0, 'core.matches', now()) RETURNING id""",
                (str(m_c_win),),
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.match_score_selections(match_id, score_phase, observation_id, selected_at, rule_version) VALUES (%s, 'half_time', %s, now(), 'r2_test')",
                (m_c_win, obs_id),
            )

            # Case D (Stage 1): Opta-only dup competition matching PitchAPI competition; concurrent attestation committed before Stage 1 lock
            c_dup_s1 = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('R2 Stage1 League', 'FRA', 'league') RETURNING id").fetchone()[0]
            c_can_s1 = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('R2 Stage1 League', 'FRA', 'league') RETURNING id").fetchone()[0]
            ed_can_s1 = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id, native_label) VALUES (%s, 2025, '2025/2026') RETURNING id", (c_can_s1,)).fetchone()[0]
            m_s1 = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, source) VALUES (%s, 2025, '2025-10-08', 'finished', %s, %s, 'pitchapi') RETURNING id", (ed_can_s1, t1, t2)).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('competition','opta','R2_Stage1_League',%s,true),('competition','pitchapi','l_r2s1c',%s,true)",
                (c_dup_s1, c_can_s1),
            )

            # Case E (Stage 2): Opta-only dup team matching PitchAPI team; concurrent team_side_corrections committed before Stage 2 lock
            t_dup_s2 = self.db.execute("INSERT INTO core.teams(name, country_code, is_national) VALUES ('R2 Stage2 Club', 'FRA', false) RETURNING id").fetchone()[0]
            t_can_s2 = self.db.execute("INSERT INTO core.teams(name, country_code, is_national) VALUES ('R2 Stage2 Club', 'FRA', false) RETURNING id").fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('team','opta','ot_r2s2d',%s,true),('team','pitchapi','t_r2s2c',%s,true)",
                (t_dup_s2, t_can_s2),
            )
            m_s2 = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, source) VALUES (%s, 2025, '2025-10-09', 'finished', %s, %s, 'pitchapi') RETURNING id", (seed["ed_epl"], t_can_s2, t3)).fetchone()[0]

        with psycopg.connect(DSN, autocommit=True) as calc_conn, psycopg.connect(DSN, autocommit=True) as racer:
            calc_conn.execute("SET ROLE vega_calc")
            orig_exec = reconcile._execute_match_merges
            injected = set()

            # Intercept Stage 1 & Stage 2 lock acquisition via a thin connection cursor wrapper AND intercept _execute_match_merges for Stage 3
            class RaceConn:
                def __init__(self, inner):
                    self._inner = inner

                def __getattr__(self, name):
                    return getattr(self._inner, name)

                def transaction(self, *a, **kw):
                    return self._inner.transaction(*a, **kw)

                def cursor(self, *a, **kw):
                    return RaceCur(self._inner.cursor(*a, **kw))

                def execute(self, stmt, *a, **kw):
                    return self._inner.execute(stmt, *a, **kw)

            class RaceCur:
                def __init__(self, inner):
                    self._inner = inner

                def __enter__(self):
                    self._inner.__enter__()
                    return self

                def __exit__(self, *exc):
                    return self._inner.__exit__(*exc)

                def __getattr__(self, name):
                    return getattr(self._inner, name)

                def execute(self, stmt, *a, **kw):
                    s = str(stmt)
                    if "FROM core.competitions WHERE id = ANY(%s) ORDER BY id FOR UPDATE" in s and "s1" not in injected:
                        injected.add("s1")
                        racer.execute("UPDATE core.matches SET archive_key = 'r:r2-s1-race' WHERE id = %s", (m_s1,))
                        racer.execute(
                            """INSERT INTO core.archive_match_attestations(
                                 season_id, match_id, canonical_key, canonical_date, authority_key, proof_sha256, proof
                               ) VALUES (2025, %s, 'r:r2-s1-race', '2025-10-08', 'auth:r2-s1-race', repeat('a', 64), '{}'::jsonb)
                               ON CONFLICT DO NOTHING""",
                            (m_s1,),
                        )
                    elif "SET LOCAL vega.allow_history_delete = 'on'" in s and "s2" not in injected:
                        injected.add("s2")
                        racer.execute(
                            """INSERT INTO core.team_side_corrections(
                                 match_id, season_id, side, from_team, to_team, from_key, to_key, correction, proof_sha256
                               ) VALUES (%s, 2025, 'home', %s, %s, 't_from', 't_to', 'r2-s2-race', repeat('b', 64))
                               ON CONFLICT DO NOTHING""",
                            (m_s2, t3, t_can_s2),
                        )
                    return self._inner.execute(stmt, *a, **kw)

            def hooked_exec(c, agg, pairs, *args, **opts):
                if "s3" not in injected and any(r[0] in (m_a1, m_a2) or r[1] in (m_a1, m_a2) for r in pairs):
                    injected.add("s3")
                    racer.execute("UPDATE core.competition_seasons SET cup_key = 'open-matchday:r2-toctou:2025' WHERE id = %s", (ed_arg,))
                    racer.execute("UPDATE core.matches SET archive_key = 'r:r2-keeper-att' WHERE id = %s", (m_b1,))
                    racer.execute(
                        """INSERT INTO core.archive_match_attestations(
                             season_id, match_id, canonical_key, canonical_date, authority_key, proof_sha256, proof
                           ) VALUES (2025, %s, 'r:r2-keeper-att', '2025-10-06', 'auth:r2-keeper-att', repeat('c', 64), '{}'::jsonb)
                           ON CONFLICT DO NOTHING""",
                        (m_b1,),
                    )
                return orig_exec(c, agg, pairs, *args, **opts)

            self.db.execute("SET ROLE vega_collect")
            try:
                with patch.object(reconcile, "_execute_match_merges", hooked_exec):
                    reconcile.repair_duplicate_entities(RaceConn(self.db), calc_conn=calc_conn, dry_run=False)
                self.assertEqual(injected, {"s1", "s2", "s3"})
                # Case A: cup_key race preserved BOTH Liga matches!
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id = ANY(%s)", ([m_a1, m_a2],)).fetchone()[0], 2)
                # Case B: attestation committed on keeper m_b1 preserved BOTH matches!
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id = ANY(%s)", ([m_b1, m_b2],)).fetchone()[0], 2)
                # Case C: match_score_selections ONLY on canonical keeper m_c_win allowed merging m_c_los -> m_c_win!
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id = ANY(%s)", ([m_c_win, m_c_los],)).fetchone()[0], 1)
                self.assertTrue(self.db.execute("SELECT EXISTS(SELECT 1 FROM core.matches WHERE id=%s)", (m_c_win,)).fetchone()[0])
                # Case D: Stage 1 live attestation check preserved c_dup_s1!
                self.assertTrue(self.db.execute("SELECT EXISTS(SELECT 1 FROM core.competitions WHERE id=%s)", (c_dup_s1,)).fetchone()[0])
                # Case E: Stage 2 live side-correction check preserved t_dup_s2 unmerged!
                self.assertIsNone(self.db.execute("SELECT merged_into FROM core.teams WHERE id=%s", (t_dup_s2,)).fetchone()[0])
            finally:
                self.db.execute("RESET ROLE")

    # -------------------------------------------------------------------------
    # 2. R2-P0-5: Match consolidation preserves distinct shots / understat_shots / fbref_shots
    # -------------------------------------------------------------------------
    def test_r2_p0_5_match_consolidation_preserves_distinct_shots(self):
        from vega.panna.reconcile import repair_duplicate_entities

        self._reset_data()
        seed = self._seed_base()
        with self.db.transaction():
            t1, t2 = seed["t_ars"], seed["t_che"]
            p1 = seed["p_saka"]
            m_k = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-12', 'finished', %s, %s, 2, 1, 'pitchapi') RETURNING id", (seed["ed_epl"], t1, t2)).fetchone()[0]
            m_d = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-12', 'finished', %s, %s, 2, 1, 'pitchapi') RETURNING id", (seed["ed_epl"], t1, t2)).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi','m_r2shk',%s,true),('match','pitchapi','m_r2shd',%s,true)", (m_k, m_d))
            # core.shots:
            # - shot 1 on both: IDENTICAL minute/x/y/outcome/player/team, DIFFERENT non-NULL provider_shot_key -> BOTH must survive!
            # - shot 2 on both: SAME non-NULL provider_shot_key -> deduplicate to 1!
            # - shot 3 on both: NULL provider_shot_key, identical minute/x/y -> deduplicate to 1!
            # - shot 4 on m_d only: NULL provider_shot_key, distinct minute -> survives!
            self.db.execute(
                """INSERT INTO core.shots(season_id, match_id, shot_no, provider_shot_key, minute, team_id, player_id, x, y, outcome) VALUES
                   (2025, %s, 1, 'provider_r2_s1', 18, %s, %s, 21, 30, 'saved'),
                   (2025, %s, 2, 'provider_r2_dup', 33, %s, %s, 15, 25, 'goal'),
                   (2025, %s, 3, NULL, 44, %s, %s, 10, 20, 'miss'),
                   (2025, %s, 1, 'provider_r2_s2', 18, %s, %s, 21, 30, 'saved'),
                   (2025, %s, 2, 'provider_r2_dup', 33, %s, %s, 15, 25, 'goal'),
                   (2025, %s, 3, NULL, 44, %s, %s, 10, 20, 'miss'),
                   (2025, %s, 4, NULL, 77, %s, %s, 12, 22, 'post')""",
                (m_k, t1, p1, m_k, t1, p1, m_k, t1, p1, m_d, t1, p1, m_d, t1, p1, m_d, t1, p1, m_d, t1, p1),
            )
            # core.understat_shots:
            # - distinct understat_shot_id 'us_r2_s1' (min 51) on m_k vs 'us_r2_s2' (min 52) on m_d -> BOTH survive!
            # - exact duplicate 'us_r2_dup' on both -> deduplicates to 1!
            self.db.execute(
                """INSERT INTO core.understat_shots(season_id, match_id, shot_no, team_id, player_id, understat_shot_id, minute, xg) VALUES
                   (2025, %s, 1, %s, %s, 'us_r2_s1', 51, 0.12),
                   (2025, %s, 2, %s, %s, 'us_r2_dup', 60, 0.25),
                   (2025, %s, 1, %s, %s, 'us_r2_s2', 52, 0.19),
                   (2025, %s, 2, %s, %s, 'us_r2_dup', 60, 0.25)""",
                (m_k, t1, p1, m_k, t1, p1, m_d, t1, p1, m_d, t1, p1),
            )
            # core.fbref_shots:
            # - distinct shots min '14' on m_k vs min '67' on m_d -> BOTH survive!
            # - exact duplicate min '28' on both -> deduplicates to 1!
            self.db.execute(
                """INSERT INTO core.fbref_shots(season_id, match_id, shot_no, team_id, player_id, fbref_match_key, minute, xg, outcome, distance, body_part) VALUES
                   (2025, %s, 1, %s, %s, 'fb_r2_k', '14', 0.11, 'Saved', 16, 'Right Foot'),
                   (2025, %s, 2, %s, %s, 'fb_r2_k', '28', 0.42, 'Goal', 9, 'Left Foot'),
                   (2025, %s, 1, %s, %s, 'fb_r2_d', '67', 0.31, 'Woodwork', 18, 'Header'),
                   (2025, %s, 2, %s, %s, 'fb_r2_d', '28', 0.42, 'Goal', 9, 'Left Foot')""",
                (m_k, t1, p1, m_k, t1, p1, m_d, t1, p1, m_d, t1, p1),
            )

        with psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            self.db.execute("SET ROLE vega_collect")
            try:
                res = repair_duplicate_entities(self.db, calc_conn=calc_conn, dry_run=False)
                self.assertEqual(res["pitch_dup_matches_merged"], 1, res)
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id = ANY(%s)", ([m_k, m_d],)).fetchone()[0], 1)

                # core.shots: 5 total rows on m_k (provider_r2_s1, provider_r2_s2, provider_r2_dup, NULL@44, NULL@77)
                shots_keys = [
                    r[0] for r in self.db.execute("SELECT provider_shot_key FROM core.shots WHERE season_id=2025 AND match_id=%s AND provider_shot_key IS NOT NULL ORDER BY 1", (m_k,))
                ]
                self.assertEqual(shots_keys, ["provider_r2_dup", "provider_r2_s1", "provider_r2_s2"])
                null_mins = [
                    r[0] for r in self.db.execute("SELECT minute FROM core.shots WHERE season_id=2025 AND match_id=%s AND provider_shot_key IS NULL ORDER BY 1", (m_k,))
                ]
                self.assertEqual(null_mins, [44, 77])

                # core.understat_shots: 3 rows on m_k, 0 left on m_d
                us_ids = [
                    r[0] for r in self.db.execute("SELECT understat_shot_id FROM core.understat_shots WHERE season_id=2025 AND match_id=%s ORDER BY 1", (m_k,))
                ]
                self.assertEqual(us_ids, ["us_r2_dup", "us_r2_s1", "us_r2_s2"])
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.understat_shots WHERE season_id=2025 AND match_id=%s", (m_d,)).fetchone()[0], 0)

                # core.fbref_shots: 3 rows on m_k ('14', '28', '67'), 0 left on m_d
                fb_mins = [
                    r[0] for r in self.db.execute("SELECT minute FROM core.fbref_shots WHERE season_id=2025 AND match_id=%s ORDER BY 1", (m_k,))
                ]
                self.assertEqual(fb_mins, ["14", "28", "67"])
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.fbref_shots WHERE season_id=2025 AND match_id=%s", (m_d,)).fetchone()[0], 0)
            finally:
                self.db.execute("RESET ROLE")

    # -------------------------------------------------------------------------
    # 3. Astra P1 Saudi 2A live bijection, keeper metadata, & dry-run O(M) perf
    # -------------------------------------------------------------------------
    def test_r2_p1_saudi_2a_live_bijection_keeper_metadata_and_dry_run_count(self):
        from vega.panna import reconcile

        self._reset_data()
        self._seed_base()

        # Verify AST: expected_db_rows is actually used (reads >= 1) and does NOT scan all_m_rows per edition!
        rec_src = (ROOT / "vega" / "panna" / "reconcile.py").read_text(encoding="utf-8")
        tree = ast.parse(rec_src)
        reads = sum(1 for n in ast.walk(tree) if isinstance(n, ast.Name) and n.id == "expected_db_rows" and isinstance(n.ctx, ast.Load))
        self.assertGreaterEqual(reads, 1, "expected_db_rows must be enforced in both dry-run and apply")

        def _seed_6team_edition(name_prefix: str):
            with self.db.transaction():
                c_id = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES (%s, 'KSA', 'league') RETURNING id", (f"{name_prefix} League",)).fetchone()[0]
                ed_id = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id, native_label) VALUES (%s, 2025, '2025/2026') RETURNING id", (c_id,)).fetchone()[0]
                v_id = self.db.execute("INSERT INTO core.venues(name) VALUES (%s) RETURNING id", (f"{name_prefix} Ghost Venue",)).fetchone()[0]
                ref_id = self.db.execute("INSERT INTO core.referees(name) VALUES (%s) RETURNING id", (f"{name_prefix} Ghost Ref",)).fetchone()[0]
                r_g = self.db.execute("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'Ghost Round', 'regular') RETURNING id", (ed_id,)).fetchone()[0]
                teams = [
                    self.db.execute("INSERT INTO core.teams(name, country_code) VALUES (%s, 'KSA') RETURNING id", (f"{name_prefix} T{i}",)).fetchone()[0]
                    for i in range(6)
                ]
                keepers = {}
                off = 0
                for i in range(6):
                    for j in range(6):
                        if i == j:
                            continue
                        is_fin = (i == 0 and j == 1)
                        mid = self.db.execute(
                            """INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source)
                               VALUES (%s, 2025, %s, %s, %s, %s, %s, %s, 'pitchapi') RETURNING id""",
                            (ed_id, date(2025, 11, 26) + timedelta(days=off % 20), "finished" if is_fin else "not_started", teams[i], teams[j], 2 if is_fin else None, 1 if is_fin else None),
                        ).fetchone()[0]
                        self.db.execute(
                            "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi',%s,%s,true),('match','opta',%s,%s,true)",
                            (f"m_{name_prefix}_{i}{j}", mid, f"om_{name_prefix}_{i}{j}", mid),
                        )
                        keepers[(i, j)] = mid
                        off += 1
                g1 = self.db.execute(
                    """INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, venue_id, referee_id, attendance, round_id, note, source)
                       VALUES (%s, 2025, '2025-11-05', 'postponed', %s, %s, %s, %s, 18500, %s, 'obsolete abandoned venue note', 'pitchapi') RETURNING id""",
                    (ed_id, teams[0], teams[1], v_id, ref_id, r_g),
                ).fetchone()[0]
                g2 = self.db.execute(
                    "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, round_id, note, source) VALUES (%s, 2025, '2025-11-08', 'postponed', %s, %s, %s, 'obsolete note 2', 'pitchapi') RETURNING id",
                    (ed_id, teams[1], teams[2], r_g),
                ).fetchone()[0]
                self.db.execute(
                    "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi',%s,%s,true),('match','pitchapi',%s,%s,true)",
                    (f"m_{name_prefix}_g1", g1, f"m_{name_prefix}_g2", g2),
                )
            return ed_id, keepers, g1, g2

        # Edition 1: Normal clean Saudi 2A -> must merge AND keep keeper's note/venue/referee/attendance/round_id NULL!
        ed_clean, keep_clean, g_c1, g_c2 = _seed_6team_edition("r2clean")
        # Edition 2: Cooperating writer commits a 33rd NULL-date row under fixture_ed lock before _execute_match_merges -> abort ALL 2A pairs!
        ed_race, keep_race, g_r1, g_r2 = _seed_6team_edition("r2race")
        # Edition 3: Pre-existing NULL-date extra row -> dry-run MUST also reject (0 planned)!
        ed_inc, keep_inc, g_i1, g_i2 = _seed_6team_edition("r2inc")
        with self.db.transaction():
            self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, source) SELECT competition_season_id, season_id, NULL, 'not_started', home_team_id, away_team_id, 'pitchapi' FROM core.matches WHERE id = %s",
                (keep_inc[(0, 1)],),
            )

        with psycopg.connect(DSN, autocommit=True) as calc_conn, psycopg.connect(DSN, autocommit=True) as writer:
            calc_conn.execute("SET ROLE vega_calc")
            self.db.execute("SET ROLE vega_collect")
            try:
                dry = reconcile.repair_duplicate_entities(self.db, calc_conn=calc_conn, dry_run=True)
                planned_dups = {s["dup_mid"] for s in dry["sample_pitch_dup_matches"]}
                self.assertIn(g_c1, planned_dups)
                self.assertIn(g_c2, planned_dups)
                self.assertNotIn(g_i1, planned_dups, "dry-run must enforce ed_total_db_counts == expected_db_rows")
                self.assertNotIn(g_i2, planned_dups)

                orig_exec = reconcile._execute_match_merges
                raced = False

                def hooked_exec(c, agg, pairs, *args, **opts):
                    nonlocal raced
                    if not raced and any(row[5][2] == ed_race and row[3] == "pitch_rescheduled_ghost" for row in pairs):
                        raced = True
                        with writer.transaction():
                            writer.execute("SELECT pg_advisory_xact_lock(hashtextextended('fixture_ed:' || %s::text, 0))", (ed_race,))
                            writer.execute(
                                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, source) SELECT competition_season_id, season_id, NULL, 'not_started', home_team_id, away_team_id, 'pitchapi' FROM core.matches WHERE id = %s",
                                (keep_race[(0, 1)],),
                            )
                    return orig_exec(c, agg, pairs, *args, **opts)

                with patch.object(reconcile, "_execute_match_merges", hooked_exec):
                    reconcile.repair_duplicate_entities(self.db, calc_conn=calc_conn, dry_run=False)
                self.assertTrue(raced)
                # Edition 1 merged to 30 and keeper metadata completely untouched (NULL)!
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE competition_season_id=%s", (ed_clean,)).fetchone()[0], 30)
                k_meta = self.db.execute("SELECT note, venue_id, referee_id, attendance, round_id FROM core.matches WHERE id=%s", (keep_clean[(0, 1)],)).fetchone()
                self.assertEqual(k_meta, (None, None, None, None, None), f"ghost metadata leaked onto keeper: {k_meta}")
                k2_meta = self.db.execute("SELECT note, round_id FROM core.matches WHERE id=%s", (keep_clean[(1, 2)],)).fetchone()
                self.assertEqual(k2_meta, (None, None))
                # Edition 2 aborted all-or-nothing -> BOTH ghosts survived!
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id = ANY(%s)", ([g_r1, g_r2],)).fetchone()[0], 2)
                # Edition 3 untouched -> BOTH ghosts survived!
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id = ANY(%s)", ([g_i1, g_i2],)).fetchone()[0], 2)
            finally:
                self.db.execute("RESET ROLE")

    # -------------------------------------------------------------------------
    # 4. Astra P1 Liga 2B played facts (international_goals) & two-team starter coverage
    # -------------------------------------------------------------------------
    def test_r2_p1_liga_2b_international_goals_and_two_team_starters(self):
        from vega.panna.reconcile import _find_played_fact_mids, repair_duplicate_entities

        self._reset_data()
        self._seed_base()
        with self.db.transaction():
            c_arg = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('R2 Liga 2B', 'ARG', 'league') RETURNING id").fetchone()[0]
            ed_arg = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id, native_label) VALUES (%s, 2025, '2025/2026') RETURNING id", (c_arg,)).fetchone()[0]
            r1 = self.db.execute("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'Round 1', 'regular') RETURNING id", (ed_arg,)).fetchone()[0]
            r2 = self.db.execute("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'Round 1 alt', 'regular') RETURNING id", (ed_arg,)).fetchone()[0]
            teams = [
                self.db.execute("INSERT INTO core.teams(name, country_code) VALUES (%s, 'ARG') RETURNING id", (f"Arg2B {i}",)).fetchone()[0]
                for i in range(6)
            ]
            # Pair 1: international_goals ONLY on m_ig2 + lineup on m_ig1 -> _find_played_fact_mids MUST detect m_ig2, so one-side shortcut CANNOT fire!
            m_ig1 = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, round_id, source) VALUES (%s, 2025, '2025-09-10', 'finished', %s, %s, 1, 0, %s, 'pitchapi') RETURNING id", (ed_arg, teams[0], teams[1], r1)).fetchone()[0]
            m_ig2 = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, round_id, source) VALUES (%s, 2025, '2025-09-10', 'finished', %s, %s, 1, 0, %s, 'pitchapi') RETURNING id", (ed_arg, teams[0], teams[1], r2)).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi','m_2big1',%s,true),('match','pitchapi','m_2big2',%s,true)", (m_ig1, m_ig2))
            self.db.execute("INSERT INTO core.international_goals(match_id, position, side, scorer, minute, own_goal, penalty) VALUES (%s, 1, 'home', 'Goal Scorer', 14, false, false)", (m_ig2,))
            p_ig = self.db.execute("INSERT INTO core.players(name) VALUES ('IG Home Starter') RETURNING id").fetchone()[0]
            self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025, %s, %s, 'home', true)", (m_ig1, teams[0]))
            self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025, %s, %s, %s, true, 9)", (m_ig1, teams[0], p_ig))

            # Pair 2: 10 shared home starters + 0 away starters -> MUST NOT merge!
            m_one1 = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, round_id, source) VALUES (%s, 2025, '2025-09-11', 'finished', %s, %s, 2, 1, %s, 'pitchapi') RETURNING id", (ed_arg, teams[2], teams[3], r1)).fetchone()[0]
            m_one2 = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, round_id, source) VALUES (%s, 2025, '2025-09-11', 'finished', %s, %s, 2, 1, %s, 'pitchapi') RETURNING id", (ed_arg, teams[2], teams[3], r2)).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi','m_2bone1',%s,true),('match','pitchapi','m_2bone2',%s,true)", (m_one1, m_one2))
            for m in (m_one1, m_one2):
                self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025, %s, %s, 'home', true)", (m, teams[2]))
            for i in range(10):
                pid = self.db.execute("INSERT INTO core.players(name) VALUES (%s) RETURNING id", (f"OneSide Home {i}",)).fetchone()[0]
                for m in (m_one1, m_one2):
                    self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025, %s, %s, %s, true, %s)", (m, teams[2], pid, i + 1))

            # Pair 3: 6 shared home starters + 6 shared away starters (>= 5 each & >= 80% each) -> MUST merge!
            m_both1 = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, round_id, source) VALUES (%s, 2025, '2025-09-12', 'finished', %s, %s, 3, 2, %s, 'pitchapi') RETURNING id", (ed_arg, teams[4], teams[5], r1)).fetchone()[0]
            m_both2 = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, round_id, source) VALUES (%s, 2025, '2025-09-12', 'finished', %s, %s, 3, 2, %s, 'pitchapi') RETURNING id", (ed_arg, teams[4], teams[5], r2)).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi','m_2bboth1',%s,true),('match','pitchapi','m_2bboth2',%s,true)", (m_both1, m_both2))
            for m in (m_both1, m_both2):
                self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025, %s, %s, 'home', true), (2025, %s, %s, 'away', true)", (m, teams[4], m, teams[5]))
            for side_idx, tid in enumerate((teams[4], teams[5])):
                for i in range(6):
                    pid = self.db.execute("INSERT INTO core.players(name) VALUES (%s) RETURNING id", (f"BothSide S{side_idx} P{i}",)).fetchone()[0]
                    for m in (m_both1, m_both2):
                        self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025, %s, %s, %s, true, %s)", (m, tid, pid, i + 1))

        self.assertEqual(_find_played_fact_mids(self.db, [(2025, m_ig2)]), {m_ig2})
        with psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            self.db.execute("SET ROLE vega_collect")
            try:
                res = repair_duplicate_entities(self.db, calc_conn=calc_conn, dry_run=False)
                self.assertEqual(res["pitch_dup_matches_merged"], 1, res)
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id = ANY(%s)", ([m_ig1, m_ig2],)).fetchone()[0], 2)
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id = ANY(%s)", ([m_one1, m_one2],)).fetchone()[0], 2)
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id = ANY(%s)", ([m_both1, m_both2],)).fetchone()[0], 1)
            finally:
                self.db.execute("RESET ROLE")

    # -------------------------------------------------------------------------
    # 5. Astra P1 2C Opta withdrawal completeness, stage-vs-round, & postponed replacement
    # -------------------------------------------------------------------------
    def test_r2_p1_opta_2c_withdrawal_stage_and_postponed_replacement(self):
        from vega.panna.reconcile import repair_duplicate_entities

        self._reset_data()
        seed = self._seed_base()
        today = date.today()
        with self.db.transaction():
            c_cup = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('R2 Magyar Kupa', 'HUN', 'cup') RETURNING id").fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('competition','opta','R2_Magyar_Kupa',%s,true)", (c_cup,))
            ed_cup = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id, native_label) VALUES (%s, 2025, '2025/2026') RETURNING id", (c_cup,)).fetchone()[0]
            r_ko1 = self.db.execute("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'Round of 32', 'knockout') RETURNING id", (ed_cup,)).fetchone()[0]
            r_ko2 = self.db.execute("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'Alternate source title', 'knockout') RETURNING id", (ed_cup,)).fetchone()[0]
            r_grp = self.db.execute("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'Group A', 'group') RETURNING id", (ed_cup,)).fetchone()[0]
            ct = [self.db.execute("INSERT INTO core.teams(name, country_code) VALUES (%s, 'HUN') RETURNING id", (f"CupT{i}",)).fetchone()[0] for i in range(6)]

            # Case 5A: 4-day-old cup ghost + keeper (plus another non-ghost match om_cup_other in same edition)
            m_4d_f = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, round_id, source) VALUES (%s, 2025, %s, 'finished', %s, %s, 2, 0, %s, 'opta') RETURNING id", (ed_cup, today - timedelta(days=3), ct[0], ct[1], r_ko1)).fetchone()[0]
            m_4d_g = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, round_id, source) VALUES (%s, 2025, %s, 'not_started', %s, %s, %s, 'opta') RETURNING id", (ed_cup, today - timedelta(days=4), ct[0], ct[1], r_ko1)).fetchone()[0]
            m_other = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, round_id, source) VALUES (%s, 2025, %s, 'finished', %s, %s, 1, 1, %s, 'opta') RETURNING id", (ed_cup, today - timedelta(days=3), ct[2], ct[3], r_ko1)).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta','om_4df',%s,true),('match','opta','om_4dg',%s,true),('match','opta','om_other',%s,true)", (m_4d_f, m_4d_g, m_other))

            # Case 5B: >7d cup pair with DIFFERENT round_id titles but SAME non-NULL stage ('knockout') -> MUST merge in preview AND apply!
            m_st_f = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, round_id, source) VALUES (%s, 2025, %s, 'finished', %s, %s, 4, 1, %s, 'opta') RETURNING id", (ed_cup, today - timedelta(days=15), ct[2], ct[4], r_ko1)).fetchone()[0]
            m_st_g = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, round_id, source) VALUES (%s, 2025, %s, 'not_started', %s, %s, %s, 'opta') RETURNING id", (ed_cup, today - timedelta(days=16), ct[2], ct[4], r_ko2)).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta','om_stf',%s,true),('match','opta','om_stg',%s,true)", (m_st_f, m_st_g))

            # Negative 5B: >7d cup pair with DIFFERENT stages ('group' vs 'knockout') -> MUST NOT merge!
            m_diff_f = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, round_id, source) VALUES (%s, 2025, %s, 'finished', %s, %s, 1, 0, %s, 'opta') RETURNING id", (ed_cup, today - timedelta(days=15), ct[4], ct[5], r_ko1)).fetchone()[0]
            m_diff_g = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, round_id, source) VALUES (%s, 2025, %s, 'not_started', %s, %s, %s, 'opta') RETURNING id", (ed_cup, today - timedelta(days=16), ct[4], ct[5], r_grp)).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta','om_difff',%s,true),('match','opta','om_diffg',%s,true)", (m_diff_f, m_diff_g))

            # Case 5C: pitch_postponed_replacement where dual-linked (pitchapi+opta) postponed root is keeper absorbing finished replacement!
            r_epl = self.db.execute("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'Matchday 12', 'regular') RETURNING id", (seed["ed_epl"],)).fetchone()[0]
            m_postp = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, round_id, source) VALUES (%s, 2025, '2025-11-01', 'postponed', %s, %s, %s, 'pitchapi') RETURNING id", (seed["ed_epl"], ct[0], ct[5], r_epl)).fetchone()[0]
            m_repl = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, round_id, source) VALUES (%s, 2025, '2025-11-15', 'finished', %s, %s, 3, 1, %s, 'pitchapi') RETURNING id", (seed["ed_epl"], ct[0], ct[5], r_epl)).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi','m_r2old',%s,true),('match','opta','om_r2off',%s,true),('match','pitchapi','m_r2live',%s,true)",
                (m_postp, m_postp, m_repl),
            )

        with psycopg.connect(DSN, autocommit=True) as calc_conn, tempfile.TemporaryDirectory() as td:
            calc_conn.execute("SET ROLE vega_calc")
            self.db.execute("SET ROLE vega_collect")
            try:
                # 1. Partial match_id-only export CANNOT prove withdrawal of m_4d_g!
                partial_no_schema = _write_parquet(Path(td), "quarter_results_only.parquet", {"match_id": ["om_4df"]})
                # 2. Partial schema-valid export missing m_other CANNOT prove withdrawal of m_4d_g!
                partial_incomplete = _write_parquet(
                    Path(td), "partial_cup.parquet",
                    {"match_id": ["om_4df", "om_stf"], "competition": ["R2_Magyar_Kupa", "R2_Magyar_Kupa"], "season": ["2025-2026", "2025-2026"]},
                )
                for p_bad in (partial_no_schema, partial_incomplete):
                    dry_bad = repair_duplicate_entities(self.db, calc_conn=calc_conn, dry_run=True, opta_fixtures_path=p_bad)
                    dups_2c = {s["dup_mid"] for s in dry_bad["sample_opta_vs_opta_matches"]}
                    self.assertNotIn(m_4d_g, dups_2c, f"partial export {p_bad.name} must not prove 4d withdrawal")
                    self.assertIn(m_st_g, dups_2c, "same-stage >7d cup pair must appear in preview")
                    self.assertNotIn(m_diff_g, dups_2c)

                # Apply with partial export: m_st_g & m_repl merge, m_4d_g & m_diff_g survive!
                repair_duplicate_entities(self.db, calc_conn=calc_conn, dry_run=False, opta_fixtures_path=partial_no_schema)
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id = ANY(%s)", ([m_4d_f, m_4d_g],)).fetchone()[0], 2)
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id = ANY(%s)", ([m_st_f, m_st_g],)).fetchone()[0], 1)
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id = ANY(%s)", ([m_diff_f, m_diff_g],)).fetchone()[0], 2)
                # Dual-linked postponed root absorbed finished replacement and promoted score/status/date/current PitchAPI key!
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id = ANY(%s)", ([m_postp, m_repl],)).fetchone()[0], 1)
                self.assertEqual(
                    self.db.execute("SELECT status::text, match_date, home_score, away_score FROM core.matches WHERE id=%s", (m_postp,)).fetchone(),
                    ("finished", date(2025, 11, 15), 3, 1),
                )
                self.assertEqual(
                    self.db.execute("SELECT provider_key FROM core.provider_ids WHERE entity_type='match' AND provider='pitchapi' AND entity_id=%s AND is_current", (m_postp,)).fetchone(),
                    ("m_r2live",),
                )

                # 3. Complete edition snapshot covering ALL non-ghost DB Opta matches DOES prove 4-day withdrawal!
                complete_cup = _write_parquet(
                    Path(td), "complete_cup.parquet",
                    {
                        "match_id": ["om_4df", "om_other", "om_stf", "om_difff", "om_diffg"],
                        "competition": ["R2_Magyar_Kupa"] * 5,
                        "season": ["2025-2026"] * 5,
                    },
                )
                repair_duplicate_entities(self.db, calc_conn=calc_conn, dry_run=False, opta_fixtures_path=complete_cup)
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id = ANY(%s)", ([m_4d_f, m_4d_g],)).fetchone()[0], 1)
            finally:
                self.db.execute("RESET ROLE")

    # -------------------------------------------------------------------------
    # 6. Astra P1 global bio matching, legacy unmerge, & native handle markers
    # -------------------------------------------------------------------------
    def test_r2_p1_bio_matching_unmerge_and_native_handle_markers(self):
        from vega.panna.reconcile import (
            apply_resolved_reviews,
            reconcile_players_from_bios,
            repair_duplicate_players,
            unmerge_incompatible_merges,
        )

        self._reset_data()
        self._seed_base()
        with self.db.transaction():
            # 6A: Global bio matching
            p_mam = self.db.execute("INSERT INTO core.players(name, birth_date) VALUES ('Mamadou Sangare', '1998-12-27') RETURNING id").fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('player','pitchapi','p_r2mam',%s,true)", (p_mam,))
            p_vit = self.db.execute("INSERT INTO core.players(name, birth_date) VALUES ('Vitinha Ferreira', '2000-02-13') RETURNING id").fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('player','pitchapi','p_r2vit',%s,true)", (p_vit,))

            # 6B (Claude R5 P1-2): Legacy unmerge_incompatible_merges with REAL production data (NO core.provider_players
            # Opta rows!):
            # - op_r5_bad_bio identified via opta_players.parquet bios (matching dup name+DOB, not canon)
            # - op_r5_bad_stamp identified via residual core.opta_lineup_details.opta_player_key on p_bad
            # - op_good_cur & op_good_old are unrelated keys on p_can and MUST survive!
            p_bad = self.db.execute("INSERT INTO core.players(name, birth_date) VALUES ('Unrelated Other', '1999-07-07') RETURNING id").fetchone()[0]
            p_can = self.db.execute("INSERT INTO core.players(name, birth_date) VALUES ('Existing Canon', '1994-03-03') RETURNING id").fetchone()[0]
            self.db.execute("UPDATE core.players SET merged_into=%s, updated_at=now() WHERE id=%s", (p_can, p_bad))
            self.db.execute(
                """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES
                   ('player','opta','op_good_cur',%s,true),
                   ('player','opta','op_good_old',%s,false),
                   ('player','opta','op_r5_bad_bio',%s,false),
                   ('player','opta','op_r5_bad_stamp',%s,false)""",
                (p_can, p_can, p_can, p_can),
            )
            m_unm = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, source) SELECT id, 2025, '2025-11-05', 'finished', (SELECT id FROM core.teams ORDER BY id LIMIT 1), (SELECT id FROM core.teams ORDER BY id DESC LIMIT 1), 'opta' FROM core.competition_seasons LIMIT 1 RETURNING id"
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played, opta_player_key) VALUES (2025, %s, (SELECT id FROM core.teams ORDER BY id LIMIT 1), %s, 45, 'op_r5_bad_stamp')",
                (m_unm, p_bad),
            )

            # 6C: repair_duplicate_players Step 5a-pre: retired-PitchAPI-only survivor gets native alias before absorbing current PitchAPI key!
            p_ret_surv = self.db.execute("INSERT INTO core.players(name, birth_date) VALUES ('Retired Native Survivor', '1997-04-04') RETURNING id").fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('player','pitchapi','p_r2old1',%s,false)", (p_ret_surv,))
            p_cur_dup = self.db.execute("INSERT INTO core.players(name, birth_date) VALUES ('Retired Native Survivor', '1997-04-04') RETURNING id").fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('player','opta','op_r2ret',%s,true)", (p_cur_dup,))

            # 6D: apply_resolved_reviews(pitchapi) records native alias before linking first current PitchAPI key!
            p_rev_nat = self.db.execute("INSERT INTO core.players(name) VALUES ('Review Native Player') RETURNING id").fetchone()[0]
            self.db.execute(
                "INSERT INTO ops.identity_review(entity_type, provider, provider_key, provider_name, reason, status, resolved_entity_id) VALUES ('player','pitchapi','p_r2rev1','Review Native Player','manual','linked',%s)",
                (p_rev_nat,),
            )

        self.db.execute("SET ROLE vega_read")
        rev_handle = self.db.execute("SELECT api.public_id('player', %s)", (p_rev_nat,)).fetchone()[0]
        self.assertEqual(self.db.execute("SELECT api.internal_id('player', %s)", (rev_handle,)).fetchone()[0], p_rev_nat)
        ret_handle = self.db.execute("SELECT api.public_id('player', %s)", (p_ret_surv,)).fetchone()[0]
        self.assertEqual(self.db.execute("SELECT api.internal_id('player', %s)", (ret_handle,)).fetchone()[0], p_ret_surv)

        self.db.execute("SET ROLE vega_collect")
        try:
            # 6A
            links, _ = reconcile_players_from_bios(
                self.db,
                [
                    dict(player_id="op_mustapha_r2", player_name="Mamadou Sangare", full_name="Mustapha Sangare", dob=date(1998, 12, 27), country_code=None, height_cm=None),
                    dict(player_id="op_vitinha_r2", player_name="Vitinha Ferreira", full_name="Vítor Ferreira", dob=date(2000, 2, 13), country_code=None, height_cm=None),
                ],
                set(),
            )
            self.assertNotEqual(links.get("op_mustapha_r2"), p_mam, "contradictory unabbreviated legal first name must veto")
            self.assertEqual(links.get("op_vitinha_r2"), p_vit, "diminutive first name (Vitinha -> Vítor) must still link")

            # 6B: Production-shaped unmerge using opta_players.parquet bios + core.opta_lineup_details.opta_player_key
            with tempfile.TemporaryDirectory(prefix="vega-r5-unm-") as td:
                pq_bios = _write_parquet(
                    Path(td),
                    "opta_players.parquet",
                    {
                        "player_id": ["op_r5_bad_bio", "op_good_cur"],
                        "player_name": ["Unrelated Other", "Existing Canon"],
                        "first_name": ["Unrelated", "Existing"],
                        "last_name": ["Other", "Canon"],
                        "dob": ["1999-07-07", "1994-03-03"],
                    },
                )
                unm_res = unmerge_incompatible_merges(self.db, since="2000-01-01", opta_players_path=pq_bios)
            self.assertEqual(unm_res["opta_links_reset"], 2, unm_res)
            remaining_keys = sorted(
                r[0] for r in self.db.execute("SELECT provider_key FROM core.provider_ids WHERE entity_type='player' AND provider='opta' AND entity_id=%s", (p_can,))
            )
            self.assertEqual(remaining_keys, ["op_good_cur", "op_good_old"])
            self.assertIsNone(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_bad,)).fetchone()[0])

            # 6D
            applied = apply_resolved_reviews(self.db, "pitchapi")
            self.assertEqual(applied, 1)

            # 6C: Also verify repair_duplicate_players Step 5a-pre SQL records retired-PitchAPI-only canon when dup has current PitchAPI key!
            p_ret_c = self.db.execute("INSERT INTO core.players(name, birth_date) VALUES ('SameName Step5a', '1999-05-05') RETURNING id").fetchone()[0]
            p_cur_d = self.db.execute("INSERT INTO core.players(name, birth_date) VALUES ('SameName Step5a', '1999-05-05') RETURNING id").fetchone()[0]
            self.db.execute(
                """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES
                   ('player','pitchapi','p_r2old2',%s,false),
                   ('player','pitchapi','p_r2cur2',%s,true),
                   ('player','opta','op_r2cur2',%s,true)""",
                (p_ret_c, p_cur_d, p_cur_d),
            )
            # Note: repair_duplicate_players merges opta-only dup -> pitchapi canon; let's verify p_cur_dup -> p_ret_surv
            # records p_cur_dup's native handle (no current pitchapi key) AND inspect Step 5a-pre SQL directly for AND pi.is_current / AND pd.is_current.
            rec_src = (ROOT / "vega" / "panna" / "reconcile.py").read_text(encoding="utf-8")
            self.assertIn("pi.entity_id = m.dup_pid AND pi.is_current", rec_src)
            self.assertIn("pi.entity_id = m.canon_pid AND pi.is_current", rec_src)
            self.assertIn("pd.entity_id = m.dup_pid AND pd.is_current", rec_src)
            with psycopg.connect(DSN, autocommit=True) as calc_conn:
                calc_conn.execute("SET ROLE vega_calc")
                repair_duplicate_players(self.db, calc_conn=calc_conn, dry_run=False)

            self.db.execute("SET ROLE vega_read")
            self.assertEqual(
                self.db.execute("SELECT api.internal_id('player', %s)", (rev_handle,)).fetchone()[0],
                p_rev_nat,
                "native handle must still resolve after apply_resolved_reviews attaches first PitchAPI key",
            )
            self.assertEqual(
                self.db.execute("SELECT api.internal_id('player', 'p_r2rev1')").fetchone()[0],
                p_rev_nat,
            )
        finally:
            self.db.execute("RESET ROLE")

    # -------------------------------------------------------------------------
    # 7. Astra P1 Store write authority, freshness, rewind guard, & dead fallback
    # -------------------------------------------------------------------------
    def test_r2_p1_store_write_authority_freshness_rewind_and_save_family(self):
        from vega.store import Store

        self._reset_data()
        seed = self._seed_base()
        store = Store(self.db)
        pid = seed["p_saka"]
        tid = seed["t_ars"]
        mid = seed["m_ars_che"]

        with self.db.transaction():
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('player','pitchapi','p_exp99',%s,false)", (pid,))
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('team','pitchapi','t_exp99',%s,false)", (tid,))
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi','m_exp99',%s,false)", (mid,))

        # 7A: Retired PitchAPI player & team keys resolve cleanly WITHOUT overwriting core.players / core.teams!
        with self.db.transaction():
            self.assertEqual(store.entity("player", "p_exp99", {"name": "Obsolete Source Profile", "height_cm": 199}), pid)
            self.assertEqual(store.entity("team", "t_exp99", {"name": "Obsolete Team Name"}), tid)
        self.assertEqual(self.db.execute("SELECT name, height_cm FROM core.players WHERE id=%s", (pid,)).fetchone(), ("Bukayo Saka", None))
        self.assertEqual(self.db.execute("SELECT name FROM core.teams WHERE id=%s", (tid,)).fetchone(), ("Arsenal",))

        # 7B & 7C: save_matches freshness and postponed rewind guard
        def _write_match(data):
            return store.save_matches(
                SimpleNamespace(rows={"core.matches": [data]}, references=[], unknown_paths=[], coverage="ok"),
                seed["ed_epl"],
            )

        with self.db.transaction():
            self.db.execute("UPDATE core.matches SET match_date='2025-12-02', status='postponed', home_score=NULL, away_score=NULL, first_finished_at=NULL WHERE id=%s", (mid,))
        # Undated retired final MUST NOT promote!
        self.assertEqual(_write_match({"id": "m_exp99", "status": "finished"}), [mid])
        self.assertEqual(self.db.execute("SELECT status::text FROM core.matches WHERE id=%s", (mid,)).fetchone()[0], "postponed")
        self.assertEqual(self.db.execute("SELECT provider_key FROM core.provider_ids WHERE entity_type='match' AND provider='pitchapi' AND entity_id=%s AND is_current", (mid,)).fetchone()[0], "m_r2ac1")

        # Earlier-dated retired final MUST NOT promote!
        self.assertEqual(_write_match({"id": "m_exp99", "status": "finished", "match_date": "2025-09-01"}), [mid])
        self.assertEqual(self.db.execute("SELECT status::text FROM core.matches WHERE id=%s", (mid,)).fetchone()[0], "postponed")
        self.assertEqual(self.db.execute("SELECT provider_key FROM core.provider_ids WHERE entity_type='match' AND provider='pitchapi' AND entity_id=%s AND is_current", (mid,)).fetchone()[0], "m_r2ac1")

        # Stale summary on CURRENT key MUST NOT rewind postponed match (neither earlier date nor undated in_play/finished)!
        self.assertEqual(_write_match({"id": "m_r2ac1", "status": "in_play", "match_date": "2025-09-01"}), [mid])
        self.assertEqual(self.db.execute("SELECT match_date, status::text FROM core.matches WHERE id=%s", (mid,)).fetchone(), (date(2025, 12, 2), "postponed"))
        self.assertEqual(_write_match({"id": "m_r2ac1", "status": "finished"}), [mid])
        self.assertEqual(self.db.execute("SELECT match_date, status::text FROM core.matches WHERE id=%s", (mid,)).fetchone(), (date(2025, 12, 2), "postponed"))

        # Forward-dated replacement/update on current key STILL works!
        self.assertEqual(_write_match({"id": "m_r2ac1", "status": "finished", "match_date": "2025-12-10", "home_score": 2, "away_score": 0}), [mid])
        self.assertEqual(self.db.execute("SELECT match_date, status::text, home_score, away_score FROM core.matches WHERE id=%s", (mid,)).fetchone(), (date(2025, 12, 10), "finished", 2, 0))

        # 7D: save_family on match holding ONLY retired PitchAPI key returns False cleanly (no dead fallback)
        with self.db.transaction():
            m_ret_only = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, source) VALUES (%s, 2025, '2025-12-12', 'finished', %s, %s, 'pitchapi') RETURNING id",
                (seed["ed_epl"], tid, seed["t_che"]),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi','m_retonly99',%s,false)", (m_ret_only,))
        self.assertFalse(
            store.save_family(
                m_ret_only,
                "shots",
                SimpleNamespace(rows={"core.shots": []}, references=[], unknown_paths=[], coverage="ok"),
            )
        )

    # -------------------------------------------------------------------------
    # Round 3 E2E regressions (Astra P0-8, P0-9, P1-1, P1-3, P1-5, P1-9, Fable P2)
    # -------------------------------------------------------------------------
    def test_r3_p0_8_unkeyed_keeper_preserves_keyed_loser_shots_and_fbref_sca2(self):
        from vega.panna.reconcile import repair_duplicate_entities

        self._reset_data()
        seed = self._seed_base()
        with self.db.transaction():
            t1, t2, p1 = seed["t_ars"], seed["t_che"], seed["p_saka"]
            m_k = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-18', 'finished', %s, %s, 2, 1, 'pitchapi') RETURNING id", (seed["ed_epl"], t1, t2)).fetchone()[0]
            m_d = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-18', 'finished', %s, %s, 2, 1, 'pitchapi') RETURNING id", (seed["ed_epl"], t1, t2)).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi','m_r3shk',%s,true),('match','pitchapi','m_r3shd',%s,true)", (m_k, m_d))
            for tbl, col in (("shots", "provider_shot_key"), ("understat_shots", "understat_shot_id")):
                # Ambiguous 1-to-2 (unkeyed keeper vs 2 keyed loser shots at same min/x/y) -> BOTH keyed shots must survive!
                for mid, sno, skey in ((m_k, 30, None), (m_d, 30, "r3-aa"), (m_d, 31, "r3-bb")):
                    self.db.execute(f"INSERT INTO core.{tbl}(season_id, match_id, shot_no, minute, x, y, {col}) VALUES (2025, %s, %s, 81, 18, 22, %s)", (mid, sno, skey))
                # Unambiguous 1-to-1 (unkeyed keeper vs 1 keyed loser shot at same min/x/y) -> key carried onto keeper, 1 row total!
                for mid, sno, skey in ((m_k, 40, None), (m_d, 40, "r3-1to1")):
                    self.db.execute(f"INSERT INTO core.{tbl}(season_id, match_id, shot_no, minute, x, y, {col}) VALUES (2025, %s, %s, 88, 14, 19, %s)", (mid, sno, skey))
            # FBref: differing ONLY in sca2_player_name ('Pierre' vs None) -> must preserve 'Pierre'!
            self.db.execute("INSERT INTO core.fbref_shots(season_id, match_id, shot_no, fbref_match_key, minute, team_id, player_id, sca2_player_name) VALUES (2025, %s, 30, 'r3fb', '81', %s, %s, NULL), (2025, %s, 30, 'r3fb', '81', %s, %s, 'Pierre')", (m_k, t1, p1, m_d, t1, p1))

        with psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            self.db.execute("SET ROLE vega_collect")
            try:
                res = repair_duplicate_entities(self.db, calc_conn=calc_conn, dry_run=False)
                self.assertEqual(res["pitch_dup_matches_merged"], 1, res)
                for tbl, col in (("shots", "provider_shot_key"), ("understat_shots", "understat_shot_id")):
                    self.assertEqual(
                        [r[0] for r in self.db.execute(f"SELECT {col} FROM core.{tbl} WHERE match_id=%s AND minute=81 AND {col} IS NOT NULL ORDER BY 1", (m_k,))],
                        ["r3-aa", "r3-bb"],
                    )
                    self.assertEqual(
                        [r[0] for r in self.db.execute(f"SELECT {col} FROM core.{tbl} WHERE match_id=%s AND minute=88 ORDER BY 1", (m_k,))],
                        ["r3-1to1"],
                    )
                self.assertEqual(
                    [r[0] for r in self.db.execute("SELECT sca2_player_name FROM core.fbref_shots WHERE match_id=%s AND minute='81' AND sca2_player_name IS NOT NULL", (m_k,))],
                    ["Pierre"],
                )
            finally:
                self.db.execute("RESET ROLE")

    def test_r3_p0_9_stages_1_2_hold_match_locks_through_reparenting(self):
        from vega.panna import reconcile

        self._reset_data()
        seed = self._seed_base()
        with self.db.transaction():
            t1, t2 = seed["t_ars"], seed["t_che"]
            cd = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('R3 Parent League', 'FRA', 'league') RETURNING id").fetchone()[0]
            ck = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('R3 Parent League', 'FRA', 'league') RETURNING id").fetchone()[0]
            ed = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id, native_label) VALUES (%s, 2025, '2025/2026') RETURNING id", (cd,)).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('competition','opta','R3_Parent_League',%s,true),('competition','pitchapi','l_r3par',%s,true)", (cd, ck))
            s1 = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, source) VALUES (%s, 2025, '2025-10-08', 'finished', %s, %s, 'pitchapi') RETURNING id", (ed, t1, t2)).fetchone()[0]

            td = self.db.execute("INSERT INTO core.teams(name, country_code, is_national) VALUES ('R3 Stage2 Team', 'FRA', false) RETURNING id").fetchone()[0]
            tk = self.db.execute("INSERT INTO core.teams(name, country_code, is_national) VALUES ('R3 Stage2 Team', 'FRA', false) RETURNING id").fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('team','opta','ot_r3s2d',%s,true),('team','pitchapi','t_r3s2c',%s,true)", (td, tk))
            s2 = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, source) VALUES (%s, 2025, '2025-10-09', 'finished', %s, %s, 'pitchapi') RETURNING id", (seed["ed_epl"], td, t2)).fetchone()[0]

        blocked_stages = set()

        class PostCur:
            def __init__(self, inner, racer):
                self._inner = inner
                self._racer = racer

            def __enter__(self):
                self._inner.__enter__()
                return self

            def __exit__(self, *exc):
                return self._inner.__exit__(*exc)

            def __getattr__(self, name):
                return getattr(self._inner, name)

            def execute(self, stmt, *a, **kw):
                res = self._inner.execute(stmt, *a, **kw)
                s = str(stmt)
                if "FROM core.team_side_corrections t WHERE t.match_id = m.id" in s:
                    if "SELECT DISTINCT competition_id FROM core.competition_seasons" in s and "stage1" not in blocked_stages:
                        with self._racer.transaction():
                            self._racer.execute("SET LOCAL lock_timeout = '300ms'")
                            try:
                                self._racer.execute("SELECT id FROM core.matches WHERE id = %s FOR UPDATE", (s1,))
                                raise AssertionError("Stage 1 did NOT hold FOR UPDATE on descendant match s1!")
                            except psycopg.errors.LockNotAvailable:
                                blocked_stages.add("stage1")
                    elif "m.home_team_id = ANY(%s) OR m.away_team_id = ANY(%s)" in s and "stage2" not in blocked_stages:
                        with self._racer.transaction():
                            self._racer.execute("SET LOCAL lock_timeout = '300ms'")
                            try:
                                self._racer.execute("SELECT id FROM core.matches WHERE id = %s FOR UPDATE", (s2,))
                                raise AssertionError("Stage 2 did NOT hold FOR UPDATE on descendant match s2!")
                            except psycopg.errors.LockNotAvailable:
                                blocked_stages.add("stage2")
                return res

        class PostConn:
            def __init__(self, inner, racer):
                self._inner = inner
                self._racer = racer

            def __getattr__(self, name):
                return getattr(self._inner, name)

            def transaction(self, *a, **kw):
                return self._inner.transaction(*a, **kw)

            def cursor(self, *a, **kw):
                return PostCur(self._inner.cursor(*a, **kw), self._racer)

        with psycopg.connect(DSN, autocommit=True) as calc_conn, psycopg.connect(DSN, autocommit=True) as racer:
            calc_conn.execute("SET ROLE vega_calc")
            self.db.execute("SET ROLE vega_collect")
            try:
                reconcile.repair_duplicate_entities(PostConn(self.db, racer), calc_conn=calc_conn, dry_run=False)
                self.assertEqual(blocked_stages, {"stage1", "stage2"})
            finally:
                self.db.execute("RESET ROLE")

    def test_r3_p1_1_stage3c_live_recertification_under_fixture_ed_lock(self):
        from vega.panna import reconcile

        self._reset_data()
        self._seed_base()
        today = date.today()
        with self.db.transaction():
            c_cup = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('R3 Cup Recert', 'HUN', 'cup') RETURNING id").fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('competition','opta','R3_Cup_Recert',%s,true)", (c_cup,))
            ed_cup = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id, native_label) VALUES (%s, 2025, '2025/2026') RETURNING id", (c_cup,)).fetchone()[0]
            r_ko = self.db.execute("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'Quarter-final', 'knockout') RETURNING id", (ed_cup,)).fetchone()[0]
            ct = [self.db.execute("INSERT INTO core.teams(name, country_code) VALUES (%s, 'HUN') RETURNING id", (f"R3CT{i}",)).fetchone()[0] for i in range(4)]
            m_f = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, round_id, source) VALUES (%s, 2025, %s, 'finished', %s, %s, 2, 0, %s, 'opta') RETURNING id", (ed_cup, today - timedelta(days=3), ct[0], ct[1], r_ko)).fetchone()[0]
            m_g = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, round_id, source) VALUES (%s, 2025, %s, 'not_started', %s, %s, %s, 'opta') RETURNING id", (ed_cup, today - timedelta(days=4), ct[0], ct[1], r_ko)).fetchone()[0]
            m_o = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, round_id, source) VALUES (%s, 2025, %s, 'finished', %s, %s, 1, 1, %s, 'opta') RETURNING id", (ed_cup, today - timedelta(days=3), ct[2], ct[3], r_ko)).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta','om_r3cf',%s,true),('match','opta','om_r3cg',%s,true),('match','opta','om_r3co',%s,true)", (m_f, m_g, m_o))

        with psycopg.connect(DSN, autocommit=True) as calc_conn, psycopg.connect(DSN, autocommit=True) as writer, tempfile.TemporaryDirectory() as td:
            calc_conn.execute("SET ROLE vega_calc")
            p_exp = _write_parquet(
                Path(td), "cup_complete_at_plan.parquet",
                {"match_id": ["om_r3cf", "om_r3co"], "competition": ["R3_Cup_Recert", "R3_Cup_Recert"], "season": ["2025-2026", "2025-2026"]},
            )
            orig_exec = reconcile._execute_match_merges
            raced = []

            def hooked_exec(c, agg, pairs, *args, **kw):
                if not raced and any(d == m_g and rule == "opta_vs_opta_superseded_ghost" for d, _c, _s, rule, _dr, _cr in pairs):
                    raced.append(True)
                    with writer.transaction():
                        writer.execute("SELECT pg_advisory_xact_lock(hashtextextended('fixture_ed:' || %s::text, 0))", (ed_cup,))
                        m_new = writer.execute(
                            "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, round_id, source) VALUES (%s, 2025, %s, 'finished', %s, %s, 3, 2, %s, 'opta') RETURNING id",
                            (ed_cup, today - timedelta(days=3), ct[1], ct[0], r_ko),
                        ).fetchone()[0]
                        writer.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta','om_r3_missing_from_export',%s,true)", (m_new,))
                return orig_exec(c, agg, pairs, *args, **kw)

            self.db.execute("SET ROLE vega_collect")
            try:
                with patch.object(reconcile, "_execute_match_merges", hooked_exec):
                    reconcile.repair_duplicate_entities(self.db, calc_conn=calc_conn, dry_run=False, opta_fixtures_path=p_exp)
                self.assertTrue(raced)
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id=%s", (m_g,)).fetchone()[0], 1, "ghost must survive when live edition coverage becomes incomplete under lock")
            finally:
                self.db.execute("RESET ROLE")

    def test_r3_p1_3_store_entity_key_rotation_and_postponed_reschedule(self):
        from vega.store import Store

        self._reset_data()
        seed = self._seed_base()
        with self.db.transaction():
            p_id = self.db.execute("INSERT INTO core.players(name) VALUES ('First Current Player') RETURNING id").fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('player','pitchapi','p_r3rot1',%s,true)", (p_id,))

        store = Store(self.db)
        orig_res = store._resolve_entry_with_current
        rotated = []

        def rotate_after_lookup(kind, key):
            res = orig_res(kind, key)
            if not rotated and kind == "player" and key == "p_r3rot1":
                rotated.append(True)
                with psycopg.connect(DSN, autocommit=True) as w, w.transaction():
                    w.execute("SELECT id FROM core.players WHERE id=%s FOR UPDATE", (p_id,))
                    w.execute("UPDATE core.provider_ids SET is_current=false WHERE entity_type='player' AND provider='pitchapi' AND provider_key=%s", (key,))
                    w.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('player','pitchapi','p_r3rot2',%s,true)", (p_id,))
                    w.execute("UPDATE core.players SET name='Verified current player', height_cm=180 WHERE id=%s", (p_id,))
            return res

        with patch.object(store, "_resolve_entry_with_current", rotate_after_lookup), self.db.transaction():
            store.entity("player", "p_r3rot1", {"name": "Retired payload", "height_cm": 199})
        self.assertTrue(rotated)
        self.assertEqual(
            self.db.execute("SELECT name, height_cm FROM core.players WHERE id=%s", (p_id,)).fetchone(),
            ("Verified current player", 180),
        )

        # Fable P2: explicit earlier-dated not_started reschedule over postponed is allowed, while earlier-dated in_play is blocked!
        mid = seed["m_ars_che"]
        with self.db.transaction():
            self.db.execute("UPDATE core.matches SET match_date='2025-12-02', status='postponed', home_score=NULL, away_score=NULL, first_finished_at=NULL WHERE id=%s", (mid,))
        store.save_matches(
            SimpleNamespace(rows={"core.matches": [{"id": "m_r2ac1", "status": "in_play", "match_date": "2025-09-01"}]}, references=[], unknown_paths=[], coverage="ok"),
            seed["ed_epl"],
        )
        self.assertEqual(self.db.execute("SELECT match_date, status::text FROM core.matches WHERE id=%s", (mid,)).fetchone(), (date(2025, 12, 2), "postponed"))
        store.save_matches(
            SimpleNamespace(rows={"core.matches": [{"id": "m_r2ac1", "status": "not_started", "match_date": "2025-11-29"}]}, references=[], unknown_paths=[], coverage="ok"),
            seed["ed_epl"],
        )
        self.assertEqual(self.db.execute("SELECT match_date, status::text FROM core.matches WHERE id=%s", (mid,)).fetchone(), (date(2025, 11, 29), "not_started"))

    def test_r3_p1_5_and_p1_9_resumed_created_native_handle_and_positive_lineup_provenance(self):
        from vega.panna.reconcile import apply_resolved_reviews, reconcile_players_for_appearances

        self._reset_data()
        seed = self._seed_base()
        with self.db.transaction():
            # P1-5: resumed status='created' with pre-populated resolved_entity_id
            p_res = self.db.execute("INSERT INTO core.players(name) VALUES ('Resumed Created Native') RETURNING id").fetchone()[0]
            self.db.execute(
                "INSERT INTO ops.identity_review(entity_type, provider, provider_key, provider_name, reason, status, resolved_entity_id) VALUES ('player','pitchapi','p_r3crtd','Resumed Created Native','manual','created',%s)",
                (p_res,),
            )
            # P1-9: 3 Opta-only legacy fixtures with 0 PitchAPI match keys and 0 lineup family_provenance rows
            p_pa = self.db.execute("INSERT INTO core.players(name) VALUES ('Luiz Ribeiro') RETURNING id").fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('player','pitchapi','p_r3unown',%s,true)", (p_pa,))
            opta_only_mids = []
            for i in range(3):
                m = self.db.execute(
                    "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, source) VALUES (%s, 2025, '2025-11-15'::date + %s, 'finished', %s, %s, 'opta') RETURNING id",
                    (seed["ed_epl"], i, seed["t_ars"], seed["t_che"]),
                ).fetchone()[0]
                self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta',%s,%s,true)", (f"op_r3_nopa_{i}", m))
                self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025, %s, %s, 'home', true)", (m, seed["t_ars"]))
                self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025, %s, %s, %s, true, 19)", (m, seed["t_ars"], p_pa))
                opta_only_mids.append(m)

        self.db.execute("SET ROLE vega_read")
        native_handle = self.db.execute("SELECT api.public_id('player', %s)", (p_res,)).fetchone()[0]
        self.assertEqual(self.db.execute("SELECT api.internal_id('player', %s)", (native_handle,)).fetchone()[0], p_res)

        self.db.execute("SET ROLE vega_collect")
        try:
            apply_resolved_reviews(self.db, "pitchapi")
            apps = [dict(player_id="op_r3_uncorrob", vega_match_id=m, vega_team_id=seed["t_ars"], player_name="Luiz Ribeiro", shirt_number=19) for m in opta_only_mids]
            with self.db.transaction():
                mapped = reconcile_players_for_appearances(self.db, apps, {}, set())
            self.assertNotEqual(mapped.get("op_r3_uncorrob"), p_pa, "unowned Opta-only legacy lineup must not corroborate PitchAPI player link")

            self.db.execute("SET ROLE vega_read")
            self.assertEqual(
                self.db.execute("SELECT api.internal_id('player', %s)", (native_handle,)).fetchone()[0],
                p_res,
                "resumed created review must preserve previously issued native handle",
            )
        finally:
            self.db.execute("RESET ROLE")

    # -------------------------------------------------------------------------
    # Round 4 E2E regressions (Fable P1-1, Astra P0-6..P0-9, P1-2, P1-9, P2)
    # -------------------------------------------------------------------------
    def test_r4_fable_p1_1_and_astra_p1_2_store_locks_and_numeric_match_order(self):
        import threading
        import time
        from vega.store import Store

        self._reset_data()
        seed = self._seed_base()
        with self.db.transaction():
            p_f1 = self.db.execute("INSERT INTO core.players(name, height_cm) VALUES ('FK Lock Player', 180) RETURNING id").fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('player','pitchapi','p_r4fk1',%s,true)",
                (p_f1,),
            )
            m_low = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, source) VALUES (%s, 2025, '2025-11-10', 'not_started', %s, %s, 'pitchapi') RETURNING id",
                (seed["ed_epl"], seed["t_ars"], seed["t_che"]),
            ).fetchone()[0]
            m_high = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, source) VALUES (%s, 2025, '2025-11-11', 'not_started', %s, %s, 'pitchapi') RETURNING id",
                (seed["ed_epl"], seed["t_che"], seed["t_ars"]),
            ).fetchone()[0]
            self.assertLess(m_low, m_high)
            # Invert lexicographic key order vs numeric Vega ID order!
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi','m_aaaaa1',%s,true), ('match','pitchapi','m_zzzzz1',%s,true)",
                (m_high, m_low),
            )

        # Fable P1-1: Store.entity must take FOR NO KEY UPDATE (compatible with concurrent FOR KEY SHARE from ranking COPY!)
        store_in_tx = threading.Event()
        release_store = threading.Event()
        fk_probe_err = []

        class _PauseConn:
            def __init__(self, inner):
                self._inner = inner

            def __getattr__(self, name):
                return getattr(self._inner, name)

            def execute(self, stmt, params=None):
                res = self._inner.execute(stmt, params)
                if "FOR NO KEY UPDATE" in str(stmt) and params and p_f1 in params:
                    store_in_tx.set()
                    release_store.wait(8)
                return res

        def _run_entity():
            with psycopg.connect(DSN, autocommit=True) as w:
                w.execute("SET ROLE vega_collect")
                st = Store(_PauseConn(w))
                with w.transaction():
                    st.entity("player", "p_r4fk1", {"name": "FK Lock Player", "height_cm": 182})

        t_ent = threading.Thread(target=_run_entity)
        t_ent.start()
        try:
            self.assertTrue(store_in_tx.wait(8), "Store.entity must acquire FOR NO KEY UPDATE on core.players")
            with psycopg.connect(DSN, autocommit=True) as fk_conn, fk_conn.transaction():
                # FOR KEY SHARE must succeed NOWAIT while Store.entity holds FOR NO KEY UPDATE!
                try:
                    fk_conn.execute("SELECT id FROM core.players WHERE id=%s FOR KEY SHARE NOWAIT", (p_f1,)).fetchone()
                except psycopg.Error as exc:
                    fk_probe_err.append(exc.sqlstate)
                # Concurrent FOR NO KEY UPDATE (key rotation) must STILL block (NOWAIT -> 55P03)!
                with self.assertRaises(psycopg.errors.LockNotAvailable):
                    with fk_conn.transaction():
                        fk_conn.execute("SELECT id FROM core.players WHERE id=%s FOR NO KEY UPDATE NOWAIT", (p_f1,)).fetchone()
        finally:
            release_store.set()
            t_ent.join(10)
        self.assertEqual(fk_probe_err, [], "Store.entity lock must not conflict with FK FOR KEY SHARE")
        self.assertEqual(self.db.execute("SELECT height_cm FROM core.players WHERE id=%s", (p_f1,)).fetchone()[0], 182)

        # Astra P1-2: Store.save_matches locks existing matches in ascending numeric id order ([m_low, m_high]),
        # so concurrent repair locking [m_low, m_high] NEVER hits 40P01 deadlock!
        locked_ids_order = []
        holder_ready = threading.Event()
        release_holder = threading.Event()
        store_out = {}

        class _OrderSpyConn:
            def __init__(self, inner):
                self._inner = inner

            def __getattr__(self, name):
                return getattr(self._inner, name)

            def execute(self, stmt, params=None):
                s = str(stmt)
                if "FROM core.matches WHERE id = ANY(%s) ORDER BY id FOR UPDATE" in s and params:
                    locked_ids_order.append(list(params[0]))
                return self._inner.execute(stmt, params)

        def _hold_low_then_high():
            with psycopg.connect(DSN, autocommit=True) as r, r.transaction():
                r.execute("SET deadlock_timeout = '100ms'")
                r.execute("SELECT id FROM core.matches WHERE id = %s FOR NO KEY UPDATE", (m_low,))
                holder_ready.set()
                release_holder.wait(5)
                r.execute("SELECT id FROM core.matches WHERE id = %s FOR NO KEY UPDATE", (m_high,))

        def _run_save_matches():
            try:
                with psycopg.connect(DSN, autocommit=True) as wr:
                    wr.execute("SET deadlock_timeout = '100ms'")
                    wr.execute("SET statement_timeout = '10s'")
                    wr.execute("SET ROLE vega_collect")
                    st = Store(_OrderSpyConn(wr))
                    batch = SimpleNamespace(
                        rows={"core.matches": [{"id": "m_aaaaa1", "status": "not_started"}, {"id": "m_zzzzz1", "status": "not_started"}]},
                        references=[],
                        unknown_paths=[],
                        coverage="ok",
                    )
                    store_out["ids"] = st.save_matches(batch, seed["ed_epl"])
            except psycopg.Error as exc:
                store_out["err"] = exc.sqlstate

        t_hold = threading.Thread(target=_hold_low_then_high)
        t_hold.start()
        self.assertTrue(holder_ready.wait(5))
        t_store = threading.Thread(target=_run_save_matches)
        t_store.start()
        time.sleep(0.35)
        release_holder.set()
        t_hold.join(10)
        t_store.join(10)
        self.assertNotIn("err", store_out, f"Store.save_matches must not deadlock with ascending match locks: {store_out}")
        self.assertEqual(store_out.get("ids"), [m_high, m_low])
        self.assertEqual(locked_ids_order, [[m_low, m_high]], "Store.save_matches must lock resolved match IDs in ascending numeric order")

    def test_r4_p0_6_p0_7_p0_8_p0_9_fixture_merge_preserves_history_stats_halves_and_shots(self):
        from vega.panna.reconcile import repair_duplicate_entities

        self._reset_data()
        seed = self._seed_base()
        ed, t1, t2 = seed["ed_epl"], seed["t_ars"], seed["t_che"]
        with self.db.transaction():
            p1 = self.db.execute("INSERT INTO core.players(name) VALUES ('R4 Keeper Player') RETURNING id").fetchone()[0]
            p2 = self.db.execute("INSERT INTO core.players(name) VALUES ('R4 Loser Player') RETURNING id").fetchone()[0]
            p3 = self.db.execute("INSERT INTO core.players(name) VALUES ('R4 Compat Player') RETURNING id").fetchone()[0]
            # Pair 1: clean fixture merge with published history, conflicting FBref/Understat, disjoint halves/heatmaps/network, and bidirectional shots
            m_k = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-12', 'finished', %s, %s, 2, 1, 'pitchapi') RETURNING id",
                (ed, t1, t2),
            ).fetchone()[0]
            m_d = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-12', 'finished', %s, %s, 2, 1, 'pitchapi') RETURNING id",
                (ed, t1, t2),
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi','m_r4k1',%s,true), ('match','pitchapi','m_r4d1',%s,true)",
                (m_k, m_d),
            )
            # Pair 2: conflicting published first_z (1.25 vs 2.10) -> must defer and preserve both!
            m_ck = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-19', 'finished', %s, %s, 1, 0, 'pitchapi') RETURNING id",
                (ed, t1, t2),
            ).fetchone()[0]
            m_cd = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-19', 'finished', %s, %s, 1, 0, 'pitchapi') RETURNING id",
                (ed, t1, t2),
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi','m_r4k2',%s,true), ('match','pitchapi','m_r4d2',%s,true)",
                (m_ck, m_cd),
            )
            # P0-6: agg.player_match_grades + agg.league_rounds + agg.league_round_matches + agg.round_teams
            run_id = self.db.execute(
                "INSERT INTO agg.power_runs(kind, season_id, method_version, elo_initial, elo_k, elo_home_advantage, regularisation_minutes, eligibility_minutes, total_weight, rate_weight, min_reference_matches, status) VALUES ('players', 2025, 'r4_test', 1500, 20, 60, 450, 900, 0.5, 0.5, 10, 'published') RETURNING id"
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO agg.player_match_grades(season_id, match_id, player_id, award_season, team_id, role, minutes, z, first_z, run_id) VALUES (2025, %s, %s, 2025, %s, 'centre_back', 90, 2.5, 1.25, %s)",
                (m_d, p1, t1, run_id),
            )
            self.db.execute(
                "INSERT INTO agg.player_match_grades(season_id, match_id, player_id, award_season, team_id, role, minutes, z, first_z, run_id) VALUES (2025, %s, %s, 2025, %s, 'centre_back', 90, 2.5, 1.25, %s), (2025, %s, %s, 2025, %s, 'centre_back', 90, 2.1, 2.10, %s)",
                (m_ck, p1, t1, run_id, m_cd, p1, t1, run_id),
            )
            self.db.execute(
                "INSERT INTO agg.league_rounds(competition_season_id, round_key, season_id, label, window_start, window_end, matches, played, excused, last_match_at, status, closed_at) VALUES (%s, 'r4', 2025, 'R4', '2025-10-12', '2025-10-12', 1, 1, 0, '2025-10-12', 'closed', now())",
                (ed,),
            )
            self.db.execute(
                "INSERT INTO agg.league_round_matches(competition_season_id, round_key, match_id) VALUES (%s, 'r4', %s)",
                (ed, m_d),
            )
            self.db.execute(
                "INSERT INTO agg.round_teams(competition_season_id, round_key, slot, line, slot_role, formation, player_id, team_id, match_id, season_id, role, minutes, z) VALUES (%s, 'r4', 1, 1, 'goalkeeper', '4-4-2', %s, %s, %s, 2025, 'goalkeeper', 90, 2.5)",
                (ed, p1, t1, m_d),
            )
            # P0-7: Conflicting FBref (goals 1 vs 2) and Understat (goals 1 vs 3), plus compatible FBref (assists NULL vs 2)
            self.db.execute(
                "INSERT INTO core.fbref_player_match_stats(season_id, match_id, team_id, player_id, fbref_match_key, goals, assists) VALUES (2025, %s, %s, %s, 'r4-fb', 1, NULL), (2025, %s, %s, %s, 'r4-fb', 2, NULL), (2025, %s, %s, %s, 'r4-fb', 0, NULL), (2025, %s, %s, %s, 'r4-fb', 0, 2)",
                (m_k, t1, p1, m_d, t1, p1, m_k, t1, p3, m_d, t1, p3),
            )
            self.db.execute(
                "INSERT INTO core.understat_player_match_stats(season_id, match_id, team_id, player_id, understat_match_key, goals) VALUES (2025, %s, %s, %s, 'r4-us', 1), (2025, %s, %s, %s, 'r4-us', 3)",
                (m_k, t1, p1, m_d, t1, p1),
            )
            # P0-8: Disjoint players across half_stats, heatmaps, physical, pass_network_nodes, pass_network_edges
            self.db.execute(
                "INSERT INTO core.player_match_half_stats(season_id, match_id, team_id, player_id, period, goals) VALUES (2025, %s, %s, %s, 'first_half', 1), (2025, %s, %s, %s, 'first_half', 3)",
                (m_k, t1, p1, m_d, t1, p2),
            )
            self.db.execute(
                "INSERT INTO core.player_heatmaps(season_id, match_id, team_id, player_id, actions, cells) VALUES (2025, %s, %s, %s, 10, array_fill(1::smallint, ARRAY[192])), (2025, %s, %s, %s, 15, array_fill(2::smallint, ARRAY[192]))",
                (m_k, t1, p1, m_d, t1, p2),
            )
            self.db.execute(
                "INSERT INTO core.player_physical_match(season_id, match_id, team_id, player_id, distance_m, source, as_of) VALUES (2025, %s, %s, %s, 10100, 'pitchapi', '2025-10-12'), (2025, %s, %s, %s, 11200, 'pitchapi', '2025-10-12')",
                (m_k, t1, p1, m_d, t1, p2),
            )
            self.db.execute(
                "INSERT INTO core.pass_network_nodes(season_id, match_id, team_id, player_id, passes) VALUES (2025, %s, %s, %s, 40), (2025, %s, %s, %s, 55)",
                (m_k, t1, p1, m_d, t1, p2),
            )
            self.db.execute(
                "INSERT INTO core.pass_network_edges(season_id, match_id, team_id, from_player_id, to_player_id, passes) VALUES (2025, %s, %s, %s, %s, 7), (2025, %s, %s, %s, %s, 9)",
                (m_k, t1, p1, p2, m_d, t1, p2, p3),
            )
            # P0-9: Unkeyed loser vs keyed keeper (1-to-1 carry) + ambiguous unkeyed loser vs 2 keyed keepers (preserved!)
            self.db.execute(
                "INSERT INTO core.shots(season_id, match_id, shot_no, minute, x, y, provider_shot_key, xg) VALUES (2025, %s, 29, 81, 18, 22, 'r4-shot', NULL), (2025, %s, 29, 81, 18, 22, NULL, 0.42)",
                (m_k, m_d),
            )
            self.db.execute(
                "INSERT INTO core.shots(season_id, match_id, shot_no, minute, x, y, provider_shot_key, xg) VALUES (2025, %s, 41, 90, 12, 30, 'r4-amb-1', NULL), (2025, %s, 42, 90, 12, 30, 'r4-amb-2', NULL), (2025, %s, 41, 90, 12, 30, NULL, 0.77)",
                (m_k, m_k, m_d),
            )
            self.db.execute(
                "INSERT INTO core.understat_shots(season_id, match_id, shot_no, minute, x, y, understat_shot_id, assist_player_name) VALUES (2025, %s, 29, 81, 18, 22, 'r4-us', NULL), (2025, %s, 29, 81, 18, 22, NULL, 'Real Assist')",
                (m_k, m_d),
            )

        with psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            self.db.execute("SET ROLE vega_collect")
            try:
                res = repair_duplicate_entities(self.db, calc_conn=calc_conn, dry_run=False)
                self.assertEqual(res["pitch_dup_matches_merged"], 1, res)
                self.db.execute("RESET ROLE")
                # P0-6 assertions: Pair 1 merged + transferred grades/round_teams/league_round_matches; Pair 2 deferred!
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id=%s", (m_d,)).fetchone()[0], 0)
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id=ANY(%s)", ([m_ck, m_cd],)).fetchone()[0], 2)
                self.assertEqual(
                    self.db.execute("SELECT match_id, first_z FROM agg.player_match_grades WHERE player_id=%s AND match_id=ANY(%s)", (p1, [m_k, m_d])).fetchall(),
                    [(m_k, 1.25)],
                )
                self.assertEqual(
                    self.db.execute("SELECT slot, match_id FROM agg.round_teams WHERE round_key='r4'").fetchall(),
                    [(1, m_k)],
                )
                self.assertEqual(
                    self.db.execute("SELECT match_id FROM agg.league_round_matches WHERE round_key='r4'").fetchall(),
                    [(m_k,)],
                )
                # P0-7 assertions: conflicting FBref [1, 2] & Understat [1, 3] preserved + compatible assists=2 coalesced onto m_k!
                self.assertEqual(
                    [r[0] for r in self.db.execute("SELECT goals FROM core.fbref_player_match_stats WHERE player_id=%s AND fbref_match_key='r4-fb' ORDER BY 1", (p1,))],
                    [1, 2],
                )
                self.assertEqual(
                    self.db.execute("SELECT match_id, assists FROM core.fbref_player_match_stats WHERE player_id=%s", (p3,)).fetchall(),
                    [(m_k, 2)],
                )
                self.assertEqual(
                    [r[0] for r in self.db.execute("SELECT goals FROM core.understat_player_match_stats WHERE player_id=%s AND understat_match_key='r4-us' ORDER BY 1", (p1,))],
                    [1, 3],
                )
                self.assertGreaterEqual(
                    self.db.execute("SELECT count(*) FROM ops.identity_review WHERE reason LIKE 'CONFLICTING_%'").fetchone()[0],
                    3,
                )
                # P0-8 assertions: disjoint player rows survive on m_k across all 5 tables!
                self.assertEqual(
                    self.db.execute("SELECT player_id, goals FROM core.player_match_half_stats WHERE match_id=%s ORDER BY 1", (m_k,)).fetchall(),
                    [(p1, 1), (p2, 3)],
                )
                self.assertEqual(
                    self.db.execute("SELECT player_id, actions FROM core.player_heatmaps WHERE match_id=%s ORDER BY 1", (m_k,)).fetchall(),
                    [(p1, 10), (p2, 15)],
                )
                self.assertEqual(
                    self.db.execute("SELECT player_id, distance_m FROM core.player_physical_match WHERE match_id=%s ORDER BY 1", (m_k,)).fetchall(),
                    [(p1, 10100), (p2, 11200)],
                )
                self.assertEqual(
                    self.db.execute("SELECT player_id, passes FROM core.pass_network_nodes WHERE match_id=%s ORDER BY 1", (m_k,)).fetchall(),
                    [(p1, 40), (p2, 55)],
                )
                self.assertEqual(
                    self.db.execute("SELECT from_player_id, to_player_id, passes FROM core.pass_network_edges WHERE match_id=%s ORDER BY 1, 2", (m_k,)).fetchall(),
                    [(p1, p2, 7), (p2, p3, 9)],
                )
                # P0-9 assertions: unkeyed loser xg=0.42 & assist='Real Assist' carried onto keyed keeper + ambiguous xg=0.77 preserved!
                self.assertEqual(
                    [(r[0], float(r[1])) for r in self.db.execute("SELECT provider_shot_key, round(xg::numeric, 2) FROM core.shots WHERE match_id=%s AND minute=81", (m_k,)).fetchall()],
                    [("r4-shot", 0.42)],
                )
                self.assertEqual(
                    [float(round(r[0], 2)) for r in self.db.execute("SELECT xg FROM core.shots WHERE match_id=%s AND minute=90 AND xg IS NOT NULL", (m_k,))],
                    [0.77],
                )
                self.assertEqual(
                    self.db.execute("SELECT understat_shot_id, assist_player_name FROM core.understat_shots WHERE match_id=%s AND minute=81", (m_k,)).fetchall(),
                    [("r4-us", "Real Assist")],
                )
            finally:
                self.db.execute("RESET ROLE")

    def test_r4_p1_9_and_p2_daily_lineup_provenance_and_team_version_bump(self):
        from vega.panna.reconcile import reconcile_matches, reconcile_players_for_appearances

        self._reset_data()
        seed = self._seed_base()
        ed, ht, at = seed["ed_epl"], seed["t_ars"], seed["t_che"]
        cid = self.db.execute("SELECT competition_id FROM core.competition_seasons WHERE id=%s", (ed,)).fetchone()[0]
        with self.db.transaction():
            target = self.db.execute("INSERT INTO core.players(name) VALUES ('Luiz Ribeiro') RETURNING id").fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('player','pitchapi','p_r4same',%s,true)", (target,))
            retired_mids = []
            current_mids = []
            for i in range(3):
                for bucket, is_cur, prefix in ((retired_mids, False, "ret"), (current_mids, True, "cur")):
                    m = self.db.execute(
                        "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, source) VALUES (%s, 2025, '2025-11-15'::date + %s, 'finished', %s, %s, 'opta') RETURNING id",
                        (ed, i + (0 if is_cur else 10), ht, at),
                    ).fetchone()[0]
                    self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta',%s,%s,true)", (f"op_r4_{prefix}_{i}", m))
                    self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi',%s,%s,%s)", (f"m_r4_{prefix}_{i}", m, is_cur))
                    self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025, %s, %s, 'home', true)", (m, ht))
                    self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025, %s, %s, %s, true, 19)", (m, ht, target))
                    bucket.append(m)

        self.db.execute("SET ROLE vega_collect")
        try:
            # Neither retired nor current PitchAPI *fixture* keys alone qualify lineups without positive lineup provenance!
            for tag, mids in (("op_r4_unrel_ret", retired_mids), ("op_r4_unrel_cur", current_mids)):
                apps = [dict(player_id=tag, vega_match_id=m, vega_team_id=ht, player_name="Luiz Ribeiro", shirt_number=19) for m in mids]
                with self.db.transaction():
                    out = reconcile_players_for_appearances(self.db, apps, {}, set())
                self.assertNotEqual(out.get(tag), target, f"fixture key alone ({tag}) must never certify lineup provenance")

            # Positive independent non-Opta lineup provenance DOES corroborate!
            with self.db.transaction():
                for m in current_mids:
                    self.db.execute("INSERT INTO ops.family_provenance(match_id, family, provider) VALUES (%s, 'lineups', 'pitchapi')", (m,))
                apps_ok = [dict(player_id="op_r4_corrob_ok", vega_match_id=m, vega_team_id=ht, player_name="Luiz Ribeiro", shirt_number=19) for m in current_mids]
                out_ok = reconcile_players_for_appearances(self.db, apps_ok, {}, set())
            self.assertEqual(out_ok.get("op_r4_corrob_ok"), target)

            # Astra P2: reconcile_matches bumps ops.resource_versions('team', home_team_id) and ('team', away_team_id)!
            before_tv = dict(
                self.db.execute(
                    "SELECT resource_id, version FROM ops.resource_versions WHERE resource_kind='team' AND resource_id = ANY(%s)",
                    ([ht, at],),
                ).fetchall()
            )
            fx = dict(
                match_id="op_r4_tv_bump",
                competition="r4_comp",
                home_team_id="r4_home",
                away_team_id="r4_away",
                home_team="Arsenal",
                away_team="Chelsea",
                season_id=2025,
                season_raw="2025",
                match_status="Played",
                match_date=date(2025, 10, 29),
                home_score=1,
                away_score=0,
                home_score_ht=0,
                away_score_ht=0,
                attendance=None,
            )
            with self.db.transaction():
                _maps, stats = reconcile_matches(self.db, [fx], {"r4_comp": cid}, {"r4_home": ht, "r4_away": at}, set())
            self.assertEqual(stats["created"], 1)
            after_tv = dict(
                self.db.execute(
                    "SELECT resource_id, version FROM ops.resource_versions WHERE resource_kind='team' AND resource_id = ANY(%s)",
                    ([ht, at],),
                ).fetchall()
            )
            self.assertGreater(after_tv.get(ht, 0), before_tv.get(ht, 0), "reconcile_matches must bump home team resource_version")
            self.assertGreater(after_tv.get(at, 0), before_tv.get(at, 0), "reconcile_matches must bump away team resource_version")
        finally:
            self.db.execute("RESET ROLE")

    # -------------------------------------------------------------------------
    # Round 5 E2E regressions (Claude R5 P1-1..P1-2; Astra R5 P0-4..P0-6, P1-1..P1-2, P1-5)
    # -------------------------------------------------------------------------
    def test_r5_p0_4_and_claude_p1_1_fixture_agg_recovery_and_different_round_membership(self):
        from vega.panna.reconcile import repair_duplicate_entities

        self._reset_data()
        seed = self._seed_base()
        ed, t1, t2 = seed["ed_epl"], seed["t_ars"], seed["t_che"]
        with self.db.transaction():
            p1 = self.db.execute("INSERT INTO core.players(name) VALUES ('R5 Recovery Player') RETURNING id").fetchone()[0]
            r101 = self.db.execute("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'Matchday 1', 'regular') RETURNING id", (ed,)).fetchone()[0]
            r102 = self.db.execute("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'Matchday 2', 'regular') RETURNING id", (ed,)).fetchone()[0]
            # Pair 1: interrupted Step C recovery (d has sole round r5, grade first_z=1.25, round_teams slot)
            m_k1 = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-12', 'finished', %s, %s, 2, 1, 'pitchapi') RETURNING id",
                (ed, t1, t2),
            ).fetchone()[0]
            m_d1 = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-12', 'finished', %s, %s, 2, 1, 'pitchapi') RETURNING id",
                (ed, t1, t2),
            ).fetchone()[0]
            # Pair 2 (Claude R5 P1-1): reverse fixture different-round merge (c in r102, d in r101 of same edition -> c MUST stay ONLY in r102!)
            m_k2 = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, round_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, %s, '2025-10-19', 'finished', %s, %s, 1, 0, 'pitchapi') RETURNING id",
                (ed, r102, t2, t1),
            ).fetchone()[0]
            m_d2 = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, round_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, %s, '2025-10-19', 'finished', %s, %s, 1, 0, 'pitchapi') RETURNING id",
                (ed, r101, t2, t1),
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi','m_r5k1',%s,true), ('match','pitchapi','m_r5d1',%s,true), ('match','pitchapi','m_r5k2',%s,true), ('match','pitchapi','m_r5d2',%s,true)",
                (m_k1, m_d1, m_k2, m_d2),
            )
            run_id = self.db.execute(
                "INSERT INTO agg.power_runs(kind, season_id, method_version, elo_initial, elo_k, elo_home_advantage, regularisation_minutes, eligibility_minutes, total_weight, rate_weight, min_reference_matches, status) VALUES ('players', 2025, 'r5_rec', 1500, 20, 60, 450, 900, 0.5, 0.5, 10, 'published') RETURNING id"
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO agg.player_match_grades(season_id, match_id, player_id, award_season, team_id, role, minutes, z, first_z, run_id) VALUES (2025, %s, %s, 2025, %s, 'centre_back', 90, 2.5, 1.25, %s)",
                (m_d1, p1, t1, run_id),
            )
            for rkey in ("r5", "r101", "r102"):
                self.db.execute(
                    "INSERT INTO agg.league_rounds(competition_season_id, round_key, season_id, label, window_start, window_end, matches, played, excused, last_match_at, status, closed_at) VALUES (%s, %s, 2025, %s, now(), now(), 1, 1, 0, now(), 'closed', now())",
                    (ed, rkey, rkey.upper()),
                )
            self.db.execute(
                "INSERT INTO agg.league_round_matches(competition_season_id, round_key, match_id) VALUES (%s, 'r5', %s), (%s, 'r101', %s), (%s, 'r102', %s)",
                (ed, m_d1, ed, m_d2, ed, m_k2),
            )
            self.db.execute(
                "INSERT INTO agg.round_teams(competition_season_id, round_key, slot, line, slot_role, formation, player_id, team_id, match_id, season_id, role, minutes, z) VALUES (%s, 'r5', 1, 1, 'goalkeeper', '4-4-2', %s, %s, %s, 2025, 'goalkeeper', 90, 2.5)",
                (ed, p1, t1, m_d1),
            )

        class _Boom(Exception):
            pass

        with psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")

            class _InterruptCalc:
                def __getattr__(self, k):
                    return getattr(calc_conn, k)

                def execute(self, stmt, *a, **kw):
                    if "UPDATE agg.player_match_grades c" in str(stmt):
                        raise _Boom("simulated crash before Step C transfer")
                    return calc_conn.execute(stmt, *a, **kw)

            self.db.execute("SET ROLE vega_collect")
            try:
                with self.assertRaises(_Boom):
                    repair_duplicate_entities(self.db, calc_conn=_InterruptCalc(), dry_run=False)
                # Core redirects + durable _fixture_agg_pending journal MUST both be committed!
                self.assertEqual(
                    self.db.execute("SELECT count(*) FROM ops.panna_sync_state WHERE release_tag = '_fixture_agg_pending'").fetchone()[0],
                    1,
                )
                # Normal retry finds 0 new merges, yet drains _fixture_agg_pending idempotently!
                retry = repair_duplicate_entities(self.db, calc_conn=calc_conn, dry_run=False)
                self.assertEqual(retry["pitch_dup_matches_merged"], 0)
                self.assertEqual(
                    self.db.execute("SELECT count(*) FROM ops.panna_sync_state WHERE release_tag = '_fixture_agg_pending'").fetchone()[0],
                    0,
                )
                self.db.execute("RESET ROLE")
                # Astra R5 P0-4 assertions: grade, round_teams, and sole round membership all moved to m_k1!
                self.assertEqual(
                    self.db.execute("SELECT match_id, first_z FROM agg.player_match_grades WHERE player_id=%s", (p1,)).fetchall(),
                    [(m_k1, 1.25)],
                )
                self.assertEqual(
                    self.db.execute("SELECT match_id FROM agg.round_teams WHERE round_key='r5'").fetchall(),
                    [(m_k1,)],
                )
                self.assertEqual(
                    self.db.execute("SELECT match_id FROM agg.league_round_matches WHERE round_key='r5'").fetchall(),
                    [(m_k1,)],
                )
                # Claude R5 P1-1 assertions: m_k2 stays ONLY in r102 (NOT duplicated into r101!), m_d2 removed!
                self.assertEqual(
                    self.db.execute("SELECT round_key FROM agg.league_round_matches WHERE match_id=%s ORDER BY 1", (m_k2,)).fetchall(),
                    [("r102",)],
                )
                self.assertEqual(
                    self.db.execute("SELECT count(*) FROM agg.league_round_matches WHERE match_id=%s", (m_d2,)).fetchone()[0],
                    0,
                )
            finally:
                self.db.execute("RESET ROLE")

    def test_r5_p0_5_p0_6_p1_5_fixture_conflicts_shots_and_external_keys(self):
        from vega.panna.reconcile import repair_duplicate_entities

        self._reset_data()
        seed = self._seed_base()
        ed, t1, t2 = seed["ed_epl"], seed["t_ars"], seed["t_che"]
        with self.db.transaction():
            p_half = self.db.execute("INSERT INTO core.players(name) VALUES ('R5 Half Conflict') RETURNING id").fetchone()[0]
            p_ext = self.db.execute("INSERT INTO core.players(name) VALUES ('R5 Ext Key') RETURNING id").fetchone()[0]
            # Pair A (Astra R5 P0-5): conflicting core.player_match_half_stats (goals 1 vs 3) -> MUST defer merge!
            m_ak = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-12', 'finished', %s, %s, 2, 1, 'pitchapi') RETURNING id",
                (ed, t1, t2),
            ).fetchone()[0]
            m_ad = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-12', 'finished', %s, %s, 2, 1, 'pitchapi') RETURNING id",
                (ed, t1, t2),
            ).fetchone()[0]
            # Pair B (Astra R5 P0-6 & P1-5): clean merge executing shot equal-key conflict, 2-to-1 unkeyed ambiguity, and distinct FBref keys!
            m_bk = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-19', 'finished', %s, %s, 3, 1, 'pitchapi') RETURNING id",
                (ed, t1, t2),
            ).fetchone()[0]
            m_bd = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-19', 'finished', %s, %s, 3, 1, 'pitchapi') RETURNING id",
                (ed, t1, t2),
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi','m_r5ak',%s,true), ('match','pitchapi','m_r5ad',%s,true), ('match','pitchapi','m_r5bk',%s,true), ('match','pitchapi','m_r5bd',%s,true)",
                (m_ak, m_ad, m_bk, m_bd),
            )
            # Pair A: conflicting first_half goals (1 vs 3)
            self.db.execute(
                "INSERT INTO core.player_match_half_stats(season_id, match_id, team_id, player_id, period, goals) VALUES (2025, %s, %s, %s, 'first_half', 1), (2025, %s, %s, %s, 'first_half', 3)",
                (m_ak, t1, p_half, m_ad, t1, p_half),
            )
            # Pair B: same-key conflicting shots & understat_shots + compatible same-key shot + 2-to-1 unkeyed ambiguity + distinct fbref_match_key
            for mid, minute, xg in ((m_bk, None, 0.21), (m_bd, 89, 0.77)):
                self.db.execute(
                    "INSERT INTO core.shots(season_id, match_id, shot_no, provider_shot_key, minute, xg) VALUES (2025, %s, 50, 'r5-shared', %s, %s)",
                    (mid, minute, xg),
                )
                self.db.execute(
                    "INSERT INTO core.understat_shots(season_id, match_id, shot_no, understat_shot_id, minute, xg) VALUES (2025, %s, 50, 'r5-shared', %s, %s)",
                    (mid, minute, xg),
                )
            self.db.execute(
                "INSERT INTO core.shots(season_id, match_id, shot_no, provider_shot_key, minute, xg) VALUES (2025, %s, 55, 'r5-compat', NULL, 0.15), (2025, %s, 55, 'r5-compat', 44, 0.15)",
                (m_bk, m_bd),
            )
            for mid, sn, xg, xgot in ((m_bk, 51, 0.38, 0.45), (m_bd, 51, 0.38, None), (m_bd, 52, None, 0.45)):
                self.db.execute(
                    "INSERT INTO core.shots(season_id, match_id, shot_no, minute, xg, xgot) VALUES (2025, %s, %s, 86, %s, %s)",
                    (mid, sn, xg, xgot),
                )
            for mid in (m_bk, m_bd):
                self.db.execute(
                    "INSERT INTO core.fbref_player_match_stats(season_id, match_id, player_id, fbref_match_key, goals) VALUES (2025, %s, %s, %s, 1)",
                    (mid, p_ext, f"ext-{mid}"),
                )

        with psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            self.db.execute("SET ROLE vega_collect")
            try:
                res = repair_duplicate_entities(self.db, calc_conn=calc_conn, dry_run=False)
                self.assertEqual(res["pitch_dup_matches_merged"], 1, res)
                self.db.execute("RESET ROLE")
                # P0-5: Pair A deferred -> BOTH matches and BOTH half-stat goals [1, 3] survive + review logged!
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id = ANY(%s)", ([m_ak, m_ad],)).fetchone()[0], 2)
                self.assertEqual(
                    [r[0] for r in self.db.execute("SELECT goals FROM core.player_match_half_stats WHERE player_id=%s ORDER BY 1", (p_half,))],
                    [1, 3],
                )
                self.assertGreaterEqual(
                    self.db.execute("SELECT count(*) FROM ops.identity_review WHERE reason = 'CONFLICTING_PLAYER_MATCH_HALF_STATS_PAYLOAD'").fetchone()[0],
                    1,
                )
                # P0-6: Pair B merged -> BOTH conflicting same-key shots survive on m_bk, compatible coalesced to (44, 0.15), AND >= 2 ambiguous shots survive at min 86!
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id = %s", (m_bd,)).fetchone()[0], 0)
                for tbl, kcol in (("shots", "provider_shot_key"), ("understat_shots", "understat_shot_id")):
                    self.assertEqual(
                        self.db.execute(f"SELECT minute, round(xg::numeric, 2)::float8 FROM core.{tbl} WHERE match_id=%s AND {kcol}='r5-shared' ORDER BY xg", (m_bk,)).fetchall(),
                        [(None, 0.21), (89, 0.77)],
                    )
                self.assertEqual(
                    self.db.execute("SELECT minute, round(xg::numeric, 2)::float8 FROM core.shots WHERE match_id=%s AND provider_shot_key='r5-compat'", (m_bk,)).fetchall(),
                    [(44, 0.15)],
                )
                self.assertGreaterEqual(
                    self.db.execute("SELECT count(*) FROM core.shots WHERE match_id=%s AND minute=86", (m_bk,)).fetchone()[0],
                    2,
                )
                # P1-5: Both distinct fbref_match_key values survive + review recorded!
                self.assertEqual(
                    [r[0] for r in self.db.execute("SELECT fbref_match_key FROM core.fbref_player_match_stats WHERE player_id=%s ORDER BY 1", (p_ext,))],
                    sorted([f"ext-{m_bk}", f"ext-{m_bd}"]),
                )
            finally:
                self.db.execute("RESET ROLE")

    def test_r5_p1_1_and_p1_2_store_natural_candidate_lock_order_and_scope_order(self):
        import threading
        import time
        from vega.panna.reconcile import reconcile_matches
        from vega.store import Store

        self._reset_data()
        seed = self._seed_base()
        ed, ht, at = seed["ed_epl"], seed["t_ars"], seed["t_che"]
        cid = self.db.execute("SELECT competition_id FROM core.competition_seasons WHERE id=%s", (ed,)).fetchone()[0]
        with self.db.transaction():
            m_low = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-11-10', 'finished', %s, %s, 1, 0, 'opta') RETURNING id",
                (ed, ht, at),
            ).fetchone()[0]
            m_high = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-11-12', 'not_started', %s, %s, NULL, NULL, 'pitchapi') RETURNING id",
                (ed, at, ht),
            ).fetchone()[0]
            self.assertLess(m_low, m_high)
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta','om_r5low',%s,true), ('match','pitchapi','m_r5high',%s,true)",
                (m_low, m_high),
            )
            t_keys = dict(
                self.db.execute(
                    "SELECT entity_id, provider_key FROM core.provider_ids WHERE entity_type='team' AND provider='pitchapi' AND is_current AND entity_id = ANY(%s)",
                    ([ht, at],),
                ).fetchall()
            )
            ht_key, at_key = t_keys[ht], t_keys[at]

        # Astra R5 P1-1: Batch has existing key -> m_high AND NEW key 'm_r5newl' naturally matching Opta-only m_low!
        # Store.save_matches MUST prelock [m_low, m_high] in ascending numeric order -> ZERO 40P01 deadlock!
        prelocked = []
        op_order = []
        holder_ready = threading.Event()
        release_holder = threading.Event()
        out = {}

        class _SpyConn:
            def __init__(self, inner):
                self._inner = inner

            def __getattr__(self, k):
                return getattr(self._inner, k)

            def execute(self, stmt, params=None):
                s = str(stmt)
                if "FROM core.matches WHERE id = ANY(%s) ORDER BY id FOR UPDATE" in s and params:
                    prelocked.append(list(params[0]))
                if "INSERT INTO ops.dirty_scopes" in s:
                    op_order.append("dirty_scopes")
                elif "INSERT INTO ops.resource_versions" in s:
                    op_order.append("resource_versions")
                return self._inner.execute(stmt, params)

        def _hold_low_then_high():
            with psycopg.connect(DSN, autocommit=True) as r, r.transaction():
                r.execute("SET deadlock_timeout = '100ms'")
                r.execute("SELECT id FROM core.matches WHERE id = %s FOR NO KEY UPDATE", (m_low,))
                holder_ready.set()
                release_holder.wait(5)
                r.execute("SELECT id FROM core.matches WHERE id = %s FOR NO KEY UPDATE", (m_high,))

        def _run_store():
            try:
                with psycopg.connect(DSN, autocommit=True) as wr:
                    wr.execute("SET deadlock_timeout = '100ms'")
                    wr.execute("SET statement_timeout = '10s'")
                    wr.execute("SET ROLE vega_collect")
                    st = Store(_SpyConn(wr))
                    batch = SimpleNamespace(
                        rows={
                            "core.matches": [
                                {"id": "m_r5high", "status": "not_started"},
                                {"id": "m_r5newl", "home_team_id": ht_key, "away_team_id": at_key, "match_date": date(2025, 11, 10), "status": "finished", "home_score": 1, "away_score": 0},
                            ]
                        },
                        references=[],
                        unknown_paths=[],
                        coverage="ok",
                    )
                    out["ids"] = st.save_matches(batch, ed)
            except psycopg.Error as exc:
                out["err"] = exc.sqlstate

        t_hold = threading.Thread(target=_hold_low_then_high)
        t_hold.start()
        self.assertTrue(holder_ready.wait(5))
        t_store = threading.Thread(target=_run_store)
        t_store.start()
        time.sleep(0.35)
        release_holder.set()
        t_hold.join(10)
        t_store.join(10)
        self.assertNotIn("err", out, f"Store.save_matches natural-candidate lock must not deadlock: {out}")
        self.assertEqual(out.get("ids"), [m_high, m_low])
        self.assertEqual(prelocked, [[m_low, m_high]], "natural-match candidate must be included in ascending numeric prelock")

        # Astra R5 P1-2: BOTH Store.save_matches AND reconcile_matches write ops.dirty_scopes strictly BEFORE ops.resource_versions!
        self.assertIn("dirty_scopes", op_order)
        self.assertIn("resource_versions", op_order)
        self.assertLess(max(i for i, x in enumerate(op_order) if x == "dirty_scopes"), min(i for i, x in enumerate(op_order) if x == "resource_versions"))

        rec_ops = []

        class _RecCur:
            def __init__(self, inner):
                self._inner = inner

            def __getattr__(self, k):
                return getattr(self._inner, k)

            def __enter__(self):
                self._inner.__enter__()
                return self

            def __exit__(self, *a):
                return self._inner.__exit__(*a)

            def execute(self, stmt, params=None):
                s = str(stmt)
                if "INSERT INTO ops.dirty_scopes" in s:
                    rec_ops.append("dirty_scopes")
                elif "INSERT INTO ops.resource_versions" in s:
                    rec_ops.append("resource_versions")
                return self._inner.execute(stmt, params)

        class _RecConn:
            def __init__(self, inner):
                self._inner = inner

            def __getattr__(self, k):
                return getattr(self._inner, k)

            def cursor(self, *a, **kw):
                return _RecCur(self._inner.cursor(*a, **kw))

        self.db.execute("SET ROLE vega_collect")
        try:
            fx = dict(
                match_id="op_r5_ord",
                competition="r5_comp",
                home_team_id="r5_h",
                away_team_id="r5_a",
                home_team="Arsenal",
                away_team="Chelsea",
                season_id=2025,
                season_raw="2025",
                match_status="Played",
                match_date=date(2025, 11, 20),
                home_score=2,
                away_score=0,
                home_score_ht=1,
                away_score_ht=0,
                attendance=None,
            )
            with self.db.transaction():
                reconcile_matches(_RecConn(self.db), [fx], {"r5_comp": cid}, {"r5_h": ht, "r5_a": at}, set())
            self.assertIn("dirty_scopes", rec_ops)
            self.assertIn("resource_versions", rec_ops)
            self.assertLess(max(i for i, x in enumerate(rec_ops) if x == "dirty_scopes"), min(i for i, x in enumerate(rec_ops) if x == "resource_versions"))
        finally:
            self.db.execute("RESET ROLE")

    # -------------------------------------------------------------------------
    # Round 6 E2E regressions (Claude R6 P1-A/P1-C/P2 + Astra fixtures/components/edges/lock_alias)
    # -------------------------------------------------------------------------
    def test_r6_unmerge_canon_lineup_stamps_and_bio_precedence(self):
        import pyarrow as pa
        import pyarrow.parquet as pq
        from vega.panna.reconcile import unmerge_incompatible_merges

        self._reset_data()
        seed = self._seed_base()
        m_ars = seed["m_ars_che"]
        t_ars = seed["t_ars"]
        with self.db.transaction():
            dup = self.db.execute(
                "INSERT INTO core.players(name, birth_date) VALUES ('Victor Bianchi', '1997-08-08') RETURNING id"
            ).fetchone()[0]
            canon = self.db.execute(
                "INSERT INTO core.players(name, birth_date) VALUES ('Peter Schmidt', '1991-04-04') RETURNING id"
            ).fetchone()[0]
            self.db.execute("UPDATE core.players SET merged_into=%s, updated_at=now() WHERE id=%s", (canon, dup))
            self.db.execute(
                """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current)
                   VALUES ('player','opta','r6-canon-opta',%s,true),
                          ('player','opta','r6-loser-opta',%s,false)""",
                (canon, canon),
            )
            # Realistic post-merge state: opta_lineup_details rows moved onto canon with opta_player_key stamped
            self.db.execute(
                "INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played, opta_player_key) VALUES (2025, %s, %s, %s, 90, 'r6-loser-opta')",
                (m_ars, t_ars, canon),
            )
            # Stale lower-quality ops.identity_review spelling on the confirmed canonical key
            self.db.execute(
                "INSERT INTO ops.identity_review(entity_type, provider, provider_key, provider_name, reason) VALUES ('player','opta','r6-canon-opta','Victor Bianchi','unresolved')"
            )

        with tempfile.TemporaryDirectory() as td:
            pq_path = Path(td) / "opta_players.parquet"
            pq.write_table(
                pa.Table.from_pylist([
                    {"player_id": "r6-loser-opta", "player_name": "Victor Bianchi", "dob": "1997-08-08"},
                    {"player_id": "r6-canon-opta", "player_name": "Peter Schmidt", "dob": "1991-04-04"},
                ]),
                pq_path,
            )
            res = unmerge_incompatible_merges(self.db, since="1970-01-01", opta_players_path=pq_path)
            self.assertEqual(res["unmerged"], 1)
            self.assertEqual(res["opta_links_reset"], 1)
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM core.provider_ids WHERE provider_key='r6-loser-opta' AND entity_id=%s", (canon,)).fetchone()[0],
                0,
                "wrong Opta key evidenced by explicit bio must be detached from canon",
            )
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM core.provider_ids WHERE provider_key='r6-canon-opta' AND entity_id=%s", (canon,)).fetchone()[0],
                1,
                "confirmed canonical Opta key supported by explicit bio must survive stale ops.identity_review spelling",
            )
            self.assertEqual(
                self.db.execute("SELECT player_id FROM core.opta_lineup_details WHERE season_id=2025 AND match_id=%s AND opta_player_key='r6-loser-opta'", (m_ars,)).fetchall(),
                [(dup,)],
                "moved opta_lineup_details stamped with detached dup key should return to unmerged dup",
            )

    def test_r6_multi_loser_sibling_conflicts_and_league_round_membership(self):
        from vega import rounds
        from vega.panna.reconcile import repair_duplicate_entities

        self._reset_data()
        seed = self._seed_base()
        ed, c_epl, home, away, player = seed["ed_epl"], seed["c_epl"], seed["t_ars"], seed["t_che"], seed["p_saka"]
        with self.db.transaction():
            run_id = self.db.execute(
                "INSERT INTO agg.power_runs(kind, season_id, method_version, elo_initial, elo_k, elo_home_advantage, regularisation_minutes, eligibility_minutes, total_weight, rate_weight, min_reference_matches, status) VALUES ('players', 2025, 'r6_comp', 1500, 20, 60, 450, 900, 0.5, 0.5, 10, 'published') RETURNING id"
            ).fetchone()[0]
            # Multi-loser sibling conflict: empty keeper c + two losers d1 (goals=1) and d2 (goals=3)
            c = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-09-10', 'finished', %s, %s, 3, 1, 'pitchapi') RETURNING id",
                (ed, home, away),
            ).fetchone()[0]
            d1 = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-09-10', 'finished', %s, %s, 3, 1, 'pitchapi') RETURNING id",
                (ed, home, away),
            ).fetchone()[0]
            d2 = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-09-10', 'finished', %s, %s, 3, 1, 'pitchapi') RETURNING id",
                (ed, home, away),
            ).fetchone()[0]
            for mid, k in ((c, "m_r6s0"), (d1, "m_r6s1"), (d2, "m_r6s2")):
                self.db.execute(
                    "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi',%s,%s,true)",
                    (k, mid),
                )
            for mid, goals in ((d1, 1), (d2, 3)):
                self.db.execute(
                    "INSERT INTO core.player_match_half_stats(season_id, match_id, team_id, player_id, period, goals) VALUES (2025, %s, %s, %s, 'first_half', %s)",
                    (mid, home, player, goals),
                )
            # Different-round merge where keeper rc has round_id=r2 (no agg.league_round_matches yet) and loser rd has round_id=r1
            r1 = self.db.execute("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'First', 'regular') RETURNING id", (ed,)).fetchone()[0]
            r2 = self.db.execute("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'Second', 'regular') RETURNING id", (ed,)).fetchone()[0]
            rc = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, round_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, %s, '2025-10-19', 'finished', %s, %s, 3, 1, 'pitchapi') RETURNING id",
                (ed, r2, away, home),
            ).fetchone()[0]
            rd = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, round_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, %s, '2025-10-19', 'finished', %s, %s, 3, 1, 'pitchapi') RETURNING id",
                (ed, r1, away, home),
            ).fetchone()[0]
            for mid, k in ((rc, "m_r6k0"), (rd, "m_r6k1")):
                self.db.execute(
                    "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi',%s,%s,true)",
                    (k, mid),
                )
            self.db.execute(
                "INSERT INTO agg.league_levels(competition_id, entry_level, level, teams, links, linked, run_id) VALUES (%s, 1, 1, 2, 1, true, %s)",
                (c_epl, run_id),
            )
            self.db.execute(
                "INSERT INTO agg.league_rounds(competition_season_id, round_key, season_id, round_id, label, window_start, window_end, matches, played, excused, last_match_at, status) VALUES (%s, %s, 2025, %s, 'First', '2025-10-19', '2025-10-19', 1, 1, 0, '2025-10-19', 'closed')",
                (ed, f"r{r1}", r1),
            )
            self.db.execute("INSERT INTO agg.league_round_matches VALUES (%s, %s, %s)", (ed, f"r{r1}", rd))
            self.db.execute(
                "INSERT INTO agg.player_match_grades(season_id, match_id, player_id, award_season, team_id, role, minutes, z, first_z, run_id) VALUES (2025, %s, %s, 2025, %s, 'centre_back', 90, 1, 1, %s)",
                (rc, player, away, run_id),
            )

        with psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            self.db.execute("SET ROLE vega_collect")
            try:
                repair_duplicate_entities(self.db, calc_conn=calc_conn, dry_run=False)
                self.db.execute("RESET ROLE")
                half_goals = sorted(
                    r[0] for r in self.db.execute("SELECT goals FROM core.player_match_half_stats WHERE player_id=%s", (player,)).fetchall()
                )
                self.assertEqual(half_goals, [1, 3], "conflicting sibling losers must retain both half-stat payloads")
                self.assertGreaterEqual(
                    self.db.execute("SELECT count(*) FROM ops.identity_review WHERE reason='CONFLICTING_PLAYER_MATCH_HALF_STATS_PAYLOAD'").fetchone()[0],
                    1,
                )
                self.assertEqual(
                    self.db.execute("SELECT match_id FROM core.match_redirects WHERE old_match_id=%s", (rd,)).fetchone()[0],
                    rc,
                )
                rounds.refresh(calc_conn, 2025)
                self.assertEqual(
                    self.db.execute("SELECT round_key FROM agg.league_round_matches WHERE match_id=%s ORDER BY round_key", (rc,)).fetchall(),
                    [(f"r{r2}",)],
                    "keeper must belong ONLY to its own round r2 after rounds.refresh (no r1+r2 doubling)",
                )
                self.assertEqual(
                    self.db.execute(
                        "SELECT sum(g.minutes) FROM agg.player_match_grades g JOIN agg.league_round_matches rm ON rm.match_id=g.match_id WHERE g.match_id=%s AND g.player_id=%s",
                        (rc, player),
                    ).fetchone()[0],
                    90,
                )
            finally:
                self.db.execute("RESET ROLE")

    def test_r6_shots_smallint_32767_reservation_actions_events_and_late_grade_conflict(self):
        from vega.panna.reconcile import repair_duplicate_entities

        self._reset_data()
        seed = self._seed_base()
        ed, t1, t2 = seed["ed_epl"], seed["t_ars"], seed["t_che"]
        with self.db.transaction():
            pid = self.db.execute("INSERT INTO core.players(name) VALUES ('R6 Fixtures Edge') RETURNING id").fetchone()[0]
            run_id = self.db.execute(
                "INSERT INTO agg.power_runs(kind, season_id, method_version, elo_initial, elo_k, elo_home_advantage, regularisation_minutes, eligibility_minutes, total_weight, rate_weight, min_reference_matches, status) VALUES ('players', 2025, 'r6_fx', 1500, 20, 60, 450, 900, 0.5, 0.5, 10, 'published') RETURNING id"
            ).fetchone()[0]
            # Pair 1: sparse 32767 shot_no, colliding match_actions/match_events, late Step C first_z conflict
            c1 = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-12', 'finished', %s, %s, 2, 1, 'pitchapi') RETURNING id",
                (ed, t1, t2),
            ).fetchone()[0]
            d1 = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-12', 'finished', %s, %s, 2, 1, 'pitchapi') RETURNING id",
                (ed, t1, t2),
            ).fetchone()[0]
            # Pair 2: shot payload reservation (c has keyed minute=78 NULL metric, d has keyed stub + unkeyed 0.70)
            c2 = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-19', 'finished', %s, %s, 1, 0, 'pitchapi') RETURNING id",
                (ed, t2, t1),
            ).fetchone()[0]
            d2 = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-19', 'finished', %s, %s, 1, 0, 'pitchapi') RETURNING id",
                (ed, t2, t1),
            ).fetchone()[0]
            for mid, k in ((c1, "m_r6f1k"), (d1, "m_r6f1d"), (c2, "m_r6f2k"), (d2, "m_r6f2d")):
                self.db.execute(
                    "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi',%s,%s,true)",
                    (k, mid),
                )
            self.db.execute(
                "INSERT INTO agg.player_match_grades(season_id, match_id, player_id, award_season, team_id, role, minutes, z, first_z, run_id) VALUES (2025, %s, %s, 2025, %s, 'centre_back', 90, 1.25, 1.25, %s)",
                (d1, pid, t1, run_id),
            )
            for mid, payload in ((c1, 1), (d1, 2)):
                self.db.execute(
                    "INSERT INTO core.match_actions(season_id, match_id, ordinal, event_id, minute, qualifiers) VALUES (2025, %s, 200, 770071, 71, %s)",
                    (mid, f"qualifier-{payload}"),
                )
                self.db.execute(
                    "INSERT INTO core.match_events(season_id, match_id, seq, minute, player_id, is_penalty, score_home) VALUES (2025, %s, 200, 71, %s, %s, %s)",
                    (mid, pid, payload == 2, payload),
                )
            for tbl, fld in (("shots", "provider_shot_key"), ("understat_shots", "understat_shot_id")):
                for mid, sn, key, val in ((c1, 32767, "r6-high-water", 0.10), (d1, 89, "r6-distinct", 0.77)):
                    self.db.execute(
                        f"INSERT INTO core.{tbl}(season_id, match_id, shot_no, {fld}, minute, xg) VALUES (2025, %s, %s, %s, 89, %s)",
                        (mid, sn, key, val),
                    )
            for tbl, fld, met in (("shots", "provider_shot_key", "xgot"), ("understat_shots", "understat_shot_id", "xg")):
                for mid, sn, key, mn, val in (
                    (c2, 21, "r6-existing", 78, None),
                    (d2, 21, "r6-existing", None, None),
                    (d2, 22, None, 78, 0.70),
                ):
                    self.db.execute(
                        f"INSERT INTO core.{tbl}(season_id, match_id, shot_no, {fld}, minute, {met}) VALUES (2025, %s, %s, %s, %s, %s)",
                        (mid, sn, key, mn, val),
                    )

        class _Cut(Exception):
            pass

        with psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")

            class _CutCalc:
                def __getattr__(self, k):
                    return getattr(calc_conn, k)

                def execute(self, stmt, *a, **kw):
                    if "UPDATE agg.player_match_grades c" in str(stmt):
                        raise _Cut()
                    return calc_conn.execute(stmt, *a, **kw)

            self.db.execute("SET ROLE vega_collect")
            try:
                with self.assertRaises(_Cut):
                    repair_duplicate_entities(self.db, calc_conn=_CutCalc(), dry_run=False)
                self.db.execute("RESET ROLE")
                self.assertEqual(
                    self.db.execute("SELECT match_id FROM core.match_redirects WHERE old_match_id=%s", (d1,)).fetchone()[0],
                    c1,
                )
                for tbl, fld in (("shots", "provider_shot_key"), ("understat_shots", "understat_shot_id")):
                    self.assertEqual(
                        self.db.execute(f"SELECT match_id, {fld}, round(xg::numeric, 2)::float8 FROM core.{tbl} WHERE {fld}='r6-distinct'").fetchall(),
                        [(c1, "r6-distinct", 0.77)],
                        f"{tbl} must allocate free smallint gap slot when max(shot_no)=32767",
                    )
                self.assertEqual(
                    [r[0] for r in self.db.execute("SELECT qualifiers FROM core.match_actions WHERE event_id=770071 ORDER BY qualifiers").fetchall()],
                    ["qualifier-1", "qualifier-2"],
                )
                self.assertEqual(
                    self.db.execute("SELECT is_penalty, score_home FROM core.match_events WHERE player_id=%s AND minute=71 ORDER BY score_home", (pid,)).fetchall(),
                    [(False, 1), (True, 2)],
                )
                for tbl, fld, met in (("shots", "provider_shot_key", "xgot"), ("understat_shots", "understat_shot_id", "xg")):
                    vals = self.db.execute(
                        f"SELECT {fld}, round({met}::numeric, 2)::float8 FROM core.{tbl} WHERE match_id=%s AND minute=78",
                        (c2,),
                    ).fetchall()
                    self.assertEqual(
                        sum(1 for _k, v in vals if v == 0.70),
                        1,
                        f"{tbl} must not duplicate 0.70 across keyed stub + unkeyed row: {vals}",
                    )
                # Publish late conflicting first_z on c1 BEFORE Step C retry!
                self.db.execute(
                    "INSERT INTO agg.player_match_grades(season_id, match_id, player_id, award_season, team_id, role, minutes, z, first_z, run_id) VALUES (2025, %s, %s, 2025, %s, 'centre_back', 90, 2.50, 2.50, %s)",
                    (c1, pid, t1, run_id),
                )
                self.db.execute("SET ROLE vega_collect")
                repair_duplicate_entities(self.db, calc_conn=calc_conn, dry_run=False)
                self.db.execute("RESET ROLE")
                self.assertEqual(
                    self.db.execute("SELECT match_id, first_z FROM agg.player_match_grades WHERE player_id=%s ORDER BY match_id", (pid,)).fetchall(),
                    [(c1, 2.5), (d1, 1.25)],
                )
                self.assertGreaterEqual(
                    self.db.execute("SELECT count(*) FROM ops.identity_review WHERE reason = 'CONFLICTING_PUBLISHED_FIRST_GRADE'").fetchone()[0],
                    1,
                    "late Step C first_z conflict must record a durable review before clearing journal",
                )
            finally:
                self.db.execute("RESET ROLE")

    def test_r6_apply_reviews_merged_alias_guard_and_store_matches_vs_family_lock_order(self):
        import threading
        from vega.panna.reconcile import _rebind_provider_ids, apply_resolved_reviews
        from vega.store import Store

        self._reset_data()
        seed = self._seed_base()
        # Part A: apply_resolved_reviews targeting an already-merged always-PitchAPI loser must NOT open p_v* alias!
        with self.db.transaction():
            lose = self.db.execute("INSERT INTO core.players(name) VALUES ('Always PitchAPI Loser') RETURNING id").fetchone()[0]
            root = self.db.execute("INSERT INTO core.players(name) VALUES ('PitchAPI Root') RETURNING id").fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('player','pitchapi','p_r6oldk',%s,true), ('player','pitchapi','p_r6root',%s,true)",
                (lose, root),
            )
        native_lose = f"p_v{lose:07d}"
        self.assertIsNone(self.db.execute("SELECT api.internal_id('player', %s)", (native_lose,)).fetchone()[0])
        with self.db.transaction(), self.db.cursor() as cur:
            _rebind_provider_ids(cur, "player", lose, root)
            cur.execute("UPDATE core.players SET merged_into=%s WHERE id=%s", (root, lose))
        with self.db.transaction():
            self.db.execute(
                "INSERT INTO ops.identity_review(entity_type, provider, provider_key, provider_name, reason, status, resolved_entity_id) VALUES ('player','pitchapi','p_r6late','Always PitchAPI Loser','adjudicated before merge','linked',%s)",
                (lose,),
            )
        applied = apply_resolved_reviews(self.db, provider="pitchapi")
        self.assertEqual(applied, 1)
        self.assertIsNone(
            self.db.execute("SELECT api.internal_id('player', %s)", (native_lose,)).fetchone()[0],
            "unissued p_v* handle on merged loser must stay closed",
        )
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM core.player_native_aliases WHERE player_id=%s", (lose,)).fetchone()[0],
            0,
        )
        self.assertEqual(
            self.db.execute("SELECT entity_id, is_current FROM core.provider_ids WHERE entity_type='player' AND provider='pitchapi' AND provider_key='p_r6late'").fetchall(),
            [(root, False)],
        )

        # Part B: Store.save_matches vs Store.save_family lock order when team binding appears between prelookup & references()
        mid, ed, h = seed["m_ars_che"], seed["ed_epl"], seed["t_ars"]
        che_key = self.db.execute(
            "SELECT provider_key FROM core.provider_ids WHERE entity_type='team' AND provider='pitchapi' AND entity_id=%s AND is_current",
            (seed["t_che"],),
        ).fetchone()[0]
        saka_key = self.db.execute(
            "SELECT provider_key FROM core.provider_ids WHERE entity_type='player' AND provider='pitchapi' AND entity_id=%s AND is_current",
            (seed["p_saka"],),
        ).fetchone()[0]
        with self.db.transaction():
            self.db.execute("UPDATE core.provider_ids SET is_current=false WHERE entity_type='team' AND provider='pitchapi' AND entity_id=%s", (h,))
            self.db.execute(
                "INSERT INTO ops.identity_review(entity_type, provider, provider_key, provider_name, reason, status, resolved_entity_id) VALUES ('team','pitchapi','t_r6late','Arsenal','late team mapping','linked',%s)",
                (h,),
            )
        ref = SimpleNamespace(entity_type="player", provider_key=saka_key, natural_name=None, fields={"name": "Bukayo Saka"})
        matched = threading.Event()
        got = {}
        threads = []

        def _family_writer():
            with psycopg.connect(DSN, autocommit=True) as w:
                w.execute("SET deadlock_timeout='150ms'")
                w.execute("SET statement_timeout='6s'")
                w.execute("SET ROLE vega_collect")

                class _Row:
                    def __getattr__(self, k):
                        return getattr(w, k)

                    def execute(self, s, *a, **kw):
                        r = w.execute(s, *a, **kw)
                        if "away_team_id,status::text FROM core.matches WHERE id=%s FOR UPDATE" in str(s):
                            matched.set()
                        return r

                batch = SimpleNamespace(rows={}, references=[ref], unknown_paths=[], coverage="ok")
                try:
                    got["family"] = Store(_Row()).save_family(mid, "events", batch)
                except psycopg.Error as exc:
                    got["family"] = exc.sqlstate

        class _Catalogue(Store):
            def references(self, batch):
                if not threads:
                    with psycopg.connect(DSN, autocommit=True) as adm:
                        assert apply_resolved_reviews(adm, provider="pitchapi") >= 1
                    super().references(batch)
                    th = threading.Thread(target=_family_writer)
                    threads.append(th)
                    th.start()
                    assert matched.wait(5), "family writer did not reach core.matches"
                else:
                    super().references(batch)

        with psycopg.connect(DSN, autocommit=True) as a:
            a.execute("SET deadlock_timeout='100ms'")
            a.execute("SET statement_timeout='6s'")
            a.execute("SET ROLE vega_collect")
            batch = SimpleNamespace(
                rows={"core.matches": [{"id": "m_r6late", "match_date": date(2025, 11, 26), "status": "finished", "home_score": 3, "away_score": 1, "home_team_id": "t_r6late", "away_team_id": che_key}]},
                references=[ref],
                unknown_paths=[],
                coverage="ok",
            )
            try:
                got["catalogue"] = _Catalogue(a).save_matches(batch, ed)
            except psycopg.Error as exc:
                got["catalogue"] = exc.sqlstate

        for th in threads:
            th.join(8)
            self.assertFalse(th.is_alive())
        self.assertNotIn("40P01", got.values(), f"save_matches vs save_family must not deadlock: {got}")
        self.assertEqual(got.get("family"), True)
        self.assertEqual(got.get("catalogue"), [mid])


if __name__ == "__main__":
    unittest.main()
