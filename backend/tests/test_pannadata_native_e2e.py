"""End-to-end tests for native PannaData (A+B+C+D) ingestion into Vega core.* (GH278 / VI-177).

Covers failure modes PN-01 through PN-26 in backend/vega/panna/FAILURE_MODES.md.
Written BEFORE migrations 187-188, store guards, reconciliation, and ingestion modules.

Run against a disposable local PostgreSQL 18 database:
  VEGA_V2_PANNADATA_E2E_DSN=postgresql://postgres:...@127.0.0.1:5432/vega_v2_pannadata_e2e \
    PYTHONPATH=backend:backend/tests python3 -m unittest -v test_pannadata_native_e2e
"""

from datetime import date, datetime, timedelta, timezone
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from urllib.parse import urlparse
import uuid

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


def _write_parquet(directory: Path, name: str, columns: dict, schema=None) -> Path:
    path = directory / name
    path.parent.mkdir(parents=True, exist_ok=True)
    if schema is not None:
        table = pa.table(columns, schema=schema)
    else:
        table = pa.table(columns)
    pq.write_table(table, path)
    return path


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _asset_entry(tag: str, path: Path, updated_at: str = "2026-11-28T14:20:00Z") -> dict:
    return {
        "release_tag": tag,
        "name": path.name,
        "size": path.stat().st_size,
        "updated_at": updated_at,
        "sha256": _file_sha256(path),
        "path": str(path),
        "url": f"file://{path}",
    }


def _build_fixture_catalog(root: Path) -> list[dict]:
    """Build realistic minimal Parquet files covering A+B+C+D and every edge case."""
    assets = []
    opta_dir = root / "opta-latest"
    fbref_dir = root / "fbref-latest"
    understat_dir = root / "understat-latest"

    # --- A. opta_fixtures.parquet (27 columns) ---
    # Matches:
    # 1. m_opta_psg_roma: existing PitchAPI match (PSG vs Roma in UCL 2025-2026, PitchAPI had NULL HT score)
    # 2. m_opta_ars_che: existing PitchAPI match (Arsenal vs Chelsea in EPL 2025-2026)
    # 3. m_opta_old_2020: historical 2020-2021 match -> MUST BE EXCLUDED (PN-20)
    # 4. m_opta_euro_2020: Euro 2020 played in 2021 -> sporting_season 2020/2021 -> EXCLUDED (PN-20)
    # 5. m_opta_afcon_2021: AFCON 2021 played in Jan 2022 -> sporting_season 2021/2022 -> INCLUDED (PN-20)
    # 6. m_opta_new_clubs: two brand-new Opta-only clubs in Ligue 1 2025-2026 -> auto-created (PN-13, PN-17)
    # 7. m_opta_ambig: involves ambiguous club "Rangers" with no prior schedule proof & 2 candidates -> quarantined (PN-14)
    # 8. m_opta_self: corrupted self-match where home_team_id == away_team_id -> quarantined (PN-15)
    fixtures = _write_parquet(opta_dir, "opta_fixtures.parquet", {
        "match_id": [
            "opta_m_psg_roma",
            "opta_m_ars_che",
            "opta_m_old_2020",
            "opta_m_euro_2020",
            "opta_m_afcon_2021",
            "opta_m_new_clubs",
            "opta_m_ambig",
            "opta_m_self",
        ],
        "match_date": [
            "2025-11-25",
            "2025-11-26",
            "2021-05-01",
            "2021-06-15",
            "2022-01-14",
            "2025-11-27",
            "2025-11-27",
            "2025-11-27",
        ],
        "match_status": ["Played", "Played", "Played", "Played", "Played", "Played", "Played", "Played"],
        "home_team": [
            "Paris Saint-Germain",
            "Arsenal",
            "Paris Saint-Germain",
            "France",
            "Senegal",
            "FC Annecy",
            "Rangers",
            "Paris Saint-Germain",
        ],
        "away_team": [
            "AS Roma",
            "Chelsea",
            "AS Roma",
            "Germany",
            "Guinea",
            "USL Dunkerque",
            "FC Annecy",
            "Paris Saint-Germain",
        ],
        "home_team_id": [
            "opta_t_psg",
            "opta_t_ars",
            "opta_t_psg",
            "opta_t_fra",
            "opta_t_sen",
            "opta_t_annecy",
            "opta_t_rangers_ambig",
            "opta_t_psg",
        ],
        "away_team_id": [
            "opta_t_roma",
            "opta_t_che",
            "opta_t_roma",
            "opta_t_ger",
            "opta_t_gui",
            "opta_t_dunkerque",
            "opta_t_annecy",
            "opta_t_psg",
        ],
        "home_score": ["2", "3", "1", "1", "0", "1", "2", "1"],
        "away_score": ["2", "1", "0", "0", "0", "0", "1", "1"],
        "home_score_ht": ["1", "2", "0", "1", "0", "1", "1", "0"],
        "away_score_ht": ["1", "0", "0", "0", "0", "0", "0", "0"],
        "competition": [
            "UCL",
            "EPL",
            "UCL",
            "UEFA_Euros",
            "AFCON",
            "Ligue_1",
            "Intl_Friendlies",
            "Ligue_1",
        ],
        "season": [
            "2025-2026",
            "2025-2026",
            "2020-2021",
            "2020",
            "2021",
            "2025-2026",
            "2025-2026",
            "2025-2026",
        ],
        "venue_id": ["v1", "v2", "v1", "v3", "v4", "v5", "v6", "v1"],
        "venue_name": [
            "Parc des Princes",
            "Emirates Stadium",
            "Parc des Princes",
            "Allianz Arena",
            "Kouekong Stadium",
            "Parc des Sports",
            "Neutral Park",
            "Parc des Princes",
        ],
        "venue_latitude": [48.8414, 51.5549, 48.8414, 48.2188, 5.47, 45.91, None, 48.8414],
        "venue_longitude": [2.2530, -0.1084, 2.2530, 11.6247, 10.42, 6.12, None, 2.2530],
        "venue_neutral": [False, False, False, True, True, False, True, False],
        "local_date": ["2025-11-25", "2025-11-26", "2021-05-01", "2021-06-15", "2022-01-14", "2025-11-27", "2025-11-27", "2025-11-27"],
        "local_time": ["21:00:00", "20:00:00", "21:00:00", "21:00:00", "14:00:00", "19:00:00", "18:00:00", "21:00:00"],
        "match_week": ["5", "12", "10", "1", "2", "13", None, "14"],
        "coverage_level": ["15", "15", "15", "15", "13", "15", "13", "15"],
        "var": ["yes", "yes", "yes", "yes", "yes", "yes", None, "yes"],
        "referee_id": ["ref_1", "ref_2", "ref_1", "ref_3", "ref_4", "ref_5", None, "ref_1"],
        "referee_name": ["Clement Turpin", "Michael Oliver", "Clement Turpin", "Carlos del Cerro", "Bamlak Tessema", "Francois Letexier", None, "Clement Turpin"],
        "attendance": [47926.0, 60260.0, 0.0, 14000.0, 5000.0, 12500.0, float("nan"), 47000.0],
        "match_officials_json": [None, None, None, None, None, None, None, None],
    })
    assets.append(_asset_entry("opta-latest", fixtures))

    # --- A. opta_players.parquet (14 columns) ---
    players = _write_parquet(opta_dir, "opta_players.parquet", {
        "player_id": ["opta_p_dembele", "opta_p_dybala", "opta_p_saka", "opta_p_new_fr", "opta_p_dob_match"],
        "player_name": ["Ousmane Dembele", "Paulo Dybala", "Bukayo Saka", "Lucas Nouveau", "Vitinha Ferreira"],
        "first_name": ["Ousmane", "Paulo", "Bukayo", "Lucas", "Vitor"],
        "last_name": ["Dembele", "Dybala", "Saka", "Nouveau", "Ferreira"],
        "dob": [date(1997, 5, 15), date(1993, 11, 15), date(2001, 9, 5), date(2003, 3, 10), date(2000, 2, 13)],
        "dob_source": ["opta", "opta", "opta", "opta", "opta"],
        "nationality": ["FRA", "ARG", "ENG", "FRA", "POR"],
        "nationality_source": ["opta", "opta", "opta", "opta", "opta"],
        "height_cm": [178.0, 177.0, 178.0, 182.0, 172.0],
        "height_source": ["opta", "opta", "opta", "opta", "opta"],
        "n_matches": [200, 250, 180, 40, 150],
        "first_match_date": ["2021-08-15"] * 5,
        "last_match_date": ["2025-11-27"] * 5,
        "built_at": ["2026-11-28T14:18:30Z"] * 5,
    })
    assets.append(_asset_entry("opta-latest", players))

    # --- A. squads.parquet (7 columns) ---
    squads = _write_parquet(opta_dir, "squads.parquet", {
        "player_id": ["opta_p_dembele", "opta_p_new_fr"],
        "team": ["Paris Saint-Germain", "FC Annecy"],
        "team_id": ["opta_t_psg", "opta_t_annecy"],
        "league": ["Ligue_1", "Ligue_1"],
        "position": ["Striker", "Midfielder"],
        "season": ["2025-2026", "2025-2026"],
        "build_id": ["b1", "b1"],
    })
    assets.append(_asset_entry("opta-latest", squads))

    # --- B. opta_lineups.parquet (25 columns) ---
    lineups = _write_parquet(opta_dir, "opta_lineups.parquet", {
        "match_id": ["opta_m_psg_roma", "opta_m_psg_roma", "opta_m_ars_che", "opta_m_new_clubs", "opta_m_old_2020"],
        "match_date": ["2025-11-25", "2025-11-25", "2025-11-26", "2025-11-27", "2021-05-01"],
        "player_id": ["opta_p_dembele", "opta_p_dybala", "opta_p_saka", "opta_p_new_fr", "opta_p_dembele"],
        "player_name": ["Ousmane Dembele", "Paulo Dybala", "Bukayo Saka", "Lucas Nouveau", "Ousmane Dembele"],
        "team_id": ["opta_t_psg", "opta_t_roma", "opta_t_ars", "opta_t_annecy", "opta_t_psg"],
        "team_name": ["Paris Saint-Germain", "AS Roma", "Arsenal", "FC Annecy", "Paris Saint-Germain"],
        "team_position": ["home", "away", "home", "home", "home"],
        "position": ["Striker", "Attacking Midfielder", "Striker", "Midfielder", "Striker"],
        "position_side": ["Right", "Centre", "Right", "Centre", "Right"],
        "formation_place": ["9", "10", "7", "8", "9"],
        "shirt_number": [10.0, 21.0, 7.0, 8.0, 10.0],
        "is_starter": [True, True, True, True, True],
        "minutes_played": [90.0, 82.0, 90.0, 90.0, 90.0],
        "sub_on_minute": [float("nan"), float("nan"), float("nan"), float("nan"), float("nan")],
        "sub_off_minute": [float("nan"), 82.0, float("nan"), float("nan"), float("nan")],
        "competition": ["UCL", "UCL", "EPL", "Ligue_1", "UCL"],
        "season": ["2025-2026", "2025-2026", "2025-2026", "2025-2026", "2020-2021"],
        "sub_position": [None, None, None, None, None],
        "captain": [False, True, True, False, False],
        "known_name": ["O. Dembele", "P. Dybala", "B. Saka", "L. Nouveau", "O. Dembele"],
        "short_first_name": ["O.", "P.", "B.", "L.", "O."],
        "short_last_name": ["Dembele", "Dybala", "Saka", "Nouveau", "Dembele"],
        "team_average_age": [25.4, 27.1, 24.8, 23.5, 26.0],
        "team_kit_json": [None] * 5,
        "team_official_json": ['{"name":"Luis Enrique"}', '{"name":"Claudio Ranieri"}', '{"name":"Mikel Arteta"}', None, None],
    })
    assets.append(_asset_entry("opta-latest", lineups))

    # --- B. opta_events.parquet (16 columns) ---
    events = _write_parquet(opta_dir, "opta_events.parquet", {
        "match_id": ["opta_m_psg_roma", "opta_m_psg_roma", "opta_m_ars_che"],
        "event_type": ["goal", "yellow card", "goal"],
        "minute": [23.0, 61.0, 15.0],
        "second": [12.0, 4.0, 30.0],
        "team_id": ["opta_t_psg", "opta_t_roma", "opta_t_ars"],
        "player_id": ["opta_p_dembele", "opta_p_dybala", "opta_p_saka"],
        "player_name": ["Ousmane Dembele", "Paulo Dybala", "Bukayo Saka"],
        "player_on_id": [None, None, None],
        "player_on_name": [None, None, None],
        "player_off_id": [None, None, None],
        "player_off_name": [None, None, None],
        "assist_player_id": [None, None, None],
        "assist_player_name": [None, None, None],
        "competition": ["UCL", "UCL", "EPL"],
        "season": ["2025-2026", "2025-2026", "2025-2026"],
        "sub_reason": [None, None, None],
    })
    assets.append(_asset_entry("opta-latest", events))

    # --- B. opta_shot_events.parquet (24 columns) ---
    shot_events = _write_parquet(opta_dir, "opta_shot_events.parquet", {
        "match_id": ["opta_m_psg_roma", "opta_m_psg_roma", "opta_m_ars_che"],
        "event_id": [1001, 1002, 2001],
        "player_id": ["opta_p_dembele", "opta_p_dybala", "opta_p_saka"],
        "player_name": ["Ousmane Dembele", "Paulo Dybala", "Bukayo Saka"],
        "team_id": ["opta_t_psg", "opta_t_roma", "opta_t_ars"],
        "minute": [23.0, 41.0, 15.0],
        "second": [12.0, 50.0, 30.0],
        "x": [89.5, 84.0, 91.2],
        "y": [48.2, 52.5, 44.1],
        "outcome": [1.0, 1.0, 1.0],
        "is_goal": [True, False, True],
        "type_id": [16.0, 15.0, 16.0],
        "body_part": ["LeftFoot", "LeftFoot", "RightFoot"],
        "situation": ["OpenPlay", "FromCorner", "OpenPlay"],
        "big_chance": [True, False, True],
        "competition": ["UCL", "UCL", "EPL"],
        "season": ["2025-2026", "2025-2026", "2025-2026"],
        "xg": [0.42, 0.11, 0.35],
        "goalmouth_y": [51.2, 49.0, 53.1],
        "goalmouth_z": [12.5, 22.0, 8.4],
        "xgot": [0.68, 0.19, 0.55],
        "is_own_goal": [False, False, False],
        "is_blocked": [False, False, False],
        "thin_feed": [False, False, False],
    })
    assets.append(_asset_entry("opta-latest", shot_events))

    # --- B. opta_shots.parquet (29 columns) ---
    shots_agg = _write_parquet(opta_dir, "opta_shots.parquet", {
        "match_id": ["opta_m_psg_roma", "opta_m_ars_che"],
        "player_id": ["opta_p_dembele", "opta_p_saka"],
        "player_name": ["Ousmane Dembele", "Bukayo Saka"],
        "team_id": ["opta_t_psg", "opta_t_ars"],
        "team_name": ["Paris Saint-Germain", "Arsenal"],
        "position": ["Striker", "Striker"],
        "minutes_played": [90, 90],
        "total_shots": [4, 3],
        "shots_on_target": [2, 2],
        "shots_off_target": [1, 1],
        "shots_blocked": [1, 0],
        "shots_inside_box": [3, 2],
        "shots_outside_box": [1, 1],
        "shots_box_centre": [2, 1],
        "shots_box_left": [0, 0],
        "shots_box_right": [1, 1],
        "shots_right_foot": [1, 2],
        "shots_left_foot": [3, 1],
        "shots_header": [0, 0],
        "goals": [1, 1],
        "goals_inside_box": [1, 1],
        "shots_open_play": [4, 3],
        "shots_corner": [0, 0],
        "shots_penalty": [0, 0],
        "big_chance_created": [2, 1],
        "big_chance_missed": [1, 0],
        "big_chance_scored": [1, 1],
        "competition": ["UCL", "EPL"],
        "season": ["2025-2026", "2025-2026"],
    })
    assets.append(_asset_entry("opta-latest", shots_agg))

    # --- B. opta_player_stats.parquet (core + extra Opta columns) ---
    player_stats = _write_parquet(opta_dir, "opta_player_stats.parquet", {
        "match_id": ["opta_m_psg_roma", "opta_m_psg_roma", "opta_m_ars_che", "opta_m_new_clubs"],
        "match_date": ["2025-11-25", "2025-11-25", "2025-11-26", "2025-11-27"],
        "match_description": ["PSG vs Roma", "PSG vs Roma", "Arsenal vs Chelsea", "Annecy vs Dunkerque"],
        "player_id": ["opta_p_dembele", "opta_p_dybala", "opta_p_saka", "opta_p_new_fr"],
        "player_name": ["Ousmane Dembele", "Paulo Dybala", "Bukayo Saka", "Lucas Nouveau"],
        "first_name": ["Ousmane", "Paulo", "Bukayo", "Lucas"],
        "last_name": ["Dembele", "Dybala", "Saka", "Nouveau"],
        "shirt_number": [10.0, 21.0, 7.0, 8.0],
        "position": ["Striker", "Attacking Midfielder", "Striker", "Midfielder"],
        "position_side": ["Right", "Centre", "Right", "Centre"],
        "formation_place": ["9", "10", "7", "8"],
        "team_id": ["opta_t_psg", "opta_t_roma", "opta_t_ars", "opta_t_annecy"],
        "team_name": ["Paris Saint-Germain", "AS Roma", "Arsenal", "FC Annecy"],
        "team_position": ["home", "away", "home", "home"],
        "team_formation": ["433", "352", "433", "442"],
        "home_score": [2.0, 2.0, 3.0, 1.0],
        "away_score": [2.0, 2.0, 1.0, 0.0],
        "competition": ["UCL", "UCL", "EPL", "Ligue_1"],
        "season": ["2025-2026", "2025-2026", "2025-2026", "2025-2026"],
        "minsPlayed": [90.0, 82.0, 90.0, 90.0],
        "goals": [1.0, 0.0, 1.0, 1.0],
        "goalAssist": [1.0, 1.0, 0.0, 0.0],
        "totalScoringAtt": [4.0, 2.0, 3.0, 2.0],
        "ontargetScoringAtt": [2.0, 1.0, 2.0, 1.0],
        "accuratePass": [45.0, 38.0, 41.0, 52.0],
        "totalPass": [52.0, 44.0, 48.0, 60.0],
        "touches": [72.0, 61.0, 65.0, 74.0],
        "touchesInOppBox": [9.0, 5.0, 8.0, 3.0],
        "carries": [28.0, 19.0, 24.0, 31.0],
        "progressiveCarries": [7.0, 4.0, 6.0, 5.0],
        "possWonAtt3rd": [3.0, 1.0, 2.0, 2.0],
        "penAreaEntries": [6.0, 3.0, 5.0, 4.0],
        "bigChanceCreated": [2.0, 1.0, 1.0, 1.0],
        "totalCrossNocorner": [3.0, 2.0, 4.0, 1.0],
        "yellowCard": [0.0, 1.0, 0.0, 0.0],
        "dob_raw": [None] * 4,
        "sub_position": [None] * 4,
        "captain": [False, True, True, False],
        "known_name": ["O. Dembele", "P. Dybala", "B. Saka", "L. Nouveau"],
        "short_first_name": ["O.", "P.", "B.", "L."],
        "short_last_name": ["Dembele", "Dybala", "Saka", "Nouveau"],
    })
    assets.append(_asset_entry("opta-latest", player_stats))

    # --- B. opta_xmetrics_bymatch.parquet ---
    xmetrics = _write_parquet(opta_dir, "opta_xmetrics_bymatch.parquet", {
        "player_id": ["opta_p_dembele", "opta_p_saka"],
        "team_id": ["opta_t_psg", "opta_t_ars"],
        "match_id": ["opta_m_psg_roma", "opta_m_ars_che"],
        "player_name": ["Ousmane Dembele", "Bukayo Saka"],
        "team_name": ["Paris Saint-Germain", "Arsenal"],
        "competition": ["UCL", "EPL"],
        "league": ["UCL", "EPL"],
        "season": ["2025-2026", "2025-2026"],
        "minutes": [90.0, 90.0],
        "xg": [0.64, 0.51],
        "npxg": [0.64, 0.51],
        "xgot": [0.71, 0.58],
        "xa": [0.33, 0.27],
        "gsaa": [float("nan"), float("nan")],
        "xgot_faced": [float("nan"), float("nan")],
        "sum_xpass": [43.2, 39.8],
        "xpass_overperformance": [1.8, 1.2],
        "placement_added": [0.07, 0.07],
        "chains_involved": [14, 12],
        "chain_xg": [1.12, 0.94],
        "aerial_woe": [0.05, -0.02],
    })
    assets.append(_asset_entry("opta-latest", xmetrics))

    # --- C. events_UCL.parquet (int64) & events_EPL.parquet (double integer cols + NaN, PN-22) ---
    events_ucl = _write_parquet(opta_dir, "events_UCL.parquet", {
        "match_id": ["opta_m_psg_roma", "opta_m_psg_roma", "opta_m_old_2020"],
        "event_id": [1001, 1002, 9999],
        "type_id": [1, 16, 1],
        "player_id": ["opta_p_dembele", "opta_p_dembele", "opta_p_dembele"],
        "player_name": ["Ousmane Dembele", "Ousmane Dembele", "Ousmane Dembele"],
        "team_id": ["opta_t_psg", "opta_t_psg", "opta_t_psg"],
        "minute": [22, 23, 10],
        "second": [55, 12, 5],
        "x": [65.0, 89.5, 50.0],
        "y": [40.0, 48.2, 50.0],
        "end_x": [89.5, float("nan"), 60.0],
        "end_y": [48.2, float("nan"), 50.0],
        "outcome": [1, 1, 1],
        "period_id": [1, 1, 1],
        "qualifier_json": ['{"140":"89.5"}', '{"212":"1"}', "{}"],
        "competition": ["UCL", "UCL", "UCL"],
        "season": ["2025-2026", "2025-2026", "2020-2021"],
    })
    assets.append(_asset_entry("opta-latest", events_ucl))

    events_epl_schema = pa.schema([
        ("match_id", pa.string()),
        ("event_id", pa.float64()),
        ("type_id", pa.float64()),
        ("player_id", pa.string()),
        ("player_name", pa.string()),
        ("team_id", pa.string()),
        ("minute", pa.float64()),
        ("second", pa.float64()),
        ("x", pa.float64()),
        ("y", pa.float64()),
        ("end_x", pa.float64()),
        ("end_y", pa.float64()),
        ("outcome", pa.float64()),
        ("period_id", pa.float64()),
        ("qualifier_json", pa.string()),
        ("competition", pa.string()),
        ("season", pa.string()),
    ])
    events_epl = _write_parquet(opta_dir, "events_EPL.parquet", {
        "match_id": ["opta_m_ars_che"],
        "event_id": [2001.0],
        "type_id": [16.0],
        "player_id": ["opta_p_saka"],
        "player_name": ["Bukayo Saka"],
        "team_id": ["opta_t_ars"],
        "minute": [15.0],
        "second": [30.0],
        "x": [91.2],
        "y": [44.1],
        "end_x": [float("nan")],
        "end_y": [float("nan")],
        "outcome": [1.0],
        "period_id": [1.0],
        "qualifier_json": ['{"15":"1"}'],
        "competition": ["EPL"],
        "season": ["2025-2026"],
    }, schema=events_epl_schema)
    assets.append(_asset_entry("opta-latest", events_epl))

    # --- D. fbref-latest (frozen 2021-2026) ---
    fb_meta = _write_parquet(fbref_dir, "metadata.parquet", {
        "fbref_id": ["fb_ars_che", "fb_old_2020"],
        "match_url": ["https://fbref.com/m/ars_che", "https://fbref.com/m/old"],
        "match_date": ["2025-11-26", "2020-12-01"],
        "home_team": ["Arsenal", "Arsenal"],
        "away_team": ["Chelsea", "Chelsea"],
        "home_score": [3.0, 1.0],
        "away_score": [1.0, 0.0],
        "home_team_id": ["fb_t_ars", "fb_t_ars"],
        "away_team_id": ["fb_t_che", "fb_t_che"],
        "league": ["ENG", "ENG"],
        "season": ["2025-2026", "2020-2021"],
    })
    fb_summary = _write_parquet(fbref_dir, "summary.parquet", {
        "fbref_id": ["fb_ars_che"],
        "player": ["Bukayo Saka"],
        "number": ["7"],
        "pos": ["RW"],
        "min": ["90"],
        "gls": ["1"],
        "ast": ["0"],
        "sh": ["3"],
        "so_t": ["2"],
        "touches": ["65"],
        "x_g": ["0.38"],
        "npx_g": ["0.38"],
        "x_ag": ["0.29"],
        "sca": ["5"],
        "gca": ["1"],
        "cmp": ["41"],
        "att": ["48"],
        "prg_p": ["7"],
        "carries": ["24"],
        "prg_c": ["6"],
        "team": ["Arsenal"],
        "is_home": [True],
        "league": ["ENG"],
        "season": ["2025-2026"],
    })
    fb_passing = _write_parquet(fbref_dir, "passing.parquet", {
        "fbref_id": ["fb_ars_che"],
        "player": ["Bukayo Saka"],
        "team": ["Arsenal"],
        "is_home": [True],
        "tot_dist": ["680"],
        "prg_dist": ["215"],
        "cmp_2": ["20"],
        "att_2": ["22"],
        "cmp_3": ["15"],
        "att_3": ["18"],
        "cmp_4": ["6"],
        "att_4": ["8"],
        "x_a": ["0.25"],
        "kp": ["4"],
        "x1_3": ["5"],
        "ppa": ["3"],
        "crs_pa": ["2"],
        "prg_p": ["7"],
        "league": ["ENG"],
        "season": ["2025-2026"],
    })
    fb_shots = _write_parquet(fbref_dir, "shots.parquet", {
        "fbref_id": ["fb_ars_che"],
        "minute": ["15"],
        "player": ["Bukayo Saka"],
        "squad": ["Arsenal"],
        "x_g": ["0.38"],
        "p_sx_g": ["0.54"],
        "outcome": ["Goal"],
        "distance": ["12"],
        "body_part": ["Right Foot"],
        "notes": [None],
        "player_2": ["Martin Odegaard"],
        "event": ["Pass (Live)"],
        "player_3": [None],
        "event_2": [None],
        "league": ["ENG"],
        "season": ["2025-2026"],
    })
    for p in (fb_meta, fb_summary, fb_passing, fb_shots):
        assets.append(_asset_entry("fbref-latest", p, updated_at="2026-04-18T08:00:00Z"))

    # --- D. understat-latest (frozen 2021-2026) ---
    us_meta = _write_parquet(understat_dir, "understat_metadata.parquet", {
        "understat_id": ["us_ars_che"],
        "match_url": ["https://understat.com/match/us_ars_che"],
        "home_team": ["Arsenal"],
        "away_team": ["Chelsea"],
        "home_team_id": ["us_t_ars"],
        "away_team_id": ["us_t_che"],
        "home_score": [3],
        "away_score": [1],
        "home_xg": [2.41],
        "away_xg": [0.89],
        "match_date": ["2025-11-26"],
        "league": ["EPL"],
        "season": ["2025"],
        "home_shots": [15],
        "away_shots": [8],
        "home_shots_on_target": [7],
        "away_shots_on_target": [3],
        "home_deep": [12],
        "away_deep": [4],
        "home_ppda": [7.8],
        "away_ppda": [13.2],
        "league_code": ["EPL"],
        "season_input": ["2025"],
    })
    us_roster = _write_parquet(understat_dir, "understat_roster.parquet", {
        "id": ["us_r_1"],
        "understat_id": ["us_ars_che"],
        "player_id": ["us_p_saka"],
        "team_id": ["us_t_ars"],
        "player": ["Bukayo Saka"],
        "h_a": ["h"],
        "is_home": [True],
        "position": ["FWR"],
        "time": ["90"],
        "goals": ["1"],
        "own_goals": ["0"],
        "assists": ["0"],
        "shots": ["3"],
        "key_passes": ["4"],
        "x_g": ["0.39"],
        "x_a": ["0.28"],
        "x_g_chain": ["1.15"],
        "x_g_buildup": ["0.48"],
        "yellow_card": ["0"],
        "red_card": ["0"],
        "league_code": ["EPL"],
        "season_input": ["2025"],
    })
    us_shots = _write_parquet(understat_dir, "understat_shots.parquet", {
        "id": ["us_s_1"],
        "understat_id": ["us_ars_che"],
        "match_id": ["us_ars_che"],
        "player_id": ["us_p_saka"],
        "player": ["Bukayo Saka"],
        "h_a": ["h"],
        "is_home": [True],
        "minute": ["15"],
        "result": ["Goal"],
        "x": ["0.91"],
        "y": ["0.44"],
        "x_g": ["0.39"],
        "situation": ["OpenPlay"],
        "shot_type": ["RightFoot"],
        "last_action": ["Pass"],
        "player_assisted": ["Martin Odegaard"],
        "season": ["2025"],
        "league_code": ["EPL"],
        "season_input": ["2025"],
    })
    for p in (us_meta, us_roster, us_shots):
        assets.append(_asset_entry("understat-latest", p, updated_at="2026-04-18T08:01:00Z"))

    return assets


@unittest.skipUnless(
    DSN and psycopg and pa,
    "set VEGA_V2_PANNADATA_E2E_DSN to a disposable local PostgreSQL 18 database with psycopg + pyarrow",
)
class PannaDataNativeE2ETest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        target = urlparse(DSN)
        if target.hostname not in ("localhost", "127.0.0.1", "::1") or not target.path.startswith("/vega_v2_"):
            raise RuntimeError("Disposable local vega_v2_* database required")
        cls.db = psycopg.connect(DSN, autocommit=True)
        cls.db.execute("DROP SCHEMA IF EXISTS api, ops, agg, core CASCADE")
        from vega.store import migrate
        migrate(cls.db)

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "db"):
            cls.db.execute("RESET ROLE")
            cls.db.execute("DROP SCHEMA IF EXISTS api, ops, agg, core CASCADE")
            cls.db.close()

    def _reset_data(self):
        self.db.execute("RESET ROLE")
        self.db.execute("DROP SCHEMA IF EXISTS api, ops, agg, core CASCADE")
        from vega.store import migrate
        migrate(self.db)

    def _seed_pitchapi_world(self):
        """Seed PitchAPI competitions, teams, players, matches, and two homonymous Rangers clubs."""
        from vega.store import Store

        store = Store(self.db)
        with self.db.transaction():
            store.season("2025/2026")
            store.season("2021/2022")
            # Countries
            for code, fr in (("FRA", "France"), ("ENG", "Angleterre"), ("ITA", "Italie"), ("SCO", "Écosse"), ("CHL", "Chili"), ("SEN", "Sénégal")):
                self.db.execute("INSERT INTO core.countries(code, name_fr) VALUES (%s, %s) ON CONFLICT DO NOTHING", (code, fr))
            # Competitions
            c_ucl = store.entity("competition", "l_ucl001", {"name": "Champions League", "kind": "cup", "tier": 1})
            c_epl = store.entity("competition", "l_epl001", {"name": "Premier League", "country_code": "ENG", "kind": "league", "tier": 1})
            c_l1 = store.entity("competition", "l_lig101", {"name": "Ligue 1", "country_code": "FRA", "kind": "league", "tier": 1})
            ed_ucl, _ = store.edition(c_ucl, "2025/2026")
            ed_epl, _ = store.edition(c_epl, "2025/2026")
            store.edition(c_l1, "2025/2026")

            # Teams (note PitchAPI spellings differ slightly from Opta!)
            t_psg = store.entity("team", "t_psg001", {"name": "PSG", "country_code": "FRA", "is_national": False})
            t_roma = store.entity("team", "t_rom001", {"name": "Roma", "country_code": "ITA", "is_national": False})
            t_ars = store.entity("team", "t_ars001", {"name": "Arsenal FC", "country_code": "ENG", "is_national": False})
            t_che = store.entity("team", "t_che001", {"name": "Chelsea FC", "country_code": "ENG", "is_national": False})
            # Two different clubs both named "Rangers" in different countries (for PN-14 ambiguity!)
            t_rangers_sco = store.entity("team", "t_rng001", {"name": "Rangers", "country_code": "SCO", "is_national": False})
            t_rangers_chl = store.entity("team", "t_rng002", {"name": "Rangers", "country_code": "CHL", "is_national": False})

            # Players
            p_dembele = store.entity("player", "p_dem001", {"name": "O. Dembélé", "shirt_number": 10})
            p_dybala = store.entity("player", "p_dyb001", {"name": "P. Dybala", "shirt_number": 21})
            p_saka = store.entity("player", "p_sak001", {"name": "Bukayo Saka", "shirt_number": 7})
            # Player matched globally by DOB + name (not in PitchAPI match lineup)
            p_vitinha = store.entity("player", "p_vit001", {"name": "Vitinha Ferreira", "birth_date": date(2000, 2, 13)})

            # Existing PitchAPI matches (PSG-Roma has NULL HT score; Arsenal-Chelsea has final score)
            m_psg_roma = self.db.execute(
                """INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id,
                                            home_score, away_score, source)
                   VALUES (%s, 2025, '2025-11-25', 'finished', %s, %s, 2, 2, 'pitchapi') RETURNING id""",
                (ed_ucl, t_psg, t_roma),
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id) VALUES ('match','pitchapi','m_psg001',%s)",
                (m_psg_roma,),
            )
            self.db.execute("INSERT INTO core.match_coverage(season_id, match_id) VALUES (2025, %s)", (m_psg_roma,))

            m_ars_che = self.db.execute(
                """INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id,
                                            home_score, away_score, source)
                   VALUES (%s, 2025, '2025-11-26', 'finished', %s, %s, 3, 1, 'pitchapi') RETURNING id""",
                (ed_epl, t_ars, t_che),
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id) VALUES ('match','pitchapi','m_ars001',%s)",
                (m_ars_che,),
            )
            self.db.execute("INSERT INTO core.match_coverage(season_id, match_id) VALUES (2025, %s)", (m_ars_che,))

            # Seed PitchAPI lineups on both matches so player matching can corroborate via match + team + shirt
            for mid, team, player, shirt in (
                (m_psg_roma, t_psg, p_dembele, 10),
                (m_psg_roma, t_roma, p_dybala, 21),
                (m_ars_che, t_ars, p_saka, 7),
            ):
                self.db.execute(
                    "INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025, %s, %s, %s, true) ON CONFLICT DO NOTHING",
                    (mid, team, "home" if team in (t_psg, t_ars) else "away"),
                )
                self.db.execute(
                    "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025, %s, %s, %s, true, %s)",
                    (mid, team, player, shirt),
                )
                self.db.execute(
                    "INSERT INTO ops.family_provenance(match_id, family, provider) VALUES (%s, 'lineups', 'pitchapi') ON CONFLICT DO NOTHING",
                    (mid,),
                )

            return {
                "ed_ucl": ed_ucl,
                "ed_epl": ed_epl,
                "t_psg": t_psg,
                "t_roma": t_roma,
                "t_ars": t_ars,
                "t_che": t_che,
                "t_rangers_sco": t_rangers_sco,
                "t_rangers_chl": t_rangers_chl,
                "p_dembele": p_dembele,
                "p_dybala": p_dybala,
                "p_saka": p_saka,
                "p_vitinha": p_vitinha,
                "m_psg_roma": m_psg_roma,
                "m_ars_che": m_ars_che,
            }

    def test_PN01_to_PN05_schema_partitions_and_roles(self):
        self._reset_data()
        # PN-01: enum values opta, fbref, understat present
        enums = {
            r[0]
            for r in self.db.execute(
                "SELECT e.enumlabel FROM pg_enum e JOIN pg_type t ON t.oid=e.enumtypid JOIN pg_namespace n ON n.oid=t.typnamespace WHERE n.nspname='core' AND t.typname='provider'"
            )
        }
        self.assertTrue({"opta", "fbref", "understat"} <= enums)

        # PN-03: zero json/jsonb columns in any of the new 188 tables
        new_tables = (
            "panna_sync_state", "identity_review", "family_provenance",
            "match_actions", "opta_player_match_extra", "opta_player_xmetrics",
            "opta_shot_aggregates", "opta_lineup_details",
            "fbref_player_match_stats", "fbref_shots",
            "understat_match_stats", "understat_player_match_stats", "understat_shots",
        )
        bad_cols = self.db.execute(
            "SELECT table_schema, table_name, column_name, data_type FROM information_schema.columns WHERE table_schema IN ('core','agg','ops') AND table_name = ANY(%s) AND data_type IN ('json','jsonb')",
            (list(new_tables),),
        ).fetchall()
        self.assertEqual(bad_cols, [], f"Forbidden JSON/JSONB columns found: {bad_cols}")

        # PN-04: new partitioned tables automatically get partitions via core.ensure_season_partitions
        self.db.execute("SET ROLE vega_collect")
        try:
            with self.db.transaction():
                self.db.execute("SELECT core.ensure_season_partitions(2028)")
            parts = {
                r[0]
                for r in self.db.execute(
                    "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='core' AND c.relname LIKE '%_s2028'"
                )
            }
            for expected in (
                "match_actions_s2028",
                "opta_player_match_extra_s2028",
                "opta_player_xmetrics_s2028",
                "opta_shot_aggregates_s2028",
                "opta_lineup_details_s2028",
                "fbref_player_match_stats_s2028",
                "fbref_shots_s2028",
                "understat_match_stats_s2028",
                "understat_player_match_stats_s2028",
                "understat_shots_s2028",
            ):
                self.assertIn(expected, parts)
        finally:
            self.db.execute("RESET ROLE")

        # PN-05: role isolation
        self.db.execute("SET ROLE vega_calc")
        try:
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.match_actions").fetchone()[0], 0)
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                with self.db.transaction():
                    self.db.execute(
                        "INSERT INTO ops.panna_sync_state(release_tag, asset_name) VALUES ('opta-latest','x.parquet')"
                    )
        finally:
            self.db.execute("RESET ROLE")

        self.db.execute("SET ROLE vega_read")
        try:
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                with self.db.transaction():
                    self.db.execute("SELECT 1 FROM core.match_actions")
        finally:
            self.db.execute("RESET ROLE")

    def test_PN06_to_PN26_full_e2e_reconciliation_ingestion_guards_replay_and_resume(self):
        self._reset_data()
        seed = self._seed_pitchapi_world()

        from vega.normalize import EntityRef, NormalizedFamily
        from vega.panna.sync import run_sync
        from vega.store import Store

        with tempfile.TemporaryDirectory(prefix="vega-panna-e2e-") as tmp:
            root = Path(tmp)
            catalog = _build_fixture_catalog(root)

            # Run full sync as vega_collect (the exact production role!)
            self.db.execute("SET ROLE vega_collect")
            try:
                summary = run_sync(self.db, assets=catalog, scratch_dir=root / "scratch")
            finally:
                self.db.execute("RESET ROLE")

            self.assertEqual(summary["errors"], 0, summary)

            # --- PN-12: Existing clubs linked with ONE Vega ID, Opta canonical name promoted, PitchAPI spelling kept ---
            psg_opta_id = self.db.execute(
                "SELECT entity_id FROM core.provider_ids WHERE entity_type='team' AND provider='opta' AND provider_key='opta_t_psg'"
            ).fetchone()
            self.assertEqual(psg_opta_id, (seed["t_psg"],))
            self.assertEqual(
                self.db.execute("SELECT name FROM core.teams WHERE id=%s", (seed["t_psg"],)).fetchone()[0],
                "Paris Saint-Germain",
            )
            self.assertTrue(
                self.db.execute(
                    "SELECT 1 FROM core.entity_names WHERE entity_type='team' AND entity_id=%s AND name='PSG' AND kind='source_spelling'",
                    (seed["t_psg"],),
                ).fetchone()
            )
            ars_opta_id = self.db.execute(
                "SELECT entity_id FROM core.provider_ids WHERE entity_type='team' AND provider='opta' AND provider_key='opta_t_ars'"
            ).fetchone()
            self.assertEqual(ars_opta_id, (seed["t_ars"],))

            # --- PN-13 & PN-17: Truly new Opta-only clubs & match created automatically ---
            annecy_id = self.db.execute(
                "SELECT entity_id FROM core.provider_ids WHERE entity_type='team' AND provider='opta' AND provider_key='opta_t_annecy'"
            ).fetchone()
            self.assertIsNotNone(annecy_id)
            self.assertRegex(
                self.db.execute("SELECT api.public_id('team', %s)", (annecy_id[0],)).fetchone()[0],
                r"^t_v\d{7}$",
            )
            new_mid = self.db.execute(
                "SELECT entity_id FROM core.provider_ids WHERE entity_type='match' AND provider='opta' AND provider_key='opta_m_new_clubs'"
            ).fetchone()
            self.assertIsNotNone(new_mid)

            # --- PN-10: PitchAPI later discovers FC Annecy -> attaches to the SAME Vega team_id (no duplicate!) ---
            self.db.execute("SET ROLE vega_collect")
            try:
                store = Store(self.db)
                with self.db.transaction():
                    pitch_annecy = store.entity("team", "t_ann001", {"name": "Annecy", "country_code": "FRA", "is_national": False})
                self.assertEqual(pitch_annecy, annecy_id[0])
                # Opta canonical name preserved even after PitchAPI links
                self.assertEqual(
                    self.db.execute("SELECT name FROM core.teams WHERE id=%s", (annecy_id[0],)).fetchone()[0],
                    "FC Annecy",
                )
            finally:
                self.db.execute("RESET ROLE")

            # --- PN-14: Ambiguous Rangers quarantined, ZERO duplicate created ---
            self.assertIsNone(
                self.db.execute(
                    "SELECT entity_id FROM core.provider_ids WHERE entity_type='team' AND provider='opta' AND provider_key='opta_t_rangers_ambig'"
                ).fetchone()
            )
            ambig = self.db.execute(
                "SELECT status, candidate_entity_ids FROM ops.identity_review WHERE entity_type='team' AND provider='opta' AND provider_key='opta_t_rangers_ambig'"
            ).fetchone()
            self.assertIsNotNone(ambig)
            self.assertEqual(ambig[0], "pending")
            self.assertEqual(set(ambig[1]), {seed["t_rangers_sco"], seed["t_rangers_chl"]})

            # --- PN-15: Self-match refused & quarantined ---
            self.assertIsNone(
                self.db.execute(
                    "SELECT entity_id FROM core.provider_ids WHERE entity_type='match' AND provider='opta' AND provider_key='opta_m_self'"
                ).fetchone()
            )
            self.assertTrue(
                self.db.execute(
                    "SELECT 1 FROM ops.identity_review WHERE entity_type='match' AND provider='opta' AND provider_key='opta_m_self' AND status='pending'"
                ).fetchone()
            )

            # --- PN-20: Windowing (2020-2021 & Euro 2020 excluded; AFCON 2021 included) ---
            for excluded in ("opta_m_old_2020", "opta_m_euro_2020"):
                self.assertIsNone(
                    self.db.execute(
                        "SELECT 1 FROM core.provider_ids WHERE entity_type='match' AND provider='opta' AND provider_key=%s",
                        (excluded,),
                    ).fetchone(),
                    f"Historical match {excluded} must not be ingested",
                )
            afcon_mid = self.db.execute(
                "SELECT entity_id FROM core.provider_ids WHERE entity_type='match' AND provider='opta' AND provider_key='opta_m_afcon_2021'"
            ).fetchone()
            self.assertIsNotNone(afcon_mid)
            self.assertEqual(
                self.db.execute("SELECT season_id FROM core.matches WHERE id=%s", (afcon_mid[0],)).fetchone()[0],
                2021,
            )

            # --- PN-16: Existing PSG-Roma match enriched by Opta (HT score 1-1, attendance, source='opta') ---
            psg_roma_opta = self.db.execute(
                "SELECT entity_id FROM core.provider_ids WHERE entity_type='match' AND provider='opta' AND provider_key='opta_m_psg_roma'"
            ).fetchone()
            self.assertEqual(psg_roma_opta, (seed["m_psg_roma"],))
            row = self.db.execute(
                "SELECT home_score, away_score, home_score_ht, away_score_ht, attendance, source::text FROM core.matches WHERE id=%s",
                (seed["m_psg_roma"],),
            ).fetchone()
            self.assertEqual(row, (2, 2, 1, 1, 47926, "opta"))

            # --- PN-18 & PN-19: Players linked via match/shirt AND via DOB, enriched with bio, plus new Opta player ---
            self.assertEqual(
                self.db.execute(
                    "SELECT entity_id FROM core.provider_ids WHERE entity_type='player' AND provider='opta' AND provider_key='opta_p_dembele'"
                ).fetchone(),
                (seed["p_dembele"],),
            )
            self.assertEqual(
                self.db.execute(
                    "SELECT birth_date, country_code, height_cm FROM core.players WHERE id=%s",
                    (seed["p_dembele"],),
                ).fetchone(),
                (date(1997, 5, 15), "FRA", 178),
            )
            self.assertEqual(
                self.db.execute(
                    "SELECT entity_id FROM core.provider_ids WHERE entity_type='player' AND provider='opta' AND provider_key='opta_p_dob_match'"
                ).fetchone(),
                (seed["p_vitinha"],),
            )
            new_pid = self.db.execute(
                "SELECT entity_id FROM core.provider_ids WHERE entity_type='player' AND provider='opta' AND provider_key='opta_p_new_fr'"
            ).fetchone()
            self.assertIsNotNone(new_pid)

            # --- PN-21 & PN-22: All A+B+C tables populated accurately (including double-typed events_EPL & NaN -> NULL) ---
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM core.shots WHERE season_id=2025 AND match_id=%s", (seed["m_psg_roma"],)).fetchone()[0],
                2,
            )
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM core.match_events WHERE season_id=2025 AND match_id=%s", (seed["m_psg_roma"],)).fetchone()[0],
                2,
            )
            pms = self.db.execute(
                "SELECT goals, assists, accurate_passes, accurate_passes_total, xg, xgot, xa FROM core.player_match_stats WHERE season_id=2025 AND match_id=%s AND player_id=%s",
                (seed["m_psg_roma"], seed["p_dembele"]),
            ).fetchone()
            self.assertEqual(pms[:4], (1, 1, 45, 52))
            self.assertAlmostEqual(pms[4], 0.64, places=2)
            self.assertAlmostEqual(pms[5], 0.71, places=2)
            self.assertAlmostEqual(pms[6], 0.33, places=2)

            # Extra Opta stats (poss_won_att3rd, pen_area_entries) stored in core.opta_player_match_extra
            extra = self.db.execute(
                "SELECT poss_won_att3rd, pen_area_entries FROM core.opta_player_match_extra WHERE season_id=2025 AND match_id=%s AND player_id=%s",
                (seed["m_psg_roma"], seed["p_dembele"]),
            ).fetchone()
            self.assertEqual(extra, (3, 6))

            # Team stats aggregated
            tms = self.db.execute(
                "SELECT total_shots, accurate_passes, passes FROM core.team_match_stats WHERE season_id=2025 AND match_id=%s AND team_id=%s AND period='all'",
                (seed["m_psg_roma"], seed["t_psg"]),
            ).fetchone()
            self.assertEqual(tms, (4, 45, 52))

            # Match actions (events_UCL + double-typed events_EPL, NaN -> SQL NULL, 2020-2021 excluded!)
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM core.match_actions WHERE season_id=2025 AND match_id=%s", (seed["m_psg_roma"],)).fetchone()[0],
                2,
            )
            epl_act = self.db.execute(
                "SELECT event_id, type_code, minute, second, end_x, player_id FROM core.match_actions WHERE season_id=2025 AND match_id=%s",
                (seed["m_ars_che"],),
            ).fetchall()
            self.assertEqual(epl_act, [(2001, 16, 15, 30, None, seed["p_saka"])])
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM core.match_actions WHERE season_id < 2021").fetchone()[0],
                0,
            )

            # --- PN-23: Frozen FBref & Understat attached to the SAME Vega match/team/player IDs ---
            fb_row = self.db.execute(
                "SELECT prg_p, carries, prg_c, sca, gca, tot_pass_dist FROM core.fbref_player_match_stats WHERE season_id=2025 AND match_id=%s AND player_id=%s",
                (seed["m_ars_che"], seed["p_saka"]),
            ).fetchone()
            self.assertEqual(fb_row, (7, 24, 6, 5, 1, 680))
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM core.fbref_shots WHERE season_id=2025 AND match_id=%s", (seed["m_ars_che"],)).fetchone()[0],
                1,
            )
            us_m = self.db.execute(
                "SELECT home_xg, away_xg, home_ppda FROM core.understat_match_stats WHERE season_id=2025 AND match_id=%s",
                (seed["m_ars_che"],),
            ).fetchone()
            self.assertAlmostEqual(us_m[0], 2.41, places=2)
            self.assertAlmostEqual(us_m[2], 7.8, places=2)
            us_p = self.db.execute(
                "SELECT xg_chain, xg_buildup FROM core.understat_player_match_stats WHERE season_id=2025 AND match_id=%s AND player_id=%s",
                (seed["m_ars_che"], seed["p_saka"]),
            ).fetchone()
            self.assertAlmostEqual(us_p[0], 1.15, places=2)
            self.assertAlmostEqual(us_p[1], 0.48, places=2)
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM core.understat_shots WHERE season_id=2025 AND match_id=%s", (seed["m_ars_che"],)).fetchone()[0],
                1,
            )

            # --- PN-06..09: PitchAPI Priority Guards (Opta > PitchAPI) ---
            self.db.execute("SET ROLE vega_collect")
            try:
                store = Store(self.db)
                # PN-06: PitchAPI attempts to overwrite PSG-Roma scores & HT scores -> Opta wins!
                pitch_summary = NormalizedFamily(
                    rows={"core.matches": [{
                        "id": "m_psg001",
                        "home_team_id": "t_psg001",
                        "away_team_id": "t_rom001",
                        "match_date": date(2025, 11, 25),
                        "status": "finished",
                        "home_score": 9,
                        "away_score": 9,
                        "home_score_ht": 0,
                        "away_score_ht": 0,
                        "note": "PitchAPI extra note filling NULL",
                    }]},
                    references=[
                        EntityRef("team", "t_psg001", {"name": "PSG"}),
                        EntityRef("team", "t_rom001", {"name": "Roma"}),
                    ],
                )
                store.save_matches(pitch_summary, seed["ed_ucl"], family="summary")
                after_guard = self.db.execute(
                    "SELECT home_score, away_score, home_score_ht, away_score_ht, note, source::text FROM core.matches WHERE id=%s",
                    (seed["m_psg_roma"],),
                ).fetchone()
                self.assertEqual(after_guard, (2, 2, 1, 1, "PitchAPI extra note filling NULL", "opta"))
                # PN-09: PSG name still "Paris Saint-Germain"
                self.assertEqual(
                    self.db.execute("SELECT name FROM core.teams WHERE id=%s", (seed["t_psg"],)).fetchone()[0],
                    "Paris Saint-Germain",
                )

                # PN-07: PitchAPI attempts to overwrite Opta-owned 'shots' with a leased job -> skipped, lease acked!
                lease_token = uuid.uuid4()
                job_id = self.db.execute(
                    """INSERT INTO ops.fetch_jobs(lane, family, entity_type, entity_id, state, lease_until, lease_token)
                       VALUES ('details', 'shots', 'match', %s, 'leased', now() + interval '5 minutes', %s) RETURNING id""",
                    (seed["m_psg_roma"], lease_token),
                ).fetchone()[0]
                pitch_shots = NormalizedFamily(rows={"core.shots": [{"shot_no": 1, "team_id": "t_psg001", "minute": 1, "xg": 0.99}]})
                changed = store.save_family(seed["m_psg_roma"], "shots", pitch_shots, lease=(job_id, lease_token))
                self.assertFalse(changed)
                # Opta's 2 shots remain intact!
                self.assertEqual(
                    self.db.execute("SELECT count(*) FROM core.shots WHERE season_id=2025 AND match_id=%s", (seed["m_psg_roma"],)).fetchone()[0],
                    2,
                )
                # Lease is acknowledged ('done') so worker does not spin
                self.assertEqual(
                    self.db.execute("SELECT state::text FROM ops.fetch_jobs WHERE id=%s", (job_id,)).fetchone()[0],
                    "done",
                )

                # PN-08: PitchAPI writes a non-Opta family ('momentum') on the same match -> succeeds!
                pitch_mom = NormalizedFamily(rows={"core.match_momentum": [{"minute": 10.0, "value": 35.0}]})
                changed_mom = store.save_family(seed["m_psg_roma"], "momentum", pitch_mom)
                self.assertTrue(changed_mom)
                self.assertEqual(
                    self.db.execute("SELECT count(*) FROM core.match_momentum WHERE season_id=2025 AND match_id=%s", (seed["m_psg_roma"],)).fetchone()[0],
                    1,
                )
            finally:
                self.db.execute("RESET ROLE")

            # --- PN-14 resolution: Resolve Rangers ambiguity -> next run applies link automatically ---
            self.db.execute(
                """UPDATE ops.identity_review SET status='linked', resolved_entity_id=%s, resolved_by='hugo', resolved_at=now()
                   WHERE entity_type='team' AND provider='opta' AND provider_key='opta_t_rangers_ambig'""",
                (seed["t_rangers_sco"],),
            )
            self.db.execute("SET ROLE vega_collect")
            try:
                res_summary = run_sync(self.db, assets=catalog, scratch_dir=root / "scratch", force=True)
            finally:
                self.db.execute("RESET ROLE")
            self.assertEqual(res_summary["errors"], 0, res_summary)
            self.assertEqual(
                self.db.execute(
                    "SELECT entity_id FROM core.provider_ids WHERE entity_type='team' AND provider='opta' AND provider_key='opta_t_rangers_ambig'"
                ).fetchone(),
                (seed["t_rangers_sco"],),
            )
            self.assertIsNotNone(
                self.db.execute(
                    "SELECT entity_id FROM core.provider_ids WHERE entity_type='match' AND provider='opta' AND provider_key='opta_m_ambig'"
                ).fetchone()
            )

            # --- PN-24: Idempotent replay on unchanged assets skips everything (0 rows written, 0 revision bumps) ---
            rev_before = self.db.execute("SELECT revision FROM core.matches WHERE id=%s", (seed["m_psg_roma"],)).fetchone()[0]
            self.db.execute("SET ROLE vega_collect")
            try:
                replay = run_sync(self.db, assets=catalog, scratch_dir=root / "scratch")
            finally:
                self.db.execute("RESET ROLE")
            self.assertEqual(replay["rows_written"], 0)
            self.assertEqual(replay["assets_processed"], 0)
            self.assertGreater(replay["assets_skipped"], 0)
            self.assertEqual(
                self.db.execute("SELECT revision FROM core.matches WHERE id=%s", (seed["m_psg_roma"],)).fetchone()[0],
                rev_before,
            )

            # --- PN-25: Simulated interruption & resume via ops.panna_sync_state ---
            self.db.execute("UPDATE ops.panna_sync_state SET status='running', checkpoint='partial' WHERE asset_name='events_EPL.parquet'")
            self.db.execute("SET ROLE vega_collect")
            try:
                resumed = run_sync(self.db, assets=catalog, scratch_dir=root / "scratch")
            finally:
                self.db.execute("RESET ROLE")
            self.assertEqual(resumed["assets_processed"], 1)
            self.assertEqual(
                self.db.execute("SELECT status FROM ops.panna_sync_state WHERE asset_name='events_EPL.parquet'").fetchone()[0],
                "ok",
            )
            # Zero duplicate action rows after resume
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM core.match_actions WHERE season_id=2025 AND match_id=%s", (seed["m_ars_che"],)).fetchone()[0],
                1,
            )

            # --- PN-26: Corrupted Parquet fails cleanly without touching committed rows ---
            bad_file = root / "opta-latest" / "events_Corrupt.parquet"
            bad_file.write_bytes(b"NOT_A_VALID_PARQUET_FILE")
            bad_catalog = list(catalog) + [_asset_entry("opta-latest", bad_file, updated_at="2026-11-29T01:00:00Z")]
            self.db.execute("SET ROLE vega_collect")
            try:
                bad_run = run_sync(self.db, assets=bad_catalog, scratch_dir=root / "scratch")
            finally:
                self.db.execute("RESET ROLE")
            self.assertEqual(bad_run["errors"], 1)
            err_row = self.db.execute(
                "SELECT status, error_code FROM ops.panna_sync_state WHERE asset_name='events_Corrupt.parquet'"
            ).fetchone()
            self.assertEqual(err_row[0], "error")
            self.assertIsNotNone(err_row[1])
            # Existing valid data untouched
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM core.match_actions WHERE season_id=2025 AND match_id=%s", (seed["m_psg_roma"],)).fetchone()[0],
                2,
            )

            # --- PN-33: CLI --mode status serializes PostgreSQL sum(bigint) (Decimal) cleanly ---
            from contextlib import redirect_stdout
            import io
            import json
            from vega.panna.__main__ import main as cli_main
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli_main(["--mode", "status", "--database-url", DSN])
            self.assertEqual(rc, 0)
            status_payload = json.loads(buf.getvalue())
            self.assertTrue(status_payload["sync_state"])
            self.assertIsInstance(status_payload["sync_state"][0]["rows_written"], int)

            # --- PN-34: Deterministic arbitration of pending team reviews + permanent ignore in reconcile_teams ---
            from vega.panna.reconcile import resolve_pending_team_reviews, reconcile_teams
            # Seed 4 ambiguous review cases covering every rule branch:
            self.db.execute("INSERT INTO core.countries(code) VALUES ('SVN'), ('NED') ON CONFLICT DO NOTHING")
            # 1) Curated D1 UEFA club (NK Maribor) with 2 candidates: PitchAPI-bound active id vs unlinked dup
            t_maribor_pitch = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Maribor', 'SVN') RETURNING id").fetchone()[0]
            t_maribor_dup = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('NK Maribor', 'SVN') RETURNING id").fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id) VALUES ('team','pitchapi','p_maribor',%s)",
                (t_maribor_pitch,),
            )
            # 2) Curated CAF club (NEC FC) whose only candidate is European (NED) -> must CREATE, not cross-link!
            t_nec_ned = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('NEC Nijmegen', 'NED') RETURNING id").fetchone()[0]
            # 3) Youth/Reserve Top-10 Euro club -> must CREATE
            # 4) D4+ amateur cup club -> must IGNORE and remain ignored on next reconcile_teams()
            for pkey, pname, cands, ctx in (
                ("4px9dur1rd4l660rv3ro7m6l6", "NK Maribor", [t_maribor_pitch, t_maribor_dup], "comps=Conference_League,Slovenian_Liga; country=SVN"),
                ("7wmoofgmdh15v3hakw2oocw7o", "NEC FC", [t_nec_ned], "comps=CAF_Confederation_Cup; country=?"),
                ("opta_t_psg_u21", "Paris Saint-Germain U21", [seed["t_psg"], t_maribor_dup], "comps=Coupe_de_France; country=FRA"),
                ("opta_t_d7_amateur", "Southall FC", [t_maribor_dup, t_nec_ned], "comps=FA_Cup; country=ENG"),
            ):
                self.db.execute(
                    """INSERT INTO ops.identity_review(entity_type, provider, provider_key, provider_name, candidate_entity_ids, reason, context, status)
                       VALUES ('team', 'opta', %s, %s, %s, 'AMBIGUOUS_TEAM_CANDIDATES', %s, 'pending')""",
                    (pkey, pname, cands, ctx),
                )

            self.db.execute("SET ROLE vega_collect")
            try:
                arb = resolve_pending_team_reviews(self.db)
                self.assertGreaterEqual(arb["linked"], 1)
                self.assertGreaterEqual(arb["created"], 2)
                self.assertGreaterEqual(arb["ignored"], 1)

                # NK Maribor linked to PitchAPI candidate, NOT duplicate
                maribor_linked = self.db.execute(
                    "SELECT entity_id FROM core.provider_ids WHERE entity_type='team' AND provider='opta' AND provider_key='4px9dur1rd4l660rv3ro7m6l6'"
                ).fetchone()
                self.assertEqual(maribor_linked[0], t_maribor_pitch)

                # NEC FC (CAF) created as new distinct club, NOT linked to Dutch NEC Nijmegen
                nec_linked = self.db.execute(
                    "SELECT entity_id FROM core.provider_ids WHERE entity_type='team' AND provider='opta' AND provider_key='7wmoofgmdh15v3hakw2oocw7o'"
                ).fetchone()
                self.assertIsNotNone(nec_linked)
                self.assertNotEqual(nec_linked[0], t_nec_ned)

                # PSG U21 created as distinct youth club
                u21_linked = self.db.execute(
                    "SELECT entity_id FROM core.provider_ids WHERE entity_type='team' AND provider='opta' AND provider_key='opta_t_psg_u21'"
                ).fetchone()
                self.assertIsNotNone(u21_linked)
                self.assertNotEqual(u21_linked[0], seed["t_psg"])

                # Southall FC ignored -> no provider_ids row AND stays skipped on subsequent reconcile_teams()
                self.assertIsNone(
                    self.db.execute(
                        "SELECT entity_id FROM core.provider_ids WHERE entity_type='team' AND provider='opta' AND provider_key='opta_t_d7_amateur'"
                    ).fetchone()
                )
                lmap, tstats = reconcile_teams(
                    self.db,
                    [{"competition": "FA_Cup", "match_date": date(2025, 11, 20), "home_score": 0, "away_score": 3,
                      "home_team_id": "opta_t_d7_amateur", "away_team_id": "opta_t_ars",
                      "home_team": "Southall FC", "away_team": "Arsenal"}],
                    {"ENG", "FRA", "SVN", "NED"},
                )
                self.assertNotIn("opta_t_d7_amateur", lmap)
                self.assertEqual(tstats["auto_created"], 0)

                # --- PN-35: Future sync automatic rules inside reconcile_teams ---
                # 1) Brand-new D7 village club appearing ONLY in FA_Cup -> auto-ignored, NOT created in core.teams
                # 2) Brand-new D7 reserve team (Little Village Reserves) -> parent NOT D1-D3 -> auto-ignored
                # 3) Brand-new Top-10 Euro D1-D3 youth club (Arsenal U21) in FA_Cup -> auto-created (never merged into Arsenal)
                # 4) Future WSL club (Arsenal in WSL) -> never merged into men's Arsenal, auto-created distinct club
                # 5) Future ambiguous D6 club in Coupe_de_France with 2 non-D3 candidates -> auto-ignored
                d6_a = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('US Village', 'FRA') RETURNING id").fetchone()[0]
                d6_b = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('US Village FC', 'FRA') RETURNING id").fetchone()[0]
                future_fixtures = [
                    {"competition": "FA_Cup", "match_date": date(2026, 1, 10), "home_score": 0, "away_score": 4,
                     "home_team_id": "opta_t_future_d7", "away_team_id": "opta_t_ars",
                     "home_team": "Little Village Rovers", "away_team": "Arsenal"},
                    {"competition": "FA_Cup", "match_date": date(2026, 1, 10), "home_score": 0, "away_score": 5,
                     "home_team_id": "opta_t_future_d7_res", "away_team_id": "opta_t_ars",
                     "home_team": "Little Village Reserves", "away_team": "Arsenal"},
                    {"competition": "FA_Cup", "match_date": date(2026, 1, 11), "home_score": 2, "away_score": 1,
                     "home_team_id": "opta_t_future_ars_u21", "away_team_id": "opta_t_che",
                     "home_team": "Arsenal U21", "away_team": "Chelsea"},
                    {"competition": "Coupe_de_France", "match_date": date(2026, 1, 12), "home_score": 0, "away_score": 5,
                     "home_team_id": "opta_t_future_d6_ambig", "away_team_id": "opta_t_psg",
                     "home_team": "US Village", "away_team": "Paris Saint-Germain"},
                    {"competition": "WSL", "match_date": date(2026, 1, 13), "home_score": 3, "away_score": 0,
                     "home_team_id": "opta_t_future_ars_wsl", "away_team_id": "opta_t_che",
                     "home_team": "Arsenal", "away_team": "Chelsea"},
                ]
                lmap2, tstats2 = reconcile_teams(self.db, future_fixtures, {"ENG", "FRA", "SVN", "NED"})
                # D7 village club, D7 reserve club & ambiguous D6 club must be ignored (not created, not pending)
                self.assertNotIn("opta_t_future_d7", lmap2)
                self.assertNotIn("opta_t_future_d7_res", lmap2)
                self.assertNotIn("opta_t_future_d6_ambig", lmap2)
                for ignored_pk in ("opta_t_future_d7", "opta_t_future_d7_res", "opta_t_future_d6_ambig"):
                    st = self.db.execute(
                        "SELECT status FROM ops.identity_review WHERE entity_type='team' AND provider='opta' AND provider_key=%s",
                        (ignored_pk,),
                    ).fetchone()
                    self.assertEqual(st, ("ignored",), ignored_pk)
                # Arsenal U21 & Arsenal WSL must both be auto-created as distinct clubs != men's Arsenal
                self.assertIn("opta_t_future_ars_u21", lmap2)
                self.assertNotEqual(lmap2["opta_t_future_ars_u21"], seed["t_ars"])
                self.assertIn("opta_t_future_ars_wsl", lmap2)
                self.assertNotEqual(lmap2["opta_t_future_ars_wsl"], seed["t_ars"])
                self.assertNotEqual(lmap2["opta_t_future_ars_wsl"], lmap2["opta_t_future_ars_u21"])
                self.assertGreaterEqual(d6_a, 1)
                self.assertGreaterEqual(d6_b, 1)
            finally:
                self.db.execute("RESET ROLE")

    def test_PN36_to_PN40_player_dedup_metrics_and_repair(self):
        """PN-36..PN-40: two-pass global player reconciliation, Opta metric calibration, xmetrics guard, and prod dedup repair."""
        self._reset_data()
        seed = self._seed_pitchapi_world()

        from vega.panna import ingest as panna_ingest
        from vega.panna.reconcile import repair_duplicate_players
        from vega.panna.sync import run_sync
        from vega.store import Store

        store = Store(self.db)
        with self.db.transaction():
            # Seed 3 realistic PitchAPI players with photos, tactical position_id, and calibrated stats:
            # 1) Vítinha (diacritic, photo, DOB, tactical slot 75)
            p_vit = store.entity("player", "p_vit_pa", {
                "name": "Vítinha", "country_code": "POR", "birth_date": date(2000, 2, 13),
                "position_id": 75, "shirt_number": 17, "image_url": "https://cdn.pitchapi.dev/vitinha.webp",
            })
            # 2) Arda Güler (full name, photo, DOB, tactical slot 85) - will only appear in Opta-only cup match!
            p_gul = store.entity("player", "p_gul_pa", {
                "name": "Arda Güler", "country_code": "TUR", "birth_date": date(2005, 2, 25),
                "position_id": 85, "shirt_number": 15, "image_url": "https://cdn.pitchapi.dev/guler.webp",
            })
            # 3) Jorge Resurrección (nickname "Koke" in Opta, NO DOB, tactical slot 65, shirt #6)
            p_kok = store.entity("player", "p_kok_pa", {
                "name": "Jorge Resurrección", "country_code": "ESP",
                "position_id": 65, "shirt_number": 6, "image_url": "https://cdn.pitchapi.dev/koke.webp",
            })
            # 4) Achraf Hakimi (for PN-37 repair test)
            p_hak = store.entity("player", "p_hak_pa", {
                "name": "Achraf Hakimi", "country_code": "MAR", "birth_date": date(1998, 11, 4),
                "position_id": 35, "shirt_number": 2, "image_url": "https://cdn.pitchapi.dev/hakimi.webp",
            })

            # Seed second PitchAPI league match (PSG vs Roma return leg) so Koke has >=2 shared shirt matches
            m_lg1 = seed["m_psg_roma"]
            m_lg2 = self.db.execute(
                """INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id,
                                            home_score, away_score, source)
                   VALUES (%s, 2025, '2025-12-02', 'finished', %s, %s, 3, 0, 'pitchapi') RETURNING id""",
                (seed["ed_ucl"], seed["t_psg"], seed["t_roma"]),
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id) VALUES ('match','pitchapi','m_psg002',%s)",
                (m_lg2,),
            )
            self.db.execute("INSERT INTO core.match_coverage(season_id, match_id) VALUES (2025, %s)", (m_lg2,))

            # Seed PitchAPI lineups & calibrated stats on m_lg1 and m_lg2
            for mid in (m_lg1, m_lg2):
                self.db.execute(
                    "INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025, %s, %s, 'home', true) ON CONFLICT DO NOTHING",
                    (mid, seed["t_psg"]),
                )
                for pid, shirt, pos_id in ((p_vit, 17, 75), (p_kok, 6, 65)):
                    self.db.execute(
                        """INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number, position_id, pitch_x, pitch_y)
                           VALUES (2025, %s, %s, %s, true, %s, %s, 0.52, 0.48) ON CONFLICT DO NOTHING""",
                        (mid, seed["t_psg"], pid, shirt, pos_id),
                    )
                self.db.execute(
                    "INSERT INTO ops.family_provenance(match_id, family, provider) VALUES (%s, 'lineups', 'pitchapi') ON CONFLICT DO NOTHING",
                    (mid,),
                )
            self.db.execute(
                """INSERT INTO core.player_match_stats
                     (season_id, match_id, team_id, player_id, position_id, minutes_played, touches,
                      accurate_passes, accurate_passes_total, passes_into_final_third, tackles, clearances, xg, xa)
                   VALUES (2025, %s, %s, %s, 75, 80, 133, 123, 130, 23, 0, 0, 0.04, 0.13)""",
                (m_lg1, seed["t_psg"], p_vit),
            )
            self.db.execute(
                """INSERT INTO core.player_match_advanced(season_id, match_id, team_id, player_id, minutes_played, progressive_passes, progressive_carries)
                   VALUES (2025, %s, %s, %s, 80, 14, 7)""",
                (m_lg1, seed["t_psg"], p_vit),
            )

        with tempfile.TemporaryDirectory(prefix="vega-pn36-") as td:
            d = Path(td)
            def _write_rows(fn: str, rows: list[dict]):
                keys = list(rows[0].keys())
                _write_parquet(d, fn, {k: [r.get(k) for r in rows] for k in keys})

            # Fixtures: Opta-only cup match FIRST (2025-11-18 Coupe_de_France), then shared m_lg1 & m_lg2
            _write_rows("opta_fixtures.parquet", [
                {"match_id": "om_cup_only", "competition": "Coupe_de_France", "season": "2025-2026",
                 "match_date": "2025-11-18", "match_status": "Played",
                 "home_team_id": "ot_psg", "away_team_id": "ot_roma",
                 "home_team": "Paris Saint-Germain", "away_team": "AS Roma",
                 "home_score": 2, "away_score": 0, "home_score_ht": 1, "away_score_ht": 0,
                 "venue_id": None, "venue_name": None, "venue_latitude": None, "venue_longitude": None,
                 "venue_neutral": False, "referee_id": None, "referee_name": None, "attendance": None},
                {"match_id": "om_lg1", "competition": "UCL", "season": "2025-2026",
                 "match_date": "2025-11-25", "match_status": "Played",
                 "home_team_id": "ot_psg", "away_team_id": "ot_roma",
                 "home_team": "Paris Saint-Germain", "away_team": "AS Roma",
                 "home_score": 2, "away_score": 2, "home_score_ht": 1, "away_score_ht": 1,
                 "venue_id": None, "venue_name": None, "venue_latitude": None, "venue_longitude": None,
                 "venue_neutral": False, "referee_id": None, "referee_name": None, "attendance": None},
                {"match_id": "om_lg2", "competition": "UCL", "season": "2025-2026",
                 "match_date": "2025-12-02", "match_status": "Played",
                 "home_team_id": "ot_psg", "away_team_id": "ot_roma",
                 "home_team": "Paris Saint-Germain", "away_team": "AS Roma",
                 "home_score": 3, "away_score": 0, "home_score_ht": 2, "away_score_ht": 0,
                 "venue_id": None, "venue_name": None, "venue_latitude": None, "venue_longitude": None,
                 "venue_neutral": False, "referee_id": None, "referee_name": None, "attendance": None},
            ])
            # opta_players.parquet: Vitinha has NO DOB; Güler has DOB + abbreviated name "A. Güler"; Koke has NO DOB
            _write_rows("opta_players.parquet", [
                {"player_id": "op_vit", "player_name": "Vitinha", "dob": None, "nationality": "Portugal", "height": 172},
                {"player_id": "op_gul", "player_name": "A. Güler", "dob": "2005-02-25", "nationality": "Turkey", "height": 175},
                {"player_id": "op_kok", "player_name": "Koke", "dob": None, "nationality": "Spain", "height": 176},
            ])
            # opta_lineups.parquet: Opta-only cup rows FIRST (Batch 1), PitchAPI matches LATER (Batches 2-3)!
            _write_rows("opta_lineups.parquet", [
                {"match_id": "om_cup_only", "team_id": "ot_psg", "team_position": "home", "player_id": "op_vit",
                 "player_name": "Vitinha", "position": "Midfielder", "position_side": "Centre", "sub_position": None,
                 "formation_place": 8, "shirt_number": 17, "is_starter": True, "minutes_played": 90,
                 "sub_on_minute": None, "sub_off_minute": None, "captain": False, "team_average_age": 25.0, "team_official_json": None},
                {"match_id": "om_cup_only", "team_id": "ot_psg", "team_position": "home", "player_id": "op_gul",
                 "player_name": "A. Güler", "position": "Midfielder", "position_side": "Right", "sub_position": None,
                 "formation_place": 10, "shirt_number": 15, "is_starter": True, "minutes_played": 70,
                 "sub_on_minute": None, "sub_off_minute": 70, "captain": False, "team_average_age": 25.0, "team_official_json": None},
                {"match_id": "om_cup_only", "team_id": "ot_psg", "team_position": "home", "player_id": "op_kok",
                 "player_name": "Koke", "position": "Midfielder", "position_side": "Centre", "sub_position": None,
                 "formation_place": 6, "shirt_number": 6, "is_starter": True, "minutes_played": 90,
                 "sub_on_minute": None, "sub_off_minute": None, "captain": True, "team_average_age": 25.0, "team_official_json": None},
                # Later batches: shared PitchAPI matches
                {"match_id": "om_lg1", "team_id": "ot_psg", "team_position": "home", "player_id": "op_vit",
                 "player_name": "Vitinha", "position": "Midfielder", "position_side": "Centre", "sub_position": None,
                 "formation_place": 8, "shirt_number": 17, "is_starter": True, "minutes_played": 80,
                 "sub_on_minute": None, "sub_off_minute": 80, "captain": False, "team_average_age": 25.0, "team_official_json": None},
                {"match_id": "om_lg1", "team_id": "ot_psg", "team_position": "home", "player_id": "op_kok",
                 "player_name": "Koke", "position": "Midfielder", "position_side": "Centre", "sub_position": None,
                 "formation_place": 6, "shirt_number": 6, "is_starter": True, "minutes_played": 90,
                 "sub_on_minute": None, "sub_off_minute": None, "captain": True, "team_average_age": 25.0, "team_official_json": None},
                {"match_id": "om_lg2", "team_id": "ot_psg", "team_position": "home", "player_id": "op_kok",
                 "player_name": "Koke", "position": "Midfielder", "position_side": "Centre", "sub_position": None,
                 "formation_place": 6, "shirt_number": 6, "is_starter": True, "minutes_played": 90,
                 "sub_on_minute": None, "sub_off_minute": None, "captain": True, "team_average_age": 25.0, "team_official_json": None},
            ])
            # opta_player_stats.parquet: totalFinalThirdPasses=39 and sparse NULL tackles/clearances/goals/assists
            _write_rows("opta_player_stats.parquet", [
                {"match_id": "om_lg1", "team_id": "ot_psg", "player_id": "op_vit", "player_name": "Vitinha",
                 "position": "Defender", "shirt_number": 17, "minsPlayed": 80, "touches": 133,
                 "accuratePass": 123, "totalPass": 130, "totalFinalThirdPasses": 39,
                 "totalTackle": None, "totalClearance": None, "interception": 1, "ballRecovery": 6,
                 "goals": None, "goalAssist": None, "ontargetScoringAtt": None, "dispossessed": None,
                 "totalScoringAtt": 2, "shotOffTarget": 2, "duelLost": 2, "fouls": 2},
                {"match_id": "om_cup_only", "team_id": "ot_psg", "player_id": "op_vit", "player_name": "Vitinha",
                 "position": "Midfielder", "shirt_number": 17, "minsPlayed": 90, "touches": 110,
                 "accuratePass": 95, "totalPass": 102, "totalFinalThirdPasses": 31,
                 "totalTackle": None, "totalClearance": None, "interception": 2, "ballRecovery": 5,
                 "goals": None, "goalAssist": None, "ontargetScoringAtt": None, "dispossessed": None,
                 "totalScoringAtt": 1, "shotOffTarget": 1, "duelLost": 1, "fouls": 1},
                # PN-39: Unused bench sub (minsPlayed=None, touches=None) must NOT be inserted into player_match_stats!
                {"match_id": "om_lg1", "team_id": "ot_psg", "player_id": "op_gul", "player_name": "A. Güler",
                 "position": "Substitute", "shirt_number": 15, "minsPlayed": None, "touches": None,
                 "accuratePass": None, "totalPass": None, "totalFinalThirdPasses": None,
                 "totalTackle": None, "totalClearance": None, "interception": None, "ballRecovery": None,
                 "goals": None, "goalAssist": None, "ontargetScoringAtt": None, "dispossessed": None,
                 "totalScoringAtt": None, "shotOffTarget": None, "duelLost": None, "fouls": None},
            ])
            # opta_xmetrics_bymatch.parquet: includes bench player op_gul on om_lg1 (not in player_match_stats!)
            _write_rows("opta_xmetrics_bymatch.parquet", [
                {"match_id": "om_lg1", "team_id": "ot_psg", "player_id": "op_vit",
                 "xg": 0.11, "npxg": 0.11, "xgot": 0.0, "xa": 0.19, "gsaa": None, "xgot_faced": None},
                {"match_id": "om_cup_only", "team_id": "ot_psg", "player_id": "op_vit",
                 "xg": 0.25, "npxg": 0.25, "xgot": 0.1, "xa": 0.08, "gsaa": None, "xgot_faced": None},
                {"match_id": "om_lg1", "team_id": "ot_psg", "player_id": "op_gul",
                 "xg": 0.0, "npxg": 0.0, "xgot": 0.0, "xa": 0.0, "gsaa": None, "xgot_faced": None},
            ])

            assets = [
                {"release_tag": "opta-latest", "name": fn, "path": str(d / fn), "sha256": f"pn36_{fn}", "updated_at": "2026-11-29T14:26:00Z"}
                for fn in ("opta_fixtures.parquet", "opta_players.parquet", "opta_lineups.parquet", "opta_player_stats.parquet", "opta_xmetrics_bymatch.parquet")
            ]

            self.db.execute("SET ROLE vega_collect")
            try:
                # Pre-mark opta_players.parquet as already 'ok' so sync.py skips it -> tests PN-36 bio_map preload!
                with self.db.transaction():
                    self.db.execute(
                        """INSERT INTO ops.panna_sync_state(release_tag, asset_name, asset_sha256, status, completed_at)
                           VALUES ('opta-latest', 'opta_players.parquet', 'pn36_opta_players.parquet', 'ok', now())"""
                    )

                old_bs = panna_ingest.BATCH_SIZE
                panna_ingest.BATCH_SIZE = 2  # Force m_cup_only into Batch 1 BEFORE m_lg1 & m_lg2!
                try:
                    res = run_sync(self.db, assets=assets, scratch_dir=d / "scratch")
                finally:
                    panna_ingest.BATCH_SIZE = old_bs

                self.assertEqual(res["errors"], 0, res)

                # PN-36: Zero duplicate players created; all 3 Opta IDs linked to their canonical PitchAPI players!
                pmap = dict(
                    self.db.execute(
                        "SELECT provider_key, entity_id FROM core.provider_ids WHERE entity_type='player' AND provider='opta' AND is_current"
                    ).fetchall()
                )
                self.assertEqual(pmap.get("op_vit"), p_vit, "Vitinha must link across batches (no duplicate!)")
                self.assertEqual(pmap.get("op_gul"), p_gul, "A. Güler must link via preloaded bio_map DOB + compatible name")
                self.assertEqual(pmap.get("op_kok"), p_kok, "Koke must link via >=2 shared (match, team, shirt#6) consensus")

                # PN-36: PitchAPI full name & photo preserved (not overwritten by abbreviated "A. Güler"!)
                gul_name, gul_photo = self.db.execute("SELECT name, photo_asset_id FROM core.players WHERE id=%s", (p_gul,)).fetchone()
                self.assertEqual(gul_name, "Arda Güler")
                self.assertIsNotNone(gul_photo)

                # PN-38: Tactical position_id preserved on lineup_players & player_match_stats (NOT overwritten with Defender=32!)
                lp_pos, lp_x = self.db.execute(
                    "SELECT position_id, pitch_x FROM core.lineup_players WHERE season_id=2025 AND match_id=%s AND player_id=%s",
                    (m_lg1, p_vit),
                ).fetchone()
                self.assertEqual(lp_pos, 75)
                self.assertAlmostEqual(lp_x, 0.52, places=2)

                # PN-38: passes_into_final_third on m_lg1 stays PitchAPI's 23 (NOT 39!), and Opta-only m_cup has NULL (not 31) + real 0s!
                lg1_row = self.db.execute(
                    """SELECT position_id, passes_into_final_third, tackles, clearances, goals, assists, xg
                       FROM core.player_match_stats WHERE season_id=2025 AND match_id=%s AND player_id=%s""",
                    (m_lg1, p_vit),
                ).fetchone()
                self.assertEqual(lg1_row[:6], (75, 23, 0, 0, 0, 0))
                self.assertAlmostEqual(lg1_row[6], 0.04, places=2)  # PN-39: PitchAPI xG preserved

                m_cup = self.db.execute(
                    "SELECT entity_id FROM core.provider_ids WHERE entity_type='match' AND provider='opta' AND provider_key='om_cup_only'"
                ).fetchone()[0]
                cup_row = self.db.execute(
                    """SELECT passes_into_final_third, tackles, clearances, goals, assists, shots_on_target, dispossessed, xg
                       FROM core.player_match_stats WHERE season_id=2025 AND match_id=%s AND player_id=%s""",
                    (m_cup, p_vit),
                ).fetchone()
                self.assertIsNone(cup_row[0], "Opta totalFinalThirdPasses must NOT pollute passes_into_final_third")
                self.assertEqual(cup_row[1:7], (0, 0, 0, 0, 0, 0), "Sparse Opta NULL counts must become 0 when mins>0 & touches not null")
                self.assertAlmostEqual(cup_row[7], 0.25, places=2)  # PN-39: Opta xG fills NULL on Opta-only match

                # PN-39 Codex #310: re-running load_xmetrics updates revised Opta xG on Opta-owned m_cup while keeping PitchAPI xG on m_lg1!
                _write_rows("opta_xmetrics_bymatch.parquet", [
                    {"match_id": "om_lg1", "team_id": "ot_psg", "player_id": "op_vit",
                     "xg": 0.99, "npxg": 0.99, "xgot": 0.0, "xa": 0.55, "gsaa": None, "xgot_faced": None},
                    {"match_id": "om_cup_only", "team_id": "ot_psg", "player_id": "op_vit",
                     "xg": 0.33, "npxg": 0.33, "xgot": 0.14, "xa": 0.12, "gsaa": None, "xgot_faced": None},
                ])
                panna_ingest.load_xmetrics(self.db, d / "opta_xmetrics_bymatch.parquet")
                self.assertAlmostEqual(
                    self.db.execute("SELECT xg FROM core.player_match_stats WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_cup, p_vit)).fetchone()[0],
                    0.33, places=2,
                )
                self.assertAlmostEqual(
                    self.db.execute("SELECT xg FROM core.player_match_stats WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_lg1, p_vit)).fetchone()[0],
                    0.04, places=2,
                )

                # PN-39: Bench player op_gul on m_lg1 must NOT have a phantom row in core.player_match_stats (but IS in opta_player_xmetrics)
                self.assertIsNone(
                    self.db.execute(
                        "SELECT 1 FROM core.player_match_stats WHERE season_id=2025 AND match_id=%s AND player_id=%s",
                        (m_lg1, p_gul),
                    ).fetchone()
                )
                self.assertIsNotNone(
                    self.db.execute(
                        "SELECT 1 FROM core.opta_player_xmetrics WHERE season_id=2025 AND match_id=%s AND player_id=%s",
                        (m_lg1, p_gul),
                    ).fetchone()
                )

                # --- PN-37 & PN-40: Production duplicate player repair (--mode repair-duplicate-players) ---
                # Simulate the exact broken prod state: duplicate p_v* rows for Vitinha (shared match) & Hakimi (DOB match)
                with self.db.transaction():
                    # Remove clean op_vit link to simulate broken duplicate state
                    self.db.execute("DELETE FROM core.provider_ids WHERE entity_type='player' AND provider='opta' AND provider_key='op_vit'")
                    dup_vit = self.db.execute("INSERT INTO core.players(name) VALUES ('Vitinha') RETURNING id").fetchone()[0]
                    dup_hak = self.db.execute(
                        "INSERT INTO core.players(name, birth_date, country_code) VALUES ('A. Hakimi', '1998-11-04', 'MAR') RETURNING id"
                    ).fetchone()[0]
                    self.db.execute(
                        "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('player','opta','op_vit',%s,true), ('player','opta','op_hak',%s,true)",
                        (dup_vit, dup_hak),
                    )
                    # Duplicate rows on shared match m_lg1 AND move m_cup rows to dup_vit + add match_actions, opta extra, agg grades
                    self.db.execute(
                        "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025, %s, %s, %s, true, 17)",
                        (m_lg1, seed["t_psg"], dup_vit),
                    )
                    self.db.execute(
                        """INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played, touches, passes_into_final_third)
                           VALUES (2025, %s, %s, %s, 80, 133, 39)""",
                        (m_lg1, seed["t_psg"], dup_vit),
                    )
                    self.db.execute(
                        "UPDATE core.lineup_players SET player_id=%s WHERE season_id=2025 AND match_id=%s AND player_id=%s",
                        (dup_vit, m_cup, p_vit),
                    )
                    self.db.execute(
                        "UPDATE core.player_match_stats SET player_id=%s WHERE season_id=2025 AND match_id=%s AND player_id=%s",
                        (dup_vit, m_cup, p_vit),
                    )
                    self.db.execute(
                        "INSERT INTO core.opta_player_match_extra(season_id, match_id, team_id, player_id, final_third_entries) VALUES (2025, %s, %s, %s, 23)",
                        (m_lg1, seed["t_psg"], dup_vit),
                    )
                    self.db.execute(
                        "INSERT INTO core.match_actions(season_id, match_id, team_id, player_id, ordinal, type_code, minute) VALUES (2025, %s, %s, %s, 1, 1, 12)",
                        (m_lg1, seed["t_psg"], dup_vit),
                    )
                    # Transfermarkt rows on dup_vit: non-conflicting contract/transfer/market_value/fact_observation MUST be preserved on p_vit (Codex #314),
                    # while a conflicting contract on the same (team_id, start_date) is cleanly deduplicated under vega.allow_history_delete.
                    self.db.execute(
                        """INSERT INTO core.player_contracts(player_id, team_id, start_date, end_date, source, as_of)
                           VALUES (%s, %s, '2024-07-01', '2029-06-30', 'transfermarkt', '2026-11-29'),
                                  (%s, %s, '2024-07-01', '2029-06-30', 'transfermarkt', '2026-11-29'),
                                  (%s, %s, '2022-07-01', '2024-06-30', 'transfermarkt', '2026-11-29')""",
                        (p_vit, seed["t_psg"], dup_vit, seed["t_psg"], dup_vit, seed["t_roma"]),
                    )
                    self.db.execute(
                        """INSERT INTO core.player_market_values(player_id, valued_at, value_eur, source, as_of)
                           VALUES (%s, '2025-06-01', 60000000, 'transfermarkt', '2026-11-29')""",
                        (dup_vit,),
                    )
                    self.db.execute(
                        """INSERT INTO core.player_transfers(player_id, transfer_date, from_team_id, to_team_id, kind, source, as_of, source_key)
                           VALUES (%s, '2022-07-01', %s, %s, 'transfer', 'transfermarkt', '2026-11-29', 'tm_tr_vit_1')""",
                        (dup_vit, seed["t_roma"], seed["t_psg"]),
                    )
                    self.db.execute(
                        """INSERT INTO core.player_fact_observations(source, source_player_id, player_id, source_url, observed_on, club_name)
                           VALUES ('transfermarkt_snapshot', 'tm_snap_vit', %s, 'https://tm/vit', '2026-11-29', 'PSG')""",
                        (dup_vit,),
                    )
                    # Phantom bench row (minutes_played IS NULL)
                    self.db.execute(
                        "INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, xg, xa) VALUES (2025, %s, %s, %s, 0.0, 0.0)",
                        (m_lg1, seed["t_psg"], p_gul),
                    )

                # Seed stale agg.player_match_grades + agg.match_grade_arrivals as vega_calc to test exact 2-role separation!
                with psycopg.connect(DSN, autocommit=True) as calc_db:
                    calc_db.execute("SET ROLE vega_calc")
                    with calc_db.transaction():
                        run_id = calc_db.execute(
                            """INSERT INTO agg.power_runs(kind, season_id, method_version, elo_initial, elo_k, elo_home_advantage,
                                 regularisation_minutes, eligibility_minutes, total_weight, rate_weight, min_reference_matches, status)
                               VALUES ('players', 2025, 'v9', 1500, 20, 60, 450, 900, 0.5, 0.5, 10, 'published') RETURNING id"""
                        ).fetchone()[0]
                        calc_db.execute(
                            """INSERT INTO agg.player_match_grades(season_id, match_id, player_id, award_season, team_id, role, minutes, z, first_z, run_id)
                               VALUES (2025, %s, %s, 2025, %s, 'central_midfielder', 80, 3.56, 3.56, %s)""",
                            (m_lg1, dup_vit, seed["t_psg"], run_id),
                        )
                        calc_db.execute(
                            """INSERT INTO agg.match_grade_arrivals(season_id, match_id, stats_at, run_id, players)
                               VALUES (2025, %s, now(), %s, 22)""",
                            (m_lg1, run_id),
                        )

                    # Dry run must detect both pairs + phantom row and mutate NOTHING
                    dry_rep = repair_duplicate_players(self.db, calc_conn=calc_db, dry_run=True)
                    self.assertEqual(dry_rep["pairs_found"], 2, dry_rep)
                    self.assertEqual(dry_rep["merged"], 0)
                    self.assertEqual(dry_rep["phantom_pms_found"], 1)
                    self.assertIsNotNone(self.db.execute("SELECT id FROM core.players WHERE id=%s", (dup_vit,)).fetchone())

                    # Real repair must merge both cleanly with 0 FK errors across vega_collect + vega_calc roles
                    real_rep = repair_duplicate_players(self.db, calc_conn=calc_db, dry_run=False)
                    self.assertEqual(real_rep["merged"], 2, real_rep)
                    self.assertEqual(real_rep["phantom_pms_deleted"], 1)
                    self.assertGreaterEqual(real_rep["agg_rows_deleted"], 1)
                    # Stale agg grade & arrival watermark cleaned
                    self.assertIsNone(
                        calc_db.execute(
                            "SELECT 1 FROM agg.player_match_grades WHERE season_id=2025 AND match_id=%s AND player_id=%s",
                            (m_lg1, dup_vit),
                        ).fetchone()
                    )
                    self.assertIsNone(
                        calc_db.execute(
                            "SELECT 1 FROM agg.match_grade_arrivals WHERE season_id=2025 AND match_id=%s",
                            (m_lg1,),
                        ).fetchone()
                    )

                # Duplicates marked merged_into canonical PitchAPI players (193_player_merges.sql, zero FK delete scan)
                self.assertEqual(
                    self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (dup_vit,)).fetchone(),
                    (p_vit,),
                )
                self.assertEqual(
                    self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (dup_hak,)).fetchone(),
                    (p_hak,),
                )
                # Read API views exclude merged rows and api.internal_id follows merged_into (legacy p_v* URLs redirect!)
                with psycopg.connect(DSN, autocommit=True) as read_db:
                    read_db.execute("SET ROLE vega_read")
                    dup_vit_pub = f"p_v{dup_vit:07d}"
                    dup_hak_pub = f"p_v{dup_hak:07d}"
                    self.assertEqual(
                        read_db.execute("SELECT api.internal_id('player', %s)", (dup_vit_pub,)).fetchone(),
                        (p_vit,),
                    )
                    self.assertEqual(
                        read_db.execute("SELECT api.internal_id('player', %s)", (dup_hak_pub,)).fetchone(),
                        (p_hak,),
                    )
                    self.assertEqual(
                        read_db.execute("SELECT count(*) FROM api.player_keys WHERE player_id = ANY(%s)", ([dup_vit, dup_hak],)).fetchone()[0],
                        0,
                    )
                    self.assertEqual(
                        read_db.execute("SELECT count(*) FROM api.players WHERE player_id = ANY(%s)", ([dup_vit, dup_hak],)).fetchone()[0],
                        0,
                    )
                    self.assertEqual(
                        read_db.execute("SELECT count(*) FROM api.player_profiles WHERE player_id = ANY(%s)", ([dup_vit, dup_hak],)).fetchone()[0],
                        0,
                    )
                    self.assertEqual(
                        read_db.execute("SELECT count(*) FROM api.search WHERE entity_type='player' AND entity_id = ANY(%s)", ([dup_vit, dup_hak],)).fetchone()[0],
                        0,
                    )
                    cov_players = read_db.execute("SELECT players FROM api.player_fact_coverage").fetchone()[0]
                    active_players = self.db.execute("SELECT count(*) FROM core.players WHERE merged_into IS NULL").fetchone()[0]
                    self.assertEqual(cov_players, active_players)

                # Subsequent DOB bio reconciliation must ignore merged_into shells
                from vega.panna.reconcile import reconcile_players_from_bios
                linked_after, bio_stats = reconcile_players_from_bios(
                    self.db,
                    [{"player_id": "op_hak_new_test", "player_name": "A. Hakimi", "dob": date(1998, 11, 4), "country_code": "MAR", "height_cm": 181}],
                    set(),
                )
                self.assertNotEqual(linked_after.get("op_hak_new_test"), dup_hak)
                self.assertEqual(bio_stats["ambiguous_dob"], 0)

                # Provider IDs rebound cleanly to canonical PitchAPI players
                self.assertEqual(
                    self.db.execute("SELECT entity_id FROM core.provider_ids WHERE entity_type='player' AND provider='opta' AND provider_key='op_vit'").fetchone(),
                    (p_vit,),
                )
                self.assertEqual(
                    self.db.execute("SELECT entity_id FROM core.provider_ids WHERE entity_type='player' AND provider='opta' AND provider_key='op_hak'").fetchone(),
                    (p_hak,),
                )
                # Shared match m_lg1 has ONLY 1 Vitinha row (PitchAPI intact: passes_into_final_third=23), Opta extra & actions repointed!
                self.assertEqual(
                    self.db.execute("SELECT count(*) FROM core.lineup_players WHERE season_id=2025 AND match_id=%s AND shirt_number=17", (m_lg1,)).fetchone()[0],
                    1,
                )
                self.assertEqual(
                    self.db.execute("SELECT passes_into_final_third FROM core.player_match_stats WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_lg1, p_vit)).fetchone(),
                    (23,),
                )
                self.assertEqual(
                    self.db.execute("SELECT final_third_entries FROM core.opta_player_match_extra WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_lg1, p_vit)).fetchone(),
                    (23,),
                )
                self.assertEqual(
                    self.db.execute("SELECT player_id FROM core.match_actions WHERE season_id=2025 AND match_id=%s AND ordinal=1", (m_lg1,)).fetchone(),
                    (p_vit,),
                )
                # Opta-only cup match moved to canonical p_vit!
                self.assertIsNotNone(
                    self.db.execute("SELECT 1 FROM core.lineup_players WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_cup, p_vit)).fetchone()
                )
                # Phantom bench row deleted!
                self.assertIsNone(
                    self.db.execute("SELECT 1 FROM core.player_match_stats WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_lg1, p_gul)).fetchone()
                )
                # Codex #314: Non-conflicting Transfermarkt history rows on dup_vit were repointed to canonical p_vit!
                self.assertEqual(
                    self.db.execute("SELECT count(*) FROM core.player_contracts WHERE player_id=%s", (p_vit,)).fetchone()[0],
                    2,
                )
                self.assertEqual(
                    self.db.execute("SELECT value_eur FROM core.player_market_values WHERE player_id=%s AND valued_at='2025-06-01'", (p_vit,)).fetchone(),
                    (60000000,),
                )
                self.assertEqual(
                    self.db.execute("SELECT source_key FROM core.player_transfers WHERE player_id=%s", (p_vit,)).fetchone(),
                    ("tm_tr_vit_1",),
                )
                self.assertEqual(
                    self.db.execute("SELECT source_player_id FROM core.player_fact_observations WHERE player_id=%s", (p_vit,)).fetchone(),
                    ("tm_snap_vit",),
                )

                # Codex #315: Self-healing Step 7 agg.* cleanup even when pairs_found == 0!
                with psycopg.connect(DSN, autocommit=True) as calc_db:
                    calc_db.execute("SET ROLE vega_calc")
                    with calc_db.transaction():
                        calc_db.execute(
                            """INSERT INTO agg.player_match_grades(season_id, match_id, player_id, award_season, team_id, role, minutes, z, first_z, run_id)
                               VALUES (2025, %s, %s, 2025, %s, 'central_midfielder', 80, 2.10, 2.10, %s)""",
                            (m_lg1, dup_vit, seed["t_psg"], run_id),
                        )
                        calc_db.execute(
                            "INSERT INTO agg.match_grade_arrivals(season_id, match_id, stats_at, run_id, players) VALUES (2025, %s, now(), %s, 22)",
                            (m_lg1, run_id),
                        )
                    heal_rep = repair_duplicate_players(self.db, calc_conn=calc_db, dry_run=False)
                    self.assertEqual(heal_rep["merged"], 0)
                    self.assertGreaterEqual(heal_rep["agg_rows_deleted"], 1)
                    self.assertIsNone(
                        calc_db.execute("SELECT 1 FROM agg.player_match_grades WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_lg1, dup_vit)).fetchone()
                    )
                    self.assertIsNone(
                        calc_db.execute("SELECT 1 FROM agg.match_grade_arrivals WHERE season_id=2025 AND match_id=%s", (m_lg1,)).fetchone()
                    )

                # Homonym mis-link reclaim (e.g. Marquinhos / Bruno Fernandes): canon PitchAPI player already holds a
                # wrong homonym Opta key from ANOTHER club (so zero opta_lineup_details on this season/team!), while
                # dup Opta-only player shares (match_id, team_id, shirt_number > 0) with canon.
                with self.db.transaction():
                    self.db.execute(
                        "UPDATE core.provider_ids SET provider_key='op_wrong_homonym' WHERE entity_type='player' AND provider='opta' AND entity_id=%s",
                        (p_kok,),
                    )
                    self.db.execute(
                        "DELETE FROM core.opta_lineup_details WHERE season_id=2025 AND team_id=%s AND player_id=%s",
                        (seed["t_psg"], p_kok),
                    )
                    # PN-46: strict _enrich_player_bio preserved PitchAPI's canonical name 'Jorge Resurrección'
                    self.assertEqual(
                        self.db.execute("SELECT name FROM core.players WHERE id=%s", (p_kok,)).fetchone()[0],
                        "Jorge Resurrección",
                    )
                    dup_kok = self.db.execute("INSERT INTO core.players(name) VALUES ('Jorge Resurrección') RETURNING id").fetchone()[0]
                    self.db.execute(
                        "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('player','opta','op_kok_real',%s,true)",
                        (dup_kok,),
                    )
                    self.db.execute(
                        "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025, %s, %s, %s, true, 6)",
                        (m_lg1, seed["t_psg"], dup_kok),
                    )
                reclaim_dry = repair_duplicate_players(self.db, dry_run=True)
                self.assertEqual(reclaim_dry["pairs_found"], 1, reclaim_dry)
                self.assertEqual(reclaim_dry["by_reclaim"], 1, reclaim_dry)
                reclaim_real = repair_duplicate_players(self.db, dry_run=False)
                self.assertEqual(reclaim_real["merged"], 1, reclaim_real)
                self.assertEqual(
                    self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (dup_kok,)).fetchone(),
                    (p_kok,),
                )
                self.assertEqual(
                    self.db.execute("SELECT provider_key FROM core.provider_ids WHERE entity_type='player' AND provider='opta' AND entity_id=%s AND is_current", (p_kok,)).fetchone(),
                    ("op_kok_real",),
                )
                self.assertEqual(
                    self.db.execute("SELECT count(*) FROM core.lineup_players WHERE season_id=2025 AND match_id=%s AND shirt_number=6", (m_lg1,)).fetchone()[0],
                    1,
                )
                self.assertEqual(repair_duplicate_players(self.db, dry_run=True)["pairs_found"], 0)

                # Step 2.6 negative guards: DOB conflict, positive shirt conflict, and canon ALREADY having opta_lineup_details on same (season, team) must NOT reclaim!
                with self.db.transaction():
                    dup_vit_dob_bad = self.db.execute(
                        "INSERT INTO core.players(name, birth_date) VALUES ('Vitinha', '1995-01-01') RETURNING id"
                    ).fetchone()[0]
                    self.db.execute(
                        "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('player','opta','op_vit_bad_dob',%s,true)",
                        (dup_vit_dob_bad,),
                    )
                    self.db.execute(
                        "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025, %s, %s, %s, true, 17)",
                        (m_lg1, seed["t_psg"], dup_vit_dob_bad),
                    )
                    # Same name but conflicting positive shirt (#99 vs #6) and canon already has opta_lineup_details on this team
                    dup_kok_shirt_bad = self.db.execute("INSERT INTO core.players(name) VALUES ('Jorge Resurrección') RETURNING id").fetchone()[0]
                    self.db.execute(
                        "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('player','opta','op_kok_bad_shirt',%s,true)",
                        (dup_kok_shirt_bad,),
                    )
                    self.db.execute(
                        "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025, %s, %s, %s, true, 99), (2025, %s, %s, %s, true, 99)",
                        (m_lg1, seed["t_psg"], dup_kok_shirt_bad, m_lg2, seed["t_psg"], dup_kok_shirt_bad),
                    )
                self.assertEqual(repair_duplicate_players(self.db, dry_run=True)["pairs_found"], 0)

                # Guard against shirt_number=0 false positives, single-initial collisions ("A. Tagybergen" vs "A. Marochkin"),
                # and distinct full-first-name homonyms ("Abdulelah Al Khaibari" vs "Abdulmalik Al Khaibari")!
                from vega.panna.reconcile import _player_names_compatible, unmerge_incompatible_merges
                self.assertFalse(_player_names_compatible("A. Tagybergen", "A. Marochkin", same_shirt=True))
                self.assertFalse(_player_names_compatible("M. Veselji", "M. García", same_shirt=True))
                self.assertFalse(_player_names_compatible("Argishti Petrosyan", "Grenik Petrosyan", same_shirt=True))
                self.assertFalse(_player_names_compatible("Abdulelah Al Khaibari", "Abdulmalik Al Khaibari", same_shirt=True))
                self.assertTrue(_player_names_compatible("K. Mbappé", "Kylian Mbappé", same_shirt=False))
                self.assertTrue(_player_names_compatible("Bruno Fernandes", "Bruno Miguel Borges Fernandes", same_shirt=False))
                self.assertTrue(_player_names_compatible("Marquinhos", "Marquinhos", same_shirt=False))

                with self.db.transaction():
                    # Two unrelated players sharing shirt_number=0 on m_lg1 & m_lg2 must NEVER merge!
                    p_kaz_canon = self.db.execute("INSERT INTO core.players(name) VALUES ('A. Marochkin') RETURNING id").fetchone()[0]
                    p_kaz_other = self.db.execute("INSERT INTO core.players(name) VALUES ('A. Tagybergen') RETURNING id").fetchone()[0]
                    self.db.execute(
                        """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current)
                           VALUES ('player','pitchapi','p_kaz001',%s,true), ('player','opta','op_kaz001',%s,true),
                                  ('player','opta','op_kaz002',%s,true)""",
                        (p_kaz_canon, p_kaz_canon, p_kaz_other),
                    )
                    for mid_zero in (m_lg1, m_lg2):
                        self.db.execute(
                            "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025, %s, %s, %s, true, 0), (2025, %s, %s, %s, true, 0)",
                            (mid_zero, seed["t_psg"], p_kaz_canon, mid_zero, seed["t_psg"], p_kaz_other),
                        )
                self.assertEqual(repair_duplicate_players(self.db, dry_run=True)["pairs_found"], 0)

                # Test unmerge_incompatible_merges safely rolls back bad merges while keeping valid merges (Vitinha, Hakimi, Koke)
                with self.db.transaction():
                    self.db.execute("UPDATE core.players SET merged_into=%s, updated_at=now() WHERE id=%s", (p_kaz_canon, p_kaz_other))
                    self.db.execute(
                        "INSERT INTO core.entity_names(entity_type, entity_id, name, normalized, kind, source) VALUES ('player', %s, 'A. Tagybergen', 'a. tagybergen', 'source_spelling', 'opta') ON CONFLICT DO NOTHING",
                        (p_kaz_canon,),
                    )
                unm_dry = unmerge_incompatible_merges(self.db, since="2020-01-01T00:00:00Z", dry_run=True)
                self.assertEqual(unm_dry["found"], 1, unm_dry)
                self.assertEqual(unm_dry["unmerged"], 0)
                unm_real = unmerge_incompatible_merges(self.db, since="2020-01-01T00:00:00Z", dry_run=False)
                self.assertEqual(unm_real["unmerged"], 1, unm_real)
                self.assertIsNone(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_kaz_other,)).fetchone()[0])
                # Valid merges (dup_vit -> p_vit, dup_hak -> p_hak, dup_kok -> p_kok) remain intact!
                self.assertEqual(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (dup_vit,)).fetchone(), (p_vit,))
                self.assertEqual(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (dup_hak,)).fetchone(), (p_hak,))
                self.assertEqual(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (dup_kok,)).fetchone(), (p_kok,))
            finally:
                self.db.execute("RESET ROLE")

    def test_PN41_to_PN45_competitions_clubs_matches_bidirectional_and_repair(self):
        """E2E tests for PN-41..PN-45: competition dedup, club anti-hijack, wider match windows,
        bidirectional Store.save_matches, and full --mode repair-entities with vega_collect + vega_calc roles."""
        self._reset_data()
        seed = self._seed_pitchapi_world()

        from vega.normalize import EntityRef, NormalizedFamily
        from vega.panna.reconcile import (
            reconcile_competitions,
            reconcile_matches,
            reconcile_teams,
            repair_duplicate_entities,
            repair_duplicate_players,
        )
        from vega.store import Store

        # --- PN-41: reconcile_competitions chooses active PitchAPI competition even when >1 same-name row exists ---
        with self.db.transaction():
            # Add a second archive/countryless "Premier League" row alongside PitchAPI's Premier League (seed["ed_epl"])
            epl_cid = self.db.execute(
                "SELECT competition_id FROM core.competition_seasons WHERE id=%s", (seed["ed_epl"],)
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.competitions(name, country_code, kind, tier) VALUES ('Premier League', NULL, 'league', 1)"
            )
            before_comp_cnt = self.db.execute(
                "SELECT count(*) FROM core.competitions WHERE name='Premier League'"
            ).fetchone()[0]
            self.assertEqual(before_comp_cnt, 2)

        self.db.execute("SET ROLE vega_collect")
        try:
            with self.db.transaction():
                comp_map = reconcile_competitions(self.db, {"EPL", "UCL"}, {"ENG", "FRA", "ITA"})
            self.assertEqual(comp_map["EPL"], epl_cid)
            # Zero new duplicate competition inserted!
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM core.competitions WHERE name='Premier League'").fetchone()[0],
                2,
            )
        finally:
            self.db.execute("RESET ROLE")

        # --- PN-42: Amateur cup-only club sorting FIRST ("000_afc_liv" / "AFC Liverpool") NEVER hijacks real Liverpool FC ---
        with self.db.transaction():
            t_liv = self.db.execute(
                "INSERT INTO core.teams(name, country_code, is_national) VALUES ('Liverpool', 'ENG', false) RETURNING id"
            ).fetchone()[0]
            t_new = self.db.execute(
                "INSERT INTO core.teams(name, country_code, is_national) VALUES ('Newcastle United', 'ENG', false) RETURNING id"
            ).fetchone()[0]
            self.db.execute(
                """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current)
                   VALUES ('team','pitchapi','t_liv_pa',%s,true), ('team','pitchapi','t_new_pa',%s,true)""",
                (t_liv, t_new),
            )
            # Seed 2 PitchAPI Premier League matches for real Liverpool (so Liverpool has 2 schedule votes!)
            for idx, (m_day, h_id, a_id, hs, as_) in enumerate([
                (date(2025, 11, 1), t_liv, seed["t_ars"], 2, 1),
                (date(2025, 11, 8), t_new, t_liv, 1, 3),
            ], start=1):
                mid = self.db.execute(
                    """INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id,
                                                home_score, away_score, source)
                       VALUES (%s, 2025, %s, 'finished', %s, %s, %s, %s, 'pitchapi') RETURNING id""",
                    (seed["ed_epl"], m_day, h_id, a_id, hs, as_),
                ).fetchone()[0]
                self.db.execute(
                    "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi',%s,%s,true)",
                    (f"m_liv_pa_{idx}", mid),
                )

        fixtures_pn42 = [
            # Amateur cup club sorts FIRST by Opta ID ("000_afc_liv") and plays only in FA_Cup (0 schedule votes!)
            {
                "match_id": "op_fa_amateur", "competition": "FA_Cup", "season_id": 2025, "season_raw": "2025-2026",
                "match_date": date(2025, 10, 15), "match_status": "Played",
                "home_team_id": "000_afc_liv", "home_team": "AFC Liverpool",
                "away_team_id": "001_amateur_fc", "away_team": "Skelmersdale United",
                "home_score": 1, "away_score": 0, "home_score_ht": 1, "away_score_ht": 0,
                "attendance": 250, "venue_neutral": False,
            },
            # Real Liverpool sorts LAST ("zzz_liv_real") and has 2 corroborated PL matches!
            {
                "match_id": "op_pl_liv_ars", "competition": "EPL", "season_id": 2025, "season_raw": "2025-2026",
                "match_date": date(2025, 11, 1), "match_status": "Played",
                "home_team_id": "zzz_liv_real", "home_team": "Liverpool FC",
                "away_team_id": "zzz_ars_real", "away_team": "Arsenal FC",
                "home_score": 2, "away_score": 1, "home_score_ht": 1, "away_score_ht": 0,
                "attendance": 60000, "venue_neutral": False,
            },
            {
                "match_id": "op_pl_new_liv", "competition": "EPL", "season_id": 2025, "season_raw": "2025-2026",
                "match_date": date(2025, 11, 8), "match_status": "Played",
                "home_team_id": "zzz_new_real", "home_team": "Newcastle United FC",
                "away_team_id": "zzz_liv_real", "away_team": "Liverpool FC",
                "home_score": 1, "away_score": 3, "home_score_ht": 0, "away_score_ht": 2,
                "attendance": 52000, "venue_neutral": False,
            },
        ]
        self.db.execute("SET ROLE vega_collect")
        try:
            with self.db.transaction():
                team_map, tstats = reconcile_teams(self.db, fixtures_pn42, {"ENG"})
            # Real Liverpool FC wins t_liv, NOT AFC Liverpool!
            self.assertEqual(team_map.get("zzz_liv_real"), t_liv)
            self.assertNotIn("000_afc_liv", team_map)
            self.assertEqual(
                self.db.execute("SELECT name FROM core.teams WHERE id=%s", (t_liv,)).fetchone()[0],
                "Liverpool FC",
            )
            # Amateur AFC Liverpool was cleanly ignored without hijacking or auto-creating
            self.assertEqual(
                self.db.execute(
                    "SELECT status FROM ops.identity_review WHERE entity_type='team' AND provider='opta' AND provider_key='000_afc_liv'"
                ).fetchone(),
                ("ignored",),
            )
        finally:
            self.db.execute("RESET ROLE")

        # --- PN-43: reconcile_matches links upcoming match shifted by 2..14 days (Elche vs Sevilla pattern) ---
        with self.db.transaction():
            m_shifted = self.db.execute(
                """INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, source)
                   VALUES (%s, 2025, '2026-04-13', 'not_started', %s, %s, 'pitchapi') RETURNING id""",
                (seed["ed_epl"], seed["t_ars"], t_liv),
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi','m_shift_pa',%s,true)",
                (m_shifted,),
            )
        fx_shifted = [{
            "match_id": "op_shift_2d", "competition": "EPL", "season_id": 2025, "season_raw": "2025-2026",
            "match_date": date(2026, 4, 11), "match_status": "Fixture",
            "home_team_id": "zzz_ars_real", "home_team": "Arsenal FC",
            "away_team_id": "zzz_liv_real", "away_team": "Liverpool FC",
            "home_score": None, "away_score": None, "home_score_ht": None, "away_score_ht": None,
            "attendance": None, "venue_neutral": False,
        }]
        self.db.execute("SET ROLE vega_collect")
        try:
            with self.db.transaction():
                m_map, m_stats = reconcile_matches(self.db, fx_shifted, comp_map, team_map, {2025})
            self.assertEqual(m_map["op_shift_2d"][0], m_shifted)
            self.assertEqual(m_stats["matched_existing"], 1)
            self.assertEqual(m_stats["created"], 0)
        finally:
            self.db.execute("RESET ROLE")

        # --- PN-44: Bidirectional Store.save_matches (Opta creates upcoming fixture FIRST, PitchAPI arrives later shifted by 2d!) ---
        fx_opta_first = [{
            "match_id": "op_upcoming_first", "competition": "EPL", "season_id": 2025, "season_raw": "2025-2026",
            "match_date": date(2026, 5, 10), "match_status": "Fixture",
            "home_team_id": "zzz_liv_real", "home_team": "Liverpool FC",
            "away_team_id": "zzz_new_real", "away_team": "Newcastle United FC",
            "home_score": None, "away_score": None, "home_score_ht": None, "away_score_ht": None,
            "attendance": None, "venue_neutral": False,
        }]
        self.db.execute("SET ROLE vega_collect")
        try:
            with self.db.transaction():
                m_map2, _ = reconcile_matches(self.db, fx_opta_first, comp_map, team_map, {2025})
            opta_first_mid = m_map2["op_upcoming_first"][0]
            # Now PitchAPI discovers the same upcoming match shifted to May 12 -> must attach to opta_first_mid (0 duplicate!)
            store = Store(self.db)
            pa_batch = NormalizedFamily(
                rows={"core.matches": [{
                    "id": "m_pa_late_arrival",
                    "home_team_id": "t_liv_pa",
                    "away_team_id": "t_new_pa",
                    "match_date": date(2026, 5, 12),
                    "status": "not_started",
                    "note": "PitchAPI late arrival",
                }]},
                references=[
                    EntityRef("team", "t_liv_pa", {"name": "Liverpool"}),
                    EntityRef("team", "t_new_pa", {"name": "Newcastle United"}),
                ],
            )
            saved_ids = store.save_matches(pa_batch, seed["ed_epl"], family="summary")
            self.assertEqual(saved_ids, [opta_first_mid])
            # Opta date (May 10) and source ('opta') preserved by PN-06; PitchAPI key & note attached!
            row_bidir = self.db.execute(
                "SELECT match_date, source::text, note FROM core.matches WHERE id=%s", (opta_first_mid,)
            ).fetchone()
            self.assertEqual(row_bidir, (date(2026, 5, 10), "opta", "PitchAPI late arrival"))
            self.assertEqual(
                self.db.execute(
                    "SELECT count(*) FROM core.matches WHERE competition_season_id=%s AND home_team_id=%s AND away_team_id=%s",
                    (seed["ed_epl"], t_liv, t_new),
                ).fetchone()[0],
                1,
            )
        finally:
            self.db.execute("RESET ROLE")

        # --- PN-45: Full repair_duplicate_entities (--dry-run + real) with vega_collect + vega_calc ---
        # Seed exact production bugs:
        # 1) Duplicate competition "LaLiga" (dup_comp_id -> canon_laliga_id) + empty dup "Bundesliga"
        # 2) Hijacked PitchAPI club "Wolverhampton" (renamed "SC Wolves" with wrong Opta key + 0 shared matches)
        #    and duplicate Opta-only club "Wolverhampton Wanderers FC" sharing 2 matches with Arsenal & Liverpool!
        # 3) Unlinked duplicate club "Leicester City FC" (Opta-only) vs PitchAPI "Leicester City"
        # 4) Duplicate matches:
        #    - Wolves vs Arsenal (in dup comp & with dup Wolves) + Wolves vs Liverpool (UCL)
        #    - Shifted LaLiga match (Elche vs Sevilla Dec 11 vs Dec 13)
        # 5) Duplicate Wolves player unlocked ONLY AFTER Wolves & its match are merged!
        with self.db.transaction():
            self.db.execute("INSERT INTO core.countries(code, name_fr) VALUES ('ESP', 'Espagne') ON CONFLICT DO NOTHING")
            run_id = self.db.execute(
                "INSERT INTO agg.power_runs(kind, season_id, method_version, status) VALUES ('elo', 2025, 'test-v1', 'published') RETURNING id"
            ).fetchone()[0]
            # 1) Competitions: canonical LaLiga (PitchAPI with kind=NULL as in prod!) + duplicate LaLiga (Opta-only kind='league')
            c_laliga_canon = self.db.execute(
                "INSERT INTO core.competitions(name, country_code, kind, tier) VALUES ('LaLiga', 'ESP', NULL, 1) RETURNING id"
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('competition','pitchapi','l_ll_canon',%s,true)",
                (c_laliga_canon,),
            )
            ed_ll_canon = self.db.execute(
                "INSERT INTO core.competition_seasons(competition_id, season_id, native_label) VALUES (%s, 2025, '2025/2026') RETURNING id",
                (c_laliga_canon,),
            ).fetchone()[0]
            c_laliga_dup = self.db.execute(
                "INSERT INTO core.competitions(name, country_code, kind, tier) VALUES ('LaLiga', 'ESP', 'league', 1) RETURNING id"
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('competition','opta','La_Liga',%s,true)",
                (c_laliga_dup,),
            )
            ed_ll_dup = self.db.execute(
                "INSERT INTO core.competition_seasons(competition_id, season_id, native_label) VALUES (%s, 2025, '2025-2026') RETURNING id",
                (c_laliga_dup,),
            ).fetchone()[0]
            # Seed agg rows on dup competition/edition to prove calc_conn cleans ON DELETE NO ACTION FKs!
            self.db.execute(
                "INSERT INTO agg.league_levels(competition_id, entry_level, level, teams, links, linked, run_id) VALUES (%s, 80.0, 80.0, 20, 10, true, %s)",
                (c_laliga_dup, run_id),
            )
            self.db.execute(
                "INSERT INTO agg.editions(competition_season_id, match_count, finished_count, collected_count, team_count) VALUES (%s, 1, 0, 0, 2)",
                (ed_ll_dup,),
            )

            # 2) Hijacked Wolves (PitchAPI t_wol_canon renamed 'SC Wolves' with amateur Opta key, 0 shared matches)
            t_wol_canon = self.db.execute(
                "INSERT INTO core.teams(name, country_code, is_national) VALUES ('SC Wolves', 'ENG', false) RETURNING id"
            ).fetchone()[0]
            self.db.execute(
                """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current)
                   VALUES ('team','pitchapi','t_wol_pa',%s,true), ('team','opta','op_amateur_sc_wolves',%s,true)""",
                (t_wol_canon, t_wol_canon),
            )
            self.db.execute(
                """INSERT INTO core.entity_names(entity_type, entity_id, name, normalized, kind, source)
                   VALUES ('team',%s,'Wolverhampton','wolverhampton','source_spelling','pitchapi'),
                          ('team',%s,'SC Wolves','sc wolves','official','opta')""",
                (t_wol_canon, t_wol_canon),
            )
            t_wol_dup = self.db.execute(
                "INSERT INTO core.teams(name, country_code, is_national) VALUES ('Wolverhampton Wanderers FC', 'ENG', false) RETURNING id"
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('team','opta','op_wol_real',%s,true)",
                (t_wol_dup,),
            )

            # 3) Unlinked Leicester (PitchAPI without Opta key + Opta-only duplicate)
            t_lei_canon = self.db.execute(
                "INSERT INTO core.teams(name, country_code, is_national) VALUES ('Leicester City', 'ENG', false) RETURNING id"
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('team','pitchapi','t_lei_pa',%s,true)",
                (t_lei_canon,),
            )
            t_lei_dup = self.db.execute(
                "INSERT INTO core.teams(name, country_code, is_national) VALUES ('Leicester City FC', 'ENG', false) RETURNING id"
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('team','opta','op_lei_real',%s,true)",
                (t_lei_dup,),
            )

            # 4) Seed duplicate matches for Wolves (2 overlapping PL matches -> proves schedule overlap >= 2!)
            # Match A: Wolves vs Arsenal (2025-12-01, 1-2)
            m_wol_ars_pa = self.db.execute(
                """INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source)
                   VALUES (%s, 2025, '2025-12-01', 'finished', %s, %s, 1, 2, 'pitchapi') RETURNING id""",
                (seed["ed_epl"], t_wol_canon, seed["t_ars"]),
            ).fetchone()[0]
            m_wol_ars_op = self.db.execute(
                """INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, home_score_ht, away_score_ht, source)
                   VALUES (%s, 2025, '2025-12-01', 'finished', %s, %s, 1, 2, 0, 1, 'opta') RETURNING id""",
                (seed["ed_epl"], t_wol_dup, seed["t_ars"]),
            ).fetchone()[0]
            # Match B: Liverpool vs Wolves (2025-12-08, 3-0)
            m_liv_wol_pa = self.db.execute(
                """INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source)
                   VALUES (%s, 2025, '2025-12-08', 'finished', %s, %s, 3, 0, 'pitchapi') RETURNING id""",
                (seed["ed_epl"], t_liv, t_wol_canon),
            ).fetchone()[0]
            m_liv_wol_op = self.db.execute(
                """INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source)
                   VALUES (%s, 2025, '2025-12-08', 'finished', %s, %s, 3, 0, 'opta') RETURNING id""",
                (seed["ed_epl"], t_liv, t_wol_dup),
            ).fetchone()[0]
            # Match C: Shifted LaLiga match (in dup comp ed_ll_dup vs canon ed_ll_canon, 2 days apart!)
            t_elche = self.db.execute("INSERT INTO core.teams(name, country_code, is_national) VALUES ('Elche CF', 'ESP', false) RETURNING id").fetchone()[0]
            t_sev = self.db.execute("INSERT INTO core.teams(name, country_code, is_national) VALUES ('Sevilla FC', 'ESP', false) RETURNING id").fetchone()[0]
            m_elche_pa = self.db.execute(
                """INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, source)
                   VALUES (%s, 2025, '2026-12-13', 'not_started', %s, %s, 'pitchapi') RETURNING id""",
                (ed_ll_canon, t_elche, t_sev),
            ).fetchone()[0]
            m_elche_op = self.db.execute(
                """INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, source)
                   VALUES (%s, 2025, '2026-12-11', 'not_started', %s, %s, 'opta') RETURNING id""",
                (ed_ll_dup, t_elche, t_sev),
            ).fetchone()[0]
            self.db.execute(
                """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current)
                   VALUES ('match','pitchapi','m_wa_pa',%s,true), ('match','opta','op_wa',%s,true),
                          ('match','pitchapi','m_lw_pa',%s,true), ('match','opta','op_lw',%s,true),
                          ('match','pitchapi','m_el_pa',%s,true), ('match','opta','op_el',%s,true)""",
                (m_wol_ars_pa, m_wol_ars_op, m_liv_wol_pa, m_liv_wol_op, m_elche_pa, m_elche_op),
            )
            # 5) Seed duplicate Wolves player (Cunha) + Opta match_actions & xMetrics on m_wol_ars_op!
            p_cunha_pa = self.db.execute("INSERT INTO core.players(name) VALUES ('Matheus Cunha') RETURNING id").fetchone()[0]
            p_cunha_op = self.db.execute("INSERT INTO core.players(name) VALUES ('Matheus Cunha') RETURNING id").fetchone()[0]
            self.db.execute(
                """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current)
                   VALUES ('player','pitchapi','p_cunha_pa',%s,true), ('player','opta','op_cunha',%s,true)""",
                (p_cunha_pa, p_cunha_op),
            )
            self.db.execute(
                """INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed)
                   VALUES (2025, %s, %s, 'home', true), (2025, %s, %s, 'home', true)""",
                (m_wol_ars_pa, t_wol_canon, m_wol_ars_op, t_wol_dup),
            )
            self.db.execute(
                """INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number)
                   VALUES (2025, %s, %s, %s, true, 10), (2025, %s, %s, %s, true, 10)""",
                (m_wol_ars_pa, t_wol_canon, p_cunha_pa, m_wol_ars_op, t_wol_dup, p_cunha_op),
            )
            self.db.execute(
                """INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played, goals, touches)
                   VALUES (2025, %s, %s, %s, 90, 1, 55), (2025, %s, %s, %s, 90, 1, 55)""",
                (m_wol_ars_pa, t_wol_canon, p_cunha_pa, m_wol_ars_op, t_wol_dup, p_cunha_op),
            )
            self.db.execute(
                """INSERT INTO core.opta_player_xmetrics(season_id, match_id, team_id, player_id, xg, xa)
                   VALUES (2025, %s, %s, %s, 0.72, 0.21)""",
                (m_wol_ars_op, t_wol_dup, p_cunha_op),
            )
            self.db.execute(
                """INSERT INTO core.match_actions(season_id, match_id, ordinal, event_id, type_code, team_id, player_id, minute, second, x, y)
                   VALUES (2025, %s, 1, 9001, 16, %s, %s, 42, 10, 91.5, 48.0)""",
                (m_wol_ars_op, t_wol_dup, p_cunha_op),
            )
            # Also seed an agg.match_grade_arrivals / agg.team_elo row on dup match/team to verify calc_conn cleans them
            self.db.execute(
                "INSERT INTO agg.match_grade_arrivals(season_id, match_id, stats_at, run_id, players) VALUES (2025, %s, now(), %s, 22)",
                (m_wol_ars_op, run_id),
            )
            self.db.execute(
                "INSERT INTO agg.team_elo(match_id, team_id, season_id, elo_before, elo_after, expected, result, run_id) VALUES (%s, %s, 2025, 1500.0, 1495.0, 0.5, 0, %s)",
                (m_wol_ars_op, t_wol_dup, run_id),
            )

        # Execute repair_duplicate_entities with separate vega_collect & vega_calc connections (EXACT prod setup!)
        with psycopg.connect(DSN, autocommit=True) as collect_conn, psycopg.connect(DSN, autocommit=True) as calc_conn:
            collect_conn.execute("SET ROLE vega_collect")
            calc_conn.execute("SET ROLE vega_calc")
            try:
                dry = repair_duplicate_entities(collect_conn, calc_conn=calc_conn, dry_run=True)
                self.assertEqual(dry["competitions_found"], 1, dry)
                self.assertEqual(dry["teams_found"], 2, dry)
                self.assertEqual(dry["teams_hijacked_found"], 1, dry)
                self.assertEqual(dry["matches_found"], 3, dry)
                self.assertEqual(dry["competitions_merged"], 0)
                self.assertEqual(dry["teams_merged"], 0)
                self.assertEqual(dry["matches_merged"], 0)

                real = repair_duplicate_entities(collect_conn, calc_conn=calc_conn, dry_run=False)
                self.assertEqual(real["competitions_merged"], 1, real)
                self.assertEqual(real["teams_merged"], 2, real)
                self.assertEqual(real["teams_unhijacked"], 1, real)
                self.assertEqual(real["matches_merged"], 3, real)

                # Replay dry-run is cleanly 0!
                after_dry = repair_duplicate_entities(collect_conn, calc_conn=calc_conn, dry_run=True)
                self.assertEqual(after_dry["competitions_found"], 0, after_dry)
                self.assertEqual(after_dry["teams_found"], 0, after_dry)
                self.assertEqual(after_dry["matches_found"], 0, after_dry)

                # Now run repair_duplicate_players -> unlocks & merges Matheus Cunha cleanly!
                p_real = repair_duplicate_players(collect_conn, calc_conn=calc_conn, dry_run=False)
                self.assertEqual(p_real["merged"], 1, p_real)
                self.assertEqual(repair_duplicate_players(collect_conn, calc_conn=calc_conn, dry_run=True)["pairs_found"], 0)
            finally:
                collect_conn.execute("RESET ROLE")
                calc_conn.execute("RESET ROLE")

        # Verify final post-repair database state!
        # 1) Duplicate LaLiga competition deleted, canonical LaLiga now holds Opta 'La_Liga' key!
        self.assertIsNone(self.db.execute("SELECT 1 FROM core.competitions WHERE id=%s", (c_laliga_dup,)).fetchone())
        self.assertEqual(
            self.db.execute("SELECT entity_id FROM core.provider_ids WHERE entity_type='competition' AND provider='opta' AND provider_key='La_Liga'").fetchone(),
            (c_laliga_canon,),
        )
        # 2) Wolves un-hijacked, real name restored, Leicester merged, legacy IDs redirect via api.internal_id!
        self.assertEqual(self.db.execute("SELECT name FROM core.teams WHERE id=%s", (t_wol_canon,)).fetchone()[0], "Wolverhampton Wanderers FC")
        self.assertEqual(self.db.execute("SELECT merged_into FROM core.teams WHERE id=%s", (t_wol_dup,)).fetchone(), (t_wol_canon,))
        self.assertEqual(self.db.execute("SELECT merged_into FROM core.teams WHERE id=%s", (t_lei_dup,)).fetchone(), (t_lei_canon,))
        self.assertEqual(
            self.db.execute("SELECT provider_key FROM core.provider_ids WHERE entity_type='team' AND provider='opta' AND entity_id=%s AND is_current", (t_wol_canon,)).fetchone(),
            ("op_wol_real",),
        )
        wol_dup_pub = self.db.execute("SELECT api.public_id('team', %s)", (t_wol_dup,)).fetchone()[0]
        self.assertEqual(self.db.execute("SELECT api.internal_id('team', %s)", (wol_dup_pub,)).fetchone()[0], t_wol_canon)
        # 3) All 3 duplicate matches deleted, Opta match keys & match_actions & xMetrics moved onto canonical PitchAPI matches!
        for dup_m in (m_wol_ars_op, m_liv_wol_op, m_elche_op):
            self.assertIsNone(self.db.execute("SELECT 1 FROM core.matches WHERE id=%s", (dup_m,)).fetchone())
        self.assertEqual(
            self.db.execute("SELECT entity_id FROM core.provider_ids WHERE entity_type='match' AND provider='opta' AND provider_key='op_wa'").fetchone(),
            (m_wol_ars_pa,),
        )
        self.assertEqual(
            self.db.execute("SELECT entity_id FROM core.provider_ids WHERE entity_type='match' AND provider='opta' AND provider_key='op_el'").fetchone(),
            (m_elche_pa,),
        )
        # Opta match_actions and xMetrics preserved on canonical match & canonical player!
        self.assertEqual(
            self.db.execute("SELECT team_id, player_id FROM core.match_actions WHERE season_id=2025 AND match_id=%s", (m_wol_ars_pa,)).fetchone(),
            (t_wol_canon, p_cunha_pa),
        )
        self.assertAlmostEqual(
            self.db.execute("SELECT xg FROM core.opta_player_xmetrics WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_wol_ars_pa, p_cunha_pa)).fetchone()[0],
            0.72,
            places=2,
        )
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM core.lineup_players WHERE season_id=2025 AND match_id=%s", (m_wol_ars_pa,)).fetchone()[0],
            1,
        )
        self.assertEqual(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_cunha_op,)).fetchone(), (p_cunha_pa,))
        # Stale agg rows purged cleanly
        self.assertEqual(self.db.execute("SELECT count(*) FROM agg.team_elo WHERE team_id=%s", (t_wol_dup,)).fetchone()[0], 0)
        self.assertEqual(self.db.execute("SELECT count(*) FROM agg.league_levels WHERE competition_id=%s", (c_laliga_dup,)).fetchone()[0], 0)

        # --- Hardening regressions (Astra + Fable + Codex review findings) ---
        from vega.panna.reconcile import _name_keys
        # 1) SC Wolves / AFC Liverpool must NEVER leak aliases to Wolverhampton / Liverpool
        self.assertNotIn("wolverhamptonwanderers", _name_keys("SC Wolves")[0])
        self.assertNotIn("liverpoolfc", _name_keys("AFC Liverpool")[0])
        # 2) repair_duplicate_entities(dry_run=False) as vega_collect WITHOUT calc_conn must fail fast!
        with psycopg.connect(DSN, autocommit=True) as collect_only:
            collect_only.execute("SET ROLE vega_collect")
            try:
                with self.assertRaisesRegex(RuntimeError, "CALC_CONN_REQUIRED_FOR_AGG_CLEANUP"):
                    repair_duplicate_entities(collect_only, calc_conn=None, dry_run=False)
            finally:
                collect_only.execute("RESET ROLE")
        # 3) Store._match_opta_only_match must NOT attach a new upcoming match to a finished match 18 days earlier!
        with self.db.transaction():
            m_fin_18d = self.db.execute(
                """INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source)
                   VALUES (%s, 2025, '2026-01-01', 'finished', %s, %s, 2, 0, 'opta') RETURNING id""",
                (seed["ed_epl"], t_liv, t_new),
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta','op_fin_18d',%s,true)",
                (m_fin_18d,),
            )
        self.db.execute("SET ROLE vega_collect")
        try:
            store = Store(self.db)
            future_18d = NormalizedFamily(
                rows={"core.matches": [{
                    "id": "m_pa_future_18d",
                    "home_team_id": "t_liv_pa",
                    "away_team_id": "t_new_pa",
                    "match_date": date(2026, 1, 19),
                    "status": "not_started",
                }]},
                references=[
                    EntityRef("team", "t_liv_pa", {"name": "Liverpool"}),
                    EntityRef("team", "t_new_pa", {"name": "Newcastle United"}),
                ],
            )
            new_mids = store.save_matches(future_18d, seed["ed_epl"], family="summary")
            self.assertNotEqual(new_mids[0], m_fin_18d)
        finally:
            self.db.execute("RESET ROLE")
        # 4) Neutral-venue reversed orientation preserves canonical (B-A 1-2) score instead of flipping to (2-1)!
        with self.db.transaction():
            ed_ucl = seed["ed_ucl"]
            m_neut = self.db.execute(
                """INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, home_score_ht, away_score_ht, source)
                   VALUES (%s, 2025, '2026-05-30', 'finished', %s, %s, 1, 2, 0, 1, 'pitchapi') RETURNING id""",
                (ed_ucl, seed["t_ars"], t_liv),
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi','m_neut_pa',%s,true)",
                (m_neut,),
            )
        fx_neut = [{
            "match_id": "op_neut_rev", "competition": "UCL", "season_id": 2025, "season_raw": "2025-2026",
            "match_date": date(2026, 5, 30), "match_status": "Played",
            "home_team_id": "zzz_liv_real", "home_team": "Liverpool FC",
            "away_team_id": "zzz_ars_real", "away_team": "Arsenal FC",
            "home_score": 2, "away_score": 1, "home_score_ht": 1, "away_score_ht": 0,
            "attendance": 70000, "venue_neutral": True,
        }]
        self.db.execute("SET ROLE vega_collect")
        try:
            with self.db.transaction():
                nm, _ = reconcile_matches(self.db, fx_neut, comp_map, team_map, {2025})
            self.assertEqual(nm["op_neut_rev"][0], m_neut)
            # Scores stay 1-2 (HT 0-1) in canonical B-A orientation, NOT flipped to 2-1!
            self.assertEqual(
                self.db.execute("SELECT home_score, away_score, home_score_ht, away_score_ht FROM core.matches WHERE id=%s", (m_neut,)).fetchone(),
                (1, 2, 0, 1),
            )
            # Replay on already-linked reversed match ALSO keeps 1-2!
            with self.db.transaction():
                reconcile_matches(self.db, fx_neut, comp_map, team_map, {2025})
            self.assertEqual(
                self.db.execute("SELECT home_score, away_score, home_score_ht, away_score_ht FROM core.matches WHERE id=%s", (m_neut,)).fetchone(),
                (1, 2, 0, 1),
            )
        finally:
            self.db.execute("RESET ROLE")
        # 5) Saudi_League + Saudi_Pro_League both map to ONE canonical KSA competition (0 duplicate created!)
        with self.db.transaction():
            self.db.execute("INSERT INTO core.countries(code, name_fr) VALUES ('KSA', 'Arabie saoudite') ON CONFLICT DO NOTHING")
            c_ksa = self.db.execute(
                "INSERT INTO core.competitions(name, country_code, kind, tier) VALUES ('Saudi Pro League', 'KSA', 'league', 1) RETURNING id"
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('competition','pitchapi','l_ksa_pa',%s,true)",
                (c_ksa,),
            )
        self.db.execute("SET ROLE vega_collect")
        try:
            with self.db.transaction():
                ksa_map = reconcile_competitions(self.db, {"Saudi_Pro_League", "Saudi_League"}, {"KSA"})
            self.assertEqual(ksa_map["Saudi_Pro_League"], c_ksa)
            self.assertEqual(ksa_map["Saudi_League"], c_ksa)
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM core.competitions WHERE country_code='KSA'").fetchone()[0],
                1,
            )
        finally:
            self.db.execute("RESET ROLE")

    # ------------------------------------------------------------------
    # PN-46: Player matcher hardening (Unicode, token-subset, non-greedy, bio guard, alias resolution)
    # ------------------------------------------------------------------
    def test_pn46_player_matcher_unicode_bio_and_non_greedy_assignment(self):
        from vega.panna.reconcile import (
            _enrich_player_bio,
            _is_abbreviated_player_name,
            _name_tokens,
            _player_names_compatible,
            reconcile_players_for_appearances,
        )

        # 1) Unicode transliteration: ß -> ss, ø -> o, ł -> l, đ -> d, æ -> ae, œ -> oe; Unicode initials
        self.assertEqual(_name_tokens("M. Faßbender"), ["m", "fassbender"])
        self.assertEqual(_name_tokens("Martin Ødegaard"), ["martin", "odegaard"])
        self.assertEqual(_name_tokens("Dominik Piła"), ["dominik", "pila"])
        self.assertEqual(_name_tokens("Milan Đurić"), ["milan", "duric"])
        self.assertTrue(_player_names_compatible("M. Faßbender", "Morgan Fassbender"))
        self.assertTrue(_is_abbreviated_player_name("Š. Kováč"))
        self.assertTrue(_is_abbreviated_player_name("Ł. Skorupski"))

        # 2) Live Kim/Kim & Salah Mohsen/Mohamed Salah bugs MUST be rejected while valid multi-surname stays True
        self.assertFalse(_player_names_compatible("Kim Min-Jae", "Kim Kyeong-Min"))
        self.assertFalse(_player_names_compatible("Kim Min-Jae", "Kim Kyeong-Min", same_shirt=True))
        self.assertFalse(_player_names_compatible("Salah Mohsen", "Mohamed Salah"))
        self.assertFalse(_player_names_compatible("Salah Mohsen", "Mohamed Salah", same_shirt=True))
        self.assertTrue(_player_names_compatible("L. Díaz", "Luis Díaz Marulanda"))
        self.assertTrue(_player_names_compatible("H. Son", "Son Heung-Min"))

        # 3) Context-only surname transliteration skeleton (Hegazi/Hegazy, Labidi/Laabidi, Youssef/Youssif)
        self.assertTrue(_player_names_compatible("Ali Youssif", "Ali Youssef", same_shirt=True))
        self.assertTrue(_player_names_compatible("C. Laabidi", "Chiheb Labidi", same_shirt=True))
        self.assertTrue(_player_names_compatible("Ahmed Hegazy", "Ahmed Hegazi", same_shirt=True))
        self.assertFalse(_player_names_compatible("Ali Youssif", "Ali Youssef", same_shirt=False))

        # 4) Non-greedy assignment + coverage check + DOB veto + strict _enrich_player_bio + demoted alias resolution
        self._reset_data()
        seed = self._seed_pitchapi_world()
        with self.db.transaction():
            self.db.execute("INSERT INTO core.countries(code, name_fr) VALUES ('EGY', 'Égypte') ON CONFLICT DO NOTHING")
            t_liv = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Liverpool FC', 'ENG') RETURNING id").fetchone()[0]
            t_masry = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Al Masry SC', 'EGY') RETURNING id").fetchone()[0]
            t_egy = self.db.execute("INSERT INTO core.teams(name, country_code, is_national) VALUES ('Egypt', 'EGY', true) RETURNING id").fetchone()[0]
            p_salah = self.db.execute(
                "INSERT INTO core.players(name, birth_date, country_code) VALUES ('Mohamed Salah', '1992-06-15', 'EGY') RETURNING id"
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('player','pitchapi','p_salah_pa',%s,true)",
                (p_salah,),
            )
            # 3 Liverpool matches + 1 Egypt match on PitchAPI
            liv_mids = []
            for d_off in (1, 8, 15):
                mid = self.db.execute(
                    """INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, source)
                       VALUES (%s, 2025, %s, 'finished', %s, %s, 'pitchapi') RETURNING id""",
                    (seed["ed_epl"], date(2025, 9, d_off), t_liv, seed["t_ars"]),
                ).fetchone()[0]
                self.db.execute(
                    "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, shirt_number, is_starter) VALUES (2025, %s, %s, %s, 11, true)",
                    (mid, t_liv, p_salah),
                )
                self.db.execute(
                    "INSERT INTO ops.family_provenance(match_id, family, provider) VALUES (%s, 'lineups', 'pitchapi') ON CONFLICT DO NOTHING",
                    (mid,),
                )
                liv_mids.append(mid)
            egy_mid = self.db.execute(
                """INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, source)
                   VALUES (%s, 2025, '2025-10-10', 'finished', %s, %s, 'pitchapi') RETURNING id""",
                (seed["ed_epl"], t_egy, seed["t_ars"]),
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, shirt_number, is_starter) VALUES (2025, %s, %s, %s, 11, true)",
                (egy_mid, t_egy, p_salah),
            )
            self.db.execute(
                "INSERT INTO ops.family_provenance(match_id, family, provider) VALUES (%s, 'lineups', 'pitchapi') ON CONFLICT DO NOTHING",
                (egy_mid,),
            )
            # 3 Al Masry Opta matches
            masry_mids = []
            for d_off in (2, 9, 16):
                mid = self.db.execute(
                    """INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, source)
                       VALUES (%s, 2025, %s, 'finished', %s, %s, 'opta') RETURNING id""",
                    (seed["ed_epl"], date(2025, 9, d_off), t_masry, seed["t_ars"]),
                ).fetchone()[0]
                masry_mids.append(mid)
            # Pre-seed an existing demoted historical Opta alias on a linked player to test non-current lookup
            p_hist = self.db.execute("INSERT INTO core.players(name) VALUES ('Morgan Fassbender') RETURNING id").fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('player','opta','op_hist_cur',%s,true), ('player','opta','op_hist_old',%s,false)",
                (p_hist, p_hist),
            )

        apps = []
        # Hijacker sorts FIRST alphabetically ('aaa_salah_mohsen') and shares 1 Egypt match, 3 Al Masry matches
        for m in masry_mids:
            apps.append({"player_id": "aaa_salah_mohsen", "player_name": "Salah Mohsen", "vega_match_id": m, "vega_team_id": t_masry, "shirt_number": 9})
        apps.append({"player_id": "aaa_salah_mohsen", "player_name": "Salah Mohsen", "vega_match_id": egy_mid, "vega_team_id": t_egy, "shirt_number": 19})
        # Real Mohamed Salah sorts LAST ('zzz_mo_salah') and shares all 3 Liverpool matches #11 + Egypt #11
        for m in liv_mids:
            apps.append({"player_id": "zzz_mo_salah", "player_name": "Mohamed Salah", "vega_match_id": m, "vega_team_id": t_liv, "shirt_number": 11})
        apps.append({"player_id": "zzz_mo_salah", "player_name": "Mohamed Salah", "vega_match_id": egy_mid, "vega_team_id": t_egy, "shirt_number": 11})
        # Historical alias appearance MUST resolve to p_hist without creating a duplicate
        apps.append({"player_id": "op_hist_old", "player_name": "M. Faßbender", "vega_match_id": liv_mids[0], "vega_team_id": seed["t_ars"], "shirt_number": 7})

        bio_map = {
            "aaa_salah_mohsen": {"player_name": "Salah Mohsen", "dob": date(1998, 9, 1), "country_code": "EGY", "height_cm": 184},
            "zzz_mo_salah": {"player_name": "Mohamed Salah", "dob": date(1992, 6, 15), "country_code": "EGY", "height_cm": 175},
        }
        self.db.execute("SET ROLE vega_collect")
        try:
            with self.db.transaction():
                linked = reconcile_players_for_appearances(self.db, apps, bio_map, {"ENG", "FRA", "EGY"})
            self.assertEqual(linked["zzz_mo_salah"], p_salah)
            self.assertNotEqual(linked["aaa_salah_mohsen"], p_salah)
            self.assertEqual(linked["op_hist_old"], p_hist)
            self.assertEqual(
                self.db.execute("SELECT name, birth_date FROM core.players WHERE id=%s", (p_salah,)).fetchone(),
                ("Mohamed Salah", date(1992, 6, 15)),
            )

            # Strict _enrich_player_bio MUST NOT overwrite conflicting DOB or incompatible name
            vp = {p_salah: ("Mohamed Salah", date(1992, 6, 15), "EGY", 175)}
            with self.db.transaction():
                _enrich_player_bio(self.db, p_salah, "Salah Mohsen", date(1998, 9, 1), "TUN", 184, vp, {"ENG", "EGY", "TUN"})
            self.assertEqual(
                self.db.execute("SELECT name, birth_date, country_code, height_cm FROM core.players WHERE id=%s", (p_salah,)).fetchone(),
                ("Mohamed Salah", date(1992, 6, 15), "EGY", 175),
            )
            self.assertGreaterEqual(
                self.db.execute("SELECT count(*) FROM ops.identity_review WHERE entity_type='player' AND reason='PLAYER_BIO_CONFLICT'").fetchone()[0],
                1,
            )
        finally:
            self.db.execute("RESET ROLE")

    # ------------------------------------------------------------------
    # PN-47: Player un-hijack with hijacker isolation + slot equivalence + brother veto
    # ------------------------------------------------------------------
    def test_pn47_player_unhijack_isolation_and_brother_veto(self):
        from vega.panna.reconcile import repair_duplicate_players

        self._reset_data()
        seed = self._seed_pitchapi_world()
        with self.db.transaction():
            self.db.execute("INSERT INTO core.countries(code, name_fr) VALUES ('EGY', 'Égypte'), ('KSA', 'Arabie saoudite') ON CONFLICT DO NOTHING")
            t_liv = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Liverpool FC', 'ENG') RETURNING id").fetchone()[0]
            t_masry = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Al Masry SC', 'EGY') RETURNING id").fetchone()[0]
            t_nantes = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('FC Nantes', 'FRA') RETURNING id").fetchone()[0]
            t_riyadh = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Al Riyadh SC', 'KSA') RETURNING id").fetchone()[0]

            # 1) Hijacked Mohamed Salah (p_salah_pa overwritten by Salah Mohsen + polluted with 2 Al Masry Opta matches!)
            p_salah_pa = self.db.execute(
                "INSERT INTO core.players(name, birth_date, country_code, height_cm) VALUES ('Salah Mohsen', '1998-09-01', 'EGY', 184) RETURNING id"
            ).fetchone()[0]
            self.db.execute(
                """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current)
                   VALUES ('player','pitchapi','p_1reWwN',%s,true), ('player','opta','op_salah_mohsen',%s,true)""",
                (p_salah_pa, p_salah_pa),
            )
            self.db.execute(
                """INSERT INTO core.entity_names(entity_type, entity_id, name, normalized, kind, source)
                   VALUES ('player', %s, 'Mohamed Salah', 'mohamed salah', 'source_spelling', 'pitchapi'),
                          ('player', %s, 'Salah Mohsen', 'salah mohsen', 'source_spelling', 'opta')""",
                (p_salah_pa, p_salah_pa),
            )
            p_salah_dup = self.db.execute(
                "INSERT INTO core.players(name, birth_date, country_code, height_cm) VALUES ('Mohamed Salah', '1992-06-15', 'EGY', 175) RETURNING id"
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('player','opta','op_mo_salah',%s,true)",
                (p_salah_dup,),
            )

            # 3 Liverpool matches (PitchAPI on p_salah_pa + Opta on p_salah_dup, exact same shirt #11, starter, 90 min!)
            liv_mids = []
            for d_off in (1, 8, 15):
                mid = self.db.execute(
                    """INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, source)
                       VALUES (%s, 2025, %s, 'finished', %s, %s, 'pitchapi') RETURNING id""",
                    (seed["ed_epl"], date(2025, 9, d_off), t_liv, seed["t_ars"]),
                ).fetchone()[0]
                self.db.execute(
                    "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi',%s,%s,true), ('match','opta',%s,%s,true)",
                    (f"m_liv_pa_{d_off}", mid, f"op_liv_{d_off}", mid),
                )
                self.db.execute("INSERT INTO ops.family_provenance(match_id, family, provider) VALUES (%s, 'lineups', 'pitchapi')", (mid,))
                self.db.execute(
                    """INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, shirt_number, is_starter)
                       VALUES (2025, %s, %s, %s, 11, true), (2025, %s, %s, %s, 11, true)""",
                    (mid, t_liv, p_salah_pa, mid, t_liv, p_salah_dup),
                )
                self.db.execute(
                    "INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025, %s, %s, %s, 90)",
                    (mid, t_liv, p_salah_dup),
                )
                self.db.execute(
                    """INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played, goals, xg)
                       VALUES (2025, %s, %s, %s, 90, 1, NULL), (2025, %s, %s, %s, 90, 1, 0.72)""",
                    (mid, t_liv, p_salah_pa, mid, t_liv, p_salah_dup),
                )
                self.db.execute(
                    "INSERT INTO core.opta_player_xmetrics(season_id, match_id, team_id, player_id, xg) VALUES (2025, %s, %s, %s, 0.72)",
                    (mid, t_liv, p_salah_dup),
                )
                liv_mids.append(mid)

            # 2 Al Masry SC Opta-only CAF matches currently polluting p_salah_pa!
            masry_mids = []
            for d_off in (3, 10):
                mid = self.db.execute(
                    """INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, source)
                       VALUES (%s, 2025, %s, 'finished', %s, %s, 'opta') RETURNING id""",
                    (seed["ed_epl"], date(2025, 10, d_off), t_masry, seed["t_ars"]),
                ).fetchone()[0]
                self.db.execute(
                    "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta',%s,%s,true)",
                    (f"op_masry_{d_off}", mid),
                )
                self.db.execute("INSERT INTO ops.family_provenance(match_id, family, provider) VALUES (%s, 'lineups', 'opta'), (%s, 'player_stats', 'opta')", (mid, mid))
                self.db.execute(
                    "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, shirt_number, is_starter) VALUES (2025, %s, %s, %s, 9, true)",
                    (mid, t_masry, p_salah_pa),
                )
                self.db.execute(
                    "INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025, %s, %s, %s, 85)",
                    (mid, t_masry, p_salah_pa),
                )
                self.db.execute(
                    "INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played, goals, xg) VALUES (2025, %s, %s, %s, 85, 1, 0.55)",
                    (mid, t_masry, p_salah_pa),
                )
                self.db.execute(
                    "INSERT INTO core.opta_player_xmetrics(season_id, match_id, team_id, player_id, xg) VALUES (2025, %s, %s, %s, 0.55)",
                    (mid, t_masry, p_salah_pa),
                )
                self.db.execute(
                    "INSERT INTO core.match_actions(season_id, match_id, ordinal, team_id, player_id, event_id, type_code, minute, x, y) VALUES (2025, %s, 1, %s, %s, %s, 1, 10, 50.0, 50.0)",
                    (mid, t_masry, p_salah_pa, 9000 + d_off),
                )
                masry_mids.append(mid)

            # 2) Transliteration duplicate: Ali Youssef (PitchAPI) vs Ali Youssif (Opta) on 2 Nantes matches #24
            p_yous_pa = self.db.execute("INSERT INTO core.players(name) VALUES ('Ali Youssef') RETURNING id").fetchone()[0]
            p_yous_op = self.db.execute("INSERT INTO core.players(name) VALUES ('Ali Youssif') RETURNING id").fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('player','pitchapi','p_2zmGFX',%s,true), ('player','opta','op_youssif',%s,true)",
                (p_yous_pa, p_yous_op),
            )
            for d_off in (5, 12):
                mid = self.db.execute(
                    "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, source) VALUES (%s, 2025, %s, 'finished', %s, %s, 'pitchapi') RETURNING id",
                    (seed["ed_epl"], date(2025, 11, d_off), t_nantes, seed["t_ars"]),
                ).fetchone()[0]
                self.db.execute(
                    "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, shirt_number, is_starter) VALUES (2025, %s, %s, %s, 24, true), (2025, %s, %s, %s, 24, true)",
                    (mid, t_nantes, p_yous_pa, mid, t_nantes, p_yous_op),
                )

            # 3) Brother/teammate HARD VETO: Abdulelah Al Khaibari (#8) vs Abdulmalik Al Khaibari (#33) co-listed on same Al Riyadh Opta sheet!
            p_abdulmalik = self.db.execute("INSERT INTO core.players(name) VALUES ('Abdulmalik Al Khaibari') RETURNING id").fetchone()[0]
            p_abdulelah = self.db.execute("INSERT INTO core.players(name) VALUES ('Abdulelah Al Khaibari') RETURNING id").fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('player','pitchapi','p_2SFz1a',%s,true), ('player','opta','op_abdulelah',%s,true)",
                (p_abdulelah, p_abdulelah),
            )
            m_riyadh = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, source) VALUES (%s, 2025, '2025-11-20', 'finished', %s, %s, 'pitchapi') RETURNING id",
                (seed["ed_epl"], t_riyadh, seed["t_ars"]),
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, shirt_number, is_starter) VALUES (2025, %s, %s, %s, 8, true), (2025, %s, %s, %s, 33, false)",
                (m_riyadh, t_riyadh, p_abdulelah, m_riyadh, t_riyadh, p_abdulmalik),
            )
            self.db.execute(
                "INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025, %s, %s, %s, 90), (2025, %s, %s, %s, 0)",
                (m_riyadh, t_riyadh, p_abdulelah, m_riyadh, t_riyadh, p_abdulmalik),
            )

        with psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            self.db.execute("SET ROLE vega_collect")
            try:
                dry = repair_duplicate_players(self.db, calc_conn=calc_conn, dry_run=True)
                self.assertEqual(dry["unhijack_found"], 1)
                self.assertEqual(dry["pairs_found"], 2)  # Salah + Ali Youssif; NEVER Al Khaibari!

                res = repair_duplicate_players(self.db, calc_conn=calc_conn, dry_run=False)
                self.assertEqual(res["unhijack_repaired"], 1)
                self.assertEqual(res["merged"], 2)

                # Verify Mohamed Salah (p_salah_pa) restored cleanly with 0 Al Masry matches!
                self.assertEqual(
                    self.db.execute("SELECT name, birth_date FROM core.players WHERE id=%s", (p_salah_pa,)).fetchone(),
                    ("Mohamed Salah", date(1992, 6, 15)),
                )
                self.assertEqual(
                    self.db.execute(
                        "SELECT provider_key FROM core.provider_ids WHERE entity_type='player' AND provider='opta' AND entity_id=%s AND is_current",
                        (p_salah_pa,),
                    ).fetchone()[0],
                    "op_mo_salah",
                )
                self.assertEqual(
                    self.db.execute("SELECT count(*) FROM core.lineup_players WHERE player_id=%s AND team_id=%s", (p_salah_pa, t_masry)).fetchone()[0],
                    0,
                )
                self.assertEqual(
                    self.db.execute("SELECT count(*) FROM core.opta_player_xmetrics WHERE player_id=%s AND team_id=%s", (p_salah_pa, t_liv)).fetchone()[0],
                    3,
                )
                # Verify Salah Mohsen isolated onto a clean new player row holding ALL 2 Al Masry matches + actions!
                h_pid = self.db.execute(
                    "SELECT entity_id FROM core.provider_ids WHERE entity_type='player' AND provider='opta' AND provider_key='op_salah_mohsen' AND is_current"
                ).fetchone()[0]
                self.assertNotIn(h_pid, (p_salah_pa, p_salah_dup))
                self.assertEqual(
                    self.db.execute("SELECT name, birth_date FROM core.players WHERE id=%s", (h_pid,)).fetchone(),
                    ("Salah Mohsen", date(1998, 9, 1)),
                )
                self.assertEqual(
                    self.db.execute("SELECT count(*) FROM core.lineup_players WHERE player_id=%s AND team_id=%s", (h_pid, t_masry)).fetchone()[0],
                    2,
                )
                self.assertEqual(
                    self.db.execute("SELECT count(*) FROM core.match_actions WHERE player_id=%s AND team_id=%s", (h_pid, t_masry)).fetchone()[0],
                    2,
                )
                # Verify redirect & api.search cleanliness (merged player excluded even via entity_names, Salah Mohsen alias removed from Salah!)
                self.assertEqual(
                    self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_salah_dup,)).fetchone()[0],
                    p_salah_pa,
                )
                self.assertEqual(
                    self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_yous_op,)).fetchone()[0],
                    p_yous_pa,
                )
                # Verify Al Khaibari brothers stayed distinct!
                self.assertIsNone(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_abdulelah,)).fetchone()[0])
                self.assertIsNone(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_abdulmalik,)).fetchone()[0])

                # Second dry-run MUST be 0/0!
                dry2 = repair_duplicate_players(self.db, calc_conn=calc_conn, dry_run=True)
                self.assertEqual(dry2["unhijack_found"], 0)
                self.assertEqual(dry2["pairs_found"], 0)
            finally:
                self.db.execute("RESET ROLE")

        # Verify api.search excludes merged players on entity_names branch AND does not leak Salah Mohsen on p_salah_pa!
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM api.search WHERE entity_type='player' AND entity_id=%s", (p_salah_dup,)).fetchone()[0],
            0,
        )
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM api.search WHERE entity_type='player' AND entity_id=%s AND normalized='salah mohsen'", (p_salah_pa,)).fetchone()[0],
            0,
        )

    # ------------------------------------------------------------------
    # PN-48: PitchAPI-vs-PitchAPI duplicate match prevention, Stage 3a repair, & historical redirects
    # ------------------------------------------------------------------
    def test_pn48_pitchapi_duplicate_matches_prevention_redirects_and_stage3a(self):
        from vega.panna.reconcile import repair_duplicate_entities
        from vega.store import Store

        self._reset_data()
        seed = self._seed_pitchapi_world()
        with self.db.transaction():
            self.db.execute(
                """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current)
                   VALUES ('team','pitchapi','t_psg_pa',%s,true), ('team','pitchapi','t_ars_pa',%s,true),
                          ('competition','pitchapi','l_l1_pa_test',%s,true)
                   ON CONFLICT DO NOTHING""",
                (seed["t_psg"], seed["t_ars"], self.db.execute("SELECT competition_id FROM core.competition_seasons WHERE id=%s", (seed["ed_epl"],)).fetchone()[0]),
            )
            self.db.execute("UPDATE core.competition_seasons SET native_label='2025/2026' WHERE id=%s", (seed["ed_epl"],))

        # 1) Store.save_matches: same-batch duplicate PitchAPI keys collapse to ONE row; alias never overwrites!
        class _Batch:
            unknown_paths = ()
            references = ()
            def __init__(self, rows):
                self.rows = rows

        store = Store(self.db)
        self.db.execute("SET ROLE vega_collect")
        try:
            b1 = _Batch({
                "core.matches": [
                    {"id": "m_dup_b", "match_date": date(2026, 5, 23), "status": "not_started", "home_team_id": "t_psg001", "away_team_id": "t_ars001"},
                    {"id": "m_dup_a", "match_date": date(2026, 5, 23), "status": "not_started", "home_team_id": "t_psg001", "away_team_id": "t_ars001"},
                ]
            })
            ids1 = store.save_matches(b1, seed["ed_epl"])
            self.assertEqual(len(set(ids1)), 1)
            canon_m = ids1[0]
            # Smallest key 'm_dup_a' is current; 'm_dup_b' is historical alias
            cur_k = self.db.execute(
                "SELECT provider_key FROM core.provider_ids WHERE entity_type='match' AND provider='pitchapi' AND entity_id=%s AND is_current",
                (canon_m,),
            ).fetchone()[0]
            self.assertEqual(cur_k, "m_dup_a")
            self.assertEqual(
                self.db.execute(
                    "SELECT entity_id, is_current FROM core.provider_ids WHERE entity_type='match' AND provider='pitchapi' AND provider_key='m_dup_b'"
                ).fetchone(),
                (canon_m, False),
            )
            # Cross-batch new key on ±1d unplayed attaches as alias without inserting a 2nd row, and alias cannot overwrite date!
            b2 = _Batch({
                "core.matches": [
                    {"id": "m_dup_c", "match_date": date(2026, 5, 24), "status": "not_started", "home_team_id": "t_psg001", "away_team_id": "t_ars001"},
                ]
            })
            ids2 = store.save_matches(b2, seed["ed_epl"])
            self.assertEqual(ids2, [canon_m])
            self.assertEqual(self.db.execute("SELECT match_date FROM core.matches WHERE id=%s", (canon_m,)).fetchone()[0], date(2026, 5, 23))

            # Legitimate second meeting 150 days apart (Apertura/Clausura) MUST remain a separate match!
            b3 = _Batch({
                "core.matches": [
                    {"id": "m_clausura", "match_date": date(2026, 10, 20), "status": "not_started", "home_team_id": "t_psg001", "away_team_id": "t_ars001"},
                ]
            })
            ids3 = store.save_matches(b3, seed["ed_epl"])
            self.assertNotEqual(ids3[0], canon_m)
        finally:
            self.db.execute("RESET ROLE")

        # 2) Stage 3a in repair_duplicate_entities: PitchAPI-vs-PitchAPI + blocked Opta + keyless archive + redirects!
        with self.db.transaction():
            # Saudi mirror: 2 identical PitchAPI rows + 1 Opta row on same day -> MUST collapse to 1 row in ONE run!
            m_s1 = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, source) VALUES (%s, 2025, '2026-04-10', 'not_started', %s, %s, 'pitchapi') RETURNING id",
                (seed["ed_epl"], seed["t_ars"], seed["t_psg"]),
            ).fetchone()[0]
            m_s2 = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, source) VALUES (%s, 2025, '2026-04-10', 'not_started', %s, %s, 'pitchapi') RETURNING id",
                (seed["ed_epl"], seed["t_ars"], seed["t_psg"]),
            ).fetchone()[0]
            m_so = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, source) VALUES (%s, 2025, '2026-04-10', 'not_started', %s, %s, 'opta') RETURNING id",
                (seed["ed_epl"], seed["t_ars"], seed["t_psg"]),
            ).fetchone()[0]
            self.db.execute(
                """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current)
                   VALUES ('match','pitchapi','m_saudi_1',%s,true), ('match','pitchapi','m_saudi_2',%s,true), ('match','opta','op_saudi_1',%s,true)""",
                (m_s1, m_s2, m_so),
            )
            # Keyless archive row vs PitchAPI row on same day with exact score -> collapses to PitchAPI winner!
            m_arch = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2026-03-01', 'finished', %s, %s, 2, 0, 'pitchapi') RETURNING id",
                (seed["ed_epl"], seed["t_ars"], seed["t_psg"]),
            ).fetchone()[0]
            m_arch_pa = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2026-03-01', 'finished', %s, %s, 2, 0, 'pitchapi') RETURNING id",
                (seed["ed_epl"], seed["t_ars"], seed["t_psg"]),
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi','m_arch_pa',%s,true)",
                (m_arch_pa,),
            )

        with psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            self.db.execute("SET ROLE vega_collect")
            try:
                res = repair_duplicate_entities(self.db, calc_conn=calc_conn, dry_run=False)
                self.assertEqual(res["pitch_dup_matches_merged"], 2)  # m_s2 -> m_s1 and m_arch -> m_arch_pa
                self.assertEqual(res["matches_merged"], 1)  # m_so -> m_s1 unlocked in the SAME pass!
                # Verify 1 single Saudi match remains with both PitchAPI keys + Opta key
                self.assertEqual(
                    self.db.execute("SELECT count(*) FROM core.matches WHERE match_date='2026-04-10' AND home_team_id=%s", (seed["t_ars"],)).fetchone()[0],
                    1,
                )
                self.assertEqual(
                    self.db.execute("SELECT entity_id FROM core.provider_ids WHERE entity_type='match' AND provider='opta' AND provider_key='op_saudi_1'").fetchone()[0],
                    m_s1,
                )
                dry2 = repair_duplicate_entities(self.db, calc_conn=calc_conn, dry_run=True)
                self.assertEqual(dry2["pitch_dup_matches_found"], 0)
                self.assertEqual(dry2["matches_found"], 0)
            finally:
                self.db.execute("RESET ROLE")

        # Verify historical PitchAPI key AND retired m_v* native ID both resolve via api.internal_id under vega_read!
        with psycopg.connect(DSN, autocommit=True) as read_conn:
            read_conn.execute("SET ROLE vega_read")
            self.assertEqual(read_conn.execute("SELECT api.internal_id('match', 'm_saudi_2')").fetchone()[0], m_s1)
            self.assertEqual(read_conn.execute("SELECT api.internal_id('match', %s)", (f"m_v{m_so:07d}",)).fetchone()[0], m_s1)

    # ------------------------------------------------------------------
    # PN-49: Tier 5 edition regularity sweep for long-range reschedules (> 21d) + split/cup/suspended guards
    # ------------------------------------------------------------------
    def test_pn49_long_range_reschedule_tier5_regularity_and_split_guard(self):
        from vega.panna.reconcile import reconcile_matches, repair_duplicate_entities

        self._reset_data()
        seed = self._seed_pitchapi_world()
        with self.db.transaction():
            self.db.execute("INSERT INTO core.seasons(id, label) VALUES (2026, '2026/2027') ON CONFLICT DO NOTHING")
            self.db.execute("INSERT INTO core.countries(code, name_fr) VALUES ('NED', 'Pays-Bas') ON CONFLICT DO NOTHING")
            c_ned = self.db.execute(
                "INSERT INTO core.competitions(name, country_code, kind, tier) VALUES ('Eredivisie', 'NED', 'league', 1) RETURNING id"
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('competition','pitchapi','l_ned_pa',%s,true), ('competition','opta','Eredivisie',%s,true)",
                (c_ned, c_ned),
            )
            ed_ned = self.db.execute(
                "INSERT INTO core.competition_seasons(competition_id, season_id, native_label) VALUES (%s, 2026, '2026/2027') RETURNING id",
                (c_ned,),
            ).fetchone()[0]
            self.db.execute("SELECT core.ensure_season_partitions(2026)")

            # 6 teams -> 6 * 5 = 30 ordered pairs (exact regular double round-robin k=1!)
            teams = []
            for idx in range(6):
                tid = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES (%s, 'NED') RETURNING id", (f"NED Club {idx}",)).fetchone()[0]
                self.db.execute(
                    "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('team','pitchapi',%s,%s,true), ('team','opta',%s,%s,true)",
                    (f"t_ned_pa_{idx}", tid, f"op_ned_{idx}", tid),
                )
                teams.append(tid)

            # Seed all 30 PitchAPI matches (pair (0, 1) on 2026-12-12, all others on unique dates)
            m_twente_pa = None
            opta_fixtures = []
            day_i = 0
            for i in range(6):
                for j in range(6):
                    if i == j:
                        continue
                    day_i += 1
                    pa_date = date(2026, 12, 12) if (i, j) == (0, 1) else date(2026, 8, 1) + timedelta(days=day_i * 5)
                    op_date = date(2027, 2, 6) if (i, j) == (0, 1) else pa_date  # 56 days apart!
                    mid = self.db.execute(
                        "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, source) VALUES (%s, 2026, %s, 'not_started', %s, %s, 'pitchapi') RETURNING id",
                        (ed_ned, pa_date, teams[i], teams[j]),
                    ).fetchone()[0]
                    self.db.execute(
                        "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi',%s,%s,true)",
                        (f"m_ned_pa_{i}_{j}", mid),
                    )
                    if (i, j) == (0, 1):
                        m_twente_pa = mid
                    opta_fixtures.append({
                        "match_id": f"op_ned_m_{i}_{j}", "competition": "Eredivisie", "season_id": 2026, "season_raw": "2026-2027",
                        "match_date": op_date, "match_status": "Fixture",
                        "home_team_id": f"op_ned_{i}", "home_team": f"NED Club {i}",
                        "away_team_id": f"op_ned_{j}", "away_team": f"NED Club {j}",
                        "home_score": None, "away_score": None, "home_score_ht": None, "away_score_ht": None, "attendance": None,
                    })

            # Negative control: non-regular / partial split edition (missing 1 pair) + 56-day gap -> MUST NOT link!
            c_split = self.db.execute(
                "INSERT INTO core.competitions(name, country_code, kind, tier) VALUES ('Split League', 'NED', 'league', 1) RETURNING id"
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('competition','pitchapi','l_spl_pa',%s,true), ('competition','opta','Split_League',%s,true)",
                (c_split, c_split),
            )
            ed_split = self.db.execute(
                "INSERT INTO core.competition_seasons(competition_id, season_id, native_label) VALUES (%s, 2026, '2026/2027') RETURNING id",
                (c_split,),
            ).fetchone()[0]
            m_spl_pa = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, source) VALUES (%s, 2026, '2026-12-12', 'not_started', %s, %s, 'pitchapi') RETURNING id",
                (ed_split, teams[0], teams[1]),
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi','m_spl_pa',%s,true)",
                (m_spl_pa,),
            )
            opta_split = [{
                "match_id": "op_spl_m_0_1", "competition": "Split_League", "season_id": 2026, "season_raw": "2026-2027",
                "match_date": date(2027, 2, 6), "match_status": "Fixture",
                "home_team_id": "op_ned_0", "home_team": "NED Club 0",
                "away_team_id": "op_ned_1", "away_team": "NED Club 1",
                "home_score": None, "away_score": None, "home_score_ht": None, "away_score_ht": None, "attendance": None,
            }]

        comp_map = {"Eredivisie": c_ned, "Split_League": c_split}
        team_map = {f"op_ned_{i}": teams[i] for i in range(6)}

        self.db.execute("SET ROLE vega_collect")
        try:
            with self.db.transaction():
                linked_ned, _ = reconcile_matches(self.db, opta_fixtures + opta_split, comp_map, team_map, {2026})
            # Regular Eredivisie 56-day reschedule MUST link (30 matches total, NOT 31!) and adopt Opta's 2027-02-06 date!
            self.assertEqual(linked_ned["op_ned_m_0_1"][0], m_twente_pa)
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE competition_season_id=%s", (ed_ned,)).fetchone()[0], 30)
            self.assertEqual(self.db.execute("SELECT match_date FROM core.matches WHERE id=%s", (m_twente_pa,)).fetchone()[0], date(2027, 2, 6))
            # Non-regular split edition MUST NOT link across 56 days (2 separate matches)!
            self.assertNotEqual(linked_ned["op_spl_m_0_1"][0], m_spl_pa)
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE competition_season_id=%s", (ed_split,)).fetchone()[0], 2)
        finally:
            self.db.execute("RESET ROLE")

        # Also verify repair_duplicate_entities Stage 3b Tier 5 merges an already-existing 56-day duplicate in a regular edition!
        with self.db.transaction():
            self.db.execute("DELETE FROM core.provider_ids WHERE entity_type='match' AND provider='opta' AND provider_key='op_ned_m_0_1'")
            self.db.execute("UPDATE core.matches SET match_date='2026-12-12', source='pitchapi' WHERE id=%s", (m_twente_pa,))
            m_twente_op = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, source) VALUES (%s, 2026, '2027-02-06', 'not_started', %s, %s, 'opta') RETURNING id",
                (ed_ned, teams[0], teams[1]),
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta','op_ned_m_0_1',%s,true)",
                (m_twente_op,),
            )

        with psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            self.db.execute("SET ROLE vega_collect")
            try:
                res = repair_duplicate_entities(self.db, calc_conn=calc_conn, dry_run=False)
                self.assertEqual(res["matches_merged"], 1)
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE competition_season_id=%s", (ed_ned,)).fetchone()[0], 30)
                self.assertEqual(self.db.execute("SELECT match_date FROM core.matches WHERE id=%s", (m_twente_pa,)).fetchone()[0], date(2027, 2, 6))
                # Split edition stays untouched (2 matches)
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE competition_season_id=%s", (ed_split,)).fetchone()[0], 2)
            finally:
                self.db.execute("RESET ROLE")

    # ------------------------------------------------------------------
    # PN-50: Adversarial review regression suite (Fable + Astra gpt-6.2-astra max findings)
    # ------------------------------------------------------------------
    def test_pn50_adversarial_hardening_invariants(self):
        from vega.panna.ingest import _opta_player_map
        from vega.panna.reconcile import (
            _player_names_compatible,
            reconcile_matches,
            repair_duplicate_entities,
            repair_duplicate_players,
        )
        from vega.store import Store

        # 1) Strict token prefix guard (Astra P1 #8, Fable P2)
        self.assertFalse(_player_names_compatible("John Park", "John Parker", same_shirt=True))
        self.assertFalse(_player_names_compatible("Abdul Hassan", "Abdulaziz Hassan", same_shirt=True))
        self.assertTrue(_player_names_compatible("J. Park", "John Park", same_shirt=True))

        self._reset_data()
        seed = self._seed_pitchapi_world()
        with self.db.transaction():
            self.db.execute("INSERT INTO core.seasons(id, label) VALUES (2026, '2026/2027') ON CONFLICT DO NOTHING")
            self.db.execute("SELECT core.ensure_season_partitions(2026)")
            self.db.execute("UPDATE core.competition_seasons SET native_label='2025/2026' WHERE id=%s", (seed["ed_epl"],))

            # 2a) Same-DOB Opta co-listed teammates (shirts 2 & 11) MUST NOT merge in Step 2 DOB repair
            p_twin_pa = self.db.execute("INSERT INTO core.players(name, birth_date) VALUES ('M. Diallo', '2000-05-05') RETURNING id").fetchone()[0]
            p_twin_op = self.db.execute("INSERT INTO core.players(name, birth_date) VALUES ('M. Diallo', '2000-05-05') RETURNING id").fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('player','pitchapi','p_twin_pa',%s,true), ('player','opta','op_twin_op',%s,true)",
                (p_twin_pa, p_twin_op),
            )
            m_twin = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, source) VALUES (%s, 2025, '2025-09-01', 'finished', %s, %s, 'pitchapi') RETURNING id",
                (seed["ed_epl"], seed["t_psg"], seed["t_ars"]),
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, shirt_number, is_starter) VALUES (2025, %s, %s, %s, 2, true), (2025, %s, %s, %s, 11, true)",
                (m_twin, seed["t_psg"], p_twin_pa, m_twin, seed["t_psg"], p_twin_op),
            )
            self.db.execute(
                "INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025, %s, %s, %s, 90), (2025, %s, %s, %s, 90)",
                (m_twin, seed["t_psg"], p_twin_pa, m_twin, seed["t_psg"], p_twin_op),
            )

            # 2b) Same person with 2 Opta IDs (no name/DOB conflict, 3 positive shirts, 3 measured slots, 0 co-listings)
            # + 45-min half stat on dup -> MUST collapse as alias (NO new H row!) & keep half stat & resolve BOTH keys in _opta_player_map!
            p_al_pa = self.db.execute("INSERT INTO core.players(name, birth_date) VALUES ('Pedri Gonzalez', '2002-11-25') RETURNING id").fetchone()[0]
            p_al_op = self.db.execute("INSERT INTO core.players(name, birth_date) VALUES ('Pedri Gonzalez', '2002-11-25') RETURNING id").fetchone()[0]
            self.db.execute(
                """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current)
                   VALUES ('player','pitchapi','p_pedri_pa',%s,true), ('player','opta','op_pedri_old',%s,true), ('player','opta','op_pedri_new',%s,true)""",
                (p_al_pa, p_al_pa, p_al_op),
            )
            for d_i in (2, 9, 16):
                mid = self.db.execute(
                    "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, source) VALUES (%s, 2025, %s, 'finished', %s, %s, 'pitchapi') RETURNING id",
                    (seed["ed_epl"], date(2025, 9, d_i), seed["t_psg"], seed["t_ars"]),
                ).fetchone()[0]
                self.db.execute(
                    "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, shirt_number, is_starter) VALUES (2025, %s, %s, %s, 8, true), (2025, %s, %s, %s, 8, true)",
                    (mid, seed["t_psg"], p_al_pa, mid, seed["t_psg"], p_al_op),
                )
                self.db.execute(
                    "INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025, %s, %s, %s, 90), (2025, %s, %s, %s, 90)",
                    (mid, seed["t_psg"], p_al_pa, mid, seed["t_psg"], p_al_op),
                )
                self.db.execute(
                    "INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025, %s, %s, %s, 90)",
                    (mid, seed["t_psg"], p_al_op),
                )
                if d_i == 2:
                    self.db.execute(
                        "INSERT INTO core.player_match_half_stats(season_id, match_id, team_id, player_id, period, touches) VALUES (2025, %s, %s, %s, 'first_half', 42)",
                        (mid, seed["t_psg"], p_al_op),
                    )

            # 2c) True hijack where victim C has PitchAPI goals on a PitchAPI match while hijacker H has Opta evidence on opposing team + actions-only match
            t_opp = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Opp Club', 'ENG') RETURNING id").fetchone()[0]
            p_vic = self.db.execute("INSERT INTO core.players(name, birth_date) VALUES ('Wrong Hijacker', '1999-01-01') RETURNING id").fetchone()[0]
            p_dup_v = self.db.execute("INSERT INTO core.players(name, birth_date) VALUES ('Real Victim', '1993-03-03') RETURNING id").fetchone()[0]
            self.db.execute(
                """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current)
                   VALUES ('player','pitchapi','p_vic_pa',%s,true), ('player','opta','op_hij_k',%s,true), ('player','opta','op_vic_k',%s,true)""",
                (p_vic, p_vic, p_dup_v),
            )
            self.db.execute(
                "INSERT INTO core.entity_names(entity_type, entity_id, name, normalized, kind, source) VALUES ('player', %s, 'Real Victim', 'real victim', 'official', 'pitchapi')",
                (p_vic,),
            )
            for d_i in (3, 10, 17):
                mid = self.db.execute(
                    "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, source) VALUES (%s, 2025, %s, 'finished', %s, %s, 'pitchapi') RETURNING id",
                    (seed["ed_epl"], date(2025, 10, d_i), seed["t_ars"], seed["t_psg"]),
                ).fetchone()[0]
                self.db.execute(
                    "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, shirt_number, is_starter) VALUES (2025, %s, %s, %s, 7, true), (2025, %s, %s, %s, 7, true)",
                    (mid, seed["t_ars"], p_vic, mid, seed["t_ars"], p_dup_v),
                )
                self.db.execute(
                    "INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025, %s, %s, %s, 80), (2025, %s, %s, %s, 80)",
                    (mid, seed["t_ars"], p_vic, mid, seed["t_ars"], p_dup_v),
                )
                self.db.execute(
                    "INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025, %s, %s, %s, 80)",
                    (mid, seed["t_ars"], p_dup_v),
                )
            # PitchAPI-owned match where victim C scored 2 goals on t_ars while hijacker H has Opta row on t_opp
            m_shared_pa = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, source) VALUES (%s, 2025, '2025-10-25', 'finished', %s, %s, 'pitchapi') RETURNING id",
                (seed["ed_epl"], seed["t_ars"], t_opp),
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi','m_shared_pa_50',%s,true)",
                (m_shared_pa,),
            )
            self.db.execute(
                "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, shirt_number, is_starter) VALUES (2025, %s, %s, %s, 7, true)",
                (m_shared_pa, seed["t_ars"], p_vic),
            )
            self.db.execute(
                "INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played, goals) VALUES (2025, %s, %s, %s, 90, 2)",
                (m_shared_pa, seed["t_ars"], p_vic),
            )
            self.db.execute(
                "INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025, %s, %s, %s, 90)",
                (m_shared_pa, t_opp, p_vic),
            )
            # Actions-only Opta match for hijacker H on t_opp (no opta_lineup_details!)
            m_act_only = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, source) VALUES (%s, 2025, '2025-10-28', 'finished', %s, %s, 'opta') RETURNING id",
                (seed["ed_epl"], t_opp, seed["t_psg"]),
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.match_actions(season_id, match_id, ordinal, team_id, player_id, event_id, type_code, minute, x, y) VALUES (2025, %s, 0, %s, %s, 77001, 1, 12, 40.0, 50.0)",
                (m_act_only, t_opp, p_vic),
            )

        n_players_before = self.db.execute("SELECT count(*) FROM core.players").fetchone()[0]
        with psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            self.db.execute("SET ROLE vega_collect")
            try:
                rep = repair_duplicate_players(self.db, calc_conn=calc_conn, dry_run=False)
                self.assertEqual(rep["unhijack_repaired"], 1, rep)  # ONLY p_vic (NOT Pedri!)
                self.assertEqual(rep["by_alias_collapse"], 1, rep)  # Pedri collapsed as alias!
                self.assertEqual(rep["merged"], 2, rep)  # Pedri + Real Victim; NEVER M. Diallo twins!
                # Total rows grew by EXACTLY 1 (only Wrong Hijacker H created, zero duplicate for Pedri!)
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.players").fetchone()[0], n_players_before + 1)
                # M. Diallo twins stayed completely separate!
                self.assertIsNone(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_twin_op,)).fetchone()[0])
                # Pedri owns BOTH Opta keys (new current + old alias) AND _opta_player_map resolves BOTH!
                pmap = _opta_player_map(self.db)
                self.assertEqual(pmap.get("op_pedri_new"), p_al_pa)
                self.assertEqual(pmap.get("op_pedri_old"), p_al_pa)
                # Pedri kept his 45-min half stat!
                self.assertEqual(
                    self.db.execute("SELECT count(*) FROM core.player_match_half_stats WHERE player_id=%s", (p_al_pa,)).fetchone()[0],
                    1,
                )
                # Real Victim kept his 2 PitchAPI goals on m_shared_pa, while Wrong Hijacker H received the actions-only match!
                h_pid = self.db.execute(
                    "SELECT entity_id FROM core.provider_ids WHERE entity_type='player' AND provider='opta' AND provider_key='op_hij_k'"
                ).fetchone()[0]
                self.assertEqual(
                    self.db.execute("SELECT goals FROM core.player_match_stats WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_shared_pa, p_vic)).fetchone(),
                    (2,),
                )
                self.assertEqual(
                    self.db.execute("SELECT player_id FROM core.match_actions WHERE season_id=2025 AND match_id=%s AND event_id=77001", (m_act_only,)).fetchone(),
                    (h_pid,),
                )
            finally:
                self.db.execute("RESET ROLE")

        # 3) Stage 3a/3b safety & zero-loss preservation (Astra P0 #2, P0 #3, P1 #3, P1 #4)
        with self.db.transaction():
            r_clausura = self.db.execute(
                "INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'Clausura R1', 'regular') RETURNING id",
                (seed["ed_epl"],),
            ).fetchone()[0]
            # 3a) Contradictory score component bridged by scoreless placeholder (1-0, NULL, 0-2 on same day) -> REJECTED!
            t_c1 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Bridge Home', 'ENG') RETURNING id").fetchone()[0]
            t_c2 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Bridge Away', 'ENG') RETURNING id").fetchone()[0]
            for pk, hs, as_, st in (("m_br_1", 1, 0, "finished"), ("m_br_2", None, None, "not_started"), ("m_br_3", 0, 2, "finished")):
                mm = self.db.execute(
                    "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-11-01', %s, %s, %s, %s, %s, 'pitchapi') RETURNING id",
                    (seed["ed_epl"], st, t_c1, t_c2, hs, as_),
                ).fetchone()[0]
                self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi',%s,%s,true)", (pk, mm))

            # 3b) NULL-round Sept postponement vs named-round March final (181d apart) -> REJECTED!
            t_p1 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Postp Home', 'ENG') RETURNING id").fetchone()[0]
            t_p2 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Postp Away', 'ENG') RETURNING id").fetchone()[0]
            m_sep = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, round_id, source) VALUES (%s, 2025, '2025-09-10', 'postponed', %s, %s, NULL, 'pitchapi') RETURNING id",
                (seed["ed_epl"], t_p1, t_p2),
            ).fetchone()[0]
            m_mar = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, round_id, source) VALUES (%s, 2025, '2026-03-10', 'finished', %s, %s, 2, 1, %s, 'pitchapi') RETURNING id",
                (seed["ed_epl"], t_p1, t_p2, r_clausura),
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi','m_sep_p',%s,true), ('match','pitchapi','m_mar_f',%s,true)",
                (m_sep, m_mar),
            )

            # 3c) Zero-loss merge: match_actions distinct event_ids {110, 210, 220} + international_goals + agg.match_forecast_log!
            t_h1 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Hist Home', 'ENG') RETURNING id").fetchone()[0]
            t_h2 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Hist Away', 'ENG') RETURNING id").fetchone()[0]
            m_win = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-11-15', 'finished', %s, %s, 2, 0, 'pitchapi') RETURNING id",
                (seed["ed_epl"], t_h1, t_h2),
            ).fetchone()[0]
            m_los = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-11-15', 'finished', %s, %s, 2, 0, 'opta') RETURNING id",
                (seed["ed_epl"], t_h1, t_h2),
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi','m_hist_w',%s,true), ('match','opta','op_hist_l',%s,true)",
                (m_win, m_los),
            )
            self.db.execute(
                "INSERT INTO core.match_actions(season_id, match_id, ordinal, event_id, type_code, minute, x, y) VALUES (2025, %s, 0, 110, 1, 10, 50, 50), (2025, %s, 0, 110, 1, 10, 50, 50), (2025, %s, 1, 210, 1, 20, 60, 50), (2025, %s, 2, 220, 1, 30, 70, 50)",
                (m_win, m_los, m_los, m_los),
            )
            self.db.execute(
                "INSERT INTO core.international_goals(match_id, position, side, scorer, minute, own_goal, penalty) VALUES (%s, 1, 'home', 'Legend Scorer', 44, false, false)",
                (m_los,),
            )

            # 3d) Two-directional ambiguity: 2 equidistant Opta finals (2-0 on Dec 10, 0-3 on Dec 12) vs 1 scoreless PitchAPI (Dec 11) -> BOTH skipped!
            t_a1 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Amb Home', 'ENG') RETURNING id").fetchone()[0]
            t_a2 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Amb Away', 'ENG') RETURNING id").fetchone()[0]
            m_amb_p = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, source) VALUES (%s, 2025, '2025-12-11', 'not_started', %s, %s, 'pitchapi') RETURNING id",
                (seed["ed_epl"], t_a1, t_a2),
            ).fetchone()[0]
            m_amb_o1 = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-12-10', 'finished', %s, %s, 2, 0, 'opta') RETURNING id",
                (seed["ed_epl"], t_a1, t_a2),
            ).fetchone()[0]
            m_amb_o2 = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-12-12', 'finished', %s, %s, 0, 3, 'opta') RETURNING id",
                (seed["ed_epl"], t_a1, t_a2),
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi','m_amb_p',%s,true), ('match','opta','op_amb_1',%s,true), ('match','opta','op_amb_2',%s,true)",
                (m_amb_p, m_amb_o1, m_amb_o2),
            )

            # 3e) Score-governed loser in core.match_score_selections MUST NOT be deleted!
            t_g1 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Gov Home', 'ENG') RETURNING id").fetchone()[0]
            t_g2 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Gov Away', 'ENG') RETURNING id").fetchone()[0]
            m_gov_p = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-12-20', 'finished', %s, %s, 1, 1, 'pitchapi') RETURNING id",
                (seed["ed_epl"], t_g1, t_g2),
            ).fetchone()[0]
            m_gov_o = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-12-20', 'finished', %s, %s, 1, 1, 'opta') RETURNING id",
                (seed["ed_epl"], t_g1, t_g2),
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi','m_gov_p',%s,true), ('match','opta','op_gov_o',%s,true)",
                (m_gov_p, m_gov_o),
            )
            obs_id = self.db.execute(
                """INSERT INTO core.match_score_observations(origin, source_match_key, score_phase, revision_no, home_goals, away_goals, home_lexeme, away_lexeme, source_dataset, seen_at)
                   VALUES ('opta', 'op_gov_o', 'half_time', 1, 1, 0, '1', '0', 'core.matches', now()) RETURNING id"""
            ).fetchone()[0]
            self.db.execute(
                """INSERT INTO core.match_score_selections(match_id, score_phase, observation_id, selected_at, rule_version)
                   VALUES (%s, 'half_time', %s, now(), 'test_governed_ht')""",
                (m_gov_o, obs_id),
            )

        with psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            with calc_conn.transaction():
                # Seed retained agg.match_forecast_log on m_win (winner forecast MUST survive untouched;
                # loser retained forecast veto is verified directly in test_pn54 per PN-54 two-connection fix!)
                calc_conn.execute(
                    """INSERT INTO agg.match_forecast_log(
                         match_id, season_id, home_win, draw, away_win, home_goals, away_goals, rho,
                         home_elo, away_elo, home_form, away_form, model_version, kickoff_at, first_computed_at, computed_at
                       ) VALUES (
                         %s, 2025, 0.5, 0.3, 0.2, 1.4, 0.9, -0.05, 1600, 1500, 0.1, -0.1, 'v1',
                         '2025-11-15T20:00:00Z', '2025-11-14T12:00:00Z', '2025-11-14T12:00:00Z'
                       )""",
                    (m_win,),
                )
            self.db.execute("SET ROLE vega_collect")
            try:
                res = repair_duplicate_entities(self.db, calc_conn=calc_conn, dry_run=False)
                self.assertEqual(res["pitch_dup_matches_merged"], 0, res)  # Both 3a & 3b vetoed!
                self.assertEqual(res["matches_merged"], 1, res)  # ONLY m_los -> m_win (3d & 3e vetoed!)
                # Verify all 3 distinct event_ids survived on m_win!
                ev_ids = {
                    r[0] for r in self.db.execute("SELECT event_id FROM core.match_actions WHERE season_id=2025 AND match_id=%s", (m_win,)).fetchall()
                }
                self.assertEqual(ev_ids, {110, 210, 220})
                # Verify international_goals reparented to m_win!
                self.assertEqual(
                    self.db.execute("SELECT scorer FROM core.international_goals WHERE match_id=%s", (m_win,)).fetchone(),
                    ("Legend Scorer",),
                )
                # Verify agg.match_forecast_log reparented to m_win!
                self.assertEqual(
                    calc_conn.execute("SELECT model_version FROM agg.match_forecast_log WHERE match_id=%s", (m_win,)).fetchone(),
                    ("v1",),
                )
                # Verify score-governed m_gov_o survived intact!
                self.assertIsNotNone(self.db.execute("SELECT 1 FROM core.matches WHERE id=%s", (m_gov_o,)).fetchone())
                # Verify equidistant ambiguous matches survived intact!
                self.assertIsNotNone(self.db.execute("SELECT 1 FROM core.matches WHERE id=%s", (m_amb_o1,)).fetchone())
                self.assertIsNotNone(self.db.execute("SELECT 1 FROM core.matches WHERE id=%s", (m_amb_o2,)).fetchone())
            finally:
                self.db.execute("RESET ROLE")

        # 4) Tier 5 vetoes on COMPLETE 6-team editions: Championship Group round name (Python regex) + team_match_stats + kickoff_at clearing!
        with self.db.transaction():
            c_cg = self.db.execute("INSERT INTO core.competitions(name, country_code, kind, tier) VALUES ('CG League', 'ENG', 'league', 1) RETURNING id").fetchone()[0]
            c_ts = self.db.execute("INSERT INTO core.competitions(name, country_code, kind, tier) VALUES ('TS League', 'ENG', 'league', 1) RETURNING id").fetchone()[0]
            c_ok = self.db.execute("INSERT INTO core.competitions(name, country_code, kind, tier) VALUES ('OK League', 'ENG', 'league', 1) RETURNING id").fetchone()[0]
            self.db.execute(
                """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current)
                   VALUES ('competition','opta','CG_League',%s,true), ('competition','opta','TS_League',%s,true), ('competition','opta','OK_League',%s,true)""",
                (c_cg, c_ts, c_ok),
            )
            ed_cg = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id, native_label) VALUES (%s, 2026, '2026/2027') RETURNING id", (c_cg,)).fetchone()[0]
            ed_ts = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id, native_label) VALUES (%s, 2026, '2026/2027') RETURNING id", (c_ts,)).fetchone()[0]
            ed_ok = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id, native_label) VALUES (%s, 2026, '2026/2027') RETURNING id", (c_ok,)).fetchone()[0]
            # Round with stage='regular' but name='Championship Group' MUST veto ed_cg (old Postgres \b regex missed this!)
            self.db.execute("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'Championship Group', 'regular')", (ed_cg,))
            t6 = []
            for idx in range(6):
                tid = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES (%s, 'ENG') RETURNING id", (f"T5 Club {idx}",)).fetchone()[0]
                self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('team','opta',%s,%s,true)", (f"op_t5_{idx}", tid))
                t6.append(tid)

            m_ok_target = None
            m_ts_target = None
            opta_fxs_50 = []
            for label, ed_id, comp_code in (("cg", ed_cg, "CG_League"), ("ts", ed_ts, "TS_League"), ("ok", ed_ok, "OK_League")):
                day_i = 0
                for i in range(6):
                    for j in range(6):
                        if i == j:
                            continue
                        day_i += 1
                        pa_d = date(2026, 12, 12) if (i, j) == (0, 1) else date(2026, 8, 1) + timedelta(days=day_i * 5)
                        op_d = date(2027, 2, 6) if (i, j) == (0, 1) else pa_d
                        ko = "2026-12-12T20:00:00Z" if (label == "ok" and (i, j) == (0, 1)) else None
                        mid = self.db.execute(
                            "INSERT INTO core.matches(competition_season_id, season_id, match_date, kickoff_at, status, home_team_id, away_team_id, source) VALUES (%s, 2026, %s, %s, 'not_started', %s, %s, 'pitchapi') RETURNING id",
                            (ed_id, pa_d, ko, t6[i], t6[j]),
                        ).fetchone()[0]
                        self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi',%s,%s,true)", (f"m_{label}_{i}_{j}", mid))
                        if label == "ok" and (i, j) == (0, 1):
                            m_ok_target = mid
                        if label == "ts" and (i, j) == (0, 1):
                            m_ts_target = mid
                            # Played fact in core.team_match_stats ONLY (12 total_shots) -> MUST veto Tier 5!
                            self.db.execute(
                                "INSERT INTO core.team_match_stats(season_id, match_id, team_id, period, total_shots) VALUES (2026, %s, %s, 'all', 12)",
                                (mid, t6[0]),
                            )
                        opta_fxs_50.append({
                            "match_id": f"op_{label}_{i}_{j}", "competition": comp_code, "season_id": 2026, "season_raw": "2026-2027",
                            "match_date": op_d, "match_status": "Fixture",
                            "home_team_id": f"op_t5_{i}", "home_team": f"T5 Club {i}",
                            "away_team_id": f"op_t5_{j}", "away_team": f"T5 Club {j}",
                            "home_score": None, "away_score": None, "home_score_ht": None, "away_score_ht": None, "attendance": None,
                        })

        self.db.execute("SET ROLE vega_collect")
        try:
            with self.db.transaction():
                lk50, _ = reconcile_matches(
                    self.db, opta_fxs_50,
                    {"CG_League": c_cg, "TS_League": c_ts, "OK_League": c_ok},
                    {f"op_t5_{i}": t6[i] for i in range(6)},
                    {2026},
                )
            # Championship Group & team_match_stats editions MUST NOT link across 56 days (31 matches each!)
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE competition_season_id=%s", (ed_cg,)).fetchone()[0], 31)
            self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE competition_season_id=%s", (ed_ts,)).fetchone()[0], 31)
            # Clean OK edition links (30 matches) AND clears obsolete kickoff_at (Astra P2 #1)!
            self.assertEqual(lk50["op_ok_0_1"][0], m_ok_target)
            self.assertEqual(
                self.db.execute("SELECT match_date, kickoff_at FROM core.matches WHERE id=%s", (m_ok_target,)).fetchone(),
                (date(2027, 2, 6), None),
            )
            # Historical is_current=false Opta match alias MUST NOT overwrite canonical match in Pass 4 (Astra P1 #11)!
            with self.db.transaction():
                self.db.execute(
                    "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta','op_ok_old_alias',%s,false)",
                    (m_ok_target,),
                )
                reconcile_matches(
                    self.db,
                    [{
                        "match_id": "op_ok_old_alias", "competition": "OK_League", "season_id": 2026, "season_raw": "2026-2027",
                        "match_date": date(2026, 9, 1), "match_status": "Postponed",
                        "home_team_id": "op_t5_0", "home_team": "T5 Club 0",
                        "away_team_id": "op_t5_1", "away_team": "T5 Club 1",
                        "home_score": None, "away_score": None, "home_score_ht": None, "away_score_ht": None, "attendance": None,
                    }],
                    {"OK_League": c_ok},
                    {f"op_t5_{i}": t6[i] for i in range(6)},
                    {2026},
                )
            self.assertEqual(
                self.db.execute("SELECT match_date, status::text FROM core.matches WHERE id=%s", (m_ok_target,)).fetchone(),
                (date(2027, 2, 6), "not_started"),
            )

            # 5) Store.save_matches replacement key promotion + stale save_family discard + surviving m_v* native redirect (Astra P1 #10, P2 #2)
            class _Batch50:
                unknown_paths = ()
                references = ()
                def __init__(self, rows, coverage="ok"):
                    self.rows = rows
                    self.coverage = coverage

            store = Store(self.db)
            b_init = _Batch50({
                "core.matches": [
                    {"id": "m_promo_old", "match_date": date(2026, 4, 20), "status": "not_started", "home_team_id": "t_psg001", "away_team_id": "t_ars001"},
                ]
            })
            m_promo = store.save_matches(b_init, seed["ed_epl"])[0]
            # Replacement key arrives with authoritative final 3-1 -> MUST promote key & write final!
            b_fin = _Batch50({
                "core.matches": [
                    {"id": "m_promo_new", "match_date": date(2026, 4, 20), "status": "finished", "home_score": 3, "away_score": 1, "home_team_id": "t_psg001", "away_team_id": "t_ars001"},
                ]
            })
            self.assertEqual(store.save_matches(b_fin, seed["ed_epl"]), [m_promo])
            self.assertEqual(
                self.db.execute("SELECT status::text, home_score, away_score FROM core.matches WHERE id=%s", (m_promo,)).fetchone(),
                ("finished", 3, 1),
            )
            self.assertEqual(
                self.db.execute("SELECT provider_key FROM core.provider_ids WHERE entity_type='match' AND provider='pitchapi' AND entity_id=%s AND is_current", (m_promo,)).fetchone()[0],
                "m_promo_new",
            )
            # Fresh momentum written under current key MUST survive a stale 'unavailable' save_family call using demoted old key!
            store.save_family(m_promo, "momentum", _Batch50({"core.match_momentum": [{"minute": 10, "value": 25}]}, "ok"), provider_key="m_promo_new")
            store.save_family(m_promo, "momentum", _Batch50({}, "unavailable"), provider_key="m_promo_old")
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM core.match_momentum WHERE match_id=%s", (m_promo,)).fetchone()[0],
                1,
            )

            # Opta-first match later gaining a PitchAPI key (PN-44) MUST still resolve its legacy m_v* URL via api.internal_id!
            with self.db.transaction():
                m_opta_first = self.db.execute(
                    "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, source) VALUES (%s, 2025, '2026-05-05', 'not_started', %s, %s, 'opta') RETURNING id",
                    (seed["ed_epl"], seed["t_psg"], seed["t_ars"]),
                ).fetchone()[0]
                self.db.execute(
                    "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta','op_first_50',%s,true)",
                    (m_opta_first,),
                )
            self.assertEqual(
                store.save_matches(
                    _Batch50({"core.matches": [{"id": "m_pa_later_50", "match_date": date(2026, 5, 5), "status": "not_started", "home_team_id": "t_psg001", "away_team_id": "t_ars001"}]}),
                    seed["ed_epl"],
                ),
                [m_opta_first],
            )
        finally:
            self.db.execute("RESET ROLE")

        with psycopg.connect(DSN, autocommit=True) as read_conn:
            read_conn.execute("SET ROLE vega_read")
            self.assertEqual(
                read_conn.execute("SELECT api.internal_id('match', %s)", (f"m_v{m_opta_first:07d}",)).fetchone()[0],
                m_opta_first,
            )

        # 6) Round 2 adversarial hardening invariants (name-order swap, leg/HT veto, keyless winner, in_play->finished, same-DOB nickname alias, retired events)
        self.assertFalse(_player_names_compatible("Ahmed Hassan", "Hassan Ahmed", same_shirt=True))
        self.assertTrue(_player_names_compatible("Son Heung-Min", "Heung-Min Son", same_shirt=True))

        with self.db.transaction():
            # 6a) Different leg & different HT score on same day MUST NOT merge in Stage 3a
            t_lh1 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('LegHT Home', 'ENG') RETURNING id").fetchone()[0]
            t_lh2 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('LegHT Away', 'ENG') RETURNING id").fetchone()[0]
            m_ht_a = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, home_score_ht, away_score_ht, leg, source) VALUES (%s, 2025, '2026-04-02', 'finished', %s, %s, 2, 1, 0, 0, 1, 'pitchapi') RETURNING id",
                (seed["ed_epl"], t_lh1, t_lh2),
            ).fetchone()[0]
            m_ht_b = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, home_score_ht, away_score_ht, leg, source) VALUES (%s, 2025, '2026-04-02', 'finished', %s, %s, 2, 1, 1, 0, 2, 'pitchapi') RETURNING id",
                (seed["ed_epl"], t_lh1, t_lh2),
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi','m_ht_a',%s,true), ('match','pitchapi','m_ht_b',%s,true)",
                (m_ht_a, m_ht_b),
            )
            # 6b) Keyless finished loser merged into postponed PitchAPI winner MUST keep winner's PitchAPI key current
            t_kl1 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Keyless Home', 'ENG') RETURNING id").fetchone()[0]
            t_kl2 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Keyless Away', 'ENG') RETURNING id").fetchone()[0]
            m_kl_w = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, source) VALUES (%s, 2025, '2026-04-03', 'postponed', %s, %s, 'pitchapi') RETURNING id",
                (seed["ed_epl"], t_kl1, t_kl2),
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi','m_kl_w',%s,true)",
                (m_kl_w,),
            )
            self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2026-04-03', 'finished', %s, %s, 1, 0, 'pitchapi')",
                (seed["ed_epl"], t_kl1, t_kl2),
            )
            # 6c) Same-DOB nickname ('Koke' vs 'Jorge Resurrección', both 1992-01-08) -> alias collapse, NEVER false hijack split!
            p_koke_pa = self.db.execute("INSERT INTO core.players(name, birth_date) VALUES ('Koke', '1992-01-08') RETURNING id").fetchone()[0]
            p_koke_op = self.db.execute("INSERT INTO core.players(name, birth_date) VALUES ('Jorge Resurrección', '1992-01-08') RETURNING id").fetchone()[0]
            self.db.execute(
                """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current)
                   VALUES ('player','pitchapi','p_koke_50',%s,true), ('player','opta','op_koke_old_50',%s,true), ('player','opta','op_koke_new_50',%s,true)""",
                (p_koke_pa, p_koke_pa, p_koke_op),
            )
            for d_i in (4, 11, 18):
                mm = self.db.execute(
                    "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, source) VALUES (%s, 2025, %s, 'finished', %s, %s, 'pitchapi') RETURNING id",
                    (seed["ed_epl"], date(2025, 11, d_i), seed["t_psg"], seed["t_ars"]),
                ).fetchone()[0]
                self.db.execute(
                    "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, shirt_number, is_starter) VALUES (2025, %s, %s, %s, 6, true), (2025, %s, %s, %s, 6, true)",
                    (mm, seed["t_psg"], p_koke_pa, mm, seed["t_psg"], p_koke_op),
                )
                self.db.execute(
                    "INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025, %s, %s, %s, 90)",
                    (mm, seed["t_psg"], p_koke_op),
                )
            # 6d) Retired Opta match key in load_events MUST NOT wipe current-key core.match_events
            m_ret_ev = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, source) VALUES (%s, 2025, '2026-04-24', 'finished', %s, %s, 'opta') RETURNING id",
                (seed["ed_epl"], t_kl1, t_kl2),
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta','op_ev_cur',%s,true), ('match','opta','op_ev_ret',%s,false)",
                (m_ret_ev, m_ret_ev),
            )
            self.db.execute(
                "INSERT INTO core.match_events(season_id, match_id, seq, minute) VALUES (2025, %s, 1, 88)",
                (m_ret_ev,),
            )

        with psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            self.db.execute("SET ROLE vega_collect")
            try:
                rep_e = repair_duplicate_entities(self.db, calc_conn=calc_conn, dry_run=False)
                # Keyless loser merged into m_kl_w (keeping m_kl_w current), while m_ht_a & m_ht_b BOTH survived!
                self.assertEqual(rep_e["pitch_dup_matches_merged"], 1, rep_e)
                self.assertEqual(
                    self.db.execute("SELECT count(*) FROM core.matches WHERE id = ANY(%s)", ([m_ht_a, m_ht_b],)).fetchone()[0],
                    2,
                )
                self.assertEqual(
                    self.db.execute("SELECT provider_key, is_current FROM core.provider_ids WHERE entity_type='match' AND provider='pitchapi' AND entity_id=%s", (m_kl_w,)).fetchall(),
                    [("m_kl_w", True)],
                )

                # in_play -> finished replacement PitchAPI key promotes cleanly!
                b_live = _Batch50({"core.matches": [{"id": "m_live_old_50", "match_date": date(2026, 4, 21), "status": "in_play", "home_score": 1, "away_score": 1, "home_team_id": "t_psg001", "away_team_id": "t_ars001"}]})
                m_live = store.save_matches(b_live, seed["ed_epl"])[0]
                b_done = _Batch50({"core.matches": [{"id": "m_live_new_50", "match_date": date(2026, 4, 21), "status": "finished", "home_score": 2, "away_score": 1, "home_team_id": "t_psg001", "away_team_id": "t_ars001"}]})
                self.assertEqual(store.save_matches(b_done, seed["ed_epl"]), [m_live])
                self.assertEqual(
                    self.db.execute("SELECT provider_key, is_current FROM core.provider_ids WHERE entity_type='match' AND provider='pitchapi' AND entity_id=%s ORDER BY provider_key", (m_live,)).fetchall(),
                    [("m_live_new_50", True), ("m_live_old_50", False)],
                )

                # Same-DOB Koke collapses as alias (0 unhijack_repaired, 1 by_alias_collapse)!
                rep_k = repair_duplicate_players(self.db, calc_conn=calc_conn, dry_run=False)
                self.assertEqual(rep_k["unhijack_repaired"], 0, rep_k)
                self.assertEqual(rep_k["by_alias_collapse"], 1, rep_k)

                # Retired Opta match key in load_events does NOT wipe current-key minute=88 event,
                # AND a file containing BOTH retired + current keys keeps ONLY the current-key stream (zero duplicate goals/shots)!
                from vega.panna.ingest import load_events, load_shot_events
                with tempfile.TemporaryDirectory() as td:
                    p_ev = Path(td) / "retired-events.parquet"
                    pq.write_table(
                        pa.table({"match_id": ["op_ev_ret"], "minute": [14], "second": [0], "team_id": ["x"], "event_type": ["Goal"], "player_id": ["x"]}),
                        p_ev,
                    )
                    self.assertEqual(load_events(self.db, p_ev), (1, 0))
                    self.assertEqual(
                        self.db.execute("SELECT minute FROM core.match_events WHERE season_id=2025 AND match_id=%s", (m_ret_ev,)).fetchall(),
                        [(88,)],
                    )
                    p_mix = Path(td) / "mixed-events.parquet"
                    pq.write_table(
                        pa.table({
                            "match_id": ["op_ev_ret", "op_ev_cur"],
                            "minute": [55, 55],
                            "second": [0, 0],
                            "team_id": ["x", "x"],
                            "event_type": ["Goal", "Goal"],
                            "player_id": ["x", "x"],
                        }),
                        p_mix,
                    )
                    self.assertEqual(load_events(self.db, p_mix), (2, 1))
                    self.assertEqual(
                        self.db.execute("SELECT minute FROM core.match_events WHERE season_id=2025 AND match_id=%s", (m_ret_ev,)).fetchall(),
                        [(55,)],
                    )
                    p_shots = Path(td) / "mixed-shots.parquet"
                    pq.write_table(
                        pa.table({
                            "match_id": ["op_ev_ret", "op_ev_cur"],
                            "minute": [60, 60],
                            "second": [0, 0],
                            "team_id": ["x", "x"],
                            "player_id": ["x", "x"],
                            "x": [88.0, 88.0],
                            "y": [50.0, 50.0],
                            "xg": [0.35, 0.35],
                            "is_goal": [True, True],
                        }),
                        p_shots,
                    )
                    self.assertEqual(load_shot_events(self.db, p_shots), (2, 1))
                    self.assertEqual(
                        self.db.execute("SELECT count(*) FROM core.shots WHERE season_id=2025 AND match_id=%s", (m_ret_ev,)).fetchone()[0],
                        1,
                    )
                    # load_match_actions: mixed current + retired stream keeps ONLY current (0 duplicate event_id),
                    # AND replaying a retired-only action with NULL event_id is idempotent (0 duplicate NULL-ID rows)!
                    from vega.panna.ingest import load_match_actions
                    p_act_null = Path(td) / "retired-null-actions.parquet"
                    pq.write_table(
                        pa.table({
                            "match_id": ["op_ev_ret"],
                            "event_id": pa.array([None], type=pa.int64()),
                            "type_id": [1],
                            "period_id": [1],
                            "minute": [12],
                            "second": [5],
                            "outcome": [1],
                            "x": [42.5],
                            "y": [51.25],
                        }),
                        p_act_null,
                    )
                    self.assertEqual(load_match_actions(self.db, p_act_null, allow_retired_replay=True), (1, 1))
                    self.assertEqual(load_match_actions(self.db, p_act_null, allow_retired_replay=True), (1, 0))
                    self.assertEqual(
                        self.db.execute("SELECT count(*) FROM core.match_actions WHERE season_id=2025 AND match_id=%s", (m_ret_ev,)).fetchone()[0],
                        1,
                    )
                    p_act_mix = Path(td) / "mixed-actions.parquet"
                    pq.write_table(
                        pa.table({
                            "match_id": ["op_ev_ret", "op_ev_cur"],
                            "event_id": [88001, 88001],
                            "type_id": [1, 1],
                            "period_id": [1, 1],
                            "minute": [20, 20],
                            "second": [0, 0],
                            "outcome": [1, 1],
                            "x": [50.0, 50.0],
                            "y": [50.0, 50.0],
                        }),
                        p_act_mix,
                    )
                    self.assertEqual(load_match_actions(self.db, p_act_mix), (2, 1))
                    self.assertEqual(
                        self.db.execute("SELECT event_id FROM core.match_actions WHERE season_id=2025 AND match_id=%s", (m_ret_ev,)).fetchall(),
                        [(88001,)],
                    )
            finally:
                self.db.execute("RESET ROLE")

        # 6e) Stage 3a preserves all score phases (90/ET/penalties) from keyless archive onto PitchAPI winner
        #     AND vetoes merging when BOTH duplicates carry retained agg.match_lineup_forecasts!
        with self.db.transaction():
            t_sp1 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('CupPen Home', 'ENG') RETURNING id").fetchone()[0]
            t_sp2 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('CupPen Away', 'ENG') RETURNING id").fetchone()[0]
            m_pen_w = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2026-04-28', 'finished', %s, %s, 2, 2, 'pitchapi') RETURNING id",
                (seed["ed_epl"], t_sp1, t_sp2),
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi','m_pen_w_50',%s,true)",
                (m_pen_w,),
            )
            self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, home_score_90, away_score_90, home_score_et, away_score_et, home_penalty_score, away_penalty_score, source) VALUES (%s, 2025, '2026-04-28', 'finished', %s, %s, 2, 2, 1, 1, 2, 2, 5, 4, 'pitchapi')",
                (seed["ed_epl"], t_sp1, t_sp2),
            )
            t_lf1 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('LineupFc Home', 'ENG') RETURNING id").fetchone()[0]
            t_lf2 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('LineupFc Away', 'ENG') RETURNING id").fetchone()[0]
            m_lf_a = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2026-04-29', 'finished', %s, %s, 1, 0, 'pitchapi') RETURNING id",
                (seed["ed_epl"], t_lf1, t_lf2),
            ).fetchone()[0]
            m_lf_b = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2026-04-29', 'finished', %s, %s, 1, 0, 'pitchapi') RETURNING id",
                (seed["ed_epl"], t_lf1, t_lf2),
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi','m_lf_a_50',%s,true), ('match','pitchapi','m_lf_b_50',%s,true)",
                (m_lf_a, m_lf_b),
            )

        with psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            with calc_conn.transaction():
                for lm in (m_lf_a, m_lf_b):
                    calc_conn.execute(
                        """INSERT INTO agg.match_lineup_forecasts(
                             match_id, season_id, home_win, draw, away_win, home_goals, away_goals,
                             likely_home, likely_away, home_elo, away_elo, home_deviation, away_deviation, elo_per_unit
                           ) VALUES (%s, 2025, 0.5, 0.3, 0.2, 1.3, 0.8, 1, 0, 1600, 1500, 0.1, -0.1, 25.0)""",
                        (lm,),
                    )
            self.db.execute("SET ROLE vega_collect")
            try:
                rep_sp = repair_duplicate_entities(self.db, calc_conn=calc_conn, dry_run=False)
                self.assertEqual(rep_sp["pitch_dup_matches_merged"], 1, rep_sp)
                self.assertEqual(
                    self.db.execute(
                        "SELECT home_score_90, away_score_90, home_score_et, away_score_et, home_penalty_score, away_penalty_score FROM core.matches WHERE id=%s",
                        (m_pen_w,),
                    ).fetchone(),
                    (1, 1, 2, 2, 5, 4),
                )
                # Both matches with retained agg.match_lineup_forecasts survived intact!
                self.assertEqual(
                    calc_conn.execute("SELECT count(*) FROM agg.match_lineup_forecasts WHERE match_id = ANY(%s)", ([m_lf_a, m_lf_b],)).fetchone()[0],
                    2,
                )
            finally:
                self.db.execute("RESET ROLE")

    def test_pn51_parquet_authoritative_ownership_and_decontamination(self):
        """PN-51: Parquet-authoritative Opta ownership separates true hijacks (A) from stale copied contamination (B).

        Covers:
        - Sub-case A1 (Salah pattern): PO victim carrying leftover victim opta_lineup_details + hijacker's Opta key,
          co-listed on national team with different shirts (#9 vs #10), existing key-less PitchAPI target (26322).
        - Sub-case A2 (Sangaré pattern): abbreviated player_name ('M. Sangaré') disambiguated ONLY via raw first_name
          ('Mustapha' vs 'Mamadou') + DOB in opta_players.parquet, co-listed on national team.
        - Sub-case B1 (Aapo vs Niilo Mäenpää twins, PO_vs_O, identical DOB): zero merge, 3 copied Halmstad rows purged
          from Aapo while preserving Östers and joint Mariehamn appearances.
        - Sub-case B2 (Assehnoun vs Adeleye & reverse-direction Dryshliuk vs Dubra, PO_vs_PO): zero merge, copied rows
          purged from the exact non-owner side determined by attested parquet while preserving joint appearances.
        - Unattested match guard (< 11 parquet lineup rows on one side): never purged.
        - Idempotence: second run performs zero mutations.
        """
        from vega.panna.reconcile import repair_player_ownership

        self._reset_data()
        seed = self._seed_pitchapi_world()
        with self.db.transaction():
            for cc in ("EGY", "BUL", "MLI", "SWE", "FIN", "CYP", "GRE", "UKR", "LVA", "MAR", "NGA"):
                self.db.execute("INSERT INTO core.countries(code, name_fr) VALUES (%s, %s) ON CONFLICT DO NOTHING", (cc, cc))
            # Create teams for scenarios
            def _mk_team(name, cc, opta_key):
                tid = self.db.execute(
                    "INSERT INTO core.teams(name, country_code) VALUES (%s, %s) RETURNING id",
                    (name, cc),
                ).fetchone()[0]
                self.db.execute(
                    "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('team', 'opta', %s, %s, true)",
                    (opta_key, tid),
                )
                return tid

            t_liv = _mk_team("PN51 Liverpool", "ENG", "ot_pn51_liv")
            t_opp = _mk_team("PN51 Opponent", "ENG", "ot_pn51_opp")
            t_masry = _mk_team("PN51 Al Masry", "EGY", "ot_pn51_masry")
            t_egy = _mk_team("PN51 Egypt", "EGY", "ot_pn51_egy")
            t_bre = _mk_team("PN51 Brentford", "ENG", "ot_pn51_bre")
            t_lev = _mk_team("PN51 Levski", "BUL", "ot_pn51_lev")
            t_mli = _mk_team("PN51 Mali", "MLI", "ot_pn51_mli")
            t_ost = _mk_team("PN51 Osters", "SWE", "ot_pn51_ost")
            t_hal = _mk_team("PN51 Halmstad", "SWE", "ot_pn51_hal")
            t_mar = _mk_team("PN51 Mariehamn", "FIN", "ot_pn51_mar")
            t_omo = _mk_team("PN51 Omonia", "CYP", "ot_pn51_omo")
            t_eno = _mk_team("PN51 Enosis", "CYP", "ot_pn51_eno")
            t_vol = _mk_team("PN51 Volos", "GRE", "ot_pn51_vol")
            t_zor = _mk_team("PN51 Zorya", "UKR", "ot_pn51_zor")
            t_ole = _mk_team("PN51 Oleksandria", "UKR", "ot_pn51_ole")

            # Dummy filler teammates (10 per side) so every attested match has >= 11 parquet rows per side
            filler_home = [f"op_pn51_fh_{i}" for i in range(12)]
            filler_away = [f"op_pn51_fa_{i}" for i in range(12)]

            def _mk_match(mday, ht, at, opta_mkey, *, pitch_key=None, fam_prov="opta"):
                mid = self.db.execute(
                    """INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source)
                       VALUES (%s, 2025, %s, 'finished', %s, %s, 1, 0, %s) RETURNING id""",
                    (seed["ed_epl"], mday, ht, at, "pitchapi" if pitch_key else "opta"),
                ).fetchone()[0]
                self.db.execute(
                    "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match', 'opta', %s, %s, true)",
                    (opta_mkey, mid),
                )
                if pitch_key:
                    self.db.execute(
                        "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match', 'pitchapi', %s, %s, true)",
                        (pitch_key, mid),
                    )
                self.db.execute(
                    "INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025, %s, %s, 'home', true), (2025, %s, %s, 'away', true) ON CONFLICT DO NOTHING",
                    (mid, ht, mid, at),
                )
                self.db.execute(
                    "INSERT INTO ops.family_provenance(match_id, family, provider) VALUES (%s, 'lineups', %s), (%s, 'player_stats', %s) ON CONFLICT DO NOTHING",
                    (mid, fam_prov, mid, fam_prov),
                )
                return mid

            def _add_app(mid, tid, pid, shirt, *, starter=True, mins=90, add_old=True, add_pms=True):
                self.db.execute(
                    """INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number)
                       VALUES (2025, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING""",
                    (mid, tid, pid, starter, shirt),
                )
                if add_old:
                    self.db.execute(
                        """INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played, formation_place)
                           VALUES (2025, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING""",
                        (mid, tid, pid, mins, 10 if starter else None),
                    )
                if add_pms:
                    self.db.execute(
                        """INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played, goals)
                           VALUES (2025, %s, %s, %s, %s, 0) ON CONFLICT DO NOTHING""",
                        (mid, tid, pid, mins),
                    )

            def _mk_player(name, dob, cc, *, pitch_key=None, opta_key=None, tm_key=None, tm_name=None, tm_dob=None, enames=()):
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
                for ename, esrc in enames:
                    self.db.execute(
                        """INSERT INTO core.entity_names(entity_type, entity_id, name, normalized, kind, source)
                           VALUES ('player', %s, %s, lower(%s), 'source_spelling', %s) ON CONFLICT DO NOTHING""",
                        (pid, ename, ename, esrc),
                    )
                return pid

            # --- A1: Salah Mohsen hijacking Mohamed Salah (with existing 26322 target) ---
            p_salah_c = _mk_player(
                "Salah Mohsen", date(1992, 6, 15), "EGY",
                pitch_key="p_51salah", opta_key="op_51_mohsen",
                tm_key="14845501", tm_name="Mohamed Salah", tm_dob=date(1992, 6, 15),
                enames=[("Mohamed Salah", "pitchapi"), ("Salah Mohsen", "opta")],
            )
            p_salah_d = _mk_player("Mohamed Salah", None, None, opta_key="op_51_msalah")
            p_mohsen_existing = _mk_player(
                "Salah Mohsen", None, "EGY",
                pitch_key="p_51mohsn", tm_key="47000901", tm_name="Salah Mohsen", tm_dob=date(1998, 9, 1),
            )

            # --- A2: Mustapha Sangaré hijacking Mamadou Sangaré (both player_name='M. Sangaré') ---
            p_sang_c = _mk_player(
                "Mamadou Sangaré", date(2002, 6, 26), "MLI",
                pitch_key="p_51sanga", opta_key="op_51_musta",
                tm_key="80834801", tm_name="Mamadou Sangaré", tm_dob=date(2002, 6, 26),
                enames=[("M. Sangaré", "opta")],
            )
            p_sang_d = _mk_player("M. Sangaré", date(2002, 6, 26), "MLI", opta_key="op_51_mamad")

            # --- B1: Twins Aapo & Niilo Mäenpää (same DOB, contaminated Halmstad rows on Aapo) ---
            p_aapo = _mk_player(
                "Aapo Jalmari Mäenpää", date(1998, 1, 14), "FIN",
                pitch_key="p_51aapo1", opta_key="op_51_aapo",
                tm_key="32299601", tm_name="Aapo Mäenpää", tm_dob=date(1998, 1, 14),
                enames=[("A. Mäenpää", "opta")],
            )
            p_niilo = _mk_player("N. Mäenpää", None, None, opta_key="op_51_niilo")

            # --- B2: PO_vs_PO Assehnoun/Adeleye + reverse-direction Dryshliuk/Dubra ---
            p_ass = _mk_player(
                "Jasin Assehnoun", date(1998, 12, 26), "MAR",
                pitch_key="p_51asseh", opta_key="op_51_ass",
                tm_key="41982801", tm_name="Jasin Assehnoun", tm_dob=date(1998, 12, 26),
            )
            p_ade = _mk_player(
                "Adebayo Adeleye", None, "NGA",
                pitch_key="p_51adele", opta_key="op_51_ade",
                tm_key="69898001", tm_name="Adebayo Adeleye", tm_dob=date(2000, 5, 17),
            )
            p_dry = _mk_player(
                "Kyrylo Dryshliuk", date(1999, 9, 16), "UKR",
                pitch_key="p_51drysh", opta_key="op_51_dry",
                tm_key="50141701", tm_name="Kyrylo Dryshlyuk", tm_dob=date(1999, 9, 16),
            )
            p_dub = _mk_player(
                "K. Dubra", date(1990, 12, 20), "LVA",
                pitch_key="p_51dubra", opta_key="op_51_dub",
                tm_key="8550601", tm_name="Kaspars Dubra", tm_dob=date(1990, 12, 20),
                enames=[("Kaspars Dubra", "pitchapi")],
            )

            # Build matches & parquet rows
            pq_lineups = {
                "match_id": [], "team_id": [], "player_id": [], "player_name": [],
                "shirt_number": [], "is_starter": [], "minutes_played": [], "formation_place": [],
            }

            def _emit_pq_match(omid, h_otid, a_otid, home_players, *, attested=True):
                for opid, pname, sh, st, mins, fp in home_players:
                    pq_lineups["match_id"].append(omid)
                    pq_lineups["team_id"].append(h_otid)
                    pq_lineups["player_id"].append(opid)
                    pq_lineups["player_name"].append(pname)
                    pq_lineups["shirt_number"].append(sh)
                    pq_lineups["is_starter"].append(st)
                    pq_lineups["minutes_played"].append(mins)
                    pq_lineups["formation_place"].append(fp)
                n_fill = 11 - len(home_players) if attested else 2
                for idx in range(max(0, n_fill)):
                    pq_lineups["match_id"].append(omid)
                    pq_lineups["team_id"].append(h_otid)
                    pq_lineups["player_id"].append(filler_home[idx])
                    pq_lineups["player_name"].append(f"Filler H{idx}")
                    pq_lineups["shirt_number"].append(40 + idx)
                    pq_lineups["is_starter"].append(True)
                    pq_lineups["minutes_played"].append(90)
                    pq_lineups["formation_place"].append(idx + 1)
                n_away = 11 if attested else 2
                for idx in range(n_away):
                    pq_lineups["match_id"].append(omid)
                    pq_lineups["team_id"].append(a_otid)
                    pq_lineups["player_id"].append(filler_away[idx])
                    pq_lineups["player_name"].append(f"Filler A{idx}")
                    pq_lineups["shirt_number"].append(50 + idx)
                    pq_lineups["is_starter"].append(True)
                    pq_lineups["minutes_played"].append(90)
                    pq_lineups["formation_place"].append(idx + 1)

            # A1 matches: 4 Liverpool (both_old=True on #10, 3 PitchAPI + 1 Opta), 1 Egypt joint (#9 vs #10), 2 Al Masry (#9)
            liv_mids = []
            for k in range(4):
                m = _mk_match(date(2025, 10, 1 + k), t_liv, t_opp, f"om_51_liv_{k}", pitch_key=f"m_51l{k}", fam_prov="pitchapi")
                liv_mids.append(m)
                _add_app(m, t_liv, p_salah_c, 10, starter=True, mins=90, add_old=True)
                _add_app(m, t_liv, p_salah_d, 10, starter=True, mins=90, add_old=True)
                _emit_pq_match(f"om_51_liv_{k}", "ot_pn51_liv", "ot_pn51_opp", [("op_51_msalah", "Mohamed Salah", 10, True, 90, 10)])
            m_egy = _mk_match(date(2025, 10, 15), t_egy, t_opp, "om_51_egy_0", fam_prov="opta")
            _add_app(m_egy, t_egy, p_salah_c, 9, starter=False, mins=12, add_old=True)
            _add_app(m_egy, t_egy, p_salah_d, 10, starter=True, mins=90, add_old=True)
            _emit_pq_match("om_51_egy_0", "ot_pn51_egy", "ot_pn51_opp", [
                ("op_51_mohsen", "Salah Mohsen", 9, False, 12, None),
                ("op_51_msalah", "Mohamed Salah", 10, True, 90, 10),
            ])
            masry_mids = []
            for k in range(2):
                m = _mk_match(date(2025, 10, 20 + k), t_masry, t_opp, f"om_51_mas_{k}", fam_prov="opta")
                masry_mids.append(m)
                _add_app(m, t_masry, p_salah_c, 9, starter=True, mins=80, add_old=True)
                _emit_pq_match(f"om_51_mas_{k}", "ot_pn51_masry", "ot_pn51_opp", [("op_51_mohsen", "Salah Mohsen", 9, True, 80, 9)])

            # A2 matches: 4 Brentford (#18 both_old=True), 1 Mali joint (#18 vs #20), 2 Levski (#12)
            bre_mids = []
            for k in range(4):
                m = _mk_match(date(2025, 11, 1 + k), t_bre, t_opp, f"om_51_bre_{k}", pitch_key=f"m_51b{k}", fam_prov="pitchapi")
                bre_mids.append(m)
                _add_app(m, t_bre, p_sang_c, 18, starter=True, mins=90, add_old=True)
                _add_app(m, t_bre, p_sang_d, 18, starter=True, mins=90, add_old=True)
                _emit_pq_match(f"om_51_bre_{k}", "ot_pn51_bre", "ot_pn51_opp", [("op_51_mamad", "M. Sangaré", 18, True, 90, 8)])
            m_mli = _mk_match(date(2025, 11, 10), t_mli, t_opp, "om_51_mli_0", fam_prov="opta")
            _add_app(m_mli, t_mli, p_sang_c, 18, starter=False, mins=45, add_old=True)
            _add_app(m_mli, t_mli, p_sang_d, 20, starter=True, mins=90, add_old=True)
            _emit_pq_match("om_51_mli_0", "ot_pn51_mli", "ot_pn51_opp", [
                ("op_51_musta", "M. Sangaré", 18, False, 45, None),
                ("op_51_mamad", "M. Sangaré", 20, True, 90, 8),
            ])
            lev_mids = []
            for k in range(2):
                m = _mk_match(date(2025, 11, 15 + k), t_lev, t_opp, f"om_51_lev_{k}", fam_prov="opta")
                lev_mids.append(m)
                _add_app(m, t_lev, p_sang_c, 12, starter=True, mins=70, add_old=True)
                _emit_pq_match(f"om_51_lev_{k}", "ot_pn51_lev", "ot_pn51_opp", [("op_51_musta", "M. Sangaré", 12, True, 70, 9)])

            # B1 matches: Aapo (2 Osters) + 3 copied Halmstad (#8 owned by Niilo!) + 1 joint Mariehamn (#22 vs #21) + 1 UNATTESTED Halmstad
            ost_mids, hal_mids = [], []
            for k in range(2):
                m = _mk_match(date(2025, 9, 1 + k), t_ost, t_opp, f"om_51_ost_{k}", fam_prov="opta")
                ost_mids.append(m)
                _add_app(m, t_ost, p_aapo, 5, starter=True, mins=90, add_old=True)
                _emit_pq_match(f"om_51_ost_{k}", "ot_pn51_ost", "ot_pn51_opp", [("op_51_aapo", "A. Mäenpää", 5, True, 90, 5)])
            for k in range(3):
                m = _mk_match(date(2025, 9, 5 + k), t_hal, t_opp, f"om_51_hal_{k}", fam_prov="opta")
                hal_mids.append(m)
                _add_app(m, t_hal, p_aapo, 8, starter=True, mins=90, add_old=True)
                _add_app(m, t_hal, p_niilo, 8, starter=True, mins=90, add_old=True)
                _emit_pq_match(f"om_51_hal_{k}", "ot_pn51_hal", "ot_pn51_opp", [("op_51_niilo", "N. Mäenpää", 8, True, 90, 8)])
            m_hal_unatt = _mk_match(date(2025, 9, 9), t_hal, t_opp, "om_51_hal_unatt", fam_prov="opta")
            _add_app(m_hal_unatt, t_hal, p_aapo, 8, starter=True, mins=90, add_old=True)
            _add_app(m_hal_unatt, t_hal, p_niilo, 8, starter=True, mins=90, add_old=True)
            _emit_pq_match("om_51_hal_unatt", "ot_pn51_hal", "ot_pn51_opp", [("op_51_niilo", "N. Mäenpää", 8, True, 90, 8)], attested=False)
            m_mar = _mk_match(date(2025, 9, 12), t_mar, t_opp, "om_51_mar_0", fam_prov="opta")
            _add_app(m_mar, t_mar, p_aapo, 22, starter=False, mins=10, add_old=True)
            _add_app(m_mar, t_mar, p_niilo, 21, starter=True, mins=90, add_old=True)
            _emit_pq_match("om_51_mar_0", "ot_pn51_mar", "ot_pn51_opp", [
                ("op_51_aapo", "A. Mäenpää", 22, False, 10, None),
                ("op_51_niilo", "N. Mäenpää", 21, True, 90, 8),
            ])

            # B2 matches: Assehnoun (2 Omonia) + 3 copied Enosis (owned by Adeleye) + 1 joint Volos (#77 vs #99)
            eno_mids, zor_mids = [], []
            for k in range(2):
                m = _mk_match(date(2025, 8, 1 + k), t_omo, t_opp, f"om_51_omo_{k}", fam_prov="opta")
                _add_app(m, t_omo, p_ass, 78, starter=True, mins=90, add_old=True)
                _emit_pq_match(f"om_51_omo_{k}", "ot_pn51_omo", "ot_pn51_opp", [("op_51_ass", "J. Assehnoun", 78, True, 90, 7)])
            for k in range(3):
                m = _mk_match(date(2025, 8, 5 + k), t_eno, t_opp, f"om_51_eno_{k}", fam_prov="opta")
                eno_mids.append(m)
                _add_app(m, t_eno, p_ass, 24, starter=True, mins=90, add_old=True)
                _add_app(m, t_eno, p_ade, 24, starter=True, mins=90, add_old=True)
                _emit_pq_match(f"om_51_eno_{k}", "ot_pn51_eno", "ot_pn51_opp", [("op_51_ade", "A. Adeleye", 24, True, 90, 1)])
            m_vol = _mk_match(date(2025, 8, 10), t_vol, t_opp, "om_51_vol_0", fam_prov="opta")
            _add_app(m_vol, t_vol, p_ass, 77, starter=True, mins=80, add_old=True)
            _add_app(m_vol, t_vol, p_ade, 99, starter=True, mins=90, add_old=True)
            _emit_pq_match("om_51_vol_0", "ot_pn51_vol", "ot_pn51_opp", [
                ("op_51_ass", "J. Assehnoun", 77, True, 80, 7),
                ("op_51_ade", "A. Adeleye", 99, True, 90, 1),
            ])
            # Reverse-direction B2 on PitchAPI-covered matches where Opta wrote lineups/stats (matching ingest.py:604):
            # Dryshliuk (#8 Zorya) copied onto higher-ID Dubra (#90 Oleksandria)
            for k in range(3):
                m = _mk_match(date(2025, 8, 15 + k), t_zor, t_opp, f"om_51_zor_{k}", pitch_key=f"m_51z{k}", fam_prov="opta")
                zor_mids.append(m)
                _add_app(m, t_zor, p_dry, 8, starter=True, mins=90, add_old=True)
                _add_app(m, t_zor, p_dub, 8, starter=True, mins=90, add_old=True)
                _emit_pq_match(f"om_51_zor_{k}", "ot_pn51_zor", "ot_pn51_opp", [("op_51_dry", "K. Dryshliuk", 8, True, 90, 8)])
            m_ole = _mk_match(date(2025, 8, 22), t_ole, t_opp, "om_51_ole_0", fam_prov="opta")
            _add_app(m_ole, t_ole, p_dry, 16, starter=True, mins=90, add_old=True)
            _add_app(m_ole, t_ole, p_dub, 90, starter=True, mins=90, add_old=True)
            _emit_pq_match("om_51_ole_0", "ot_pn51_ole", "ot_pn51_opp", [
                ("op_51_dry", "K. Dryshliuk", 16, True, 90, 8),
                ("op_51_dub", "K. Dubra", 90, True, 90, 6),
            ])

        with tempfile.TemporaryDirectory() as td:
            p_players = _write_parquet(
                Path(td), "opta_players.parquet",
                {
                    "player_id": [
                        "op_51_mohsen", "op_51_msalah", "op_51_musta", "op_51_mamad",
                        "op_51_aapo", "op_51_niilo", "op_51_ass", "op_51_ade", "op_51_dry", "op_51_dub",
                    ],
                    "player_name": [
                        "Salah Mohsen", "Mohamed Salah", "M. Sangaré", "M. Sangaré",
                        "A. Mäenpää", "N. Mäenpää", "J. Assehnoun", "A. Adeleye", "K. Dryshliuk", "K. Dubra",
                    ],
                    "first_name": [
                        "Salah", "Mohamed", "Mustapha", "Mamadou",
                        "Aapo", "Niilo", "Jasin", "Adebayo", "Kyrylo", "Kaspars",
                    ],
                    "last_name": [
                        "Mohsen", "Salah", "Sangaré", "Sangaré",
                        "Mäenpää", "Mäenpää", "Assehnoun", "Adeleye", "Dryshliuk", "Dubra",
                    ],
                    "dob": [
                        "1998-09-01", "1992-06-15", None, "2002-06-26",
                        "1998-01-14", "1998-01-14", "1998-12-26", "2000-05-17", "1999-09-16", "1990-12-20",
                    ],
                    "nationality": [
                        "Egypt", "Egypt", "Mali", "Mali",
                        "Finland", "Finland", "Morocco", "Nigeria", "Ukraine", "Latvia",
                    ],
                },
            )
            p_lineups = _write_parquet(Path(td), "opta_lineups.parquet", pq_lineups)

            self.db.execute("SET ROLE vega_collect")
            try:
                dry = repair_player_ownership(
                    self.db, opta_players_path=p_players, opta_lineups_path=p_lineups, dry_run=True,
                )
                self.assertGreaterEqual(dry["hijacks_found"], 2, dry)
                self.assertGreaterEqual(dry["contaminated_rows_found"], 9, dry)

                res = repair_player_ownership(
                    self.db, opta_players_path=p_players, opta_lineups_path=p_lineups, dry_run=False,
                )
                self.assertEqual(res["hijacks_repaired"], 2, res)
                self.assertGreaterEqual(res["contaminated_rows_purged"], 9, res)

                # A1: Mohamed Salah on p_salah_c, Salah Mohsen adopted onto existing p_mohsen_existing
                self.assertEqual(
                    self.db.execute("SELECT name, merged_into FROM core.players WHERE id=%s", (p_salah_c,)).fetchone(),
                    ("Mohamed Salah", None),
                )
                self.assertEqual(
                    self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_salah_d,)).fetchone()[0],
                    p_salah_c,
                )
                self.assertEqual(
                    self.db.execute(
                        "SELECT entity_id FROM core.provider_ids WHERE entity_type='player' AND provider='opta' AND provider_key='op_51_msalah' AND is_current"
                    ).fetchone()[0],
                    p_salah_c,
                )
                self.assertEqual(
                    self.db.execute(
                        "SELECT entity_id FROM core.provider_ids WHERE entity_type='player' AND provider='opta' AND provider_key='op_51_mohsen' AND is_current"
                    ).fetchone()[0],
                    p_mohsen_existing,
                )
                # Egypt joint match preserved: #10 on Mohamed Salah, #9 on Salah Mohsen!
                egy_rows = self.db.execute(
                    "SELECT player_id, shirt_number FROM core.lineup_players WHERE season_id=2025 AND match_id=%s ORDER BY shirt_number",
                    (m_egy,),
                ).fetchall()
                self.assertEqual(egy_rows, [(p_mohsen_existing, 9), (p_salah_c, 10)])
                # Al Masry matches moved to Salah Mohsen, zero left on Mohamed Salah!
                self.assertEqual(
                    self.db.execute("SELECT count(*) FROM core.lineup_players WHERE player_id=%s AND match_id = ANY(%s)", (p_salah_c, masry_mids)).fetchone()[0],
                    0,
                )
                self.assertEqual(
                    self.db.execute("SELECT count(*) FROM core.lineup_players WHERE player_id=%s AND match_id = ANY(%s)", (p_mohsen_existing, masry_mids)).fetchone()[0],
                    2,
                )
                # opta_player_key stamped on opta_lineup_details!
                self.assertEqual(
                    self.db.execute(
                        "SELECT opta_player_key FROM core.opta_lineup_details WHERE season_id=2025 AND match_id=%s AND player_id=%s",
                        (liv_mids[0], p_salah_c),
                    ).fetchone()[0],
                    "op_51_msalah",
                )
                # Contaminated Salah Mohsen alias removed from p_salah_c
                self.assertEqual(
                    self.db.execute(
                        "SELECT count(*) FROM core.entity_names WHERE entity_type='player' AND entity_id=%s AND normalized='salah mohsen'",
                        (p_salah_c,),
                    ).fetchone()[0],
                    0,
                )

                # A2: Mamadou Sangaré on p_sang_c, Mustapha isolated onto fresh player
                self.assertEqual(
                    self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_sang_d,)).fetchone()[0],
                    p_sang_c,
                )
                mustapha_pid = self.db.execute(
                    "SELECT entity_id FROM core.provider_ids WHERE entity_type='player' AND provider='opta' AND provider_key='op_51_musta' AND is_current"
                ).fetchone()[0]
                self.assertNotEqual(mustapha_pid, p_sang_c)
                self.assertEqual(
                    self.db.execute("SELECT count(*) FROM core.lineup_players WHERE player_id=%s AND match_id = ANY(%s)", (mustapha_pid, lev_mids)).fetchone()[0],
                    2,
                )
                self.assertEqual(
                    self.db.execute("SELECT player_id, shirt_number FROM core.lineup_players WHERE season_id=2025 AND match_id=%s ORDER BY shirt_number", (m_mli,)).fetchall(),
                    [(mustapha_pid, 18), (p_sang_c, 20)],
                )

                # B1 & B2: ZERO merges across all 6 distinct players!
                for distinct_pid in (p_aapo, p_niilo, p_ass, p_ade, p_dry, p_dub):
                    self.assertIsNone(
                        self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (distinct_pid,)).fetchone()[0],
                        f"distinct player {distinct_pid} was wrongly merged!",
                    )
                # Attested Halmstad rows purged from Aapo, kept on Niilo; UNATTESTED Halmstad row kept untouched!
                self.assertEqual(
                    self.db.execute("SELECT count(*) FROM core.lineup_players WHERE player_id=%s AND match_id = ANY(%s)", (p_aapo, hal_mids)).fetchone()[0],
                    0,
                )
                self.assertEqual(
                    self.db.execute("SELECT count(*) FROM core.lineup_players WHERE player_id=%s AND match_id = ANY(%s)", (p_niilo, hal_mids)).fetchone()[0],
                    3,
                )
                self.assertEqual(
                    self.db.execute("SELECT count(*) FROM core.lineup_players WHERE player_id=%s AND match_id=%s", (p_aapo, m_hal_unatt)).fetchone()[0],
                    1,
                )
                # Mariehamn joint match preserved on both twins
                self.assertEqual(
                    self.db.execute("SELECT player_id, shirt_number FROM core.lineup_players WHERE season_id=2025 AND match_id=%s ORDER BY shirt_number", (m_mar,)).fetchall(),
                    [(p_niilo, 21), (p_aapo, 22)],
                )
                # Enosis purged from Assehnoun (kept on Adeleye), Volos joint preserved
                self.assertEqual(
                    self.db.execute("SELECT count(*) FROM core.lineup_players WHERE player_id=%s AND match_id = ANY(%s)", (p_ass, eno_mids)).fetchone()[0],
                    0,
                )
                self.assertEqual(
                    self.db.execute("SELECT count(*) FROM core.lineup_players WHERE player_id=%s AND match_id = ANY(%s)", (p_ade, eno_mids)).fetchone()[0],
                    3,
                )
                self.assertEqual(
                    self.db.execute("SELECT count(*) FROM core.lineup_players WHERE season_id=2025 AND match_id=%s", (m_vol,)).fetchone()[0],
                    2,
                )
                # Reverse direction: Zorya purged from higher-ID Dubra (kept on Dryshliuk), Oleksandria joint preserved
                self.assertEqual(
                    self.db.execute("SELECT count(*) FROM core.lineup_players WHERE player_id=%s AND match_id = ANY(%s)", (p_dub, zor_mids)).fetchone()[0],
                    0,
                )
                self.assertEqual(
                    self.db.execute("SELECT count(*) FROM core.lineup_players WHERE player_id=%s AND match_id = ANY(%s)", (p_dry, zor_mids)).fetchone()[0],
                    3,
                )
                self.assertEqual(
                    self.db.execute("SELECT count(*) FROM core.lineup_players WHERE season_id=2025 AND match_id=%s", (m_ole,)).fetchone()[0],
                    2,
                )

                # Idempotence: second run performs zero mutations
                res2 = repair_player_ownership(
                    self.db, opta_players_path=p_players, opta_lineups_path=p_lineups, dry_run=False,
                )
                self.assertEqual(res2["hijacks_repaired"], 0, res2)
                self.assertEqual(res2["contaminated_rows_purged"], 0, res2)
            finally:
                self.db.execute("RESET ROLE")

    def test_pn52_dual_pitchapi_keys_migration197_and_prevention(self):
        """PN-52: Dual PitchAPI keys (P_vs_PO & hijacked PO_vs_PO), Migration 197 historical player redirects, and loader prevention."""
        from vega.panna.ingest import load_lineups, load_player_stats, load_shot_aggregates, load_xmetrics
        from vega.panna.reconcile import repair_player_ownership

        self._reset_data()
        seed = self._seed_pitchapi_world()
        with self.db.transaction():
            for cc in ("CZE", "ISL", "POR", "BRA"):
                self.db.execute("INSERT INTO core.countries(code, name_fr) VALUES (%s, %s) ON CONFLICT DO NOTHING", (cc, cc))
            t_jab = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('PN52 Jablonec', 'CZE') RETURNING id").fetchone()[0]
            t_opp = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('PN52 Rival', 'CZE') RETURNING id").fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('team','opta','ot_52_jab',%s,true), ('team','opta','ot_52_opp',%s,true)",
                (t_jab, t_opp),
            )
            # 1) Clean P_vs_PO: Daniel Souček (DOB NULL in core.players, TM DOB 1998-07-18) vs D. Souček (Opta first_name='Daniel')
            p_sou_p = self.db.execute("INSERT INTO core.players(name, country_code) VALUES ('Daniel Souček', 'CZE') RETURNING id").fetchone()[0]
            p_sou_po = self.db.execute("INSERT INTO core.players(name, country_code) VALUES ('D. Souček', 'CZE') RETURNING id").fetchone()[0]
            self.db.execute(
                """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES
                   ('player','pitchapi','p_52sou1',%s,true),
                   ('player','transfermarkt','32120952',%s,true),
                   ('player','pitchapi','p_52sou2',%s,true),
                   ('player','opta','op_52_soucek',%s,true)""",
                (p_sou_p, p_sou_p, p_sou_po, p_sou_po),
            )
            self.db.execute(
                "INSERT INTO core.provider_players(provider, provider_key, name, birth_date, read_on) VALUES ('transfermarkt','32120952','Daniel Soucek','1998-07-18','2026-11-28')"
            )
            self.db.execute(
                "INSERT INTO core.entity_names(entity_type, entity_id, name, normalized, kind, source) VALUES ('player',%s,'Daniel Souček','daniel souček','source_spelling','pitchapi')",
                (p_sou_po,),
            )

            # 2) Soft-hyphen P_vs_PO: Jóhann Berg Guðmunds\xadson vs Johann Berg Gudmundsson
            p_gud_p = self.db.execute("INSERT INTO core.players(name, country_code) VALUES (%s, 'ISL') RETURNING id", ("Jóhann Berg Guðmunds\xadson",)).fetchone()[0]
            p_gud_po = self.db.execute("INSERT INTO core.players(name, country_code) VALUES ('Johann Berg Gudmundsson', 'ISL') RETURNING id").fetchone()[0]
            self.db.execute(
                """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES
                   ('player','pitchapi','p_52gud1',%s,true),
                   ('player','transfermarkt','10218052',%s,true),
                   ('player','pitchapi','p_52gud2',%s,true),
                   ('player','opta','op_52_gud',%s,true)""",
                (p_gud_p, p_gud_p, p_gud_po, p_gud_po),
            )

            # 3) Hijacked PO_vs_PO with shirt=0 co-listing (João Lameira vs João Victor!)
            p_lam_c = self.db.execute("INSERT INTO core.players(name, country_code) VALUES ('João Lameira', 'POR') RETURNING id").fetchone()[0]
            p_lam_d = self.db.execute("INSERT INTO core.players(name, country_code) VALUES ('João Victor', 'POR') RETURNING id").fetchone()[0]
            self.db.execute(
                """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES
                   ('player','pitchapi','p_52lam1',%s,true),
                   ('player','transfermarkt','35716552',%s,true),
                   ('player','opta','op_52_lameira',%s,true),
                   ('player','pitchapi','p_52lam2',%s,true),
                   ('player','opta','op_52_jvictor',%s,true)""",
                (p_lam_c, p_lam_c, p_lam_c, p_lam_d, p_lam_d),
            )
            self.db.execute(
                "INSERT INTO core.provider_players(provider, provider_key, name, birth_date, read_on) VALUES ('transfermarkt','35716552','João Lameira','1999-04-19','2026-11-28')"
            )
            self.db.execute(
                "INSERT INTO core.entity_names(entity_type, entity_id, name, normalized, kind, source) VALUES ('player',%s,'João Lameira','joão lameira','source_spelling','pitchapi')",
                (p_lam_d,),
            )

            # 4) Native alias test: player with native alias registered vs ordinary PitchAPI player
            p_nat = self.db.execute("INSERT INTO core.players(name, country_code) VALUES ('Native Promoted', 'FRA') RETURNING id").fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('player','pitchapi','p_52nat1',%s,true)",
                (p_nat,),
            )
            self.db.execute("INSERT INTO core.player_native_aliases(player_id) VALUES (%s)", (p_nat,))

            pq_lineups = {
                "match_id": [], "team_id": [], "player_id": [], "player_name": [],
                "shirt_number": [], "is_starter": [], "minutes_played": [], "formation_place": [],
            }
            for k in range(3):
                mid = self.db.execute(
                    "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, %s, 'finished', %s, %s, 2, 1, 'pitchapi') RETURNING id",
                    (seed["ed_epl"], date(2025, 10, 1 + k), t_jab, t_opp),
                ).fetchone()[0]
                self.db.execute(
                    "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta',%s,%s,true), ('match','pitchapi',%s,%s,true)",
                    (f"om_52_{k}", mid, f"m_52p{k}", mid),
                )
                self.db.execute(
                    "INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true) ON CONFLICT DO NOTHING",
                    (mid, t_jab, mid, t_opp),
                )
                # Souček #14 on both P and PO (only PO has opta_lineup_details)
                self.db.execute(
                    "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,14),(2025,%s,%s,%s,true,14)",
                    (mid, t_jab, p_sou_p, mid, t_jab, p_sou_po),
                )
                self.db.execute(
                    "INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)",
                    (mid, t_jab, p_sou_po),
                )
                # Gudmundsson #7 on both P and PO
                self.db.execute(
                    "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,7),(2025,%s,%s,%s,true,7)",
                    (mid, t_jab, p_gud_p, mid, t_jab, p_gud_po),
                )
                self.db.execute(
                    "INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90)",
                    (mid, t_jab, p_gud_po),
                )
                # Lameira #16 on both PO rows (both_old=True)
                self.db.execute(
                    "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,16),(2025,%s,%s,%s,true,16)",
                    (mid, t_jab, p_lam_c, mid, t_jab, p_lam_d),
                )
                self.db.execute(
                    "INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,90),(2025,%s,%s,%s,90)",
                    (mid, t_jab, p_lam_c, mid, t_jab, p_lam_d),
                )
                # Attested parquet rows (11+ per side)
                for opid, pname, sh in [("op_52_soucek", "D. Souček", 14), ("op_52_gud", "J. Gudmundsson", 7), ("op_52_lameira", "João Lameira", 16)]:
                    pq_lineups["match_id"].append(f"om_52_{k}")
                    pq_lineups["team_id"].append("ot_52_jab")
                    pq_lineups["player_id"].append(opid)
                    pq_lineups["player_name"].append(pname)
                    pq_lineups["shirt_number"].append(sh)
                    pq_lineups["is_starter"].append(True)
                    pq_lineups["minutes_played"].append(90)
                    pq_lineups["formation_place"].append(5)
                for f_i in range(9):
                    pq_lineups["match_id"].append(f"om_52_{k}")
                    pq_lineups["team_id"].append("ot_52_jab")
                    pq_lineups["player_id"].append(f"op_52_fh_{f_i}")
                    pq_lineups["player_name"].append(f"Home {f_i}")
                    pq_lineups["shirt_number"].append(30 + f_i)
                    pq_lineups["is_starter"].append(True)
                    pq_lineups["minutes_played"].append(90)
                    pq_lineups["formation_place"].append(f_i + 1)
                for f_i in range(11):
                    pq_lineups["match_id"].append(f"om_52_{k}")
                    pq_lineups["team_id"].append("ot_52_opp")
                    pq_lineups["player_id"].append(f"op_52_fa_{f_i}")
                    pq_lineups["player_name"].append(f"Away {f_i}")
                    pq_lineups["shirt_number"].append(50 + f_i)
                    pq_lineups["is_starter"].append(True)
                    pq_lineups["minutes_played"].append(90)
                    pq_lineups["formation_place"].append(f_i + 1)

            # Raw shirt=0 co-listing match for João Lameira & João Victor!
            m_sh0 = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-20', 'finished', %s, %s, 1, 1, 'opta') RETURNING id",
                (seed["ed_epl"], t_jab, t_opp),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta','om_52_sh0',%s,true)", (m_sh0,))
            self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true) ON CONFLICT DO NOTHING", (m_sh0, t_jab, m_sh0, t_opp))
            self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,0),(2025,%s,%s,%s,true,0)", (m_sh0, t_jab, p_lam_c, m_sh0, t_jab, p_lam_d))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025,%s,%s,%s,46),(2025,%s,%s,%s,90)", (m_sh0, t_jab, p_lam_c, m_sh0, t_jab, p_lam_d))
            for opid, pname, mins in [("op_52_lameira", "João Lameira", 46), ("op_52_jvictor", "João Victor", 90)]:
                pq_lineups["match_id"].append("om_52_sh0")
                pq_lineups["team_id"].append("ot_52_jab")
                pq_lineups["player_id"].append(opid)
                pq_lineups["player_name"].append(pname)
                pq_lineups["shirt_number"].append(0)
                pq_lineups["is_starter"].append(True)
                pq_lineups["minutes_played"].append(mins)
                pq_lineups["formation_place"].append(None)
            for f_i in range(10):
                pq_lineups["match_id"].append("om_52_sh0")
                pq_lineups["team_id"].append("ot_52_jab")
                pq_lineups["player_id"].append(f"op_52_fh_{f_i}")
                pq_lineups["player_name"].append(f"Home {f_i}")
                pq_lineups["shirt_number"].append(30 + f_i)
                pq_lineups["is_starter"].append(True)
                pq_lineups["minutes_played"].append(90)
                pq_lineups["formation_place"].append(f_i + 1)
            for f_i in range(11):
                pq_lineups["match_id"].append("om_52_sh0")
                pq_lineups["team_id"].append("ot_52_opp")
                pq_lineups["player_id"].append(f"op_52_fa_{f_i}")
                pq_lineups["player_name"].append(f"Away {f_i}")
                pq_lineups["shirt_number"].append(50 + f_i)
                pq_lineups["is_starter"].append(True)
                pq_lineups["minutes_played"].append(90)
                pq_lineups["formation_place"].append(f_i + 1)

            # Retired Opta match key prevention test
            m_ret = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-11-05', 'finished', %s, %s, 1, 0, 'opta') RETURNING id",
                (seed["ed_epl"], t_jab, t_opp),
            ).fetchone()[0]
            self.db.execute(
                """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES
                   ('match','opta','om_52_cur',%s,true),
                   ('match','opta','om_52_ret',%s,false)""",
                (m_ret, m_ret),
            )

        with tempfile.TemporaryDirectory() as td:
            p_players = _write_parquet(
                Path(td), "opta_players.parquet",
                {
                    "player_id": ["op_52_soucek", "op_52_gud", "op_52_lameira", "op_52_jvictor"],
                    "player_name": ["D. Souček", "J. Gudmundsson", "João Lameira", "João Victor"],
                    "first_name": ["Daniel", "Jóhann Berg", "João Pedro", "João Victor"],
                    "last_name": ["Souček", "Guðmundsson", "Lameira", "Cunha Borges"],
                    "dob": [None, "1990-10-27", "1999-04-19", "1998-07-17"],
                    "nationality": ["Czech Republic", "Iceland", "Portugal", "Brazil"],
                },
            )
            p_lineups = _write_parquet(Path(td), "opta_lineups.parquet", pq_lineups)
            self.db.execute("SET ROLE vega_collect")
            try:
                res = repair_player_ownership(
                    self.db, opta_players_path=p_players, opta_lineups_path=p_lineups, dry_run=False,
                )
                self.assertEqual(res["dual_pitchapi_merged"], 3, res)

                # Souček: TM-anchored p_sou_p survives, retired p_52sou2 resolves cleanly via api.internal_id under vega_read!
                self.assertEqual(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_sou_po,)).fetchone()[0], p_sou_p)
                self.db.execute("SET ROLE vega_read")
                self.assertEqual(self.db.execute("SELECT api.internal_id('player', 'p_52sou1')").fetchone()[0], p_sou_p)
                self.assertEqual(self.db.execute("SELECT api.internal_id('player', 'p_52sou2')").fetchone()[0], p_sou_p)
                self.assertEqual(self.db.execute("SELECT api.public_id('player', %s)", (p_sou_p,)).fetchone()[0], "p_52sou1")
                # Unissued p_v* on active PitchAPI player still returns NULL; registered native alias resolves!
                self.assertIsNone(self.db.execute("SELECT api.internal_id('player', %s)", (f"p_v{p_sou_p:07d}",)).fetchone()[0])
                self.assertEqual(self.db.execute("SELECT api.internal_id('player', %s)", (f"p_v{p_nat:07d}",)).fetchone()[0], p_nat)
                self.assertEqual(self.db.execute("SELECT api.internal_id('player', 'p_52lam2')").fetchone()[0], p_lam_c)
                self.db.execute("SET ROLE vega_collect")

                # Soft-hyphen stripped from display name on Gudmundsson
                gud_name = self.db.execute("SELECT name FROM core.players WHERE id=%s", (p_gud_p,)).fetchone()[0]
                self.assertNotIn("\xad", gud_name)
                self.assertEqual(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_gud_po,)).fetchone()[0], p_gud_p)

                # Lameira: João Victor isolated (shirt=0 co-listing!), then dual PitchAPI key p_lam_d merged into p_lam_c!
                self.assertEqual(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_lam_d,)).fetchone()[0], p_lam_c)
                jv_pid = self.db.execute(
                    "SELECT entity_id FROM core.provider_ids WHERE entity_type='player' AND provider='opta' AND provider_key='op_52_jvictor' AND is_current"
                ).fetchone()[0]
                self.assertNotEqual(jv_pid, p_lam_c)

                # Retired Opta match key ignored by load_lineups, load_player_stats, load_shot_aggregates, load_xmetrics!
                p_lu_ret = _write_parquet(
                    Path(td), "ret_lineups.parquet",
                    {
                        "match_id": ["om_52_ret", "om_52_cur"],
                        "team_id": ["ot_52_jab", "ot_52_jab"],
                        "player_id": ["op_52_gud", "op_52_soucek"],
                        "player_name": ["J. Gudmundsson", "D. Souček"],
                        "team_position": ["home", "home"],
                        "position": ["Midfielder", "Defender"],
                        "shirt_number": [7, 14],
                        "is_starter": [True, True],
                        "minutes_played": [90, 90],
                        "formation_place": [7, 4],
                    },
                )
                load_lineups(self.db, p_lu_ret, {}, {"CZE", "ISL"})
                ret_lu_pids = [
                    r[0] for r in self.db.execute("SELECT player_id FROM core.opta_lineup_details WHERE season_id=2025 AND match_id=%s", (m_ret,)).fetchall()
                ]
                self.assertEqual(ret_lu_pids, [p_sou_p])
                self.assertEqual(
                    self.db.execute("SELECT opta_player_key FROM core.opta_lineup_details WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_ret, p_sou_p)).fetchone()[0],
                    "op_52_soucek",
                )
                p_ps_ret = _write_parquet(
                    Path(td), "ret_pstats.parquet",
                    {
                        "match_id": ["om_52_ret", "om_52_cur"],
                        "team_id": ["ot_52_jab", "ot_52_jab"],
                        "player_id": ["op_52_gud", "op_52_soucek"],
                        "player_name": ["J. Gudmundsson", "D. Souček"],
                        "minsPlayed": [90, 90],
                        "goals": [2, 1],
                    },
                )
                load_player_stats(self.db, p_ps_ret, {}, {"CZE", "ISL"})
                self.assertEqual(
                    self.db.execute("SELECT player_id, goals FROM core.player_match_stats WHERE season_id=2025 AND match_id=%s", (m_ret,)).fetchall(),
                    [(p_sou_p, 1)],
                )
                p_xm_ret = _write_parquet(
                    Path(td), "ret_xm.parquet",
                    {
                        "match_id": ["om_52_ret", "om_52_cur"],
                        "team_id": ["ot_52_jab", "ot_52_jab"],
                        "player_id": ["op_52_gud", "op_52_soucek"],
                        "xg": [1.5, 0.4],
                    },
                )
                load_xmetrics(self.db, p_xm_ret)
                self.assertEqual(
                    self.db.execute("SELECT player_id FROM core.opta_player_xmetrics WHERE season_id=2025 AND match_id=%s", (m_ret,)).fetchall(),
                    [(p_sou_p,)],
                )
                p_sa_ret = _write_parquet(
                    Path(td), "ret_sagg.parquet",
                    {
                        "match_id": ["om_52_ret", "om_52_cur"],
                        "team_id": ["ot_52_jab", "ot_52_jab"],
                        "player_id": ["op_52_gud", "op_52_soucek"],
                        "total_shots": [4, 2],
                    },
                )
                load_shot_aggregates(self.db, p_sa_ret)
                self.assertEqual(
                    self.db.execute("SELECT player_id FROM core.opta_shot_aggregates WHERE season_id=2025 AND match_id=%s", (m_ret,)).fetchall(),
                    [(p_sou_p,)],
                )
            finally:
                self.db.execute("RESET ROLE")

    def test_pn53_stuck_names_dobs_and_full_season_agg_purge(self):
        """PN-53: Stuck hijacked name restoration (Kim Min-Jae), nickname preservation (Vitinha), double-anchored DOB fix, and full-season agg purge."""
        from vega.panna.reconcile import repair_player_ownership

        self._reset_data()
        seed = self._seed_pitchapi_world()
        with self.db.transaction():
            for cc in ("KOR", "POR", "ESP"):
                self.db.execute("INSERT INTO core.countries(code, name_fr) VALUES (%s, %s) ON CONFLICT DO NOTHING", (cc, cc))
            # 1) Stuck name (13897 pattern): stored 'Kim Kyeong-Min', but PitchAPI + TM + Opta bio all agree 'Kim Min-Jae'
            p_kim = self.db.execute(
                "INSERT INTO core.players(name, birth_date, country_code) VALUES ('Kim Kyeong-Min', '1996-11-15', 'KOR') RETURNING id"
            ).fetchone()[0]
            self.db.execute(
                """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES
                   ('player','pitchapi','p_53kim1',%s,true),
                   ('player','transfermarkt','50348253',%s,true),
                   ('player','opta','op_53_kim',%s,true)""",
                (p_kim, p_kim, p_kim),
            )
            self.db.execute(
                "INSERT INTO core.provider_players(provider, provider_key, name, birth_date, read_on) VALUES ('transfermarkt','50348253','Min-jae Kim','1996-11-15','2026-11-28')"
            )
            self.db.execute(
                """INSERT INTO core.entity_names(entity_type, entity_id, name, normalized, kind, source) VALUES
                   ('player',%s,'Kim Min-Jae','kim min-jae','source_spelling','pitchapi'),
                   ('player',%s,'Kim Kyeong-Min','kim kyeong-min','source_spelling','opta')""",
                (p_kim, p_kim),
            )

            # 2) Legitimate nickname (Vitinha) -> MUST NOT be renamed!
            p_vit = self.db.execute(
                "INSERT INTO core.players(name, birth_date, country_code) VALUES ('Vitinha', '2000-02-13', 'POR') RETURNING id"
            ).fetchone()[0]
            self.db.execute(
                """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES
                   ('player','pitchapi','p_53vit1',%s,true),
                   ('player','transfermarkt','48746953',%s,true),
                   ('player','opta','op_53_vit',%s,true)""",
                (p_vit, p_vit, p_vit),
            )
            self.db.execute(
                "INSERT INTO core.provider_players(provider, provider_key, name, birth_date, read_on) VALUES ('transfermarkt','48746953','Vitor Ferreira','2000-02-13','2026-11-28')"
            )

            # 3) Double-anchored hijacked DOB (379 Hugo Álvarez pattern): stored 1985-06-21, BOTH TM and Opta bio say 2003-07-02
            p_hugo = self.db.execute(
                "INSERT INTO core.players(name, birth_date, country_code) VALUES ('Hugo Álvarez', '1985-06-21', 'ESP') RETURNING id"
            ).fetchone()[0]
            self.db.execute(
                """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES
                   ('player','pitchapi','p_53hug1',%s,true),
                   ('player','transfermarkt','89292953',%s,true),
                   ('player','opta','op_53_hugo',%s,true)""",
                (p_hugo, p_hugo, p_hugo),
            )
            self.db.execute(
                "INSERT INTO core.provider_players(provider, provider_key, name, birth_date, read_on) VALUES ('transfermarkt','89292953','Hugo Álvarez','2003-07-02','2026-11-28')"
            )

            # 4) Single-source DOB conflict -> MUST remain untouched!
            p_single = self.db.execute(
                "INSERT INTO core.players(name, birth_date, country_code) VALUES ('Single Conflict', '1995-05-05', 'FRA') RETURNING id"
            ).fetchone()[0]
            self.db.execute(
                """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES
                   ('player','pitchapi','p_53sng1',%s,true),
                   ('player','transfermarkt','99911153',%s,true),
                   ('player','opta','op_53_single',%s,true)""",
                (p_single, p_single, p_single),
            )
            self.db.execute(
                "INSERT INTO core.provider_players(provider, provider_key, name, birth_date, read_on) VALUES ('transfermarkt','99911153','Single Conflict','1996-06-06','2026-11-28')"
            )

            # 5) Merged player holding residual pre-2025 agg.player_match_grades row!
            self.db.execute("INSERT INTO core.seasons(id, label) VALUES (2023, '2023/2024') ON CONFLICT DO NOTHING")
            p_merged = self.db.execute(
                "INSERT INTO core.players(name, merged_into) VALUES ('Merged Residual', %s) RETURNING id",
                (p_kim,),
            ).fetchone()[0]

        with psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            with calc_conn.transaction():
                run_id = calc_conn.execute(
                    """INSERT INTO agg.power_runs(kind, season_id, method_version, elo_initial, elo_k, elo_home_advantage,
                         regularisation_minutes, eligibility_minutes, total_weight, rate_weight, min_reference_matches, status)
                       VALUES ('players', 2023, 'pn53-test', 1500, 20, 60, 450, 900, 0.5, 0.5, 10, 'published') RETURNING id"""
                ).fetchone()[0]
                calc_conn.execute(
                    """INSERT INTO agg.player_match_grades(season_id, match_id, player_id, award_season, team_id, role, minutes, z, first_z, run_id)
                       VALUES (2023, %s, %s, 2023, %s, 'centre_back', 90, 2.1, 2.1, %s)""",
                    (seed["m_ars_che"], p_merged, seed["t_ars"], run_id),
                )

            with tempfile.TemporaryDirectory() as td:
                p_players = _write_parquet(
                    Path(td), "opta_players.parquet",
                    {
                        "player_id": ["op_53_kim", "op_53_vit", "op_53_hugo", "op_53_single"],
                        "player_name": ["Kim Min-Jae", "Vitinha", "Hugo Álvarez", "Single Conflict"],
                        "first_name": ["Min-Jae", "Vítor", "Hugo", "Single"],
                        "last_name": ["Kim", "Ferreira", "Álvarez", "Conflict"],
                        "dob": ["1996-11-15", "2000-02-13", "2003-07-02", None],
                        "nationality": ["South Korea", "Portugal", "Spain", "France"],
                    },
                )
                p_lineups = _write_parquet(
                    Path(td), "opta_lineups.parquet",
                    {"match_id": pa.array([], pa.string()), "team_id": pa.array([], pa.string()),
                     "player_id": pa.array([], pa.string()), "player_name": pa.array([], pa.string()),
                     "shirt_number": pa.array([], pa.int32()), "is_starter": pa.array([], pa.bool_()),
                     "minutes_played": pa.array([], pa.int32()), "formation_place": pa.array([], pa.int32())},
                )
                self.db.execute("SET ROLE vega_collect")
                try:
                    res = repair_player_ownership(
                        self.db, opta_players_path=p_players, opta_lineups_path=p_lineups,
                        calc_conn=calc_conn, dry_run=False,
                    )
                    self.assertEqual(res["names_restored"], 1, res)
                    self.assertEqual(res["dobs_repaired"], 1, res)
                    self.assertEqual(self.db.execute("SELECT name FROM core.players WHERE id=%s", (p_kim,)).fetchone()[0], "Kim Min-Jae")
                    self.assertEqual(
                        self.db.execute("SELECT count(*) FROM core.entity_names WHERE entity_type='player' AND entity_id=%s AND normalized='kim kyeong-min'", (p_kim,)).fetchone()[0],
                        0,
                    )
                    self.assertEqual(self.db.execute("SELECT name FROM core.players WHERE id=%s", (p_vit,)).fetchone()[0], "Vitinha")
                    self.assertEqual(self.db.execute("SELECT birth_date FROM core.players WHERE id=%s", (p_hugo,)).fetchone()[0], date(2003, 7, 2))
                    self.assertEqual(self.db.execute("SELECT birth_date FROM core.players WHERE id=%s", (p_single,)).fetchone()[0], date(1995, 5, 5))
                    # Pre-2025 residual agg row on merged player purged!
                    self.assertEqual(
                        calc_conn.execute("SELECT count(*) FROM agg.player_match_grades WHERE player_id=%s", (p_merged,)).fetchone()[0],
                        0,
                    )
                finally:
                    self.db.execute("RESET ROLE")

    def test_pn54_saudi_liga_opta_cups_and_tx_safety(self):
        """PN-54/PN-55: Saudi 2A bijection sweep, Liga Pro 2B same-day differing-round merge, Opta-vs-Opta 2C cup merge,
        chained match_redirects reparenting, single-side loser forecast veto, and open_matchday/archive isolation."""
        from vega.panna.reconcile import repair_duplicate_entities

        self._reset_data()
        seed = self._seed_pitchapi_world()
        with self.db.transaction():
            for cc in ("KSA", "ARG", "HUN", "INT", "GER"):
                self.db.execute("INSERT INTO core.countries(code, name_fr) VALUES (%s, %s) ON CONFLICT DO NOTHING", (cc, cc))
            # --- 2A: Regular 6-team single round-robin (30 slots) + 2 Saudi-pattern postponed ghosts (13d & 21d away) ---
            c_saudi = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('PN54 Saudi League', 'KSA', 'league') RETURNING id").fetchone()[0]
            ed_saudi = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id, native_label) VALUES (%s, 2025, '2025/2026') RETURNING id", (c_saudi,)).fetchone()[0]
            r_sau_1 = self.db.execute("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'Round 1', 'regular') RETURNING id", (ed_saudi,)).fetchone()[0]
            r_sau_2 = self.db.execute("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'Round 2', 'regular') RETURNING id", (ed_saudi,)).fetchone()[0]
            sau_teams = [
                self.db.execute("INSERT INTO core.teams(name, country_code) VALUES (%s, 'KSA') RETURNING id", (f"Saudi Club {i}",)).fetchone()[0]
                for i in range(6)
            ]
            # Seed all 30 bijective ordered pairs as dual-linked (pitchapi+opta)
            sau_keepers = {}
            day_off = 0
            for i in range(6):
                for j in range(6):
                    if i == j:
                        continue
                    is_fin = (i == 0 and j == 1)
                    is_null_round = (i == 1 and j == 2)
                    mid = self.db.execute(
                        """INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, round_id, source)
                           VALUES (%s, 2025, %s, %s, %s, %s, %s, %s, %s, 'pitchapi') RETURNING id""",
                        (
                            ed_saudi,
                            date(2025, 11, 26) + timedelta(days=day_off % 20),
                            "finished" if is_fin else "not_started",
                            sau_teams[i], sau_teams[j],
                            1 if is_fin else None, 0 if is_fin else None,
                            None if is_null_round else r_sau_1,
                        ),
                    ).fetchone()[0]
                    self.db.execute(
                        "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi',%s,%s,true), ('match','opta',%s,%s,true)",
                        (f"m_54s{i}{j}", mid, f"om_54s{i}{j}", mid),
                    )
                    sau_keepers[(i, j)] = mid
                    day_off += 1
            # Ghost 1 (21d earlier, postponed, round=None vs finished 1-0 keeper)
            m_sau_g1 = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, round_id, source) VALUES (%s, 2025, '2025-11-05', 'postponed', %s, %s, NULL, 'pitchapi') RETURNING id",
                (ed_saudi, sau_teams[0], sau_teams[1]),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi','m_54g1',%s,true)", (m_sau_g1,))
            # Ghost 2 (13d earlier, postponed, round=r_sau_2 vs not_started keeper with round=None)
            m_sau_g2 = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, round_id, source) VALUES (%s, 2025, '2025-11-13', 'postponed', %s, %s, %s, 'pitchapi') RETURNING id",
                (ed_saudi, sau_teams[1], sau_teams[2], r_sau_2),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi','m_54g2',%s,true)", (m_sau_g2,))
            # Chained redirect pointing to m_sau_g1 -> MUST reparent to sau_keepers[(0, 1)] instead of cascading away!
            self.db.execute("INSERT INTO core.match_redirects(old_match_id, match_id) VALUES (9954001, %s)", (m_sau_g1,))

            # Negative control 2A: incomplete edition (missing 1 pair) -> MUST NOT merge!
            c_inc = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('PN54 Incomplete', 'KSA', 'league') RETURNING id").fetchone()[0]
            ed_inc = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id, native_label) VALUES (%s, 2025, '2025/2026') RETURNING id", (c_inc,)).fetchone()[0]
            m_inc_k = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-11-26', 'finished', %s, %s, 1, 0, 'pitchapi') RETURNING id", (ed_inc, sau_teams[0], sau_teams[1])).fetchone()[0]
            m_inc_g = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, source) VALUES (%s, 2025, '2025-11-05', 'postponed', %s, %s, 'pitchapi') RETURNING id", (ed_inc, sau_teams[0], sau_teams[1])).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi','m_54ik',%s,true),('match','opta','om_54ik',%s,true),('match','pitchapi','m_54ig',%s,true)", (m_inc_k, m_inc_k, m_inc_g))

            # --- 2B: Liga Profesional same-day identical FT/HT differing regular round_id (positive + negative) ---
            c_arg = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('PN54 Liga Pro', 'ARG', 'league') RETURNING id").fetchone()[0]
            ed_arg = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id, native_label) VALUES (%s, 2025, '2025/2026') RETURNING id", (c_arg,)).fetchone()[0]
            r_arg1 = self.db.execute("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'Round 10', 'regular') RETURNING id", (ed_arg,)).fetchone()[0]
            r_arg2 = self.db.execute("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'Round 10 dup', 'regular') RETURNING id", (ed_arg,)).fetchone()[0]
            t_lan = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('PN54 Lanus', 'ARG') RETURNING id").fetchone()[0]
            t_est = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('PN54 Estudiantes', 'ARG') RETURNING id").fetchone()[0]
            t_hur = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('PN54 Huracan', 'ARG') RETURNING id").fetchone()[0]
            m_arg1 = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, kickoff_at, status, home_team_id, away_team_id, home_score, away_score, home_score_ht, away_score_ht, round_id, source) VALUES (%s, 2025, '2025-09-22', '2025-09-22T20:00:00Z', 'finished', %s, %s, 2, 1, 1, 0, %s, 'pitchapi') RETURNING id",
                (ed_arg, t_lan, t_est, r_arg1),
            ).fetchone()[0]
            m_arg2 = self.db.execute(
                "INSERT INTO core.matches(competition_season_id, season_id, match_date, kickoff_at, status, home_team_id, away_team_id, home_score, away_score, home_score_ht, away_score_ht, round_id, source) VALUES (%s, 2025, '2025-09-22', '2025-09-22T20:00:00Z', 'finished', %s, %s, 2, 1, 1, 0, %s, 'pitchapi') RETURNING id",
                (ed_arg, t_lan, t_est, r_arg2),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi','m_54a1',%s,true),('match','pitchapi','m_54a2',%s,true)", (m_arg1, m_arg2))
            # Add lineup facts ONLY on m_arg1 so fact-only-on-one-side passes cleanly
            p_arg_pl = self.db.execute("INSERT INTO core.players(name) VALUES ('PN54 Arg Player') RETURNING id").fetchone()[0]
            self.db.execute("INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (2025,%s,%s,'home',true)", (m_arg1, t_lan))
            self.db.execute("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, shirt_number) VALUES (2025,%s,%s,%s,true,9)", (m_arg1, t_lan, p_arg_pl))
            # Negative 2B: differing HT score (1-0 vs 0-1) -> MUST NOT merge!
            m_arg_n1 = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, home_score_ht, away_score_ht, round_id, source) VALUES (%s, 2025, '2025-09-22', 'finished', %s, %s, 2, 1, 1, 0, %s, 'pitchapi') RETURNING id", (ed_arg, t_hur, t_est, r_arg1)).fetchone()[0]
            m_arg_n2 = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, home_score_ht, away_score_ht, round_id, source) VALUES (%s, 2025, '2025-09-22', 'finished', %s, %s, 2, 1, 0, 1, %s, 'pitchapi') RETURNING id", (ed_arg, t_hur, t_est, r_arg2)).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi','m_54an1',%s,true),('match','pitchapi','m_54an2',%s,true)", (m_arg_n1, m_arg_n2))

            # --- 2C: Opta-vs-Opta Cup (Magyar Kupa finished vs stale past not_started ±1d with equal knockout stage) + Friendly negative control ---
            c_cup = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('PN54 Magyar Kupa', 'HUN', 'cup') RETURNING id").fetchone()[0]
            ed_cup = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id, native_label) VALUES (%s, 2025, '2025/2026') RETURNING id", (c_cup,)).fetchone()[0]
            r_cup_ko = self.db.execute("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'Round of 32', 'knockout') RETURNING id", (ed_cup,)).fetchone()[0]
            m_cup_f = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, round_id, source) VALUES (%s, 2025, '2025-08-23', 'finished', %s, %s, 0, 5, %s, 'opta') RETURNING id", (ed_cup, t_lan, t_est, r_cup_ko)).fetchone()[0]
            m_cup_g = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, round_id, source) VALUES (%s, 2025, '2025-08-22', 'not_started', %s, %s, %s, 'opta') RETURNING id", (ed_cup, t_lan, t_est, r_cup_ko)).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta','om_54cupf',%s,true),('match','opta','om_54cupg',%s,true)", (m_cup_f, m_cup_g))

            c_fri = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('International Friendlies', 'INT', 'cup') RETURNING id").fetchone()[0]
            ed_fri = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id, native_label) VALUES (%s, 2025, '2025/2026') RETURNING id", (c_fri,)).fetchone()[0]
            m_fri_f = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-08-23', 'finished', %s, %s, 1, 0, 'opta') RETURNING id", (ed_fri, t_lan, t_est)).fetchone()[0]
            m_fri_g = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, source) VALUES (%s, 2025, '2025-08-22', 'not_started', %s, %s, 'opta') RETURNING id", (ed_fri, t_lan, t_est)).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta','om_54frif',%s,true),('match','opta','om_54frig',%s,true)", (m_fri_f, m_fri_g))

            # --- TX safety: single-side loser forecast veto + open_matchday cup_key protection ---
            m_fc_w = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-11-20', 'finished', %s, %s, 2, 0, 'pitchapi') RETURNING id", (seed["ed_epl"], t_lan, t_hur)).fetchone()[0]
            m_fc_l = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, source) VALUES (%s, 2025, '2025-11-20', 'not_started', %s, %s, 'pitchapi') RETURNING id", (seed["ed_epl"], t_lan, t_hur)).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi','m_54fcw',%s,true),('match','pitchapi','m_54fcl',%s,true)", (m_fc_w, m_fc_l))

            c_omd = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('PN54 OpenMatchday Cup', 'GER', 'cup') RETURNING id").fetchone()[0]
            ed_omd = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id, native_label, cup_key) VALUES (%s, 2025, '2025/2026', 'open-matchday:GER_CUP_test:2025/2026') RETURNING id", (c_omd,)).fetchone()[0]
            m_omd1 = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-27', 'finished', %s, %s, 2, 4, 'open_matchday') RETURNING id", (ed_omd, t_lan, t_est)).fetchone()[0]
            m_omd2 = self.db.execute("INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, '2025-10-27', 'finished', %s, %s, 2, 4, 'open_matchday') RETURNING id", (ed_omd, t_lan, t_est)).fetchone()[0]

        with psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            with calc_conn.transaction():
                # Retained forecast ONLY on the loser m_fc_l -> MUST BLOCK retiring m_fc_l (no pre-commit calc_conn mutation!)
                calc_conn.execute(
                    """INSERT INTO agg.match_lineup_forecasts(
                         match_id, season_id, home_win, draw, away_win, home_goals, away_goals,
                         likely_home, likely_away, home_elo, away_elo, home_deviation, away_deviation, elo_per_unit
                       ) VALUES (%s, 2025, 0.5, 0.3, 0.2, 1.3, 0.8, 1, 0, 1600, 1500, 0.1, -0.1, 25.0)""",
                    (m_fc_l,),
                )
            self.db.execute("SET ROLE vega_collect")
            try:
                res = repair_duplicate_entities(self.db, calc_conn=calc_conn, dry_run=False)
                # 2A Saudi: exact 30 matches remain; keeper round=None preserved; chained redirect 9954001 -> sau_keepers[(0,1)]!
                self.assertEqual(
                    self.db.execute("SELECT count(*) FROM core.matches WHERE competition_season_id=%s", (ed_saudi,)).fetchone()[0],
                    30,
                    res,
                )
                self.assertIsNone(
                    self.db.execute("SELECT round_id FROM core.matches WHERE id=%s", (sau_keepers[(1, 2)],)).fetchone()[0]
                )
                self.assertEqual(
                    self.db.execute("SELECT match_id FROM core.match_redirects WHERE old_match_id=9954001").fetchone()[0],
                    sau_keepers[(0, 1)],
                )
                self.db.execute("SET ROLE vega_read")
                self.assertEqual(self.db.execute("SELECT api.internal_id('match', 'm_54g1')").fetchone()[0], sau_keepers[(0, 1)])
                self.db.execute("SET ROLE vega_collect")
                # Negative 2A: incomplete edition untouched
                self.assertEqual(
                    self.db.execute("SELECT count(*) FROM core.matches WHERE competition_season_id=%s", (ed_inc,)).fetchone()[0],
                    2,
                )
                # 2B Liga Pro: positive merged (1 row), negative differing HT untouched (2 rows)
                self.assertEqual(
                    self.db.execute("SELECT count(*) FROM core.matches WHERE id = ANY(%s)", ([m_arg1, m_arg2],)).fetchone()[0],
                    1,
                )
                self.assertEqual(
                    self.db.execute("SELECT count(*) FROM core.matches WHERE id = ANY(%s)", ([m_arg_n1, m_arg_n2],)).fetchone()[0],
                    2,
                )
                # 2C Opta-vs-Opta: Magyar Kupa merged + redirect, International Friendlies untouched!
                self.assertEqual(res["opta_vs_opta_matches_merged"], 1, res)
                self.assertEqual(
                    self.db.execute("SELECT count(*) FROM core.matches WHERE id = ANY(%s)", ([m_cup_f, m_cup_g],)).fetchone()[0],
                    1,
                )
                self.assertEqual(
                    self.db.execute("SELECT match_id FROM core.match_redirects WHERE old_match_id=%s", (m_cup_g,)).fetchone()[0],
                    m_cup_f,
                )
                self.assertEqual(
                    self.db.execute("SELECT count(*) FROM core.matches WHERE id = ANY(%s)", ([m_fri_f, m_fri_g],)).fetchone()[0],
                    2,
                )
                # Loser forecast veto: BOTH m_fc_w and m_fc_l survived!
                self.assertEqual(
                    self.db.execute("SELECT count(*) FROM core.matches WHERE id = ANY(%s)", ([m_fc_w, m_fc_l],)).fetchone()[0],
                    2,
                )
                # open_matchday cup_key edition strictly untouched!
                self.assertEqual(
                    self.db.execute("SELECT count(*) FROM core.matches WHERE id = ANY(%s)", ([m_omd1, m_omd2],)).fetchone()[0],
                    2,
                )
            finally:
                self.db.execute("RESET ROLE")

    def test_pn55_adversarial_hardening_invariants(self):
        """PN-55 adversarial hardening E2E (written BEFORE fixes per AGENTS.md): covers every P0, P1, and P2
        finding from Fable + Astra audits across ownership, reconcile, store, ingest, and Migration 197."""
        import subprocess
        import sys
        from types import SimpleNamespace

        # P2-1: Direct import of vega.panna.ownership in a clean subprocess MUST NOT raise circular import error!
        imp_res = subprocess.run(
            [sys.executable, "-B", "-c", "import vega.panna.ownership"],
            cwd=str(Path(__file__).resolve().parents[1]),
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(imp_res.returncode, 0, f"direct import failed: {imp_res.stderr}")

        from vega.panna.ownership import (
            _anchor_bio_compat,
            _merge_player_full,
            _scan_opta_lineups_verified,
            repair_player_ownership,
        )
        from vega.panna.reconcile import (
            reconcile_players_for_appearances,
            reconcile_players_from_bios,
            repair_duplicate_entities,
        )
        from vega.store import Store

        self._reset_data()
        seed = self._seed_pitchapi_world()

        # P1-9: Migration 197 must NOT create any index on core.opta_lineup_details(opta_player_key)!
        self.assertEqual(
            self.db.execute(
                """SELECT count(*) FROM pg_indexes
                   WHERE schemaname='core' AND tablename='opta_lineup_details' AND indexname='opta_lineup_details_player_key'"""
            ).fetchone()[0],
            0,
        )

        # P1-1a: Duplicate copies of 1 player x11 must NOT attest a match; opponents enter raw_colisted_okeys!
        with tempfile.TemporaryDirectory() as td:
            p_rep = _write_parquet(
                Path(td), "repeat.parquet",
                {"match_id": ["okm"] * 22, "team_id": ["a"] * 11 + ["b"] * 11,
                 "player_id": ["a1"] * 11 + ["b1"] * 11, "shirt_number": [9] * 22},
            )
            att, _apps, colisted = _scan_opta_lineups_verified(p_rep, {"okm": (1234, 2025)}, {"a": 22, "b": 44}, {"a1", "b1"})
            self.assertNotIn(1234, att)
            self.assertIn(("a1", "b1"), colisted)

        # P1-1b: Conflicting core DOB without TM returns None (never True!)
        rec_dob = dict(name="Named Player", pa_names=["Named Player"], tm_name=None, tm_dob=None, dob=date(1990, 1, 1), pitch_keys=["p_namedx"])
        bio_dob = dict(full_name="Named Player", player_name="Named Player", dob=date(2000, 1, 1))
        self.assertIsNone(_anchor_bio_compat(rec_dob, "k", {"k": bio_dob}))

        # P0-1, P0-2, P0-3, P1-2, P1-7, P1-8: Player ownership adversarial suite
        with self.db.transaction():
            for cc in ("EGY", "FIN", "CZE", "KOR", "POR", "FRA", "KSA", "ARG", "HUN", "GER"):
                self.db.execute("INSERT INTO core.countries(code, name_fr) VALUES (%s, %s) ON CONFLICT DO NOTHING", (cc, cc))
            t_h1 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('PN55 Club A', 'EGY') RETURNING id").fetchone()[0]
            t_h2 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('PN55 Egypt', 'EGY') RETURNING id").fetchone()[0]
            t_opp = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('PN55 Opp', 'EGY') RETURNING id").fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('team','opta','ot_55_a',%s,true),('team','opta','ot_55_egy',%s,true),('team','opta','ot_55_opp',%s,true)",
                (t_h1, t_h2, t_opp),
            )

            # (1) P0-1a + P0-3: Salah hijack with PitchAPI-owned events/shots on Egypt joint match + mixed valuations & honour titles!
            p_sal_c = self.db.execute("INSERT INTO core.players(name, birth_date, country_code) VALUES ('Salah Mohsen', '1992-06-15', 'EGY') RETURNING id").fetchone()[0]
            p_sal_d = self.db.execute("INSERT INTO core.players(name, birth_date, country_code) VALUES ('Mohamed Salah', '1992-06-15', 'EGY') RETURNING id").fetchone()[0]
            self.db.execute(
                """INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES
                   ('player','pitchapi','p_55salc',%s,true),('player','opta','op_55_moh',%s,true),('player','transfermarkt','14845555',%s,true),
                   ('player','opta','op_55_sal',%s,true)""",
                (p_sal_c, p_sal_c, p_sal_c, p_sal_d),
            )
            self.db.execute("INSERT INTO core.provider_players(provider,provider_key,name,birth_date,read_on) VALUES ('transfermarkt','14845555','Mohamed Salah','1992-06-15','2026-11-28')")
            self.db.execute("INSERT INTO core.entity_names(entity_type,entity_id,name,normalized,kind,source) VALUES ('player',%s,'Mohamed Salah','mohamed salah','source_spelling','pitchapi')", (p_sal_c,))
            # P0-3: one colliding valuation date (2020-01-01) and one distinct historical valuation date (2021-01-01), plus colliding honour_titles seq=1!
            self.db.execute(
                "INSERT INTO core.player_market_values(player_id,valued_at,value_eur,source,as_of) VALUES (%s,'2020-01-01',100,'transfermarkt','2026-01-01'),(%s,'2020-01-01',100,'transfermarkt','2026-01-01'),(%s,'2021-01-01',200,'transfermarkt','2026-01-01')",
                (p_sal_c, p_sal_d, p_sal_d),
            )
            self.db.execute(
                "INSERT INTO core.player_honour_titles(player_id,seq,category,name,team,seasons) VALUES (%s,1,'team','Premier League','Liverpool','{2020}'),(%s,1,'team','FA Cup','Liverpool','{2022}')",
                (p_sal_c, p_sal_d),
            )

            # (2) P0-1b: Hijack with UNSEPARABLE match_actions on a joint match -> MUST defer entire pair to review!
            p_def_c = self.db.execute("INSERT INTO core.players(name, birth_date, country_code) VALUES ('Mustapha Sangaré', '2002-06-26', 'EGY') RETURNING id").fetchone()[0]
            p_def_d = self.db.execute("INSERT INTO core.players(name, birth_date, country_code) VALUES ('Mamadou Sangaré', '2002-06-26', 'EGY') RETURNING id").fetchone()[0]
            self.db.execute(
                """INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES
                   ('player','pitchapi','p_55defc',%s,true),('player','opta','op_55_mus',%s,true),('player','transfermarkt','6655001',%s,true),
                   ('player','opta','op_55_mam',%s,true)""",
                (p_def_c, p_def_c, p_def_c, p_def_d),
            )
            self.db.execute("INSERT INTO core.provider_players(provider,provider_key,name,birth_date,read_on) VALUES ('transfermarkt','6655001','Mamadou Sangaré','2002-06-26','2026-11-28')")
            self.db.execute("INSERT INTO core.entity_names(entity_type,entity_id,name,normalized,kind,source) VALUES ('player',%s,'Mamadou Sangaré','mamadou sangaré','source_spelling','pitchapi')", (p_def_c,))

            # (3) P0-2a & P0-2b: Pass 2 present-with-different-shirt protection (Aapo #22) + absent-player event/shot REPOINT (not delete!)
            p_aapo = self.db.execute("INSERT INTO core.players(name, birth_date, country_code) VALUES ('Aapo Mäenpää', '1998-01-14', 'FIN') RETURNING id").fetchone()[0]
            p_niilo = self.db.execute("INSERT INTO core.players(name, birth_date, country_code) VALUES ('Niilo Mäenpää', '1998-01-14', 'FIN') RETURNING id").fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('player','pitchapi','p_55aapo',%s,true),('player','opta','op_55_aapo',%s,true),('player','opta','op_55_niilo',%s,true)",
                (p_aapo, p_aapo, p_niilo),
            )
            self.db.execute("INSERT INTO core.entity_names(entity_type,entity_id,name,normalized,kind,source) VALUES ('player',%s,'Aapo Mäenpää','aapo mäenpää','source_spelling','pitchapi')", (p_aapo,))

            # (4) P1-2: 3-way tie on Daniel Souček (2 equally supported P candidates for 1 PO) -> MUST VETO (all 3 active!)
            p_tie_p1 = self.db.execute("INSERT INTO core.players(name, birth_date, country_code) VALUES ('Daniel Souček', '1998-07-18', 'CZE') RETURNING id").fetchone()[0]
            p_tie_p2 = self.db.execute("INSERT INTO core.players(name, birth_date, country_code) VALUES ('Daniel Souček', '1998-07-18', 'CZE') RETURNING id").fetchone()[0]
            p_tie_po = self.db.execute("INSERT INTO core.players(name, birth_date, country_code) VALUES ('D. Souček', '1998-07-18', 'CZE') RETURNING id").fetchone()[0]
            self.db.execute(
                """INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES
                   ('player','pitchapi','p_55tie1',%s,true),('player','pitchapi','p_55tie2',%s,true),
                   ('player','pitchapi','p_55tiepo',%s,true),('player','opta','op_55_sou',%s,true)""",
                (p_tie_p1, p_tie_p2, p_tie_po, p_tie_po),
            )

            # (5) P1-8 & P2-2: Pass 5 profile-only fix (Kim Min-Jae) must NOT delete agg.* rows, AND shorter PitchAPI nickname preserved!
            p_kim55 = self.db.execute("INSERT INTO core.players(name, birth_date, country_code) VALUES ('Kim Kyeong-Min', '1996-11-15', 'KOR') RETURNING id").fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('player','pitchapi','p_55kim',%s,true),('player','transfermarkt','50348255',%s,true),('player','opta','op_55_kim',%s,true)",
                (p_kim55, p_kim55, p_kim55),
            )
            self.db.execute("INSERT INTO core.provider_players(provider,provider_key,name,birth_date,read_on) VALUES ('transfermarkt','50348255','Min-jae Kim','1996-11-15','2026-11-28')")
            self.db.execute("INSERT INTO core.entity_names(entity_type,entity_id,name,normalized,kind,source) VALUES ('player',%s,'Kim Min-Jae','kim min-jae','source_spelling','pitchapi')", (p_kim55,))

            p_nick55 = self.db.execute("INSERT INTO core.players(name, birth_date, country_code) VALUES ('Koke', '1992-01-08', 'POR') RETURNING id").fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('player','pitchapi','p_55koke',%s,true),('player','transfermarkt','7422955',%s,true),('player','opta','op_55_koke',%s,true)",
                (p_nick55, p_nick55, p_nick55),
            )
            self.db.execute("INSERT INTO core.provider_players(provider,provider_key,name,birth_date,read_on) VALUES ('transfermarkt','7422955','Jorge Resurrección','1992-01-08','2026-11-28')")
            self.db.execute(
                "INSERT INTO core.entity_names(entity_type,entity_id,name,normalized,kind,source) VALUES ('player',%s,'Koke','koke','source_spelling','pitchapi'),('player',%s,'Jorge Resurrección Merodio','jorge resurrección merodio','source_spelling','pitchapi')",
                (p_nick55, p_nick55),
            )

            pq_lu = {"match_id": [], "team_id": [], "player_id": [], "player_name": [], "shirt_number": [], "is_starter": [], "minutes_played": [], "formation_place": []}

            def _emit55(omid, hotid, aotid, h_rows):
                for opid, pn, sh, st, mins in h_rows:
                    pq_lu["match_id"].append(omid); pq_lu["team_id"].append(hotid); pq_lu["player_id"].append(opid)
                    pq_lu["player_name"].append(pn); pq_lu["shirt_number"].append(sh); pq_lu["is_starter"].append(st)
                    pq_lu["minutes_played"].append(mins); pq_lu["formation_place"].append(5)
                for fi in range(max(0, 11 - len(h_rows))):
                    pq_lu["match_id"].append(omid); pq_lu["team_id"].append(hotid); pq_lu["player_id"].append(f"op_55_fh_{fi}")
                    pq_lu["player_name"].append(f"FH{fi}"); pq_lu["shirt_number"].append(40 + fi); pq_lu["is_starter"].append(True)
                    pq_lu["minutes_played"].append(90); pq_lu["formation_place"].append(fi + 1)
                for fi in range(11):
                    pq_lu["match_id"].append(omid); pq_lu["team_id"].append(aotid); pq_lu["player_id"].append(f"op_55_fa_{fi}")
                    pq_lu["player_name"].append(f"FA{fi}"); pq_lu["shirt_number"].append(50 + fi); pq_lu["is_starter"].append(True)
                    pq_lu["minutes_played"].append(90); pq_lu["formation_place"].append(fi + 1)

            # 3 attested matches for Salah, Deferred Sangaré, and 3-way Souček tie
            for k in range(3):
                m = self.db.execute(
                    "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,%s,'finished',%s,%s,2,0,'pitchapi') RETURNING id",
                    (seed["ed_epl"], date(2025, 10, 1 + k), t_h1, t_opp),
                ).fetchone()[0]
                self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','opta',%s,%s,true),('match','pitchapi',%s,%s,true)", (f"om_55_m{k}", m, f"m_55p{k}", m))
                self.db.execute("INSERT INTO core.lineups(season_id,match_id,team_id,side,confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m, t_h1, m, t_opp))
                for pid_x, sh_x, add_o in [
                    (p_sal_c, 10, True), (p_sal_d, 10, True),
                    (p_def_c, 18, True), (p_def_d, 18, True),
                    (p_tie_p1, 14, False), (p_tie_p2, 14, False), (p_tie_po, 14, True),
                ]:
                    self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,true,%s)", (m, t_h1, pid_x, sh_x))
                    if add_o:
                        self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_h1, pid_x))
                _emit55(f"om_55_m{k}", "ot_55_a", "ot_55_opp", [
                    ("op_55_sal", "Mohamed Salah", 10, True, 90),
                    ("op_55_mam", "Mamadou Sangaré", 18, True, 90),
                    ("op_55_sou", "D. Souček", 14, True, 90),
                ])

            # Joint Egypt match for Salah: PitchAPI-owned events & shots on p_sal_c MUST stay on p_sal_c, while #9 lineup moves to Mohsen!
            m_egy55 = self.db.execute(
                "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-10-15','finished',%s,%s,2,1,'pitchapi') RETURNING id",
                (seed["ed_epl"], t_h2, t_opp),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','opta','om_55_egy',%s,true),('match','pitchapi','m_55egy',%s,true)", (m_egy55, m_egy55))
            self.db.execute("INSERT INTO ops.family_provenance(match_id,family,provider) VALUES (%s,'events','pitchapi'),(%s,'shots','pitchapi'),(%s,'lineups','opta')", (m_egy55, m_egy55, m_egy55))
            self.db.execute("INSERT INTO core.lineups(season_id,match_id,team_id,side,confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m_egy55, t_h2, m_egy55, t_opp))
            self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,false,9),(2025,%s,%s,%s,true,10)", (m_egy55, t_h2, p_sal_c, m_egy55, t_h2, p_sal_d))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,15),(2025,%s,%s,%s,90)", (m_egy55, t_h2, p_sal_c, m_egy55, t_h2, p_sal_d))
            self.db.execute("INSERT INTO core.match_events(season_id,match_id,seq,player_id) VALUES (2025,%s,1,%s)", (m_egy55, p_sal_c))
            self.db.execute("INSERT INTO core.shots(season_id,match_id,shot_no,player_id) VALUES (2025,%s,1,%s)", (m_egy55, p_sal_c))
            _emit55("om_55_egy", "ot_55_egy", "ot_55_opp", [("op_55_moh", "Salah Mohsen", 9, False, 15), ("op_55_sal", "Mohamed Salah", 10, True, 90)])

            # Joint Mali match for Deferred Sangaré WITH unseparable match_actions on p_def_c -> MUST defer entire hijack!
            m_mli55 = self.db.execute(
                "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-10-16','finished',%s,%s,1,0,'opta') RETURNING id",
                (seed["ed_epl"], t_h2, t_opp),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','opta','om_55_mli',%s,true)", (m_mli55,))
            self.db.execute("INSERT INTO core.lineups(season_id,match_id,team_id,side,confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m_mli55, t_h2, m_mli55, t_opp))
            self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,false,18),(2025,%s,%s,%s,true,20)", (m_mli55, t_h2, p_def_c, m_mli55, t_h2, p_def_d))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,20),(2025,%s,%s,%s,90)", (m_mli55, t_h2, p_def_c, m_mli55, t_h2, p_def_d))
            self.db.execute("INSERT INTO core.match_actions(season_id,match_id,ordinal,event_id,player_id) VALUES (2025,%s,1,55123,%s)", (m_mli55, p_def_c))
            _emit55("om_55_mli", "ot_55_egy", "ot_55_opp", [("op_55_mus", "Mustapha Sangaré", 18, False, 20), ("op_55_mam", "Mamadou Sangaré", 20, True, 90)])

            # Pass 2a (Aapo PRESENT as #22 in parquet -> NEVER purge!) & Pass 2b (Aapo ABSENT -> REPOINT events/shots/actions to Niilo, NEVER delete!)
            m_p2_pres = self.db.execute(
                "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-10-18','finished',%s,%s,1,1,'opta') RETURNING id",
                (seed["ed_epl"], t_h1, t_opp),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','opta','om_55_p2pres',%s,true)", (m_p2_pres,))
            self.db.execute("INSERT INTO core.lineups(season_id,match_id,team_id,side,confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m_p2_pres, t_h1, m_p2_pres, t_opp))
            self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,true,8),(2025,%s,%s,%s,true,8)", (m_p2_pres, t_h1, p_aapo, m_p2_pres, t_h1, p_niilo))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,90),(2025,%s,%s,%s,90)", (m_p2_pres, t_h1, p_aapo, m_p2_pres, t_h1, p_niilo))
            self.db.execute("INSERT INTO core.match_events(season_id,match_id,seq,player_id) VALUES (2025,%s,1,%s)", (m_p2_pres, p_aapo))
            self.db.execute("INSERT INTO core.shots(season_id,match_id,shot_no,player_id) VALUES (2025,%s,1,%s)", (m_p2_pres, p_aapo))
            self.db.execute("INSERT INTO core.match_actions(season_id,match_id,ordinal,event_id,player_id) VALUES (2025,%s,1,55200,%s)", (m_p2_pres, p_aapo))
            _emit55("om_55_p2pres", "ot_55_a", "ot_55_opp", [("op_55_niilo", "Niilo Mäenpää", 8, True, 90), ("op_55_aapo", "Aapo Mäenpää", 22, True, 90)])

            m_p2_abs = self.db.execute(
                "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-10-19','finished',%s,%s,2,1,'opta') RETURNING id",
                (seed["ed_epl"], t_h1, t_opp),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','opta','om_55_p2abs',%s,true)", (m_p2_abs,))
            self.db.execute("INSERT INTO core.lineups(season_id,match_id,team_id,side,confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m_p2_abs, t_h1, m_p2_abs, t_opp))
            self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,true,8),(2025,%s,%s,%s,true,8)", (m_p2_abs, t_h1, p_aapo, m_p2_abs, t_h1, p_niilo))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,90),(2025,%s,%s,%s,90)", (m_p2_abs, t_h1, p_aapo, m_p2_abs, t_h1, p_niilo))
            self.db.execute("INSERT INTO core.match_events(season_id,match_id,seq,player_id,related_player_id) VALUES (2025,%s,1,%s,%s)", (m_p2_abs, p_aapo, p_aapo))
            self.db.execute("INSERT INTO core.shots(season_id,match_id,shot_no,player_id,keeper_id) VALUES (2025,%s,1,%s,%s)", (m_p2_abs, p_aapo, p_aapo))
            self.db.execute("INSERT INTO core.match_actions(season_id,match_id,ordinal,event_id,player_id) VALUES (2025,%s,1,55201,%s)", (m_p2_abs, p_aapo))
            _emit55("om_55_p2abs", "ot_55_a", "ot_55_opp", [("op_55_niilo", "Niilo Mäenpää", 8, True, 90)])

        with psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            with calc_conn.transaction():
                run_id = calc_conn.execute(
                    """INSERT INTO agg.power_runs(kind,season_id,method_version,elo_initial,elo_k,elo_home_advantage,
                         regularisation_minutes,eligibility_minutes,total_weight,rate_weight,min_reference_matches,status)
                       VALUES ('players',2025,'pn55-test',1500,20,60,450,900,0.5,0.5,10,'published') RETURNING id"""
                ).fetchone()[0]
                # Seed agg row for p_kim55 (profile-only fix -> MUST NOT be purged!)
                calc_conn.execute(
                    "INSERT INTO agg.player_match_grades(season_id,match_id,player_id,award_season,team_id,role,minutes,z,first_z,run_id) VALUES (2025,%s,%s,2025,%s,'centre_back',90,1.5,1.5,%s)",
                    (seed["m_ars_che"], p_kim55, seed["t_ars"], run_id),
                )
                # Seed agg.player_similar referencing p_sal_d via similar_player_id (MUST be purged in Pass 6!)
                crun_id = calc_conn.execute(
                    "INSERT INTO agg.calc_runs(kind, model_version, status) VALUES ('similarity', 'pn55', 'published') RETURNING id"
                ).fetchone()[0]
                coh_id = calc_conn.execute(
                    "INSERT INTO agg.cohorts(entity_type, label, season_id, universe, key, calc_run_id) VALUES ('player', 'pn55-test', 2025, 'europe', 'pn55_test', %s) RETURNING id",
                    (crun_id,),
                ).fetchone()[0]
                calc_conn.execute(
                    "INSERT INTO agg.player_similar(season_id,cohort_id,player_id,similar_player_id,rank,similarity,calc_run_id) VALUES (2025,%s,%s,%s,1,0.95,%s)",
                    (coh_id, p_kim55, p_sal_d, crun_id),
                )

            with tempfile.TemporaryDirectory() as td:
                p_pl = _write_parquet(
                    Path(td), "opta_players.parquet",
                    {
                        "player_id": ["op_55_moh", "op_55_sal", "op_55_mus", "op_55_mam", "op_55_aapo", "op_55_niilo", "op_55_sou", "op_55_kim", "op_55_koke"],
                        "player_name": ["Salah Mohsen", "Mohamed Salah", "M. Sangaré", "M. Sangaré", "A. Mäenpää", "N. Mäenpää", "D. Souček", "Kim Min-Jae", "Koke"],
                        "first_name": ["Salah", "Mohamed", "Mustapha", "Mamadou", "Aapo", "Niilo", "Daniel", "Min-Jae", "Jorge"],
                        "last_name": ["Mohsen", "Salah", "Sangaré", "Sangaré", "Mäenpää", "Mäenpää", "Souček", "Kim", "Resurrección"],
                        "dob": ["1998-09-01", "1992-06-15", "2001-01-01", "2002-06-26", "1998-01-14", "1998-01-14", "1998-07-18", "1996-11-15", "1992-01-08"],
                        "nationality": ["Egypt", "Egypt", "Mali", "Mali", "Finland", "Finland", "Czech Republic", "South Korea", "Spain"],
                    },
                )
                p_l = _write_parquet(Path(td), "opta_lineups.parquet", pq_lu)
                self.db.execute("SET ROLE vega_collect")
                try:
                    res = repair_player_ownership(
                        self.db, opta_players_path=p_pl, opta_lineups_path=p_l, calc_conn=calc_conn, dry_run=False,
                    )
                    # P0-1a: Salah repaired cleanly; PitchAPI-owned event & shot on Egypt STAY on p_sal_c!
                    self.assertEqual(res["hijacks_repaired"], 1, res)
                    self.assertEqual(self.db.execute("SELECT player_id FROM core.match_events WHERE season_id=2025 AND match_id=%s", (m_egy55,)).fetchall(), [(p_sal_c,)])
                    self.assertEqual(self.db.execute("SELECT player_id FROM core.shots WHERE season_id=2025 AND match_id=%s", (m_egy55,)).fetchall(), [(p_sal_c,)])
                    # P0-3: Distinct historical valuation (200) AND distinct honour title BOTH survive on p_sal_c!
                    self.assertEqual(
                        [r[0] for r in self.db.execute("SELECT value_eur FROM core.player_market_values WHERE player_id=%s ORDER BY valued_at", (p_sal_c,)).fetchall()],
                        [100, 200],
                    )
                    self.assertEqual(
                        self.db.execute("SELECT count(*) FROM core.player_honour_titles WHERE player_id=%s", (p_sal_c,)).fetchone()[0],
                        2,
                    )
                    # P0-1b: Sangaré hijack deferred due to unseparable match_actions on joint match -> zero corruption!
                    self.assertIsNone(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_def_d,)).fetchone()[0])
                    self.assertEqual(self.db.execute("SELECT player_id FROM core.match_actions WHERE season_id=2025 AND match_id=%s", (m_mli55,)).fetchall(), [(p_def_c,)])

                    # P0-2a: Aapo present as #22 in m_p2_pres -> NEVER purged, all 3 actors remain on p_aapo!
                    self.assertEqual(self.db.execute("SELECT player_id FROM core.match_events WHERE season_id=2025 AND match_id=%s", (m_p2_pres,)).fetchall(), [(p_aapo,)])
                    self.assertEqual(self.db.execute("SELECT player_id FROM core.shots WHERE season_id=2025 AND match_id=%s", (m_p2_pres,)).fetchall(), [(p_aapo,)])
                    self.assertEqual(self.db.execute("SELECT player_id FROM core.match_actions WHERE season_id=2025 AND match_id=%s", (m_p2_pres,)).fetchall(), [(p_aapo,)])

                    # P0-2b: Aapo absent in m_p2_abs -> Opta-owned event/shot/action REPOINTED to witness p_niilo (NEVER deleted!)
                    self.assertEqual(self.db.execute("SELECT player_id, related_player_id FROM core.match_events WHERE season_id=2025 AND match_id=%s", (m_p2_abs,)).fetchall(), [(p_niilo, p_niilo)])
                    self.assertEqual(self.db.execute("SELECT player_id, keeper_id FROM core.shots WHERE season_id=2025 AND match_id=%s", (m_p2_abs,)).fetchall(), [(p_niilo, p_niilo)])
                    self.assertEqual(self.db.execute("SELECT player_id FROM core.match_actions WHERE season_id=2025 AND match_id=%s", (m_p2_abs,)).fetchall(), [(p_niilo,)])

                    # P1-2: 3-way Souček tie vetoed -> all 3 remain active!
                    self.assertEqual(
                        self.db.execute("SELECT count(*) FROM core.players WHERE id = ANY(%s) AND merged_into IS NULL", ([p_tie_p1, p_tie_p2, p_tie_po],)).fetchone()[0],
                        3,
                    )

                    # P1-8 & P2-2: Kim Min-Jae renamed WITHOUT deleting his agg.player_match_grades; Koke shorter nickname preserved; similar_player_id purged!
                    self.assertEqual(self.db.execute("SELECT name FROM core.players WHERE id=%s", (p_kim55,)).fetchone()[0], "Kim Min-Jae")
                    self.assertEqual(calc_conn.execute("SELECT count(*) FROM agg.player_match_grades WHERE player_id=%s", (p_kim55,)).fetchone()[0], 1)
                    self.assertEqual(calc_conn.execute("SELECT count(*) FROM agg.player_similar WHERE similar_player_id=%s", (p_sal_d,)).fetchone()[0], 0)
                    self.assertEqual(self.db.execute("SELECT name FROM core.players WHERE id=%s", (p_nick55,)).fetchone()[0], "Koke")

                    # P1-2 daily ingestion prevention: Mustapha Sangaré ('M. Sangaré') NEVER links to Mamadou Sangaré via shirt-only OR bio-only!
                    with self.db.transaction():
                        p_mam = self.db.execute("INSERT INTO core.players(name, birth_date) VALUES ('Mamadou Sangaré', '2001-02-01') RETURNING id").fetchone()[0]
                        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('player','pitchapi','p_55mam',%s,true)", (p_mam,))
                        self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,true,84),(2025,%s,%s,%s,true,84)", (seed["m_ars_che"], seed["t_ars"], p_mam, m_egy55, t_h2, p_mam))
                        apps_d = [
                            dict(player_id="op_55_mus_d1", player_name="M. Sangaré", vega_match_id=seed["m_ars_che"], vega_team_id=seed["t_ars"], shirt_number=84),
                            dict(player_id="op_55_mus_d1", player_name="M. Sangaré", vega_match_id=m_egy55, vega_team_id=t_h2, shirt_number=84),
                        ]
                        bio_mus = dict(player_id="op_55_mus_d1", player_name="M. Sangaré", full_name="Mustapha Sangaré", dob=date(2001, 2, 1), country_code=None, height_cm=None)
                        mapped_app = reconcile_players_for_appearances(self.db, apps_d, {"op_55_mus_d1": bio_mus}, set())
                        self.assertNotEqual(mapped_app.get("op_55_mus_d1"), p_mam)
                        bio_mus2 = dict(bio_mus, player_id="op_55_mus_d2")
                        mapped_bio, _ = reconcile_players_from_bios(self.db, [bio_mus2], set())
                        self.assertNotEqual(mapped_bio.get("op_55_mus_d2"), p_mam)

                    # P1-7: Native handle promotion + always-PitchAPI loser closure!
                    with self.db.transaction():
                        p_fn = self.db.execute("INSERT INTO core.players(name) VALUES ('Former Native 55') RETURNING id").fetchone()[0]
                        p_ap = self.db.execute("INSERT INTO core.players(name) VALUES ('Always PitchAPI 55') RETURNING id").fetchone()[0]
                        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('player','pitchapi','p_55ap',%s,true)", (p_ap,))
                        with self.db.cursor() as cur:
                            _merge_player_full(cur, p_ap, p_fn, [])
                    self.db.execute("SET ROLE vega_read")
                    self.assertEqual(self.db.execute("SELECT api.internal_id('player', %s)", (f"p_v{p_fn:07d}",)).fetchone()[0], p_fn)
                    self.assertIsNone(self.db.execute("SELECT api.internal_id('player', %s)", (f"p_v{p_ap:07d}",)).fetchone()[0])
                    self.assertEqual(self.db.execute("SELECT api.internal_id('player', 'p_55ap')").fetchone()[0], p_fn)
                    self.db.execute("SET ROLE vega_collect")
                finally:
                    self.db.execute("RESET ROLE")

        # P0-4, P0-5, P1-3, P1-4, P1-5, P1-6: Entity repair & Store adversarial invariants!
        with self.db.transaction():
            # P0-5: Protected cup_key competition + same-named PitchAPI peer -> Stage 1 MUST NOT merge/delete cup_key edition!
            c_prot_o = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('PN55 Protected Cup', 'GER', 'cup') RETURNING id").fetchone()[0]
            c_prot_p = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('PN55 Protected Cup', 'GER', 'cup') RETURNING id").fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('competition','opta','pn55_prot_o',%s,true),('competition','pitchapi','l_55prot',%s,true)", (c_prot_o, c_prot_p))
            ed_prot = self.db.execute("INSERT INTO core.competition_seasons(competition_id,season_id,native_label,cup_key) VALUES (%s,2025,'2025/2026','open-matchday:PN55:2025') RETURNING id", (c_prot_o,)).fetchone()[0]

            # P1-3: 2A Saudi with POSTPONED dual-linked keeper vs NOT_STARTED earlier ghost -> keeper keeps postponed status/date/round/key!
            c_s55 = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('PN55 Saudi', 'KSA', 'league') RETURNING id").fetchone()[0]
            ed_s55 = self.db.execute("INSERT INTO core.competition_seasons(competition_id,season_id,native_label) VALUES (%s,2025,'2025/2026') RETURNING id", (c_s55,)).fetchone()[0]
            r_s55_1 = self.db.execute("INSERT INTO core.rounds(competition_season_id,name,stage) VALUES (%s,'R1','regular') RETURNING id", (ed_s55,)).fetchone()[0]
            r_s55_2 = self.db.execute("INSERT INTO core.rounds(competition_season_id,name,stage) VALUES (%s,'R2','regular') RETURNING id", (ed_s55,)).fetchone()[0]
            st55 = [self.db.execute("INSERT INTO core.teams(name, country_code) VALUES (%s,'KSA') RETURNING id", (f"S55 {i}",)).fetchone()[0] for i in range(6)]
            k_postp = None
            for i in range(6):
                for j in range(6):
                    if i == j:
                        continue
                    is_k = (i == 0 and j == 1)
                    mid = self.db.execute(
                        "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,round_id,source) VALUES (%s,2025,%s,%s,%s,%s,%s,'pitchapi') RETURNING id",
                        (ed_s55, date(2025, 12, 2) if is_k else date(2025, 11, 28), "postponed" if is_k else "not_started", st55[i], st55[j], None if is_k else r_s55_1),
                    ).fetchone()[0]
                    self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','pitchapi',%s,%s,true),('match','opta',%s,%s,true)", (f"m_55s{i}{j}", mid, f"om_55s{i}{j}", mid))
                    if is_k:
                        k_postp = mid
            g_ns = self.db.execute(
                "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,round_id,source) VALUES (%s,2025,'2025-11-13','not_started',%s,%s,%s,'pitchapi') RETURNING id",
                (ed_s55, st55[0], st55[1], r_s55_2),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','pitchapi','m_55gns',%s,true)", (g_ns,))

            # P1-4: 2B Liga Pro where second fixture has match_events -> NOT empty, MUST survive!
            c_l55 = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('PN55 Liga', 'ARG', 'league') RETURNING id").fetchone()[0]
            ed_l55 = self.db.execute("INSERT INTO core.competition_seasons(competition_id,season_id,native_label) VALUES (%s,2025,'2025/2026') RETURNING id", (c_l55,)).fetchone()[0]
            rl1 = self.db.execute("INSERT INTO core.rounds(competition_season_id,name,stage) VALUES (%s,'R1','regular') RETURNING id", (ed_l55,)).fetchone()[0]
            rl2 = self.db.execute("INSERT INTO core.rounds(competition_season_id,name,stage) VALUES (%s,'R2','regular') RETURNING id", (ed_l55,)).fetchone()[0]
            m_b1 = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,kickoff_at,status,home_team_id,away_team_id,home_score,away_score,round_id,source) VALUES (%s,2025,'2025-09-22','2025-09-22T20:00:00Z','finished',%s,%s,1,0,%s,'pitchapi') RETURNING id", (ed_l55, st55[0], st55[1], rl1)).fetchone()[0]
            m_b2 = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,kickoff_at,status,home_team_id,away_team_id,home_score,away_score,round_id,source) VALUES (%s,2025,'2025-09-22','2025-09-22T20:00:00Z','finished',%s,%s,1,0,%s,'pitchapi') RETURNING id", (ed_l55, st55[0], st55[1], rl2)).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','pitchapi','m_55b1',%s,true),('match','pitchapi','m_55b2',%s,true)", (m_b1, m_b2))
            self.db.execute("INSERT INTO core.lineups(season_id,match_id,team_id,side,confirmed) VALUES (2025,%s,%s,'home',true)", (m_b1, st55[0]))
            self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,true,9)", (m_b1, st55[0], p_kim55))
            self.db.execute("INSERT INTO core.match_events(season_id,match_id,seq,minute) VALUES (2025,%s,1,24)", (m_b2,))

            # P1-5: 2C 4-day-old Opta cup ghost STILL published in opta_fixtures.parquet -> MUST survive!
            c_c55 = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('PN55 Cup', 'HUN', 'cup') RETURNING id").fetchone()[0]
            ed_c55 = self.db.execute("INSERT INTO core.competition_seasons(competition_id,season_id,native_label) VALUES (%s,2025,'2025/2026') RETURNING id", (c_c55,)).fetchone()[0]
            rc55 = self.db.execute("INSERT INTO core.rounds(competition_season_id,name,stage) VALUES (%s,'QF','knockout') RETURNING id", (ed_c55,)).fetchone()[0]
            d4 = date.today() - timedelta(days=4)
            d3 = date.today() - timedelta(days=3)
            m_c55_f = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,round_id,source) VALUES (%s,2025,%s,'finished',%s,%s,2,0,%s,'opta') RETURNING id", (ed_c55, d3, st55[0], st55[1], rc55)).fetchone()[0]
            m_c55_g = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,round_id,source) VALUES (%s,2025,%s,'not_started',%s,%s,%s,'opta') RETURNING id", (ed_c55, d4, st55[0], st55[1], rc55)).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','opta','om_55cf',%s,true),('match','opta','om_55cg',%s,true)", (m_c55_f, m_c55_g))

            # P0-4: Pair for concurrent forecast FOR UPDATE lock proof!
            m_fc_w55 = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-11-20','finished',%s,%s,2,0,'pitchapi') RETURNING id", (seed["ed_epl"], st55[2], st55[3])).fetchone()[0]
            m_fc_l55 = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,source) VALUES (%s,2025,'2025-11-20','not_started',%s,%s,'pitchapi') RETURNING id", (seed["ed_epl"], st55[2], st55[3])).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','pitchapi','m_55fcw',%s,true),('match','pitchapi','m_55fcl',%s,true)", (m_fc_w55, m_fc_l55))

        with psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            concurrent_blocked = []

            class _ForecastRaceHook:
                def __init__(self, base):
                    self.base = base
                def __getattr__(self, k):
                    return getattr(self.base, k)
                def execute(self, query, params=None):
                    cur = self.base.execute(query, params)
                    if isinstance(query, str) and "agg.match_lineup_forecasts" in query and params and m_fc_l55 in params[0] and not concurrent_blocked:
                        # Under FOR UPDATE on core.matches(m_fc_l55), a concurrent FK insert into match_lineup_forecasts MUST BLOCK!
                        with psycopg.connect(DSN, autocommit=True) as writer:
                            writer.execute("SET ROLE vega_calc")
                            writer.execute("SET lock_timeout = '300ms'")
                            try:
                                writer.execute(
                                    """INSERT INTO agg.match_lineup_forecasts(
                                         match_id,season_id,home_win,draw,away_win,home_goals,away_goals,
                                         likely_home,likely_away,home_elo,away_elo,home_deviation,away_deviation,elo_per_unit
                                       ) VALUES (%s,2025,0.5,0.3,0.2,1.3,0.8,1,0,1600,1500,0.1,-0.1,25)""",
                                    (m_fc_l55,),
                                )
                                concurrent_blocked.append("COMMITTED_DURING_LOCK_BUG")
                            except psycopg.errors.LockNotAvailable:
                                concurrent_blocked.append("BLOCKED_BY_FOR_UPDATE")
                    return cur

            with tempfile.TemporaryDirectory() as td:
                p_fx = _write_parquet(Path(td), "opta_fixtures.parquet", {"match_id": ["om_55cf", "om_55cg"]})
                self.db.execute("SET ROLE vega_collect")
                try:
                    repair_duplicate_entities(
                        self.db, calc_conn=_ForecastRaceHook(calc_conn), dry_run=False, opta_fixtures_path=p_fx,
                    )
                    self.assertEqual(concurrent_blocked, ["BLOCKED_BY_FOR_UPDATE"])
                    # P0-5: Protected cup_key edition still exists!
                    self.assertEqual(self.db.execute("SELECT count(*) FROM core.competition_seasons WHERE id=%s AND cup_key IS NOT NULL", (ed_prot,)).fetchone()[0], 1)
                    # P1-3: Saudi postponed keeper kept status='postponed', date='2025-12-02', round=NULL, key='m_55s01'!
                    self.assertEqual(
                        self.db.execute(
                            """SELECT status::text, match_date::text, round_id,
                                      (SELECT provider_key FROM core.provider_ids WHERE entity_type='match' AND provider='pitchapi' AND entity_id=m.id AND is_current)
                               FROM core.matches m WHERE id=%s""",
                            (k_postp,),
                        ).fetchone(),
                        ("postponed", "2025-12-02", None, "m_55s01"),
                    )
                    # P1-4: Liga Pro second fixture with match_events survived!
                    self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id=%s", (m_b2,)).fetchone()[0], 1)
                    # P1-5: 4-day-old still-published Opta cup ghost survived!
                    self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id=%s", (m_c55_g,)).fetchone()[0], 1)

                    # P1-6: Store.save_family inferred-key concurrent demotion + Store.save_matches earlier in_play retired key guard!
                    def _mk_batch(rows):
                        return SimpleNamespace(rows=rows, coverage="ok", unknown_paths=(), references=())

                    m_race = seed["m_ars_che"]
                    cur_key = self.db.execute("SELECT provider_key FROM core.provider_ids WHERE entity_type='match' AND provider='pitchapi' AND entity_id=%s AND is_current", (m_race,)).fetchone()[0]
                    demoted = []

                    class _DemoteConn:
                        def __getattr__(self, k):
                            return getattr(self_db, k)
                        def execute(self, q, p=None):
                            if not demoted and isinstance(q, str) and "pg_advisory_xact_lock" in q and p == (f"pitchapi:match:{cur_key}",):
                                with psycopg.connect(DSN, autocommit=True) as other:
                                    other.execute("SET ROLE vega_collect")
                                    with other.transaction():
                                        other.execute("SELECT id FROM core.matches WHERE id=%s FOR UPDATE", (m_race,))
                                        other.execute("UPDATE core.provider_ids SET is_current=false WHERE entity_type='match' AND provider='pitchapi' AND entity_id=%s", (m_race,))
                                demoted.append(True)
                            return self_db.execute(q, p)

                    self_db = self.db
                    Store(_DemoteConn()).save_family(m_race, "momentum", _mk_batch({"core.match_momentum": [{"minute": 11, "value": 87}]}))
                    self.assertTrue(demoted)
                    self.assertIsNone(self.db.execute("SELECT 1 FROM core.match_momentum WHERE match_id=%s AND minute=11 AND value=87", (m_race,)).fetchone())

                    # Re-attach newer current key on postponed 2025-12-02 match, send earlier 2025-09-06 in_play retired key -> MUST NOT promote!
                    with self.db.transaction():
                        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','pitchapi','m_55latest',%s,true)", (m_race,))
                        self.db.execute("UPDATE core.matches SET status='postponed', match_date='2025-12-02' WHERE id=%s", (m_race,))
                    ars_key = self.db.execute("SELECT provider_key FROM core.provider_ids WHERE entity_type='team' AND provider='pitchapi' AND entity_id=%s AND is_current", (seed["t_ars"],)).fetchone()[0]
                    che_key = self.db.execute("SELECT provider_key FROM core.provider_ids WHERE entity_type='team' AND provider='pitchapi' AND entity_id=%s AND is_current", (seed["t_che"],)).fetchone()[0]
                    Store(self.db).save_matches(
                        _mk_batch({"core.matches": [{"id": cur_key, "match_date": date(2025, 9, 6), "status": "in_play", "home_team_id": ars_key, "away_team_id": che_key}]}),
                        seed["ed_epl"],
                    )
                    self.assertEqual(
                        self.db.execute("SELECT status::text, match_date::text, (SELECT provider_key FROM core.provider_ids WHERE entity_type='match' AND provider='pitchapi' AND entity_id=m.id AND is_current) FROM core.matches m WHERE id=%s", (m_race,)).fetchone(),
                        ("postponed", "2025-12-02", "m_55latest"),
                    )
                finally:
                    self.db.execute("RESET ROLE")

    def test_pn56_round2_adversarial_hardening(self):
        """PN-56 Round 2 + Round 3 adversarial hardening E2E (written BEFORE fixes per AGENTS.md): covers Round 2 & Round 3
        P0/P1 findings from Fable + Astra across ownership, reconcile, store, ingest, CLI, and Migration 197."""
        from types import SimpleNamespace
        from unittest.mock import patch

        from vega.panna import __main__ as panna_main
        from vega.panna import ingest, ownership, reconcile
        from vega.store import Store

        self._reset_data()
        seed = self._seed_pitchapi_world()

        # =====================================================================
        # BLOCK 1: Player Ownership (P0-1, P0-2, P0-3, Fable P1 #1/#2/#3, P2,
        #          Pass 4, Adoption, FBref/Understat, Crash+Retry Recovery)
        # =====================================================================
        with self.db.transaction():
            for cc in ("EGY", "FIN", "CZE", "MLI", "ANG", "KSA", "ARG", "HUN", "GER", "POR"):
                self.db.execute("INSERT INTO core.countries(code, name_fr) VALUES (%s, %s) ON CONFLICT DO NOTHING", (cc, cc))
            c_extra = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('PN56 Extra League', 'ENG', 'league') RETURNING id").fetchone()[0]
            ed_adopt_extra = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id, native_label) VALUES (%s, 2025, '2025/2026') RETURNING id", (c_extra,)).fetchone()[0]
            t_h1 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('PN56 Club A', 'EGY') RETURNING id").fetchone()[0]
            t_h2 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('PN56 Nat Team', 'EGY') RETURNING id").fetchone()[0]
            t_opp = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('PN56 Opp', 'EGY') RETURNING id").fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('team','opta','ot_56_a',%s,true),('team','opta','ot_56_nat',%s,true),('team','opta','ot_56_opp',%s,true)",
                (t_h1, t_h2, t_opp),
            )

            # (1a) P0-1a: Pass 1 historical Opta key joint-match classification (Mamadou vs Mustapha Sangaré)
            p_m56_c = self.db.execute("INSERT INTO core.players(name, birth_date, country_code) VALUES ('Mustapha Sangaré', '2002-06-26', 'MLI') RETURNING id").fetchone()[0]
            p_m56_d = self.db.execute("INSERT INTO core.players(name, birth_date, country_code) VALUES ('Mamadou Sangaré', '2002-06-26', 'MLI') RETURNING id").fetchone()[0]
            self.db.execute(
                """INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES
                   ('player','pitchapi','p_56mlic',%s,true),('player','opta','op_56_mus',%s,true),('player','transfermarkt','6656001',%s,true),
                   ('player','opta','op_56_mam',%s,true),('player','opta','op_56_mam_old',%s,false)""",
                (p_m56_c, p_m56_c, p_m56_c, p_m56_d, p_m56_d),
            )
            self.db.execute("INSERT INTO core.provider_players(provider,provider_key,name,birth_date,read_on) VALUES ('transfermarkt','6656001','Mamadou Sangaré','2002-06-26','2026-11-28')")
            self.db.execute("INSERT INTO core.entity_names(entity_type,entity_id,name,normalized,kind,source) VALUES ('player',%s,'Mamadou Sangaré','mamadou sangaré','source_spelling','pitchapi')", (p_m56_c,))

            # (1b) P0-1b + P0-3 + Adoption (PitchAPI entity_names veto + FOR UPDATE race) + FBref/Understat-only match facts
            p_s56_c = self.db.execute("INSERT INTO core.players(name, birth_date, country_code) VALUES ('Salah Mohsen', '1992-06-15', 'EGY') RETURNING id").fetchone()[0]
            p_s56_d = self.db.execute("INSERT INTO core.players(name, birth_date, country_code) VALUES ('Mohamed Salah', '1992-06-15', 'EGY') RETURNING id").fetchone()[0]
            self.db.execute(
                """INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES
                   ('player','pitchapi','p_56salc',%s,true),('player','opta','op_56_moh',%s,true),('player','transfermarkt','14845656',%s,true),
                   ('player','opta','op_56_sal',%s,true)""",
                (p_s56_c, p_s56_c, p_s56_c, p_s56_d),
            )
            self.db.execute("INSERT INTO core.provider_players(provider,provider_key,name,birth_date,read_on) VALUES ('transfermarkt','14845656','Mohamed Salah','1992-06-15','2026-11-28')")
            self.db.execute("INSERT INTO core.entity_names(entity_type,entity_id,name,normalized,kind,source) VALUES ('player',%s,'Mohamed Salah','mohamed salah','source_spelling','pitchapi')", (p_s56_c,))
            # P0-3: Conflicting newer valuation 999 vs 100 on same (valued_at, source), plus distinct 200 date
            self.db.execute(
                """INSERT INTO core.player_market_values(player_id,valued_at,value_eur,source,as_of) VALUES
                   (%s,'2020-01-01',100,'transfermarkt','2026-01-01'),
                   (%s,'2020-01-01',999,'transfermarkt','2026-02-01'),
                   (%s,'2021-01-01',200,'transfermarkt','2026-02-01')""",
                (p_s56_c, p_s56_d, p_s56_d),
            )
            # Adoption candidate 1: contradicting PitchAPI entity_names -> MUST be rejected by _find_hijacker_adoption_candidate!
            p_adopt_pa_bad = self.db.execute("INSERT INTO core.players(name, birth_date, country_code) VALUES ('Salah Mohsen', '1998-09-01', 'EGY') RETURNING id").fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('player','pitchapi','p_56adbad',%s,true)", (p_adopt_pa_bad,))
            self.db.execute("INSERT INTO core.entity_names(entity_type,entity_id,name,normalized,kind,source) VALUES ('player',%s,'Completely Different Person','completely different person','source_spelling','pitchapi')", (p_adopt_pa_bad,))
            # Adoption candidate 2: initially valid, mutated concurrently under FOR UPDATE -> MUST be rejected under lock!
            p_adopt_race = self.db.execute("INSERT INTO core.players(name, birth_date, country_code) VALUES ('Salah Mohsen', '1998-09-01', 'EGY') RETURNING id").fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('player','pitchapi','p_56adrace',%s,true)", (p_adopt_race,))
            self.db.execute("INSERT INTO core.entity_names(entity_type,entity_id,name,normalized,kind,source) VALUES ('player',%s,'Salah Mohsen','salah mohsen','source_spelling','pitchapi')", (p_adopt_race,))

            # (1c) Fable P1 #1 / P2: Clean hijack with VALID adopted hijacker in separate edition ed_adopt_extra!
            p_ad56_c = self.db.execute("INSERT INTO core.players(name, birth_date, country_code) VALUES ('Beni Jetour', '2002-05-21', 'ANG') RETURNING id").fetchone()[0]
            p_ad56_d = self.db.execute("INSERT INTO core.players(name, birth_date, country_code) VALUES ('Beni Mukendi', '2002-05-21', 'ANG') RETURNING id").fetchone()[0]
            p_adopt_ok = self.db.execute("INSERT INTO core.players(name, birth_date, country_code) VALUES ('Beni Jetour', '1999-04-10', 'ANG') RETURNING id").fetchone()[0]
            self.db.execute(
                """INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES
                   ('player','pitchapi','p_56benic',%s,true),('player','opta','op_56_jet',%s,true),('player','transfermarkt','7756001',%s,true),
                   ('player','opta','op_56_muk',%s,true),('player','pitchapi','p_56adok',%s,true)""",
                (p_ad56_c, p_ad56_c, p_ad56_c, p_ad56_d, p_adopt_ok),
            )
            self.db.execute("INSERT INTO core.provider_players(provider,provider_key,name,birth_date,read_on) VALUES ('transfermarkt','7756001','Beni Mukendi','2002-05-21','2026-11-28')")
            self.db.execute("INSERT INTO core.entity_names(entity_type,entity_id,name,normalized,kind,source) VALUES ('player',%s,'Beni Mukendi','beni mukendi','source_spelling','pitchapi'),('player',%s,'Beni Jetour','beni jetour','source_spelling','pitchapi')", (p_ad56_c, p_adopt_ok))
            m_adopt_extra = self.db.execute(
                "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-10-05','finished',%s,%s,1,1,'pitchapi') RETURNING id",
                (ed_adopt_extra, t_h1, t_opp),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.lineups(season_id,match_id,team_id,side,confirmed) VALUES (2025,%s,%s,'home',true)", (m_adopt_extra, t_h1))
            self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,true,7)", (m_adopt_extra, t_h1, p_adopt_ok))

            # (2) P0-2 + Fable P1 #2 + P2: Pass 2 Aapo / Niilo suite
            p_aapo56 = self.db.execute("INSERT INTO core.players(name, birth_date, country_code) VALUES ('Aapo Mäenpää', '1998-01-14', 'FIN') RETURNING id").fetchone()[0]
            p_niilo56 = self.db.execute("INSERT INTO core.players(name, birth_date, country_code) VALUES ('Niilo Mäenpää', '1998-01-14', 'FIN') RETURNING id").fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('player','pitchapi','p_56aapo',%s,true),('player','opta','op_56_aapo',%s,true),('player','opta','op_56_niilo',%s,true)",
                (p_aapo56, p_aapo56, p_niilo56),
            )
            self.db.execute("INSERT INTO core.entity_names(entity_type,entity_id,name,normalized,kind,source) VALUES ('player',%s,'Aapo Mäenpää','aapo mäenpää','source_spelling','pitchapi')", (p_aapo56,))

            # (3) Fable P1 #3: Pass 3 P_only loses to PO -> PitchAPI lineup_players & player_match_stats preserved!
            p_p3_ponly = self.db.execute("INSERT INTO core.players(name, birth_date, country_code) VALUES ('Daniel Souček', '1998-07-18', 'CZE') RETURNING id").fetchone()[0]
            p_p3_po = self.db.execute("INSERT INTO core.players(name, birth_date, country_code) VALUES ('Daniel Souček', '1998-07-18', 'CZE') RETURNING id").fetchone()[0]
            self.db.execute(
                """INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES
                   ('player','pitchapi','p_56p3only',%s,true),
                   ('player','pitchapi','p_56p3po',%s,true),('player','opta','op_56_sou',%s,true),('player','transfermarkt','8856001',%s,true)""",
                (p_p3_ponly, p_p3_po, p_p3_po, p_p3_po),
            )
            self.db.execute("INSERT INTO core.provider_players(provider,provider_key,name,birth_date,read_on) VALUES ('transfermarkt','8856001','Daniel Souček','1998-07-18','2026-11-28')")

            # (4) Astra P1 Pass 4: (a) unobserved undated NULL-slot twins, (b) observed undated homonyms -> BOTH stay unmerged!
            p_twin_o = self.db.execute("INSERT INTO core.players(name) VALUES ('Twin Example') RETURNING id").fetchone()[0]
            p_twin_po = self.db.execute("INSERT INTO core.players(name) VALUES ('Twin Example') RETURNING id").fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('player','opta','op_56_twinA',%s,true),('player','opta','op_56_twinB',%s,true),('player','pitchapi','p_56twin',%s,true)",
                (p_twin_o, p_twin_po, p_twin_po),
            )
            self.db.execute("INSERT INTO core.entity_names(entity_type,entity_id,name,normalized,kind,source) VALUES ('player',%s,'Twin Example','twin example','source_spelling','pitchapi')", (p_twin_po,))

            p_nodob_o = self.db.execute("INSERT INTO core.players(name) VALUES ('Undated Homonym') RETURNING id").fetchone()[0]
            p_nodob_po = self.db.execute("INSERT INTO core.players(name) VALUES ('Undated Homonym') RETURNING id").fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('player','opta','op_56_ndA',%s,true),('player','opta','op_56_ndB',%s,true),('player','pitchapi','p_56nd',%s,true)",
                (p_nodob_o, p_nodob_po, p_nodob_po),
            )
            self.db.execute("INSERT INTO core.entity_names(entity_type,entity_id,name,normalized,kind,source) VALUES ('player',%s,'Undated Homonym','undated homonym','source_spelling','pitchapi')", (p_nodob_po,))

            pq_lu = {"match_id": [], "team_id": [], "player_id": [], "player_name": [], "shirt_number": [], "is_starter": [], "minutes_played": [], "formation_place": []}

            def _emit56(omid, hotid, aotid, h_rows, *, add_sub=False):
                for opid, pn, sh, st, mins in h_rows:
                    pq_lu["match_id"].append(omid); pq_lu["team_id"].append(hotid); pq_lu["player_id"].append(opid)
                    pq_lu["player_name"].append(pn); pq_lu["shirt_number"].append(sh); pq_lu["is_starter"].append(st)
                    pq_lu["minutes_played"].append(mins); pq_lu["formation_place"].append(5)
                starters_h = sum(1 for _o, _p, _sh, st, _m in h_rows if st)
                for fi in range(max(0, 11 - starters_h)):
                    pq_lu["match_id"].append(omid); pq_lu["team_id"].append(hotid); pq_lu["player_id"].append(f"op_56_fh_{fi}")
                    pq_lu["player_name"].append(f"FH{fi}"); pq_lu["shirt_number"].append(40 + fi); pq_lu["is_starter"].append(True)
                    pq_lu["minutes_played"].append(90); pq_lu["formation_place"].append(fi + 1)
                if add_sub:
                    pq_lu["match_id"].append(omid); pq_lu["team_id"].append(hotid); pq_lu["player_id"].append("op_56_sub_h")
                    pq_lu["player_name"].append("Home Sub"); pq_lu["shirt_number"].append(91); pq_lu["is_starter"].append(False)
                    pq_lu["minutes_played"].append(12); pq_lu["formation_place"].append(None)
                for fi in range(11):
                    pq_lu["match_id"].append(omid); pq_lu["team_id"].append(aotid); pq_lu["player_id"].append(f"op_56_fa_{fi}")
                    pq_lu["player_name"].append(f"FA{fi}"); pq_lu["shirt_number"].append(50 + fi); pq_lu["is_starter"].append(True)
                    pq_lu["minutes_played"].append(90); pq_lu["formation_place"].append(fi + 1)

            # 3 attested club matches (m_56_m0..m2)
            club_mids = []
            for k in range(3):
                m = self.db.execute(
                    "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,%s,'finished',%s,%s,2,0,'pitchapi') RETURNING id",
                    (seed["ed_epl"], date(2025, 10, 1 + k), t_h1, t_opp),
                ).fetchone()[0]
                club_mids.append(m)
                self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','opta',%s,%s,true),('match','pitchapi',%s,%s,true)", (f"om_56_m{k}", m, f"m_56p{k}", m))
                self.db.execute("INSERT INTO core.lineups(season_id,match_id,team_id,side,confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m, t_h1, m, t_opp))
                for pid_x, sh_x, st_x, add_o in [
                    (p_m56_c, 18, True, True), (p_m56_d, 18, True, True),
                    (p_s56_c, 10, True, True), (p_s56_d, 10, True, True),
                    (p_ad56_c, 6, True, True), (p_ad56_d, 6, True, True),
                    (p_twin_o, 39, None, False), (p_twin_po, 39, None, False),
                    (p_nodob_o, 37, True, False), (p_nodob_po, 37, True, False),
                ]:
                    self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,%s,%s)", (m, t_h1, pid_x, st_x, sh_x))
                    if add_o:
                        self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_h1, pid_x))
                # Pass 3 Fable P1 #3 rows: P_only holds PitchAPI tactical position_id=6, pitch_x/y & calibrated stats; PO holds coarse Opta row + xg!
                self.db.execute("INSERT INTO ops.family_provenance(match_id,family,provider) VALUES (%s,'lineups','pitchapi'),(%s,'player_stats','pitchapi')", (m, m))
                self.db.execute(
                    "INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number,position_id,pitch_x,pitch_y) VALUES (2025,%s,%s,%s,true,14,6,0.35,0.72),(2025,%s,%s,%s,true,14,2,NULL,NULL)",
                    (m, t_h1, p_p3_ponly, m, t_h1, p_p3_po),
                )
                self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,90)", (m, t_h1, p_p3_po))
                self.db.execute(
                    """INSERT INTO core.player_match_stats(season_id,match_id,team_id,player_id,minutes_played,position_id,passes_into_final_third,chances_created,xg)
                       VALUES (2025,%s,%s,%s,90,6,12,4,NULL),(2025,%s,%s,%s,90,2,NULL,NULL,0.45)""",
                    (m, t_h1, p_p3_ponly, m, t_h1, p_p3_po),
                )
                h_emit = [
                    ("op_56_mam", "Mamadou Sangaré", 18, True, 90),
                    ("op_56_sal", "Mohamed Salah", 10, True, 90),
                    ("op_56_muk", "Beni Mukendi", 6, True, 90),
                    ("op_56_sou", "Daniel Souček", 14, True, 90),
                ]
                if k == 0:
                    h_emit.append(("op_56_ndA", "Undated Homonym", 37, True, 90))
                elif k == 1:
                    h_emit.append(("op_56_ndB", "Undated Homonym", 37, True, 90))
                _emit56(f"om_56_m{k}", "ot_56_a", "ot_56_opp", h_emit, add_sub=True)

            # Joint Mali match where Mamadou appears via HISTORICAL key 'op_56_mam_old' -> P0-1a MUST classify as joint & defer!
            m_mli56 = self.db.execute(
                "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-10-16','finished',%s,%s,1,0,'opta') RETURNING id",
                (seed["ed_epl"], t_h2, t_opp),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','opta','om_56_mli',%s,true)", (m_mli56,))
            self.db.execute("INSERT INTO core.lineups(season_id,match_id,team_id,side,confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m_mli56, t_h2, m_mli56, t_opp))
            self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,false,18),(2025,%s,%s,%s,true,20)", (m_mli56, t_h2, p_m56_c, m_mli56, t_h2, p_m56_d))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,20),(2025,%s,%s,%s,90)", (m_mli56, t_h2, p_m56_c, m_mli56, t_h2, p_m56_d))
            self.db.execute("INSERT INTO core.match_actions(season_id,match_id,ordinal,event_id,player_id) VALUES (2025,%s,1,56123,%s)", (m_mli56, p_m56_c))
            _emit56("om_56_mli", "ot_56_nat", "ot_56_opp", [("op_56_mus", "Mustapha Sangaré", 18, False, 20), ("op_56_mam_old", "Mamadou Sangaré", 20, True, 90)], add_sub=True)

            # Pure-Opta hijacker-only match for op_56_moh holding independent external facts on p_s56_c -> P0-1b MUST NOT move external facts!
            m_khonly = self.db.execute(
                "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-10-17','finished',%s,%s,1,0,'opta') RETURNING id",
                (seed["ed_epl"], t_h2, t_opp),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','opta','om_56_khonly',%s,true)", (m_khonly,))
            self.db.execute("INSERT INTO core.lineups(season_id,match_id,team_id,side,confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m_khonly, t_h2, m_khonly, t_opp))
            self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,true,9)", (m_khonly, t_h2, p_s56_c))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,90)", (m_khonly, t_h2, p_s56_c))
            self.db.execute("INSERT INTO core.fbref_player_match_stats(season_id,match_id,player_id,fbref_match_key,goals) VALUES (2025,%s,%s,'fb_kh56',1)", (m_khonly, p_s56_c))
            self.db.execute("INSERT INTO core.understat_player_match_stats(season_id,match_id,player_id,understat_match_key,goals) VALUES (2025,%s,%s,'us_kh56',1)", (m_khonly, p_s56_c))
            self.db.execute("INSERT INTO core.international_goals(match_id,position,side,scorer,minute,own_goal,penalty,player_id) VALUES (%s,1,'home','Mohamed Salah',33,false,false,%s)", (m_khonly, p_s56_c))
            _emit56("om_56_khonly", "ot_56_nat", "ot_56_opp", [("op_56_moh", "Salah Mohsen", 9, True, 90)], add_sub=True)

            # Lonely FBref/Understat-only match for merged loser p_s56_d -> MUST follow merged survivor p_s56_c!
            m_lonely = self.db.execute(
                "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-03-19','finished',%s,%s,2,1,'opta') RETURNING id",
                (seed["ed_epl"], t_h1, t_opp),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.fbref_player_match_stats(season_id,match_id,player_id,fbref_match_key,goals) VALUES (2025,%s,%s,'fb_lone56',1)", (m_lonely, p_s56_d))
            self.db.execute("INSERT INTO core.understat_player_match_stats(season_id,match_id,player_id,understat_match_key,goals) VALUES (2025,%s,%s,'us_lone56',1)", (m_lonely, p_s56_d))
            self.db.execute("INSERT INTO core.fbref_shots(season_id,match_id,shot_no,team_id,player_id,fbref_match_key,minute,xg,outcome) VALUES (2025,%s,1,%s,%s,'fb_lone56','41',0.31,'Goal')", (m_lonely, t_h1, p_s56_d))
            self.db.execute("INSERT INTO core.understat_shots(season_id,match_id,shot_no,team_id,player_id,understat_shot_id,minute,xg) VALUES (2025,%s,1,%s,%s,'us_lone_s1',41,0.31)", (m_lonely, t_h1, p_s56_d))

            # Pass 2a (P0-2a + Fable P1 #2): Starters-only Opta roster + PitchAPI-owned sub (15m) + affirmative opta_player_key stamp!
            m_56_sub = self.db.execute(
                "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-10-18','finished',%s,%s,2,1,'pitchapi') RETURNING id",
                (seed["ed_epl"], t_h1, t_opp),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','opta','om_56_sub',%s,true),('match','pitchapi','m_56sub',%s,true)", (m_56_sub, m_56_sub))
            self.db.execute("INSERT INTO ops.family_provenance(match_id,family,provider) VALUES (%s,'lineups','pitchapi'),(%s,'player_stats','pitchapi'),(%s,'events','pitchapi'),(%s,'player_halves','pitchapi')", (m_56_sub, m_56_sub, m_56_sub, m_56_sub))
            self.db.execute("INSERT INTO core.lineups(season_id,match_id,team_id,side,confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m_56_sub, t_h1, m_56_sub, t_opp))
            self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,false,8),(2025,%s,%s,%s,true,8)", (m_56_sub, t_h1, p_aapo56, m_56_sub, t_h1, p_niilo56))
            self.db.execute("INSERT INTO core.player_match_stats(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,15),(2025,%s,%s,%s,75)", (m_56_sub, t_h1, p_aapo56, m_56_sub, t_h1, p_niilo56))
            self.db.execute("INSERT INTO core.player_match_half_stats(season_id,match_id,team_id,player_id,period,minutes_played) VALUES (2025,%s,%s,%s,'second_half',15),(2025,%s,%s,%s,'second_half',30)", (m_56_sub, t_h1, p_aapo56, m_56_sub, t_h1, p_niilo56))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,minutes_played,opta_player_key) VALUES (2025,%s,%s,%s,15,'op_56_aapo'),(2025,%s,%s,%s,75,NULL)", (m_56_sub, t_h1, p_aapo56, m_56_sub, t_h1, p_niilo56))
            _emit56("om_56_sub", "ot_56_a", "ot_56_opp", [("op_56_niilo", "Niilo Mäenpää", 8, True, 75)], add_sub=False)

            # Pass 2b (P0-2b + Fable P1 #2): Live locked provenance TOCTOU race -> flips to 'pitchapi' BEFORE FOR KEY SHARE!
            m_56_prov_race = self.db.execute(
                "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-10-19','finished',%s,%s,1,0,'pitchapi') RETURNING id",
                (seed["ed_epl"], t_h1, t_opp),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','opta','om_56_race',%s,true),('match','pitchapi','m_56race',%s,true)", (m_56_prov_race, m_56_prov_race))
            self.db.execute("INSERT INTO ops.family_provenance(match_id,family,provider) VALUES (%s,'events','opta'),(%s,'lineups','opta'),(%s,'player_stats','opta')", (m_56_prov_race, m_56_prov_race, m_56_prov_race))
            self.db.execute("INSERT INTO core.lineups(season_id,match_id,team_id,side,confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m_56_prov_race, t_h1, m_56_prov_race, t_opp))
            self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,true,8),(2025,%s,%s,%s,true,8)", (m_56_prov_race, t_h1, p_aapo56, m_56_prov_race, t_h1, p_niilo56))
            self.db.execute("INSERT INTO core.player_match_stats(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,45),(2025,%s,%s,%s,90)", (m_56_prov_race, t_h1, p_aapo56, m_56_prov_race, t_h1, p_niilo56))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,45),(2025,%s,%s,%s,90)", (m_56_prov_race, t_h1, p_aapo56, m_56_prov_race, t_h1, p_niilo56))
            self.db.execute("INSERT INTO core.match_events(season_id,match_id,seq,player_id,related_player_id) VALUES (2025,%s,1,%s,%s)", (m_56_prov_race, p_aapo56, p_aapo56))
            _emit56("om_56_race", "ot_56_a", "ot_56_opp", [("op_56_niilo", "Niilo Mäenpää", 8, True, 90)], add_sub=True)

            # Pass 2c: Genuine Opta-only absent contamination -> repoints to witness & marks p_aapo56 fact-changed for crash+retry recovery!
            m_56_oabs = self.db.execute(
                "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-10-20','finished',%s,%s,2,1,'opta') RETURNING id",
                (seed["ed_epl"], t_h1, t_opp),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','opta','om_56_oabs',%s,true)", (m_56_oabs,))
            self.db.execute("INSERT INTO core.lineups(season_id,match_id,team_id,side,confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m_56_oabs, t_h1, m_56_oabs, t_opp))
            self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,true,8),(2025,%s,%s,%s,true,8)", (m_56_oabs, t_h1, p_aapo56, m_56_oabs, t_h1, p_niilo56))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,90),(2025,%s,%s,%s,90)", (m_56_oabs, t_h1, p_aapo56, m_56_oabs, t_h1, p_niilo56))
            self.db.execute("INSERT INTO core.match_events(season_id,match_id,seq,player_id) VALUES (2025,%s,1,%s)", (m_56_oabs, p_aapo56))
            _emit56("om_56_oabs", "ot_56_a", "ot_56_opp", [("op_56_niilo", "Niilo Mäenpää", 8, True, 90)], add_sub=True)

            # Pass 2d (Astra P2): Different-shirt collision (Aapo observed as #22 in raw Opta, stored as #8 in DB) -> shirt corrected to #22!
            m_56_diffsh = self.db.execute(
                "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,source) VALUES (%s,2025,'2025-10-21','finished',%s,%s,1,1,'opta') RETURNING id",
                (seed["ed_epl"], t_h1, t_opp),
            ).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','opta','om_56_diffsh',%s,true)", (m_56_diffsh,))
            self.db.execute("INSERT INTO core.lineups(season_id,match_id,team_id,side,confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (m_56_diffsh, t_h1, m_56_diffsh, t_opp))
            self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,true,8),(2025,%s,%s,%s,true,8)", (m_56_diffsh, t_h1, p_aapo56, m_56_diffsh, t_h1, p_niilo56))
            self.db.execute("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,minutes_played) VALUES (2025,%s,%s,%s,90),(2025,%s,%s,%s,90)", (m_56_diffsh, t_h1, p_aapo56, m_56_diffsh, t_h1, p_niilo56))
            self.db.execute("INSERT INTO core.match_events(season_id,match_id,seq,player_id) VALUES (2025,%s,1,%s)", (m_56_diffsh, p_aapo56))
            _emit56("om_56_diffsh", "ot_56_a", "ot_56_opp", [("op_56_niilo", "Niilo Mäenpää", 8, True, 90), ("op_56_aapo", "Aapo Mäenpää", 22, True, 90)], add_sub=True)

            # P0-3 partial unique index predicate check on _merge_generic_fk_table (core.player_transfers)
            p_tr_c = self.db.execute("INSERT INTO core.players(name) VALUES ('Transfer Canon 56') RETURNING id").fetchone()[0]
            p_tr_d = self.db.execute("INSERT INTO core.players(name) VALUES ('Transfer Dup 56') RETURNING id").fetchone()[0]
            self.db.execute(
                """INSERT INTO core.player_transfers(player_id,transfer_date,source,as_of,source_key) VALUES
                   (%s,'2024-07-01','pitchapi','2025-01-01',NULL),
                   (%s,'2023-07-01','transfermarkt','2025-01-01','tm_56_keep'),
                   (%s,'2025-01-15','pitchapi','2025-02-01',NULL),
                   (%s,'2022-07-01','transfermarkt','2025-02-01','tm_56_move')""",
                (p_tr_c, p_tr_c, p_tr_d, p_tr_d),
            )
            with self.db.cursor() as cur:
                cur.execute("SET LOCAL vega.allow_history_delete = 'on'")
                ownership._merge_generic_fk_table(cur, "core", "player_transfers", "player_id", p_tr_d, p_tr_c)
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM core.player_transfers WHERE player_id=%s", (p_tr_c,)).fetchone()[0],
                4,
                "Partial unique index predicate on player_transfers must preserve non-Transfermarkt NULL source_key rows",
            )

            # Backdate changed finished match m_56_oabs updated_at to verify Fable P1-1 bumps core.matches.updated_at for due_seasons!
            oabs_updated_before = self.db.execute(
                "UPDATE core.matches SET updated_at = now() - interval '1 hour' WHERE id = %s RETURNING updated_at",
                (m_56_oabs,),
            ).fetchone()[0]

        with psycopg.connect(DSN, autocommit=True) as calc_conn:
            calc_conn.execute("SET ROLE vega_calc")
            with calc_conn.transaction():
                run_id = calc_conn.execute(
                    """INSERT INTO agg.power_runs(kind,season_id,method_version,elo_initial,elo_k,elo_home_advantage,
                         regularisation_minutes,eligibility_minutes,total_weight,rate_weight,min_reference_matches,status)
                       VALUES ('players',2025,'pn56-test',1500,20,60,450,900,0.5,0.5,10,'published') RETURNING id"""
                ).fetchone()[0]
                # Seed stale grade on changed (m_56_oabs, p_aapo56) -> MUST be purged on retry;
                # AND unrelated survivor grade on (m_adopt_extra, p_adopt_ok) -> MUST preserve first_z (Astra P0-10)!
                calc_conn.execute(
                    """INSERT INTO agg.player_match_grades(season_id,match_id,player_id,award_season,team_id,role,minutes,z,first_z,run_id)
                       VALUES (2025,%s,%s,2025,%s,'centre_back',90,1.2,1.2,%s),
                              (2025,%s,%s,2025,%s,'centre_back',90,0.9,0.9,%s)""",
                    (m_56_oabs, p_aapo56, t_h1, run_id, m_adopt_extra, p_adopt_ok, t_h1, run_id),
                )
                # Seed frozen closed-round Team of the Round & season race for live p_aapo56 -> MUST NOT be deleted (Fable P0-1)!
                calc_conn.execute(
                    """INSERT INTO agg.league_rounds(competition_season_id,round_key,season_id,label,window_start,window_end,matches,played,excused,last_match_at,status,closed_at)
                       VALUES (%s,'w:2025-10-14',2025,'Matchday 1','2025-10-14T00:00:00Z','2025-10-20T23:59:59Z',1,1,0,'2025-10-20T22:00:00Z','closed','2025-10-21T00:00:00Z')""",
                    (seed["ed_epl"],),
                )
                calc_conn.execute(
                    """INSERT INTO agg.round_teams(competition_season_id,round_key,slot,line,slot_role,formation,player_id,team_id,match_id,season_id,role,minutes,z)
                       VALUES (%s,'w:2025-10-14',1,1,'cb','4-3-3',%s,%s,%s,2025,'centre_back',90,1.2)""",
                    (seed["ed_epl"], p_aapo56, t_h1, m_56_oabs),
                )
                calc_conn.execute(
                    """INSERT INTO agg.round_season_race(competition_season_id,round_key,rank,player_id,team_id,z,matches,minutes)
                       VALUES (%s,'w:2025-10-14',1,%s,%s,1.2,5,450)""",
                    (seed["ed_epl"], p_aapo56, t_h1),
                )

            with tempfile.TemporaryDirectory() as td:
                p_pl = _write_parquet(
                    Path(td), "opta_players.parquet",
                    {
                        "player_id": [
                            "op_56_mus", "op_56_mam", "op_56_mam_old", "op_56_moh", "op_56_sal",
                            "op_56_jet", "op_56_muk", "op_56_aapo", "op_56_niilo", "op_56_sou",
                            "op_56_twinA", "op_56_twinB", "op_56_ndA", "op_56_ndB",
                        ],
                        "player_name": [
                            "M. Sangaré", "M. Sangaré", "M. Sangaré", "Salah Mohsen", "Mohamed Salah",
                            "Beni Jetour", "Beni Mukendi", "A. Mäenpää", "N. Mäenpää", "Daniel Souček",
                            "Twin Example", "Twin Example", "Undated Homonym", "Undated Homonym",
                        ],
                        "first_name": [
                            "Mustapha", "Mamadou", "Mamadou", "Salah", "Mohamed",
                            "Beni", "Beni", "Aapo", "Niilo", "Daniel",
                            "Twin", "Twin", "Undated", "Undated",
                        ],
                        "last_name": [
                            "Sangaré", "Sangaré", "Sangaré", "Mohsen", "Salah",
                            "Jetour", "Mukendi", "Mäenpää", "Mäenpää", "Souček",
                            "Example", "Example", "Homonym", "Homonym",
                        ],
                        "dob": [
                            "2001-01-01", "2002-06-26", "2002-06-26", "1998-09-01", "1992-06-15",
                            "1999-04-10", "2002-05-21", "1998-01-14", "1998-01-14", "1998-07-18",
                            None, None, None, None,
                        ],
                        "nationality": [
                            "Mali", "Mali", "Mali", "Egypt", "Egypt",
                            "Angola", "Angola", "Finland", "Finland", "Czech Republic",
                            None, None, None, None,
                        ],
                    },
                )
                p_l = _write_parquet(Path(td), "opta_lineups.parquet", pq_lu)

                prov_race_fired = [False]
                adopt_race_fired = [False]

                class _CrashBeforePass6(Exception):
                    pass

                def _prov_hook(query, params):
                    q_up = str(query).upper()
                    if (
                        not prov_race_fired[0]
                        and "CORE.MATCHES" in q_up
                        and ("FOR KEY SHARE" in q_up or "FOR UPDATE" in q_up or "FOR NO KEY UPDATE" in q_up)
                        and params
                        and any(isinstance(p, (list, tuple, set)) and m_56_prov_race in p for p in params)
                    ):
                        prov_race_fired[0] = True
                        with psycopg.connect(DSN, autocommit=True) as other:
                            other.execute("SET ROLE vega_collect")
                            with other.transaction():
                                other.execute("SELECT id FROM core.matches WHERE id=%s FOR UPDATE", (m_56_prov_race,))
                                other.execute(
                                    "UPDATE ops.family_provenance SET provider='pitchapi' WHERE match_id=%s AND family IN ('events','lineups','player_stats')",
                                    (m_56_prov_race,),
                                )
                                other.execute(
                                    "UPDATE core.match_events SET player_id=%s, related_player_id=%s WHERE season_id=2025 AND match_id=%s",
                                    (p_aapo56, p_aapo56, m_56_prov_race),
                                )

                class _CursorProxy:
                    def __init__(self, cur):
                        self._cur = cur
                    def __enter__(self):
                        self._cur.__enter__()
                        return self
                    def __exit__(self, *exc):
                        return self._cur.__exit__(*exc)
                    def __getattr__(self, k):
                        return getattr(self._cur, k)
                    def execute(self, query, params=None, *a, **kw):
                        _prov_hook(query, params)
                        return self._cur.execute(query, params, *a, **kw)

                class _ConnProxy:
                    def __init__(self, base):
                        self._base = base
                    def __getattr__(self, k):
                        return getattr(self._base, k)
                    def cursor(self, *a, **kw):
                        return _CursorProxy(self._base.cursor(*a, **kw))
                    def execute(self, query, params=None, *a, **kw):
                        _prov_hook(query, params)
                        return self._base.execute(query, params, *a, **kw)

                orig_find_adopt = ownership._find_hijacker_adoption_candidate

                def _adopt_race_wrapper(c, bio, excluded):
                    res_id = orig_find_adopt(c, bio, excluded)
                    if res_id == p_adopt_race and not adopt_race_fired[0]:
                        adopt_race_fired[0] = True
                        with psycopg.connect(DSN, autocommit=True) as other:
                            other.execute("SET ROLE vega_collect")
                            with other.transaction():
                                other.execute("SELECT id FROM core.players WHERE id=%s FOR UPDATE", (p_adopt_race,))
                                other.execute("UPDATE core.players SET name='Separate Real Person', birth_date='1980-03-14' WHERE id=%s", (p_adopt_race,))
                    return res_id

                self.db.execute("SET ROLE vega_collect")
                try:
                    # Run #1: commits Passes 1–4, then crashes right before Pass 6 (testing durable agg recovery + retry!)
                    with (
                        patch.object(ownership, "_find_hijacker_adoption_candidate", _adopt_race_wrapper),
                        patch.object(ownership, "_sweep_residual_unindexed_refs", side_effect=_CrashBeforePass6("injected")),
                    ):
                        with self.assertRaises(_CrashBeforePass6):
                            ownership.repair_player_ownership(
                                _ConnProxy(self.db), opta_players_path=p_pl, opta_lineups_path=p_l,
                                calc_conn=calc_conn, dry_run=False,
                            )

                    self.assertTrue(prov_race_fired[0], "Pass 2 FOR KEY SHARE live-provenance race hook must fire")
                    self.assertTrue(adopt_race_fired[0], "Adoption candidate race hook must fire (proving contradicting PA entity_names candidate was rejected)")
                    # Pre-crash stale grade still exists before retry runs Pass 6
                    self.assertEqual(calc_conn.execute("SELECT count(*) FROM agg.player_match_grades WHERE player_id=%s", (p_aapo56,)).fetchone()[0], 1)

                    # Simulate live worker draining ops.dirty_scopes BEFORE Pass 6 runs (Fable P1 #1!)
                    self.db.execute("DELETE FROM ops.dirty_scopes")

                    # Run #2 (retry): 0 new pairs, MUST drain durable pending agg-purge journal AND re-queue dirty_scopes AFTER purge!
                    ownership.repair_player_ownership(
                        self.db, opta_players_path=p_pl, opta_lineups_path=p_l,
                        calc_conn=calc_conn, dry_run=False,
                    )

                    # P0-1a: Historical Opta key classified om_56_mli as joint -> deferred, action 56123 stayed on p_m56_c!
                    self.assertIsNone(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_m56_d,)).fetchone()[0])
                    self.assertEqual(
                        self.db.execute("SELECT player_id FROM core.match_actions WHERE season_id=2025 AND match_id=%s AND event_id=56123", (m_mli56,)).fetchone()[0],
                        p_m56_c,
                    )

                    # P0-1b: Hijack split NEVER moved external fbref/understat/international_goals off victim p_s56_c!
                    self.assertEqual(self.db.execute("SELECT player_id FROM core.fbref_player_match_stats WHERE season_id=2025 AND match_id=%s", (m_khonly,)).fetchone()[0], p_s56_c)
                    self.assertEqual(self.db.execute("SELECT player_id FROM core.understat_player_match_stats WHERE season_id=2025 AND match_id=%s", (m_khonly,)).fetchone()[0], p_s56_c)
                    self.assertEqual(self.db.execute("SELECT player_id FROM core.international_goals WHERE match_id=%s AND position=1", (m_khonly,)).fetchone()[0], p_s56_c)

                    # P0-3: Conflicting 999 valuation retained (not silently erased!), distinct 200 valuation moved to p_s56_c!
                    self.assertTrue(
                        self.db.execute("SELECT EXISTS (SELECT 1 FROM core.player_market_values WHERE value_eur=999 AND player_id=ANY(%s))", ([p_s56_c, p_s56_d],)).fetchone()[0]
                    )
                    self.assertTrue(
                        self.db.execute("SELECT EXISTS (SELECT 1 FROM core.player_market_values WHERE value_eur=200 AND player_id=%s)", (p_s56_c,)).fetchone()[0]
                    )

                    # Astra P1 Adoption: mutated p_adopt_race & bad PA-name p_adopt_pa_bad NOT given op_56_moh; valid p_adopt_ok WAS given op_56_jet!
                    self.assertFalse(self.db.execute("SELECT EXISTS (SELECT 1 FROM core.provider_ids WHERE provider_key='op_56_moh' AND entity_id=ANY(%s))", ([p_adopt_race, p_adopt_pa_bad],)).fetchone()[0])
                    self.assertTrue(self.db.execute("SELECT EXISTS (SELECT 1 FROM core.provider_ids WHERE provider_key='op_56_jet' AND entity_id=%s AND is_current)", (p_adopt_ok,)).fetchone()[0])

                    # Astra P1 FBref/Understat-only match facts followed merged loser p_s56_d -> p_s56_c!
                    for tbl in ("fbref_player_match_stats", "understat_player_match_stats", "fbref_shots", "understat_shots"):
                        self.assertEqual(
                            self.db.execute(f"SELECT player_id FROM core.{tbl} WHERE season_id=2025 AND match_id=%s", (m_lonely,)).fetchone()[0],
                            p_s56_c,
                            f"{tbl} on external-only match must follow merged player",
                        )

                    # P0-2a + Fable P1 #2: Starters-only Opta roster preserved PitchAPI sub stats, half_stats, & affirmative opta_player_key stamp!
                    self.assertEqual(
                        self.db.execute("SELECT player_id, minutes_played FROM core.player_match_stats WHERE season_id=2025 AND match_id=%s ORDER BY player_id", (m_56_sub,)).fetchall(),
                        [(p_aapo56, 15), (p_niilo56, 75)],
                    )
                    self.assertEqual(
                        self.db.execute("SELECT count(*) FROM core.player_match_half_stats WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_56_sub, p_aapo56)).fetchone()[0],
                        1,
                    )
                    self.assertEqual(
                        self.db.execute("SELECT player_id, opta_player_key FROM core.opta_lineup_details WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_56_sub, p_aapo56)).fetchall(),
                        [(p_aapo56, "op_56_aapo")],
                    )

                    # P0-2b + Fable P1 #2: Live locked provenance recheck preserved newly PitchAPI-owned events, lineup_players, & player_match_stats!
                    self.assertEqual(
                        self.db.execute("SELECT player_id, related_player_id FROM core.match_events WHERE season_id=2025 AND match_id=%s", (m_56_prov_race,)).fetchall(),
                        [(p_aapo56, p_aapo56)],
                    )
                    self.assertEqual(self.db.execute("SELECT count(*) FROM core.lineup_players WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_56_prov_race, p_aapo56)).fetchone()[0], 1)
                    self.assertEqual(self.db.execute("SELECT count(*) FROM core.player_match_stats WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_56_prov_race, p_aapo56)).fetchone()[0], 1)

                    # Pass 2c: Genuine Opta-only absent event repointed to witness Niilo!
                    self.assertEqual(
                        self.db.execute("SELECT player_id FROM core.match_events WHERE season_id=2025 AND match_id=%s", (m_56_oabs,)).fetchall(),
                        [(p_niilo56,)],
                    )

                    # Astra P2: Different-shirt collision corrected DB shirt from #8 to raw observed #22 while preserving actors!
                    self.assertEqual(
                        self.db.execute("SELECT shirt_number FROM core.lineup_players WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_56_diffsh, p_aapo56)).fetchone()[0],
                        22,
                    )
                    self.assertEqual(
                        self.db.execute("SELECT player_id FROM core.match_events WHERE season_id=2025 AND match_id=%s", (m_56_diffsh,)).fetchall(),
                        [(p_aapo56,)],
                    )

                    # Fable P1 #3: Pass 3 P_only -> PO preserved PitchAPI position_id=6, pitch_x/y, passes_into_final_third=12, chances_created=4, AND Opta xg=0.45!
                    self.assertEqual(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_p3_ponly,)).fetchone()[0], p_p3_po)
                    lp_p3 = self.db.execute("SELECT position_id, pitch_x, pitch_y FROM core.lineup_players WHERE season_id=2025 AND match_id=%s AND player_id=%s", (club_mids[0], p_p3_po)).fetchone()
                    self.assertEqual(lp_p3[0], 6)
                    self.assertAlmostEqual(lp_p3[1], 0.35, places=3)
                    self.assertAlmostEqual(lp_p3[2], 0.72, places=3)
                    pms_p3 = self.db.execute("SELECT passes_into_final_third, chances_created, xg FROM core.player_match_stats WHERE season_id=2025 AND match_id=%s AND player_id=%s", (club_mids[0], p_p3_po)).fetchone()
                    self.assertEqual((pms_p3[0], pms_p3[1]), (12, 4))
                    self.assertAlmostEqual(pms_p3[2], 0.45, places=3)

                    # Astra P1 Pass 4: Both unobserved/NULL-slot twins AND observed-but-undated homonyms remained separate!
                    self.assertEqual(self.db.execute("SELECT count(*) FROM core.players WHERE id=ANY(%s) AND merged_into IS NULL", ([p_twin_o, p_twin_po],)).fetchone()[0], 2)
                    self.assertEqual(self.db.execute("SELECT count(*) FROM core.players WHERE id=ANY(%s) AND merged_into IS NULL", ([p_nodob_o, p_nodob_po],)).fetchone()[0], 2)

                    # Fable P0-1 + Astra P0-10 + Fable P1-1 + Astra Aggregate Recovery:
                    # (a) Changed (m_56_oabs, p_aapo56) stale grade purged on retry;
                    # (b) Unrelated survivor (m_adopt_extra, p_adopt_ok) first_z=0.9 PRESERVED;
                    # (c) Frozen closed-round agg.round_teams & agg.round_season_race for live p_aapo56 PRESERVED;
                    # (d) Changed finished match m_56_oabs updated_at bumped for due_seasons/refresh_daily;
                    # (e) ops.dirty_scopes re-queued AFTER Pass 6 purge for BOTH ed_epl AND adopted hijacker's ed_adopt_extra!
                    self.assertEqual(calc_conn.execute("SELECT count(*) FROM agg.player_match_grades WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_56_oabs, p_aapo56)).fetchone()[0], 0)
                    adopt_grade = calc_conn.execute("SELECT first_z FROM agg.player_match_grades WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_adopt_extra, p_adopt_ok)).fetchone()
                    self.assertIsNotNone(adopt_grade, "Unrelated survivor match grade must preserve first_z (Astra P0-10)")
                    self.assertAlmostEqual(adopt_grade[0], 0.9, places=3)
                    self.assertEqual(calc_conn.execute("SELECT count(*) FROM agg.round_teams WHERE player_id=%s", (p_aapo56,)).fetchone()[0], 1, "Frozen agg.round_teams must not be deleted for live player (Fable P0-1)")
                    self.assertEqual(calc_conn.execute("SELECT count(*) FROM agg.round_season_race WHERE player_id=%s", (p_aapo56,)).fetchone()[0], 1, "Frozen agg.round_season_race must not be deleted for live player (Fable P0-1)")
                    oabs_updated_after = self.db.execute("SELECT updated_at FROM core.matches WHERE id = %s", (m_56_oabs,)).fetchone()[0]
                    self.assertGreater(oabs_updated_after, oabs_updated_before, "Changed finished match updated_at must bump for due_seasons/refresh_daily (Fable P1-1)")
                    queued_eds = {
                        r[0]
                        for r in self.db.execute("SELECT competition_season_id FROM ops.dirty_scopes WHERE scope_kind='competition_season'").fetchall()
                    }
                    self.assertIn(seed["ed_epl"], queued_eds, "Pass 6 must re-queue repaired editions in ops.dirty_scopes AFTER agg purge")
                    self.assertIn(ed_adopt_extra, queued_eds, "Adopted hijacker's untouched edition must be collected & re-queued AFTER agg purge")
                finally:
                    self.db.execute("RESET ROLE")

        # =====================================================================
        # BLOCK 2: Match Consolidation & Entity Repair (P0-4, P0-5, Saudi 2A,
        #          Liga 2B, Opta 2C, Postponed Replacement)
        # =====================================================================
        with self.db.transaction():
            # (2.1) P0-4a: Archive cup_key added concurrently before _execute_match_merges -> MUST preserve loser!
            c_arch = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('PN56 Arch Liga', 'ARG', 'league') RETURNING id").fetchone()[0]
            ed_arch = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id, native_label) VALUES (%s, 2025, '2025/2026') RETURNING id", (c_arch,)).fetchone()[0]
            ra1 = self.db.execute("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'R1', 'regular') RETURNING id", (ed_arch,)).fetchone()[0]
            ra2 = self.db.execute("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'R2', 'regular') RETURNING id", (ed_arch,)).fetchone()[0]
            t_b1 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('PN56 Arg A', 'ARG') RETURNING id").fetchone()[0]
            t_b2 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('PN56 Arg B', 'ARG') RETURNING id").fetchone()[0]
            t_b3 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('PN56 Arg C', 'ARG') RETURNING id").fetchone()[0]
            t_b4 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('PN56 Arg D', 'ARG') RETURNING id").fetchone()[0]
            m_arch1 = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,kickoff_at,status,home_team_id,away_team_id,home_score,away_score,home_score_ht,away_score_ht,round_id,source) VALUES (%s,2025,'2025-09-22','2025-09-22T20:00:00Z','finished',%s,%s,2,1,1,0,%s,'pitchapi') RETURNING id", (ed_arch, t_b1, t_b2, ra1)).fetchone()[0]
            m_arch2 = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,kickoff_at,status,home_team_id,away_team_id,home_score,away_score,home_score_ht,away_score_ht,round_id,source) VALUES (%s,2025,'2025-09-22','2025-09-22T20:00:00Z','finished',%s,%s,2,1,1,0,%s,'pitchapi') RETURNING id", (ed_arch, t_b1, t_b2, ra2)).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','pitchapi','m_56arch1',%s,true),('match','pitchapi','m_56arch2',%s,true)", (m_arch1, m_arch2))
            self.db.execute("INSERT INTO core.lineups(season_id,match_id,team_id,side,confirmed) VALUES (2025,%s,%s,'home',true)", (m_arch1, t_b1))
            self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,true,9)", (m_arch1, t_b1, p_aapo56))

            # (2.2) P0-4b + P0-5 + Liga 2B two-team starters & international_goals in clean Liga edition ed_liga
            c_liga = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('PN56 Liga 2B', 'ARG', 'league') RETURNING id").fetchone()[0]
            ed_liga = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id, native_label) VALUES (%s, 2025, '2025/2026') RETURNING id", (c_liga,)).fetchone()[0]
            rl1 = self.db.execute("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'R10', 'regular') RETURNING id", (ed_liga,)).fetchone()[0]
            rl2 = self.db.execute("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'R10 dup', 'regular') RETURNING id", (ed_liga,)).fetchone()[0]

            # P0-4b: Side-correction added on KEEPER m_att1 concurrently -> BOTH endpoints protected!
            m_att1 = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,kickoff_at,status,home_team_id,away_team_id,home_score,away_score,home_score_ht,away_score_ht,round_id,source) VALUES (%s,2025,'2025-09-23','2025-09-23T20:00:00Z','finished',%s,%s,1,0,0,0,%s,'pitchapi') RETURNING id", (ed_liga, t_b1, t_b2, rl1)).fetchone()[0]
            m_att2 = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,kickoff_at,status,home_team_id,away_team_id,home_score,away_score,home_score_ht,away_score_ht,round_id,source) VALUES (%s,2025,'2025-09-23','2025-09-23T20:00:00Z','finished',%s,%s,1,0,0,0,%s,'pitchapi') RETURNING id", (ed_liga, t_b1, t_b2, rl2)).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','pitchapi','m_56att1',%s,true),('match','pitchapi','m_56att2',%s,true)", (m_att1, m_att2))
            self.db.execute("INSERT INTO core.lineups(season_id,match_id,team_id,side,confirmed) VALUES (2025,%s,%s,'home',true)", (m_att1, t_b1))
            self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,true,9)", (m_att1, t_b1, p_aapo56))

            # P0-5: Eligible dual-fact 2B merge (6 home starters + 6 away starters matching 100% on BOTH teams!)
            #       with distinct core.shots.provider_shot_key, distinct understat_shots, and distinct fbref_shots!
            m_sh1 = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,kickoff_at,status,home_team_id,away_team_id,home_score,away_score,home_score_ht,away_score_ht,round_id,source) VALUES (%s,2025,'2025-09-24','2025-09-24T20:00:00Z','finished',%s,%s,2,1,1,0,%s,'pitchapi') RETURNING id", (ed_liga, t_b1, t_b3, rl1)).fetchone()[0]
            m_sh2 = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,kickoff_at,status,home_team_id,away_team_id,home_score,away_score,home_score_ht,away_score_ht,round_id,source) VALUES (%s,2025,'2025-09-24','2025-09-24T20:00:00Z','finished',%s,%s,2,1,1,0,%s,'pitchapi') RETURNING id", (ed_liga, t_b1, t_b3, rl2)).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','pitchapi','m_56sh1',%s,true),('match','pitchapi','m_56sh2',%s,true)", (m_sh1, m_sh2))
            for mid in (m_sh1, m_sh2):
                self.db.execute("INSERT INTO core.lineups(season_id,match_id,team_id,side,confirmed) VALUES (2025,%s,%s,'home',true),(2025,%s,%s,'away',true)", (mid, t_b1, mid, t_b3))
            last_hp = None
            for i in range(6):
                hp = self.db.execute("INSERT INTO core.players(name) VALUES (%s) RETURNING id", (f"PN56 2B Home {i}",)).fetchone()[0]
                ap = self.db.execute("INSERT INTO core.players(name) VALUES (%s) RETURNING id", (f"PN56 2B Away {i}",)).fetchone()[0]
                last_hp = hp
                for mid in (m_sh1, m_sh2):
                    self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,true,%s),(2025,%s,%s,%s,true,%s)", (mid, t_b1, hp, 10 + i, mid, t_b3, ap, 20 + i))
            for mid, sn, key, fb_min in [(m_sh1, 51, "pn56_s1", "31"), (m_sh2, 52, "pn56_s2", "67")]:
                self.db.execute("INSERT INTO core.shots(season_id,match_id,shot_no,provider_shot_key,minute,team_id,player_id,x,y,outcome) VALUES (2025,%s,1,%s,18,%s,%s,21,30,'saved')", (mid, f"prov_{key}", t_b1, last_hp))
                self.db.execute("INSERT INTO core.understat_shots(season_id,match_id,shot_no,understat_shot_id,minute,xg) VALUES (2025,%s,%s,%s,%s,0.12)", (mid, sn, key, sn))
                self.db.execute("INSERT INTO core.fbref_shots(season_id,match_id,shot_no,team_id,player_id,fbref_match_key,minute,xg,outcome) VALUES (2025,%s,1,%s,%s,%s,%s,0.22,'Saved')", (mid, t_b1, last_hp, f"fb_{key}", fb_min))

            # Liga 2B negative 1: 10 shared home starters + ZERO away starters -> MUST NOT merge!
            m_1t1 = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,kickoff_at,status,home_team_id,away_team_id,home_score,away_score,home_score_ht,away_score_ht,round_id,source) VALUES (%s,2025,'2025-09-25','2025-09-25T20:00:00Z','finished',%s,%s,1,1,0,0,%s,'pitchapi') RETURNING id", (ed_liga, t_b2, t_b3, rl1)).fetchone()[0]
            m_1t2 = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,kickoff_at,status,home_team_id,away_team_id,home_score,away_score,home_score_ht,away_score_ht,round_id,source) VALUES (%s,2025,'2025-09-25','2025-09-25T20:00:00Z','finished',%s,%s,1,1,0,0,%s,'pitchapi') RETURNING id", (ed_liga, t_b2, t_b3, rl2)).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','pitchapi','m_561t1',%s,true),('match','pitchapi','m_561t2',%s,true)", (m_1t1, m_1t2))
            for mid in (m_1t1, m_1t2):
                self.db.execute("INSERT INTO core.lineups(season_id,match_id,team_id,side,confirmed) VALUES (2025,%s,%s,'home',true)", (mid, t_b2))
            for i in range(10):
                p1t = self.db.execute("INSERT INTO core.players(name) VALUES (%s) RETURNING id", (f"PN56 OneTeam {i}",)).fetchone()[0]
                for mid in (m_1t1, m_1t2):
                    self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,true,%s)", (mid, t_b2, p1t, 30 + i))

            # Liga 2B negative 2: international_goals counts as played fact (blocks one-sided shortcut!)
            m_ig1 = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,kickoff_at,status,home_team_id,away_team_id,home_score,away_score,home_score_ht,away_score_ht,round_id,source) VALUES (%s,2025,'2025-09-26','2025-09-26T20:00:00Z','finished',%s,%s,1,0,1,0,%s,'pitchapi') RETURNING id", (ed_liga, t_b3, t_b4, rl1)).fetchone()[0]
            m_ig2 = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,kickoff_at,status,home_team_id,away_team_id,home_score,away_score,home_score_ht,away_score_ht,round_id,source) VALUES (%s,2025,'2025-09-26','2025-09-26T20:00:00Z','finished',%s,%s,1,0,1,0,%s,'pitchapi') RETURNING id", (ed_liga, t_b3, t_b4, rl2)).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','pitchapi','m_56ig1',%s,true),('match','pitchapi','m_56ig2',%s,true)", (m_ig1, m_ig2))
            self.db.execute("INSERT INTO core.lineups(season_id,match_id,team_id,side,confirmed) VALUES (2025,%s,%s,'home',true)", (m_ig1, t_b3))
            self.db.execute("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,shirt_number) VALUES (2025,%s,%s,%s,true,9)", (m_ig1, t_b3, p_aapo56))
            self.db.execute("INSERT INTO core.international_goals(match_id,position,side,scorer,minute,own_goal,penalty) VALUES (%s,1,'home','Independent Scorer',14,false,false)", (m_ig2,))
            self.assertEqual(sorted(reconcile._find_played_fact_mids(self.db, [(2025, m_ig2)])), [m_ig2])

            # (2.3) Astra P1 pitch_postponed_replacement: dual-linked postponed keeper absorbs verified finished PitchAPI replacement!
            m_pp_keep = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,round_id,source) VALUES (%s,2025,'2025-11-01','postponed',%s,%s,%s,'pitchapi') RETURNING id", (ed_liga, t_b1, t_b4, rl1)).fetchone()[0]
            m_pp_fin = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,round_id,source) VALUES (%s,2025,'2025-11-15','finished',%s,%s,3,1,%s,'pitchapi') RETURNING id", (ed_liga, t_b1, t_b4, rl1)).fetchone()[0]
            self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','pitchapi','m_56pp_old',%s,true),('match','opta','om_56pp_off',%s,true),('match','pitchapi','m_56pp_live',%s,true)", (m_pp_keep, m_pp_keep, m_pp_fin))

            # (2.4) Astra P1 Saudi 2A:
            #       (a) ed_sau_race: 30 keepers + 2 ghosts; concurrent 33rd row under fixture_ed lock aborts edition!
            #       (b) ed_sau_ok: 30 keepers + 1 ghost with obsolete note/attendance/round -> merges WITHOUT touching keeper metadata!
            #       (c) ed_sau_inc: 30 keepers + 1 ghost + 1 NULL-date incomplete row -> rejected in dry-run too!
            def _seed_saudi_ed(label, pfx, *, with_null_row=False):
                c_s = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES (%s, 'KSA', 'league') RETURNING id", (label,)).fetchone()[0]
                ed_s = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id, native_label) VALUES (%s, 2025, '2025/2026') RETURNING id", (c_s,)).fetchone()[0]
                r1 = self.db.execute("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'R1', 'regular') RETURNING id", (ed_s,)).fetchone()[0]
                r2 = self.db.execute("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'R2', 'regular') RETURNING id", (ed_s,)).fetchone()[0]
                ts = [self.db.execute("INSERT INTO core.teams(name, country_code) VALUES (%s, 'KSA') RETURNING id", (f"{pfx} Club {i}",)).fetchone()[0] for i in range(6)]
                ks = {}
                off = 0
                for i in range(6):
                    for j in range(6):
                        if i == j:
                            continue
                        is_k01 = (i == 0 and j == 1)
                        mid = self.db.execute(
                            "INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,round_id,source) VALUES (%s,2025,%s,'not_started',%s,%s,%s,'pitchapi') RETURNING id",
                            (ed_s, date(2025, 11, 26) + timedelta(days=off % 18), ts[i], ts[j], None if is_k01 else r1),
                        ).fetchone()[0]
                        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','pitchapi',%s,%s,true),('match','opta',%s,%s,true)", (f"m_{pfx}_{i}{j}", mid, f"om_{pfx}_{i}{j}", mid))
                        ks[(i, j)] = mid
                        off += 1
                g1 = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,round_id,note,attendance,source) VALUES (%s,2025,'2025-11-05','postponed',%s,%s,%s,'obsolete abandoned venue note',12345,'pitchapi') RETURNING id", (ed_s, ts[0], ts[1], r2)).fetchone()[0]
                self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','pitchapi',%s,%s,true)", (f"m_{pfx}_g1", g1))
                g2 = None
                if not with_null_row:
                    g2 = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,round_id,source) VALUES (%s,2025,'2025-11-06','postponed',%s,%s,%s,'pitchapi') RETURNING id", (ed_s, ts[1], ts[2], r2)).fetchone()[0]
                    self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','pitchapi',%s,%s,true)", (f"m_{pfx}_g2", g2))
                else:
                    self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,source) VALUES (%s,2025,NULL,'not_started',%s,%s,'pitchapi')", (ed_s, ts[2], ts[3]))
                return ed_s, ks, g1, g2

            ed_sau_race, ks_race, g_race1, g_race2 = _seed_saudi_ed("PN56 Saudi Race", "56sr")
            ed_sau_ok, ks_ok, g_ok1, _g_ok2 = _seed_saudi_ed("PN56 Saudi Ok", "56so")
            ed_sau_inc, _ks_inc, g_inc1, _g_inc2 = _seed_saudi_ed("PN56 Saudi Inc", "56si", with_null_row=True)

            # (2.5) Astra P1 2C Opta withdrawal (1-row partial export rejected) + same known knockout stage differing round_id!
            c_cup56 = self.db.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('PN56 Cup 2C', 'HUN', 'cup') RETURNING id").fetchone()[0]
            ed_cup56 = self.db.execute("INSERT INTO core.competition_seasons(competition_id, season_id, native_label) VALUES (%s, 2025, '2025/2026') RETURNING id", (c_cup56,)).fetchone()[0]
            r_ko_main = self.db.execute("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'Quarter Final', 'knockout') RETURNING id", (ed_cup56,)).fetchone()[0]
            r_ko_alt = self.db.execute("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'Alternate QF Title', 'knockout') RETURNING id", (ed_cup56,)).fetchone()[0]
            d4 = date.today() - timedelta(days=4)
            d3 = date.today() - timedelta(days=3)
            m_c4f = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,round_id,source) VALUES (%s,2025,%s,'finished',%s,%s,2,0,%s,'opta') RETURNING id", (ed_cup56, d3, t_b1, t_b2, r_ko_main)).fetchone()[0]
            m_c4g = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,round_id,source) VALUES (%s,2025,%s,'not_started',%s,%s,%s,'opta') RETURNING id", (ed_cup56, d4, t_b1, t_b2, r_ko_main)).fetchone()[0]
            m_c8f = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,home_score,away_score,round_id,source) VALUES (%s,2025,'2025-08-23','finished',%s,%s,3,0,%s,'opta') RETURNING id", (ed_cup56, t_b3, t_b4, r_ko_main)).fetchone()[0]
            m_c8g = self.db.execute("INSERT INTO core.matches(competition_season_id,season_id,match_date,status,home_team_id,away_team_id,round_id,source) VALUES (%s,2025,'2025-08-22','not_started',%s,%s,%s,'opta') RETURNING id", (ed_cup56, t_b3, t_b4, r_ko_alt)).fetchone()[0]
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','opta','om_56c4f',%s,true),('match','opta','om_56c4g',%s,true),('match','opta','om_56c8f',%s,true),('match','opta','om_56c8g',%s,true)",
                (m_c4f, m_c4g, m_c8f, m_c8g),
            )

        with psycopg.connect(DSN, autocommit=True) as calc_conn, tempfile.TemporaryDirectory() as td:
            calc_conn.execute("SET ROLE vega_calc")
            # Partial 1-row match_id-only parquet -> CANNOT prove withdrawal of 4-day-old m_c4g!
            p_partial_fx = _write_parquet(Path(td), "quarter_results_only.parquet", {"match_id": ["om_56c4f"]})

            self.db.execute("SET ROLE vega_collect")
            try:
                # Dry-run checks: incomplete Saudi edition rejected, same-stage differing-round 2C planned, postponed replacement planned!
                preview = reconcile.repair_duplicate_entities(self.db, calc_conn=calc_conn, dry_run=True, opta_fixtures_path=p_partial_fx)
                self.assertFalse(any(row["dup_mid"] == g_inc1 for row in preview["sample_pitch_dup_matches"]), "Incomplete Saudi edition must be excluded even in dry-run")
                self.assertTrue(any({row["dup_mid"], row["canon_mid"]} == {m_c8g, m_c8f} for row in preview["sample_opta_vs_opta_matches"]))
                self.assertFalse(any({row["dup_mid"], row["canon_mid"]} == {m_c4g, m_c4f} for row in preview["sample_opta_vs_opta_matches"]))
                self.assertTrue(any({row["dup_mid"], row["canon_mid"]} == {m_pp_keep, m_pp_fin} for row in preview["sample_pitch_dup_matches"]))

                # Apply with concurrent archive cup_key, keeper side-correction, and Saudi 33rd-row interleavings!
                orig_exec = reconcile._execute_match_merges
                seeded_races: set[str] = set()

                def _interleave_exec(c, agg, pairs, *args, **opts):
                    with psycopg.connect(DSN, autocommit=True) as other:
                        if any(r[3] == "pitch_rescheduled_ghost" and r[5][2] == ed_sau_race for r in pairs) and "saudi" not in seeded_races:
                            with other.transaction():
                                other.execute("SELECT pg_advisory_xact_lock(hashtextextended('fixture_ed:'||%s::text,0))", (ed_sau_race,))
                                other.execute(
                                    "INSERT INTO core.matches(season_id,competition_season_id,match_date,status,home_team_id,away_team_id,source) SELECT season_id,competition_season_id,NULL,'not_started',home_team_id,away_team_id,'pitchapi' FROM core.matches WHERE id=%s",
                                    (ks_race[(0, 1)],),
                                )
                            seeded_races.add("saudi")
                        if any(r[0] in (m_arch1, m_arch2) or r[1] in (m_arch1, m_arch2) for r in pairs) and "archive" not in seeded_races:
                            other.execute("UPDATE core.competition_seasons SET cup_key='open-matchday:pn56:2025' WHERE id=%s", (ed_arch,))
                            seeded_races.add("archive")
                        if any(r[0] in (m_att1, m_att2) or r[1] in (m_att1, m_att2) for r in pairs) and "keeper_sc" not in seeded_races:
                            other.execute(
                                "INSERT INTO core.team_side_corrections(match_id,season_id,side,from_team,to_team,from_key,to_key,correction,proof_sha256) VALUES (%s,2025,'home',%s,%s,'t_a','t_b','pn56 keeper guard',repeat('a',64))",
                                (m_att1, t_b1, t_b2),
                            )
                            seeded_races.add("keeper_sc")
                    return orig_exec(c, agg, pairs, *args, **opts)

                with patch.object(reconcile, "_execute_match_merges", _interleave_exec):
                    reconcile.repair_duplicate_entities(self.db, calc_conn=calc_conn, dry_run=False, opta_fixtures_path=p_partial_fx)

                self.assertEqual(seeded_races, {"saudi", "archive", "keeper_sc"})
                # P0-4a & P0-4b: Concurrent archive cup_key & keeper side-correction preserved BOTH pairs!
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id=ANY(%s)", ([m_arch1, m_arch2],)).fetchone()[0], 2)
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id=ANY(%s)", ([m_att1, m_att2],)).fetchone()[0], 2)

                # P0-5: Eligible dual-fact 2B merge consolidated into 1 match AND kept ALL distinct shots, understat_shots, & fbref_shots!
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id=ANY(%s)", ([m_sh1, m_sh2],)).fetchone()[0], 1)
                self.assertEqual(
                    [r[0] for r in self.db.execute("SELECT provider_shot_key FROM core.shots WHERE provider_shot_key LIKE 'prov_pn56_%' ORDER BY 1").fetchall()],
                    ["prov_pn56_s1", "prov_pn56_s2"],
                )
                self.assertEqual(
                    [r[0] for r in self.db.execute("SELECT understat_shot_id FROM core.understat_shots WHERE understat_shot_id LIKE 'pn56_%' ORDER BY 1").fetchall()],
                    ["pn56_s1", "pn56_s2"],
                )
                self.assertEqual(
                    [r[0] for r in self.db.execute("SELECT minute FROM core.fbref_shots WHERE fbref_match_key LIKE 'fb_pn56_%' ORDER BY 1").fetchall()],
                    ["31", "67"],
                )

                # Liga 2B negatives: one-team starters AND international_goals pairs survived untouched!
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id=ANY(%s)", ([m_1t1, m_1t2],)).fetchone()[0], 2)
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id=ANY(%s)", ([m_ig1, m_ig2],)).fetchone()[0], 2)

                # Saudi 2A race aborted (both ghosts survive); Saudi 2A clean merged with ZERO metadata copied to keeper!
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id=ANY(%s)", ([g_race1, g_race2],)).fetchone()[0], 2)
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE competition_season_id=%s", (ed_sau_ok,)).fetchone()[0], 30)
                self.assertEqual(
                    self.db.execute("SELECT note, attendance, round_id FROM core.matches WHERE id=%s", (ks_ok[(0, 1)],)).fetchone(),
                    (None, None, None),
                )

                # 2C: partial 1-row export preserved 4-day-old m_c4g; >7d same-stage differing-round merged m_c8g into m_c8f!
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id=ANY(%s)", ([m_c4f, m_c4g],)).fetchone()[0], 2)
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id=ANY(%s)", ([m_c8f, m_c8g],)).fetchone()[0], 1)

                # Postponed replacement: dual-linked postponed keeper absorbed finished PitchAPI replacement!
                self.assertEqual(self.db.execute("SELECT count(*) FROM core.matches WHERE id=ANY(%s)", ([m_pp_keep, m_pp_fin],)).fetchone()[0], 1)
                self.assertEqual(
                    self.db.execute("SELECT status::text, home_score, away_score, match_date FROM core.matches WHERE id=%s", (m_pp_keep,)).fetchone(),
                    ("finished", 3, 1, date(2025, 11, 15)),
                )
            finally:
                self.db.execute("RESET ROLE")

        # =====================================================================
        # BLOCK 3: Store Write Authority, Opta Daily Ingest Locks & Exact Key
        #          Recheck, Global Bio Rec, Legacy Unmerge, Native Handles, CLI
        # =====================================================================
        self.db.execute("SET ROLE vega_collect")
        try:
            store = Store(self.db)
            # (3.1) Store retired player key must NOT overwrite live Bukayo Saka
            p_saka = seed["p_saka"]
            with self.db.transaction():
                self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('player','pitchapi','p_56ret_saka',%s,false)", (p_saka,))
                resolved_saka = store.entity("player", "p_56ret_saka", {"name": "Obsolete Source Profile", "height_cm": 199})
            self.assertEqual(resolved_saka, p_saka)
            self.assertEqual(self.db.execute("SELECT name, height_cm FROM core.players WHERE id=%s", (p_saka,)).fetchone(), ("Bukayo Saka", None))

            # (3.2) Store undated retired final must NOT promote over postponed match, and stale summary must NOT rewind!
            m_ars = seed["m_ars_che"]
            with self.db.transaction():
                self.db.execute("UPDATE core.matches SET match_date='2025-12-02', status='postponed', home_score=NULL, away_score=NULL, first_finished_at=NULL WHERE id=%s", (m_ars,))
                self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','pitchapi','m_56ret_ars',%s,false)", (m_ars,))

            def _save_m(row_dict):
                store.save_matches(SimpleNamespace(rows={"core.matches": [row_dict]}, references=[], unknown_paths=[], coverage="ok"), seed["ed_epl"])

            _save_m({"id": "m_56ret_ars", "status": "finished"})
            self.assertEqual(
                (
                    self.db.execute("SELECT status::text FROM core.matches WHERE id=%s", (m_ars,)).fetchone()[0],
                    self.db.execute("SELECT provider_key FROM core.provider_ids WHERE entity_type='match' AND provider='pitchapi' AND entity_id=%s AND is_current", (m_ars,)).fetchone()[0],
                ),
                ("postponed", "m_ars001"),
            )
            _save_m({"id": "m_ars001", "status": "in_play", "match_date": "2025-09-01"})
            self.assertEqual(
                self.db.execute("SELECT match_date, status::text FROM core.matches WHERE id=%s", (m_ars,)).fetchone(),
                (date(2025, 12, 2), "postponed"),
            )

            # (3.3) Opta daily ingest: retired events/shots blocked by default & exact locked (provider_key, entity_id) recheck in all 4 loaders!
            with tempfile.TemporaryDirectory() as td:
                m_psg = seed["m_psg_roma"]
                with self.db.transaction():
                    self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','opta','om_56ret_psg',%s,false)", (m_psg,))
                    self.db.execute("INSERT INTO ops.family_provenance(match_id,family,provider) VALUES (%s,'events','pitchapi'),(%s,'shots','pitchapi') ON CONFLICT (match_id,family) DO UPDATE SET provider=EXCLUDED.provider", (m_psg, m_psg))
                p_ev = _write_parquet(Path(td), "ev.parquet", {"match_id": ["om_56ret_psg"], "event_type": ["goal"], "minute": [24], "second": [30], "team_id": ["unknown"], "player_id": ["unknown"]})
                p_sh = _write_parquet(Path(td), "sh.parquet", {"match_id": ["om_56ret_psg"], "event_id": ["old_5609"], "minute": [24], "second": [30], "team_id": ["unknown"], "player_id": ["unknown"], "x": [12.0], "y": [13.0]})
                _, n_ev = ingest.load_events(self.db, p_ev)
                _, n_sh = ingest.load_shot_events(self.db, p_sh)
                self.assertEqual((n_ev, n_sh), (0, 0))
                self.assertEqual(
                    self.db.execute("SELECT family::text, provider::text FROM ops.family_provenance WHERE match_id=%s AND family IN ('events','shots') ORDER BY 1", (m_psg,)).fetchall(),
                    [("events", "pitchapi"), ("shots", "pitchapi")],
                )

                # Exact locked (provider_key, entity_id) recheck across load_lineups, load_player_stats, load_xmetrics, load_shot_aggregates
                # PLUS verify load_player_stats holds core.matches lock during _copy_upsert (FOR UPDATE NOWAIT raises LockNotAvailable)!
                t_ars = seed["t_ars"]
                with self.db.transaction():
                    self.db.execute("DELETE FROM core.player_match_stats WHERE season_id=2025 AND match_id=%s", (m_ars,))
                    self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','opta','om_56lock',%s,true),('player','opta','op_56saka',%s,true),('team','opta','ot_56ars',%s,true)", (m_ars, p_saka, t_ars))
                p_st_ok = _write_parquet(Path(td), "st_ok.parquet", {"match_id": ["om_56lock"], "player_id": ["op_56saka"], "team_id": ["ot_56ars"], "player_name": ["Bukayo Saka"], "minsPlayed": [83], "touches": [45], "totalPass": [41]})
                lock_blocked = []
                orig_copy = ingest._copy_upsert

                def _check_match_locked(c, table, *args, **kw):
                    if table == "player_match_stats" and not lock_blocked:
                        with psycopg.connect(DSN, autocommit=True) as other:
                            other.execute("SET ROLE vega_collect")
                            with other.transaction():
                                try:
                                    other.execute("SELECT id FROM core.matches WHERE id=%s FOR UPDATE NOWAIT", (m_ars,))
                                    lock_blocked.append("UNLOCKED_BUG")
                                except psycopg.errors.LockNotAvailable:
                                    lock_blocked.append("LOCKED_OK")
                    return orig_copy(c, table, *args, **kw)

                with patch.object(ingest, "_copy_upsert", _check_match_locked):
                    ingest.load_player_stats(self.db, p_st_ok, {}, set())
                self.assertEqual(lock_blocked, ["LOCKED_OK"], "load_player_stats must lock core.matches FOR NO KEY UPDATE before _copy_upsert")

                # Now rotate om_56_rot{k}_old -> om_56_rot{k}_new right after _opta_effective_match_map returns -> ALL 4 loaders must write 0 rows!
                orig_eff_map = ingest._opta_effective_match_map
                for idx_l, (loader_name, fn_call, pq_name, pq_cols) in enumerate([
                    ("lineups", lambda p: ingest.load_lineups(self.db, p, {}, set()), "rot_lu.parquet", {"match_id": ["om_56rot0_old"], "team_id": ["ot_56ars"], "player_id": ["op_56saka"], "player_name": ["Bukayo Saka"], "team_position": ["home"], "is_starter": [True], "shirt_number": [7]}),
                    ("stats", lambda p: ingest.load_player_stats(self.db, p, {}, set()), "rot_st.parquet", {"match_id": ["om_56rot1_old"], "team_id": ["ot_56ars"], "player_id": ["op_56saka"], "player_name": ["Bukayo Saka"], "minsPlayed": [77], "touches": [30], "totalPass": [20]}),
                    ("xmetrics", lambda p: ingest.load_xmetrics(self.db, p), "rot_xm.parquet", {"match_id": ["om_56rot2_old"], "team_id": ["ot_56ars"], "player_id": ["op_56saka"], "xg": [0.42]}),
                    ("shot_agg", lambda p: ingest.load_shot_aggregates(self.db, p), "rot_sa.parquet", {"match_id": ["om_56rot3_old"], "team_id": ["ot_56ars"], "player_id": ["op_56saka"], "total_shots": [3]}),
                ]):
                    old_k = f"om_56rot{idx_l}_old"
                    new_k = f"om_56rot{idx_l}_new"
                    with self.db.transaction():
                        self.db.execute("UPDATE core.provider_ids SET is_current=false WHERE entity_type='match' AND provider='opta' AND entity_id=%s AND is_current", (m_ars,))
                        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','opta',%s,%s,true)", (old_k, m_ars))
                    p_rot = _write_parquet(Path(td), pq_name, pq_cols)
                    rotated = [False]

                    def _rotate_after_map(c, _old=old_k, _new=new_k, _flag=rotated):
                        res_m = orig_eff_map(c)
                        if not _flag[0]:
                            _flag[0] = True
                            with psycopg.connect(DSN, autocommit=True) as other:
                                other.execute("SET ROLE vega_collect")
                                with other.transaction():
                                    other.execute("SELECT id FROM core.matches WHERE id=%s FOR UPDATE", (m_ars,))
                                    other.execute("UPDATE core.provider_ids SET is_current=false WHERE entity_type='match' AND provider='opta' AND provider_key=%s", (_old,))
                                    other.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','opta',%s,%s,true)", (_new, m_ars))
                        return res_m

                    with patch.object(ingest, "_opta_effective_match_map", _rotate_after_map):
                        _, n_written = fn_call(p_rot)
                    self.assertTrue(rotated[0])
                    self.assertEqual(n_written, 0, f"{loader_name} must verify exact (provider_key, entity_id) is_current under lock")

            # (3.4) Global bio reconciliation: veto contradictory unabbreviated full_name while preserving diminutive nickname (Vitinha -> Vítor)!
            with self.db.transaction():
                p_mam56 = self.db.execute("INSERT INTO core.players(name, birth_date) VALUES ('Mamadou Sangaré', '1998-12-27') RETURNING id").fetchone()[0]
                self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('player','pitchapi','p_56mam_bio',%s,true)", (p_mam56,))
                p_dim56 = self.db.execute("INSERT INTO core.players(name, birth_date) VALUES ('Vitinha', '1999-04-17') RETURNING id").fetchone()[0]
                self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('player','pitchapi','p_56dim_bio',%s,true)", (p_dim56,))
                links_bio, _ = reconcile.reconcile_players_from_bios(
                    self.db,
                    [
                        dict(player_id="op_56_mus_bio", player_name="Mamadou Sangaré", full_name="Mustapha Sangaré", dob=date(1998, 12, 27), country_code=None, height_cm=None),
                        dict(player_id="op_56_dim_bio", player_name="Vitinha", full_name="Vítor Machado Ferreira", dob=date(1999, 4, 17), country_code=None, height_cm=None),
                    ],
                    set(),
                )
            self.assertNotEqual(links_bio.get("op_56_mus_bio"), p_mam56)
            self.assertEqual(links_bio.get("op_56_dim_bio"), p_dim56)

            # (3.5) Legacy unmerge preserves unrelated current & historical Opta keys on canon_pid!
            with self.db.transaction():
                p_bad56 = self.db.execute("INSERT INTO core.players(name) VALUES ('Unrelated Other 56') RETURNING id").fetchone()[0]
                p_can56 = self.db.execute("INSERT INTO core.players(name) VALUES ('Existing Canon 56') RETURNING id").fetchone()[0]
                self.db.execute("UPDATE core.players SET merged_into=%s, updated_at=now() WHERE id=%s", (p_can56, p_bad56))
                self.db.execute(
                    "INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('player','opta','op_56_keep_cur',%s,true),('player','opta','op_56_keep_hist',%s,false)",
                    (p_can56, p_can56),
                )
            reconcile.unmerge_incompatible_merges(self.db, since="2000-01-01")
            self.assertIsNone(self.db.execute("SELECT merged_into FROM core.players WHERE id=%s", (p_bad56,)).fetchone()[0])
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM core.provider_ids WHERE provider_key=ANY(%s)", (["op_56_keep_cur", "op_56_keep_hist"],)).fetchone()[0],
                2,
            )

            # (3.6) Native handle issuance: retired-PitchAPI-only root keeps p_v* across merge AND apply_resolved_reviews preserves p_v*!
            with self.db.transaction():
                p_nat_ret = self.db.execute("INSERT INTO core.players(name) VALUES ('Retired Alias Native 56') RETURNING id").fetchone()[0]
                self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('player','pitchapi','p_56oldnat',%s,false)", (p_nat_ret,))
                p_live_pa = self.db.execute("INSERT INTO core.players(name) VALUES ('Current Pitch Record 56') RETURNING id").fetchone()[0]
                self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('player','pitchapi','p_56livepa',%s,true)", (p_live_pa,))
                p_nat_rev = self.db.execute("INSERT INTO core.players(name) VALUES ('Review Native 56') RETURNING id").fetchone()[0]
                self.db.execute(
                    "INSERT INTO ops.identity_review(entity_type,provider,provider_key,provider_name,reason,status,resolved_entity_id) VALUES ('player','pitchapi','p_56revpa','Review Native 56','manual','linked',%s)",
                    (p_nat_rev,),
                )
            self.db.execute("SET ROLE vega_read")
            h_ret = self.db.execute("SELECT api.public_id('player', %s)", (p_nat_ret,)).fetchone()[0]
            h_rev = self.db.execute("SELECT api.public_id('player', %s)", (p_nat_rev,)).fetchone()[0]
            self.assertEqual(self.db.execute("SELECT api.internal_id('player', %s)", (h_ret,)).fetchone()[0], p_nat_ret)
            self.assertEqual(self.db.execute("SELECT api.internal_id('player', %s)", (h_rev,)).fetchone()[0], p_nat_rev)
            self.db.execute("SET ROLE vega_collect")
            with self.db.transaction():
                with self.db.cursor() as cur:
                    ownership._merge_player_full(cur, p_live_pa, p_nat_ret, [])
            reconcile.apply_resolved_reviews(self.db, "pitchapi")
            self.db.execute("SET ROLE vega_read")
            self.assertEqual(self.db.execute("SELECT api.internal_id('player', %s)", (h_ret,)).fetchone()[0], p_nat_ret)
            self.assertEqual(self.db.execute("SELECT api.internal_id('player', %s)", (h_rev,)).fetchone()[0], p_nat_rev)
            self.db.execute("SET ROLE vega_collect")
        finally:
            self.db.execute("RESET ROLE")

        # (3.7) CLI non-dry-run repair-player-ownership & repair-entities MUST fail fast when conn lacks agg DELETE & no calc-database-url!
        orig_pg_connect = panna_main.psycopg.connect

        def _collect_role_connect(url, *a, **kw):
            c = orig_pg_connect(url, *a, **kw)
            c.execute("SET ROLE vega_collect")
            return c

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("V2_CALC_DATABASE_URL", None)
            with patch.object(panna_main.psycopg, "connect", _collect_role_connect):
                for mode in ("repair-player-ownership", "repair-entities"):
                    try:
                        rc = panna_main.main(["--mode", mode, "--database-url", DSN])
                    except (SystemExit, RuntimeError, PermissionError) as exc:
                        rc = exc.code if isinstance(exc, SystemExit) else 1
                    self.assertNotEqual(rc, 0, f"CLI --mode {mode} without agg DELETE privilege or --calc-database-url must fail fast")


if __name__ == "__main__":
    unittest.main()
