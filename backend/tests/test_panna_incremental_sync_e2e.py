"""PostgreSQL 18 E2E tests for incremental PannaData sync (`recent_days` window).

Verifies that nightly `panna-sync` (`VEGA_PANNA_RECENT_DAYS=60`):
1. Skips already-loaded finished historical matches (> recent_days old, untouched by load_fixtures)
   across all 7 Opta match loaders (`load_lineups`, `load_events`, `load_shot_events`,
   `load_shot_aggregates`, `load_player_stats`, `load_xmetrics`, `load_match_actions`),
   preserving both existing values and `xmin`.
2. STILL loads finished historical matches (> recent_days old) that are missing Opta data.
3. STILL refreshes finished historical matches (> recent_days old) whose fixture row was updated in
   the same run (`core.matches.updated_at >= sync_started_at`).
4. ALWAYS refreshes recent matches (<= recent_days old).
5. Disables the window completely when `force=True`.
"""

from datetime import date, timedelta
import hashlib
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

from template_base import fresh

DSN = os.environ.get("VEGA_V2_PANNADATA_E2E_DSN")


def _write_parquet(directory: Path, name: str, columns: dict) -> Path:
    path = directory / name
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.table(columns), path)
    return path


def _asset(path: Path, *, updated_at: str) -> dict:
    return {
        "release_tag": "opta-latest",
        "name": path.name,
        "size": path.stat().st_size,
        "updated_at": updated_at,
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "path": str(path),
        "url": f"file://{path}",
    }


def _season_str(d: date) -> str:
    y = d.year if d.month >= 7 else d.year - 1
    y = max(y, 2021)
    return f"{y}-{y + 1}"


