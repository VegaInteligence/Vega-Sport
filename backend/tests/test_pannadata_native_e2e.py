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
                calc_conn.execute(
                    """INSERT INTO agg.match_forecast_log(
                         match_id, season_id, home_win, draw, away_win, home_goals, away_goals, rho,
                         home_elo, away_elo, home_form, away_form, model_version, kickoff_at, first_computed_at, computed_at
                       ) VALUES (
                         %s, 2025, 0.5, 0.3, 0.2, 1.4, 0.9, -0.05, 1600, 1500, 0.1, -0.1, 'v1',
                         '2025-11-15T20:00:00Z', '2025-11-14T12:00:00Z', '2025-11-14T12:00:00Z'
                       )""",
                    (m_los,),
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
                    self.assertEqual(load_match_actions(self.db, p_act_null), (1, 1))
                    self.assertEqual(load_match_actions(self.db, p_act_null), (1, 0))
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


if __name__ == "__main__":
    unittest.main()