def _build_catalog(
    root: Path,
    *,
    dates_by_match: dict[str, date],
    include_missing_data: bool,
    updated_attendance: float,
    v2_values: bool,
    updated_at: str,
) -> list[dict]:
    opta_dir = root / "opta-latest"
    all_mids = ["m_hist_loaded", "m_hist_missing", "m_hist_updated", "m_recent"]
    m_date = {m: dates_by_match[m].isoformat() for m in all_mids}
    m_season = {m: _season_str(dates_by_match[m]) for m in all_mids}

    fixtures = _write_parquet(opta_dir, "opta_fixtures.parquet", {
        "match_id": all_mids,
        "match_date": [m_date[m] for m in all_mids],
        "match_status": ["Played"] * 4,
        "home_team": ["Paris Saint-Germain"] * 4,
        "away_team": ["Olympique Lyonnais"] * 4,
        "home_team_id": ["opta_t_psg"] * 4,
        "away_team_id": ["opta_t_ol"] * 4,
        "home_score": ["2", "1", "3", "2"],
        "away_score": ["0", "0", "1", "1"],
        "home_score_ht": ["1", "0", "1", "1"],
        "away_score_ht": ["0", "0", "0", "0"],
        "competition": ["Ligue_1"] * 4,
        "season": [m_season[m] for m in all_mids],
        "venue_id": ["v1"] * 4,
        "venue_name": ["Parc des Princes"] * 4,
        "venue_latitude": [48.8414] * 4,
        "venue_longitude": [2.2530] * 4,
        "venue_neutral": [False] * 4,
        "referee_id": ["ref_1"] * 4,
        "referee_name": ["Clement Turpin"] * 4,
        "attendance": [45000.0, 44000.0, updated_attendance, 47000.0],
    })

    players = _write_parquet(opta_dir, "opta_players.parquet", {
        "player_id": ["opta_p_1"],
        "player_name": ["Ousmane Dembele"],
        "first_name": ["Ousmane"],
        "last_name": ["Dembele"],
        "dob": [date(1997, 5, 15)],
        "nationality": ["FRA"],
        "height_cm": [178.0],
    })

    active_mids = ["m_hist_loaded", "m_hist_updated", "m_recent"]
    if include_missing_data:
        active_mids.insert(1, "m_hist_missing")
    m_ev_base = {
        "m_hist_loaded": 1000,
        "m_hist_missing": 2000,
        "m_hist_updated": 3000,
        "m_recent": 4000,
    }

    # Mutate all 7 match-level values between Run 1 (v2_values=False) and Run 2 (v2_values=True)
    # so we distinguish a genuine skip from an identical-value no-op upsert.
    ev_minute = 25 if v2_values else 20
    lu_minutes = 85.0 if v2_values else 90.0
    lu_shirt = 11.0 if v2_values else 10.0
    shot_total = 4 if v2_values else 3
    pms_touches = 77.0 if v2_values else 65.0
    xm_xpass = 42.5 if v2_values else 35.0

    lineups = _write_parquet(opta_dir, "opta_lineups.parquet", {
        "match_id": active_mids,
        "match_date": [m_date[m] for m in active_mids],
        "player_id": ["opta_p_1"] * len(active_mids),
        "player_name": ["Ousmane Dembele"] * len(active_mids),
        "team_id": ["opta_t_psg"] * len(active_mids),
        "team_name": ["Paris Saint-Germain"] * len(active_mids),
        "team_position": ["home"] * len(active_mids),
        "position": ["Striker"] * len(active_mids),
        "position_side": ["Right"] * len(active_mids),
        "formation_place": ["9"] * len(active_mids),
        "shirt_number": [lu_shirt] * len(active_mids),
        "is_starter": [True] * len(active_mids),
        "minutes_played": [lu_minutes] * len(active_mids),
        "sub_on_minute": [float("nan")] * len(active_mids),
        "sub_off_minute": [float("nan")] * len(active_mids),
        "competition": ["Ligue_1"] * len(active_mids),
        "season": [m_season[m] for m in active_mids],
        "sub_position": [None] * len(active_mids),
        "captain": [False] * len(active_mids),
        "known_name": ["O. Dembele"] * len(active_mids),
        "short_first_name": ["O."] * len(active_mids),
        "short_last_name": ["Dembele"] * len(active_mids),
        "team_average_age": [25.0] * len(active_mids),
        "team_kit_json": [None] * len(active_mids),
        "team_official_json": [None] * len(active_mids),
    })

    events = _write_parquet(opta_dir, "opta_events.parquet", {
        "match_id": active_mids,
        "event_id": [str(m_ev_base[m] + 1) for m in active_mids],
        "event_type": ["goal"] * len(active_mids),
        "minute": [float(ev_minute)] * len(active_mids),
        "second": [5.0] * len(active_mids),
        "team_id": ["opta_t_psg"] * len(active_mids),
        "player_id": ["opta_p_1"] * len(active_mids),
        "player_name": ["Ousmane Dembele"] * len(active_mids),
        "player_on_id": [None] * len(active_mids),
        "player_off_id": [None] * len(active_mids),
        "competition": ["Ligue_1"] * len(active_mids),
        "season": [m_season[m] for m in active_mids],
    })

    shot_events = _write_parquet(opta_dir, "opta_shot_events.parquet", {
        "match_id": active_mids,
        "event_id": [m_ev_base[m] + 2 for m in active_mids],
        "player_id": ["opta_p_1"] * len(active_mids),
        "player_name": ["Ousmane Dembele"] * len(active_mids),
        "team_id": ["opta_t_psg"] * len(active_mids),
        "minute": [float(ev_minute)] * len(active_mids),
        "second": [5.0] * len(active_mids),
        "x": [89.0] * len(active_mids),
        "y": [50.0] * len(active_mids),
        "outcome": [1.0] * len(active_mids),
        "is_goal": [True] * len(active_mids),
        "type_id": [16.0] * len(active_mids),
        "body_part": ["LeftFoot"] * len(active_mids),
        "situation": ["OpenPlay"] * len(active_mids),
        "big_chance": [True] * len(active_mids),
        "competition": ["Ligue_1"] * len(active_mids),
        "season": [m_season[m] for m in active_mids],
        "xg": [0.45] * len(active_mids),
        "goalmouth_y": [50.0] * len(active_mids),
        "goalmouth_z": [12.0] * len(active_mids),
        "xgot": [0.60] * len(active_mids),
        "is_own_goal": [False] * len(active_mids),
        "is_blocked": [False] * len(active_mids),
        "thin_feed": [False] * len(active_mids),
    })

    shots_agg = _write_parquet(opta_dir, "opta_shots.parquet", {
        "match_id": active_mids,
        "player_id": ["opta_p_1"] * len(active_mids),
        "player_name": ["Ousmane Dembele"] * len(active_mids),
        "team_id": ["opta_t_psg"] * len(active_mids),
        "team_name": ["Paris Saint-Germain"] * len(active_mids),
        "position": ["Striker"] * len(active_mids),
        "minutes_played": [int(lu_minutes)] * len(active_mids),
        "total_shots": [shot_total] * len(active_mids),
        "shots_on_target": [2] * len(active_mids),
        "shots_off_target": [1] * len(active_mids),
        "shots_blocked": [0] * len(active_mids),
        "shots_inside_box": [2] * len(active_mids),
        "shots_outside_box": [1] * len(active_mids),
        "shots_box_centre": [2] * len(active_mids),
        "shots_box_left": [0] * len(active_mids),
        "shots_box_right": [1] * len(active_mids),
        "shots_right_foot": [1] * len(active_mids),
        "shots_left_foot": [2] * len(active_mids),
        "shots_header": [0] * len(active_mids),
        "goals": [1] * len(active_mids),
        "goals_inside_box": [1] * len(active_mids),
        "shots_open_play": [shot_total] * len(active_mids),
        "shots_corner": [0] * len(active_mids),
        "shots_penalty": [0] * len(active_mids),
        "big_chance_created": [1] * len(active_mids),
        "big_chance_missed": [0] * len(active_mids),
        "big_chance_scored": [1] * len(active_mids),
        "competition": ["Ligue_1"] * len(active_mids),
        "season": [m_season[m] for m in active_mids],
    })

    player_stats = _write_parquet(opta_dir, "opta_player_stats.parquet", {
        "match_id": active_mids,
        "match_date": [m_date[m] for m in active_mids],
        "match_description": ["PSG vs OL"] * len(active_mids),
        "player_id": ["opta_p_1"] * len(active_mids),
        "player_name": ["Ousmane Dembele"] * len(active_mids),
        "first_name": ["Ousmane"] * len(active_mids),
        "last_name": ["Dembele"] * len(active_mids),
        "shirt_number": [10.0] * len(active_mids),
        "position": ["Striker"] * len(active_mids),
        "position_side": ["Right"] * len(active_mids),
        "formation_place": ["9"] * len(active_mids),
        "team_id": ["opta_t_psg"] * len(active_mids),
        "team_name": ["Paris Saint-Germain"] * len(active_mids),
        "team_position": ["home"] * len(active_mids),
        "team_formation": ["433"] * len(active_mids),
        "home_score": [2.0] * len(active_mids),
        "away_score": [0.0] * len(active_mids),
        "competition": ["Ligue_1"] * len(active_mids),
        "season": [m_season[m] for m in active_mids],
        "minsPlayed": [lu_minutes] * len(active_mids),
        "goals": [1.0] * len(active_mids),
        "goalAssist": [0.0] * len(active_mids),
        "totalScoringAtt": [float(shot_total)] * len(active_mids),
        "ontargetScoringAtt": [2.0] * len(active_mids),
        "accuratePass": [40.0] * len(active_mids),
        "totalPass": [48.0] * len(active_mids),
        "touches": [pms_touches] * len(active_mids),
        "touchesInOppBox": [7.0] * len(active_mids),
        "carries": [20.0] * len(active_mids),
        "progressiveCarries": [5.0] * len(active_mids),
        "possWonAtt3rd": [2.0] * len(active_mids),
        "penAreaEntries": [4.0] * len(active_mids),
        "bigChanceCreated": [1.0] * len(active_mids),
        "totalCrossNocorner": [2.0] * len(active_mids),
        "yellowCard": [0.0] * len(active_mids),
    })

    xmetrics = _write_parquet(opta_dir, "opta_xmetrics_bymatch.parquet", {
        "player_id": ["opta_p_1"] * len(active_mids),
        "team_id": ["opta_t_psg"] * len(active_mids),
        "match_id": active_mids,
        "player_name": ["Ousmane Dembele"] * len(active_mids),
        "team_name": ["Paris Saint-Germain"] * len(active_mids),
        "competition": ["Ligue_1"] * len(active_mids),
        "league": ["Ligue_1"] * len(active_mids),
        "season": [m_season[m] for m in active_mids],
        "minutes": [lu_minutes] * len(active_mids),
        "xg": [0.45] * len(active_mids),
        "npxg": [0.45] * len(active_mids),
        "xgot": [0.60] * len(active_mids),
        "xa": [0.20] * len(active_mids),
        "gsaa": [float("nan")] * len(active_mids),
        "xgot_faced": [float("nan")] * len(active_mids),
        "sum_xpass": [xm_xpass] * len(active_mids),
        "xpass_overperformance": [1.2] * len(active_mids),
        "placement_added": [0.05] * len(active_mids),
        "chains_involved": [10] * len(active_mids),
        "chain_xg": [0.80] * len(active_mids),
        "aerial_woe": [0.01] * len(active_mids),
    })

    actions = _write_parquet(opta_dir, "events_Ligue_1.parquet", {
        "match_id": active_mids,
        "event_id": [m_ev_base[m] + 10 for m in active_mids],
        "type_id": [1] * len(active_mids),
        "player_id": ["opta_p_1"] * len(active_mids),
        "player_name": ["Ousmane Dembele"] * len(active_mids),
        "team_id": ["opta_t_psg"] * len(active_mids),
        "minute": [ev_minute] * len(active_mids),
        "second": [5] * len(active_mids),
        "x": [75.0] * len(active_mids),
        "y": [50.0] * len(active_mids),
        "end_x": [89.0] * len(active_mids),
        "end_y": [50.0] * len(active_mids),
        "outcome": [1] * len(active_mids),
        "period_id": [1] * len(active_mids),
        "qualifier_json": ['{"140":"89.0"}'] * len(active_mids),
        "competition": ["Ligue_1"] * len(active_mids),
        "season": [m_season[m] for m in active_mids],
    })

    return [
        _asset(p, updated_at=updated_at)
        for p in (fixtures, players, lineups, events, shot_events, shots_agg, player_stats, xmetrics, actions)
    ]


@unittest.skipUnless(
    DSN and psycopg is not None and pa is not None and pq is not None,
    "Set VEGA_V2_PANNADATA_E2E_DSN with psycopg+pyarrow installed to run PG 18 incremental Panna E2E",
)
class PannaIncrementalSyncE2ETest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        target = urlparse(DSN)
        if target.hostname not in ("localhost", "127.0.0.1", "::1") or not target.path.startswith("/vega_v2_"):
            raise RuntimeError("Disposable local vega_v2_* database required")
        cls.db = fresh(DSN)
        cls.db.execute("INSERT INTO core.countries(code) VALUES ('FRA') ON CONFLICT DO NOTHING")

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "db"):
            cls.db.execute("DROP SCHEMA IF EXISTS api, ops, agg, core CASCADE")
            cls.db.close()

    def _match_snapshot(self, vmid: int) -> dict[str, tuple]:
        specs = {
            "lineup_players": "SELECT shirt_number, xmin::text FROM core.lineup_players WHERE match_id = %s",
            "opta_lineup_details": "SELECT minutes_played, xmin::text FROM core.opta_lineup_details WHERE match_id = %s",
            "match_events": "SELECT minute, xmin::text FROM core.match_events WHERE match_id = %s",
            "shots": "SELECT minute, xmin::text FROM core.shots WHERE match_id = %s",
            "opta_shot_aggregates": "SELECT total_shots, xmin::text FROM core.opta_shot_aggregates WHERE match_id = %s",
            "player_match_stats": "SELECT touches, xmin::text FROM core.player_match_stats WHERE match_id = %s",
            "opta_player_xmetrics": "SELECT round(sum_xpass::numeric, 1), xmin::text FROM core.opta_player_xmetrics WHERE match_id = %s",
            "match_actions": "SELECT minute, xmin::text FROM core.match_actions WHERE match_id = %s",
        }
        return {tbl: self.db.execute(sql, (vmid,)).fetchone() for tbl, sql in specs.items()}

    def test_recent_days_skips_loaded_history_loads_missing_and_refreshes_updated_and_recent(self):
        from vega.panna.sync import run_sync

        today = date.today()
        dates_by_match = {
            "m_hist_loaded": today - timedelta(days=200),
            "m_hist_missing": today - timedelta(days=190),
            "m_hist_updated": today - timedelta(days=180),
            "m_recent": today - timedelta(days=10),
        }

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # Run 1 (full initial sync, recent_days=None): loads m_hist_loaded, m_hist_updated, m_recent;
            # m_hist_missing exists as a fixture only (no Opta match data yet).
            cat1 = _build_catalog(
                root / "run1",
                dates_by_match=dates_by_match,
                include_missing_data=False,
                updated_attendance=46000.0,
                v2_values=False,
                updated_at="2026-12-07T01:00:00Z",
            )
            res1 = run_sync(self.db, assets=cat1, scratch_dir=root / "sc1")
            self.assertEqual(res1["status"], "ok")
            self.assertEqual(res1["errors"], 0)
            self.assertIsNone(res1["recent_days"])

            mids = dict(
                self.db.execute(
                    """SELECT provider_key, entity_id FROM core.provider_ids
                       WHERE entity_type = 'match' AND provider = 'opta' AND is_current"""
                ).fetchall()
            )
            self.assertEqual(set(mids.keys()), set(dates_by_match.keys()))

            # Backdate prior asset started_at older than core.matches.updated_at (both before Run 2's
            # sync_started_at) to simulate downstream loaders (load_shot_events/load_xmetrics) bumping
            # core.matches.updated_at after earlier assets started in the prior run — Run 2 MUST still skip!
            self.db.execute("UPDATE ops.panna_sync_state SET started_at = now() - interval '2 hours'")
            self.db.execute("UPDATE core.matches SET updated_at = now() - interval '1 hour'")

            snap_loaded_r1 = self._match_snapshot(mids["m_hist_loaded"])
            for tbl, row in snap_loaded_r1.items():
                self.assertIsNotNone(row, f"m_hist_loaded missing initial row in core.{tbl}")
            for tbl, row in self._match_snapshot(mids["m_hist_missing"]).items():
                self.assertIsNone(row, f"m_hist_missing should start empty in core.{tbl}")

            # Run 2 (nightly incremental sync, recent_days=60):
            # All Parquet SHA-256s change AND every match has v2_values=True.
            cat2 = _build_catalog(
                root / "run2",
                dates_by_match=dates_by_match,
                include_missing_data=True,
                updated_attendance=46123.0,  # bumps core.matches.updated_at for m_hist_updated!
                v2_values=True,
                updated_at="2026-12-08T01:00:00Z",
            )
            res2 = run_sync(self.db, assets=cat2, scratch_dir=root / "sc2", recent_days=60)
            self.assertEqual(res2["status"], "ok")
            self.assertEqual(res2["errors"], 0)
            self.assertEqual(res2["recent_days"], 60)

            # 1) m_hist_loaded MUST be skipped across all 7 tables (old v1 values + exact same xmin!)
            self.assertEqual(
                self._match_snapshot(mids["m_hist_loaded"]),
                snap_loaded_r1,
                "Already-loaded finished historical match must preserve values and xmin across all 7 Opta tables",
            )

            # 2) m_hist_missing MUST be loaded across all 7 tables despite being 190 days old!
            expected_v2 = {
                "lineup_players": 11,
                "opta_lineup_details": 85,
                "match_events": 25,
                "shots": 25,
                "opta_shot_aggregates": 4,
                "player_match_stats": 77,
                "opta_player_xmetrics": 42.5,
                "match_actions": 25,
            }
            for label in ("m_hist_missing", "m_hist_updated", "m_recent"):
                snap = self._match_snapshot(mids[label])
                for tbl, want in expected_v2.items():
                    self.assertIsNotNone(snap[tbl], f"{label} missing row in core.{tbl}")
                    self.assertEqual(float(snap[tbl][0]), float(want), f"{label} was not updated to v2 in core.{tbl}")

            # 3) Run 3 simulating an interrupted/errored asset (status='error' on events_Ligue_1.parquet):
            # ONLY the interrupted asset bypasses incremental skip and reloads m_hist_loaded, while clean 'ok'
            # assets remain skipped.
            self.db.execute(
                "UPDATE ops.panna_sync_state SET status = 'error' WHERE release_tag = 'opta-latest' AND asset_name = 'events_Ligue_1.parquet'"
            )
            res_retry = run_sync(self.db, assets=cat2, scratch_dir=root / "sc_retry", recent_days=60)
            self.assertEqual(res_retry["status"], "ok")
            snap_after_retry = self._match_snapshot(mids["m_hist_loaded"])
            self.assertEqual(float(snap_after_retry["match_actions"][0]), 25.0, "Errored asset retry must reload m_hist_loaded")
            self.assertEqual(snap_after_retry["player_match_stats"], snap_loaded_r1["player_match_stats"], "Unchanged ok assets stay skipped")

            # 4) Run 4 with force=True ignores recent_days and reloads m_hist_loaded to v2 across all tables
            res3 = run_sync(self.db, assets=cat2, scratch_dir=root / "sc3", force=True, recent_days=60)
            self.assertEqual(res3["status"], "ok")
            self.assertIsNone(res3["recent_days"])
            snap_loaded_r3 = self._match_snapshot(mids["m_hist_loaded"])
            for tbl, want in expected_v2.items():
                self.assertEqual(float(snap_loaded_r3[tbl][0]), float(want), f"force=True must reload core.{tbl}")


if __name__ == "__main__":
    unittest.main()
