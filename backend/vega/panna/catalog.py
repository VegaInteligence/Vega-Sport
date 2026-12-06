"""PannaData GitHub Releases catalog, season windowing (2021/22+), and column contracts."""

from datetime import date, datetime, timezone
import json
import math
import re
import urllib.request

from ..seasons import sporting_season

REPO = "peteowen1/pannadata"
GITHUB_API = "https://api.github.com"
FIRST_SEASON = 2021
FIRST_DAY = date(2021, 1, 1)

# Releases & exact assets in scope for A + B + C + D (Bloc E models & R .rds binaries excluded).
OPTA_CORE_ASSETS = (
    "opta_fixtures.parquet",
    "opta_players.parquet",
    "squads.parquet",
    "opta_lineups.parquet",
    "opta_events.parquet",
    "opta_shot_events.parquet",
    "opta_shots.parquet",
    "opta_player_stats.parquet",
    "opta_xmetrics_bymatch.parquet",
)
OPTA_EVENTS_RE = re.compile(r"^events_[A-Za-z0-9_]+\.parquet$")
FBREF_ASSETS = (
    "metadata.parquet",
    "summary.parquet",
    "passing.parquet",
    "passing_types.parquet",
    "defense.parquet",
    "possession.parquet",
    "misc.parquet",
    "keeper.parquet",
    "shots.parquet",
)
UNDERSTAT_ASSETS = (
    "understat_metadata.parquet",
    "understat_roster.parquet",
    "understat_shots.parquet",
)

# PN-73 / Residual #1: All 9 FK-free Migration-188 per-match tables carrying team_id
# (invisible to pg_constraint FK discovery in identity.py / uefa.py).
UNINDEXED_MIG188_TEAM_TABLES = (
    "match_actions",
    "opta_lineup_details",
    "opta_player_match_extra",
    "opta_player_xmetrics",
    "opta_shot_aggregates",
    "fbref_player_match_stats",
    "fbref_shots",
    "understat_player_match_stats",
    "understat_shots",
)

# PN-79 / OP-02: Empirically proven linear scale factors from raw Opta [0..100] pitch & goalmouth
# coordinates into Vega's UEFA 105x68m frame (goal width 7.32m centered at y=34.0m, crossbar 2.44m).
OPTA_PITCH_X_SCALE = 105.0 / 100.0
OPTA_PITCH_Y_SCALE = 68.0 / 100.0
OPTA_GOALMOUTH_Y_SCALE = 7.32 / 9.6
OPTA_GOALMOUTH_Z_SCALE = 2.44 / 38.6


def normalize_opta_shot_coords(
    x: float | None,
    y: float | None,
    gy: float | None,
    gz: float | None,
    *,
    thin_feed: bool = False,
) -> tuple[float | None, float | None, float | None, float | None]:
    """Scale raw Opta [0..100] shot pitch & goalmouth coords into Vega's 105x68m frame (PN-79 / OP-02).

    Nulls (0.0, 0.0) thin-feed pitch & goalmouth sentinels and out-of-range coordinates.
    """
    _ = thin_feed  # Kept for explicit call-site clarity; (0.0, 0.0) is never a real shot coordinate.
    out_x = out_y = None
    if (
        x is not None
        and y is not None
        and not (x == 0.0 and y == 0.0)
        and 0.0 <= x <= 100.0
        and 0.0 <= y <= 100.0
    ):
        # Piecewise box-landmark calibration (xg.opta_to_meters): maps Opta penalty spot x=88.5 -> exact 94.0m (11m).
        from ..xg import opta_to_meters
        mx, my = opta_to_meters(x, y)
        out_x = round(mx, 4)
        out_y = round(my, 4)
    out_gy = out_gz = None
    if gy is not None and gz is not None and not (gy == 0.0 and gz == 0.0):
        if 0.0 <= gy <= 100.0:
            out_gy = round(34.0 + (gy - 50.0) * OPTA_GOALMOUTH_Y_SCALE, 4)
        if 0.0 <= gz <= 100.0:
            out_gz = round(gz * OPTA_GOALMOUTH_Z_SCALE, 4)
    elif gy is not None and 0.0 < gy <= 100.0:
        out_gy = round(34.0 + (gy - 50.0) * OPTA_GOALMOUTH_Y_SCALE, 4)
    elif gz is not None and 0.0 < gz <= 100.0:
        out_gz = round(gz * OPTA_GOALMOUTH_Z_SCALE, 4)
    return out_x, out_y, out_gy, out_gz


def infer_opta_shot_period(minute: int | None, *, has_et: bool = False) -> str | None:
    """Infer valid `core.period` enum for an Opta shot (PN-79 / F17).

    Returns None when minute is NULL; keeps 2H stoppage time (>90') as 'second_half'
    unless the parent match actually went to extra time / penalties (`has_et=True`).
    """
    if minute is None:
        return None
    if minute <= 45:
        return "first_half"
    if minute > 90 and has_et:
        return "extra_time"
    return "second_half"

# Opta competition code -> (canonical name, country ISO3 or None, kind, tier, calendar_year, is_national, known PitchAPI aliases)
COMPETITIONS = {
    # Big 5 European Leagues
    "EPL": ("Premier League", "ENG", "league", 1, False, False, ("English Premier League", "Premier League")),
    "La_Liga": ("La Liga", "ESP", "league", 1, False, False, ("LaLiga", "La Liga", "Primera División")),
    "Bundesliga": ("Bundesliga", "GER", "league", 1, False, False, ("Bundesliga", "1. Bundesliga")),
    "Serie_A": ("Serie A", "ITA", "league", 1, False, False, ("Serie A",)),
    "Ligue_1": ("Ligue 1", "FRA", "league", 1, False, False, ("Ligue 1",)),
    # Extended European Leagues
    "Eredivisie": ("Eredivisie", "NED", "league", 1, False, False, ("Eredivisie",)),
    "Primeira_Liga": ("Primeira Liga", "POR", "league", 1, False, False, ("Liga Portugal", "Primeira Liga")),
    "Super_Lig": ("Süper Lig", "TUR", "league", 1, False, False, ("Super Lig", "Süper Lig", "Trendyol Süper Lig")),
    "Championship": ("Championship", "ENG", "league", 2, False, False, ("Championship", "EFL Championship")),
    "League_One": ("League One", "ENG", "league", 3, False, False, ("League One", "EFL League One")),
    "League_Two": ("League Two", "ENG", "league", 4, False, False, ("League Two", "EFL League Two")),
    "Scottish_Premiership": ("Scottish Premiership", "SCO", "league", 1, False, False, ("Premiership", "Scottish Premiership")),
    "Belgian_First_Division": ("First Division A", "BEL", "league", 1, False, False, ("First Division A", "Jupiler Pro League", "Pro League", "Belgian First Division")),
    "Swiss_Super_League": ("Super League", "SUI", "league", 1, False, False, ("Super League", "Swiss Super League")),
    "Austrian_Bundesliga": ("Austrian Bundesliga", "AUT", "league", 1, False, False, ("Bundesliga", "Austrian Bundesliga")),
    "Danish_Superliga": ("Superligaen", "DEN", "league", 1, False, False, ("Superligaen", "Superliga", "Danish Superliga")),
    "Greek_Super_League": ("Super League Greece", "GRE", "league", 1, False, False, ("Super League", "Super League 1", "Greek Super League")),
    "Croatian_HNL": ("HNL", "CRO", "league", 1, False, False, ("HNL", "SuperSport HNL", "1. HNL", "Croatian HNL")),
    "Czech_Liga": ("Czech First League", "CZE", "league", 1, False, False, ("1. Liga", "Chance Liga", "Czech Liga")),
    "Romanian_Liga_I": ("SuperLiga", "ROU", "league", 1, False, False, ("Liga I", "SuperLiga", "Romanian Liga I")),
    "Serbian_Super_Liga": ("Super Liga", "SRB", "league", 1, False, False, ("Super Liga", "Serbian Super Liga")),
    "Slovak_Liga": ("Nike Liga", "SVK", "league", 1, False, False, ("Super Liga", "Niké Liga", "Slovak Liga", "1. liga")),
    "Slovenian_Liga": ("PrvaLiga", "SVN", "league", 1, False, False, ("PrvaLiga", "1. SNL", "Slovenian Liga")),
    "NB_I": ("NB I", "HUN", "league", 1, False, False, ("NB I", "OTP Bank Liga")),
    "Ekstraklasa": ("Ekstraklasa", "POL", "league", 1, False, False, ("Ekstraklasa",)),
    "Ukrainian_Premier_League": ("Ukrainian Premier League", "UKR", "league", 1, False, False, ("Premier League", "Ukrainian Premier League")),
    "Ligat_Haal": ("Ligat Ha'al", "ISR", "league", 1, False, False, ("Ligat Ha'al", "Israeli Premier League")),
    "Allsvenskan": ("Allsvenskan", "SWE", "league", 1, True, False, ("Allsvenskan",)),
    "Eliteserien": ("Eliteserien", "NOR", "league", 1, True, False, ("Eliteserien",)),
    "Veikkausliiga": ("Veikkausliiga", "FIN", "league", 1, True, False, ("Veikkausliiga",)),
    "Icelandic_Premier": ("Besta deild", "ISL", "league", 1, True, False, ("Besta deild", "Besta deild karla", "Icelandic Premier")),
    "Irish_Premier": ("Premier Division", "IRL", "league", 1, True, False, ("Premier Division", "League of Ireland Premier Division", "Irish Premier")),
    "UAE_Pro_League": ("Pro League", "UAE", "league", 1, False, False, ("Pro League", "UAE Pro League")),
    "Ligue_2": ("Ligue 2", "FRA", "league", 2, False, False, ("Ligue 2",)),
    "2_Bundesliga": ("2. Bundesliga", "GER", "league", 2, False, False, ("2. Bundesliga",)),
    "Segunda_Division": ("LaLiga 2", "ESP", "league", 2, False, False, ("LaLiga 2", "Segunda División")),
    "Serie_B": ("Serie B", "ITA", "league", 2, False, False, ("Serie B",)),
    # Americas & Rest of World
    "MLS": ("MLS", "USA", "league", 1, True, False, ("MLS", "Major League Soccer")),
    "Brazilian_Serie_A": ("Brasileirão Série A", "BRA", "league", 1, True, False, ("Serie A", "Série A", "Brasileirão")),
    "Argentine_Liga_Profesional": ("Liga Profesional", "ARG", "league", 1, True, False, ("Liga Profesional", "Primera División")),
    "Liga_MX": ("Liga MX", "MEX", "league", 1, False, False, ("Liga MX",)),
    "Saudi_Pro_League": ("Saudi Pro League", "KSA", "league", 1, False, False, ("Saudi Pro League", "Saudi League", "Pro League")),
    "Saudi_League": ("Saudi Pro League", "KSA", "league", 1, False, False, ("Saudi Pro League", "Saudi League", "Pro League")),
    "J1_League": ("J1 League", "JPN", "league", 1, True, False, ("J1 League",)),
    "K_League_1": ("K League 1", "KOR", "league", 1, True, False, ("K League 1",)),
    "A_League": ("A-League Men", "AUS", "league", 1, False, False, ("A-League", "A-League Men")),
    "WSL": ("Women's Super League", "ENG", "league", 1, False, False, ("WSL", "Women's Super League")),
    # European & Continental Club Cups
    "UCL": ("UEFA Champions League", None, "cup", 1, False, False, ("Champions League", "UEFA Champions League")),
    "UEL": ("UEFA Europa League", None, "cup", 2, False, False, ("Europa League", "UEFA Europa League")),
    "Conference_League": ("UEFA Conference League", None, "cup", 3, False, False, ("Conference League", "UEFA Conference League", "UEFA Europa Conference League")),
    "UEFA_Super_Cup": ("UEFA Super Cup", None, "cup", 1, False, False, ("UEFA Super Cup",)),
    "Club_World_Cup": ("FIFA Club World Cup", None, "cup", 1, True, False, ("Club World Cup", "FIFA Club World Cup")),
    "CONMEBOL_Libertadores": ("Copa Libertadores", None, "cup", 1, True, False, ("Copa Libertadores",)),
    "CONMEBOL_Sudamericana": ("Copa Sudamericana", None, "cup", 2, True, False, ("Copa Sudamericana",)),
    "Concacaf_Champions_Cup": ("CONCACAF Champions Cup", None, "cup", 1, True, False, ("CONCACAF Champions Cup", "CONCACAF Champions League")),
    "CAF_CL": ("CAF Champions League", None, "cup", 1, True, False, ("CAF Champions League",)),
    "AFC_Champions_League_Elite": ("AFC Champions League Elite", None, "cup", 1, False, False, ("AFC Champions League", "AFC Champions League Elite")),
    # Domestic Cups
    "FA_Cup": ("FA Cup", "ENG", "cup", 1, False, False, ("FA Cup",)),
    "EFL_Cup": ("EFL Cup", "ENG", "cup", 2, False, False, ("EFL Cup", "Carabao Cup", "League Cup")),
    "Copa_del_Rey": ("Copa del Rey", "ESP", "cup", 1, False, False, ("Copa del Rey",)),
    "DFB_Pokal": ("DFB-Pokal", "GER", "cup", 1, False, False, ("DFB-Pokal", "DFB Pokal")),
    "Coppa_Italia": ("Coppa Italia", "ITA", "cup", 1, False, False, ("Coppa Italia",)),
    "Coupe_de_France": ("Coupe de France", "FRA", "cup", 1, False, False, ("Coupe de France",)),
    # International Tournaments & Qualifiers
    "World_Cup": ("World Cup", None, "international", 1, False, True, ("World Cup", "FIFA World Cup")),
    "UEFA_Euros": ("UEFA Euro", None, "international", 1, False, True, ("UEFA Euro", "Euro", "European Championship")),
    "UEFA_Nations_League": ("UEFA Nations League", None, "international", 1, False, True, ("UEFA Nations League", "Nations League")),
    "Copa_America": ("Copa America", None, "international", 1, False, True, ("Copa America", "Copa América")),
    "AFCON": ("Africa Cup of Nations", None, "international", 1, False, True, ("Africa Cup of Nations", "AFCON", "CAN")),
    "AFC_Asian_Cup": ("Asian Cup", None, "international", 1, False, True, ("Asian Cup", "AFC Asian Cup")),
    "CONCACAF_Gold_Cup": ("Gold Cup", None, "international", 1, False, True, ("Gold Cup", "CONCACAF Gold Cup")),
    "Intl_Friendlies": ("International Friendlies", None, "international", 2, False, True, ("International Friendlies", "Friendlies")),
    "UEFA_WC_Qualifiers": ("UEFA World Cup Qualifiers", None, "international", 1, False, True, ("World Cup Qualification UEFA",)),
    "UEFA_Euro_Qualifiers": ("UEFA Euro Qualifiers", None, "international", 1, False, True, ("Euro Qualification",)),
    "CONMEBOL_WC_Qualifiers": ("CONMEBOL World Cup Qualifiers", None, "international", 1, False, True, ("World Cup Qualification CONMEBOL",)),
    "CAF_WC_Qualifiers": ("CAF World Cup Qualifiers", None, "international", 1, False, True, ("World Cup Qualification CAF",)),
    "AFC_WC_Qualifiers": ("AFC World Cup Qualifiers", None, "international", 1, False, True, ("World Cup Qualification AFC",)),
    "Concacaf_WC_Qualifiers": ("CONCACAF World Cup Qualifiers", None, "international", 1, False, True, ("World Cup Qualification CONCACAF",)),
    "AFCON_Qualifiers": ("AFCON Qualifiers", None, "international", 1, False, True, ("Africa Cup of Nations Qualification",)),
    "Asian_Cup_Qualifiers": ("Asian Cup Qualifiers", None, "international", 1, False, True, ("Asian Cup Qualification",)),
}

TOURNAMENT_NAMES = {
    "World_Cup": "World Cup",
    "UEFA_Euros": "UEFA Euro",
    "Copa_America": "Copa America",
    "CONCACAF_Gold_Cup": "Gold Cup",
    "AFCON": "Africa Cup of Nations",
    "AFC_Asian_Cup": "Asian Cup",
    "Club_World_Cup": "Club World Cup",
}
DATED_COMPETITIONS = frozenset({
    "AFCON_Qualifiers", "AFC_WC_Qualifiers", "Asian_Cup_Qualifiers", "CAF_WC_Qualifiers",
    "CONMEBOL_WC_Qualifiers", "Concacaf_WC_Qualifiers", "UEFA_Euro_Qualifiers",
    "UEFA_WC_Qualifiers", "Intl_Friendlies",
})
DATED_NAME_RE = re.compile(r"qualif|friendl", re.I)

# FBref & Understat league code -> Opta competition code
FBREF_LEAGUE_TO_OPTA = {
    "ENG": "EPL", "ESP": "La_Liga", "GER": "Bundesliga", "ITA": "Serie_A", "FRA": "Ligue_1",
    "UCL": "UCL", "UEL": "UEL", "UECL": "Conference_League", "FA_CUP": "FA_Cup", "EFL_CUP": "EFL_Cup",
    "NED": "Eredivisie", "POR": "Primeira_Liga", "ENG2": "Championship", "BRA": "Brazilian_Serie_A",
    "MEX": "Liga_MX", "USA": "MLS", "BEL": "Belgian_First_Division", "WC": "World_Cup", "EURO": "UEFA_Euros",
}
UNDERSTAT_LEAGUE_TO_OPTA = {
    "EPL": "EPL", "ENG": "EPL", "La_Liga": "La_Liga", "La_liga": "La_Liga", "ESP": "La_Liga",
    "Bundesliga": "Bundesliga", "GER": "Bundesliga", "Serie_A": "Serie_A", "ITA": "Serie_A",
    "Ligue_1": "Ligue_1", "FRA": "Ligue_1", "RFPL": "Russian_Premier_League",
}

# Opta player_stats camelCase -> Vega core.player_match_stats columns
OPTA_TO_PLAYER_STATS = {
    "minsPlayed": "minutes_played",
    "goals": "goals",
    "goalAssist": "assists",
    "ownGoals": "own_goals",
    "totalScoringAtt": "total_shots",
    "ontargetScoringAtt": "shots_on_target",
    "shotOffTarget": "shots_off_target",
    "blockedScoringAtt": "blocked_shots",
    "hitWoodwork": "shots_woodwork",
    "bigChanceCreated": "big_chances_created",
    "bigChanceMissed": "big_chances_missed",
    "penaltyWon": "penalties_won",
    "attPenMiss": "penalties_missed",
    "accuratePass": "accurate_passes",
    "totalPass": "accurate_passes_total",
    # PN-38: Do NOT map totalFinalThirdPasses -> passes_into_final_third (passes *in* vs *into* final third).
    "totalAttAssist": "chances_created",
    "totalCross": "crosses",
    "accurateCross": "accurate_crosses",
    "accurateLongBalls": "long_balls_accurate",
    "totalLongBalls": "long_balls_total",
    "cornerTaken": "corners",
    "totalThrows": "throw_ins",
    "touches": "touches",
    "touchesInOppBox": "touches_opp_box",
    "wonContest": "dribbles_succeeded",
    "totalContest": "dribbles_total",
    "dispossessed": "dispossessed",
    "totalOffside": "offsides",
    "wasFouled": "was_fouled",
    "totalTackle": "tackles",
    "lastManTackle": "last_man_tackles",
    "interception": "interceptions",
    "totalClearance": "clearances",
    "headClearance": "headed_clearances",
    "clearanceOffLine": "clearances_off_line",
    "outfielderBlock": "shot_blocks",
    "ballRecovery": "recoveries",
    "challengeLost": "dribbled_past",
    "errorLeadToGoal": "errors_led_to_goal",
    "penaltyConceded": "penalties_conceded",
    "fouls": "fouls",
    "duelWon": "duels_won",
    "duelLost": "duels_lost",
    "aerialWon": "aerials_won",
    "saves": "saves",
    "savedIbox": "saves_inside_box",
    "divingSave": "diving_saves",
    "totalHighClaim": "high_claims",
    "punches": "punches",
    "accurateKeeperSweeper": "sweeper_actions",
    "goalsConceded": "goals_conceded",
    "penaltySave": "penalties_saved",
}

# PN-38: Counting columns that Opta omits as NULL in opta_player_stats.parquet when count == 0.
# For played appearances (minutes_played > 0 and touches is not None), store 0 to match PitchAPI calibration.
OPTA_OUTFIELD_ZERO_COLS = frozenset({
    "goals", "assists", "own_goals", "total_shots", "shots_on_target", "shots_off_target",
    "blocked_shots", "shots_woodwork", "big_chances_created", "big_chances_missed",
    "penalties_won", "penalties_missed", "chances_created", "crosses", "accurate_crosses",
    "accurate_crosses_total", "long_balls_accurate", "long_balls_total", "corners", "throw_ins",
    "touches_opp_box", "dribbles_succeeded", "dribbles_total", "dispossessed", "offsides",
    "was_fouled", "tackles", "last_man_tackles", "interceptions", "clearances",
    "headed_clearances", "clearances_off_line", "shot_blocks", "recoveries", "dribbled_past",
    "errors_led_to_goal", "penalties_conceded", "fouls", "duels_won", "duels_lost",
    "aerials_won", "aerials_total", "ground_duels_won", "ground_duels_total", "defensive_actions",
})
OPTA_GK_ZERO_COLS = frozenset({
    "saves", "saves_inside_box", "diving_saves", "high_claims", "punches",
    "sweeper_actions", "goals_conceded", "penalties_saved",
})

OPTA_PLAYER_STATS_HEADER = frozenset({
    "match_id", "match_date", "match_description", "player_id", "player_name",
    "first_name", "last_name", "shirt_number", "position", "position_side",
    "formation_place", "formationPlace", "team_id", "team_name", "team_position",
    "team_formation", "home_score", "away_score", "competition", "season",
    "dob_raw", "sub_position", "captain", "known_name", "short_first_name", "short_last_name",
})

# Opta position slot -> Vega core.players / lineup_players position_id (starters: slot > 3)
# PC-2 (GH #401): Default defender is centre_back (35) and wing back is full_back (51, group 'D').
# Prefer opta_position_id(position, position_side, sub_position, formation) whenever side/formation exist.
OPTA_POSITION_ID = {
    "goalkeeper": 11,
    "defender": 35,
    "wing back": 51,
    "defensive midfielder": 65,
    "midfielder": 75,
    "attacking midfielder": 85,
    "striker": 105,
    "forward": 105,
}
# Opta substitute sub_position -> PitchAPI/Vega substitute line codes (0=GK, 1=DEF, 2=MID, 3=FWD/ATT; <= 3)
# PC-2 (GH #401): attacking midfielder maps to 3 ('O'), matching starter 85 ('O') in core.position_group().
OPTA_SUB_POSITION_ID = {
    "goalkeeper": 0,
    "defender": 1,
    "wing back": 1,
    "defensive midfielder": 2,
    "midfielder": 2,
    "attacking midfielder": 3,
    "striker": 3,
    "forward": 3,
}


def parse_formation(formation: str | None) -> list[int]:
    """Parse dashed ('4-2-3-1') or compact ('4231', '41212', '343') formations into positive line counts summing to 10."""
    raw = (formation or "").strip()
    if not raw:
        return []
    if "-" in raw:
        parts = raw.split("-")
        if 3 <= len(parts) <= 5 and all(len(p) == 1 and "1" <= p <= "9" for p in parts):
            lines = [int(p) for p in parts]
            return lines if sum(lines) == 10 else []
        return []
    if 3 <= len(raw) <= 5 and all("1" <= ch <= "9" for ch in raw):
        lines = [int(ch) for ch in raw]
        return lines if sum(lines) == 10 else []
    return []


def opta_position_id(
    position: str | None,
    position_side: str | None = None,
    sub_position: str | None = None,
    formation: str | None = None,
) -> int | None:
    """Decode Opta (position, position_side, sub_position, formation) into a canonical Vega position_id.

    Mirrors SQL core.opta_position_id() (Migration 203 / 211) so power.role_of(),
    level._winger_slot(), level.centre_back_slot() and core.position_group() classify Opta-only
    lineups identically to PitchAPI tactical slots.
    """
    p = (position or "").strip().lower()
    if not p:
        return None
    s = (position_side or "").strip().lower()
    sp = (sub_position or "").strip().lower()
    if p == "substitute":
        return OPTA_SUB_POSITION_ID.get(sp)
    lines = parse_formation(formation)
    back_three = bool(lines) and lines[0] == 3
    wide_mid = bool(lines) and (lines[1] >= 4 or (len(lines) >= 3 and lines[1] == 1 and lines[2] >= 4))
    two_front = bool(lines) and lines[-1] == 2

    if p == "goalkeeper":
        return 11
    if p == "defender":
        if s in ("left/centre", "centre/left"):
            return 34
        if s in ("centre/right", "right/centre"):
            return 36
        if back_three:
            return 34 if s == "left" else 36 if s == "right" else 35
        if s == "left":
            return 32
        if s == "right":
            return 38
        return 35
    if p == "wing back":
        return 59 if s == "right" else 51
    if p == "defensive midfielder":
        return 64 if s == "left" else 66 if s == "right" else 65
    if p == "midfielder":
        if wide_mid and s == "left":
            return 72
        if wide_mid and s == "right":
            return 78
        if s == "left":
            return 74
        if s == "right":
            return 76
        return 75
    if p == "attacking midfielder":
        if s == "left":
            return 92
        if s == "right":
            return 98
        return 85
    if p in ("striker", "forward"):
        if not two_front and s == "left":
            return 102
        if not two_front and s == "right":
            return 108
        return 105
    return None


def normalize_opta_own_goal_teams(
    events: list[tuple],
    home_id: int | None,
    away_id: int | None,
    home_score: int | None,
    away_score: int | None,
) -> list[tuple]:
    """Ensure own-goal event rows carry the credited team (Vega 132_match_scoring contract).

    Each event tuple has layout (sort_min, second, vtid, ev_type, minute, period, pid, rel, is_og, is_pen, ev_id).
    If non-shootout goal counts already match (home_score, away_score), leave untouched.
    If flipping is_og team_id (home <-> away) makes the counts match (home_score, away_score), flip them.
    """
    if home_id is None or away_id is None or home_score is None or away_score is None:
        return events
    if not any(e[3] == "goal" and e[8] and e[5] != "penalties" for e in events):
        return events
    as_is = [0, 0]
    flipped = [0, 0]
    for e in events:
        if e[3] != "goal" or e[5] == "penalties":
            continue
        vtid, is_og = e[2], bool(e[8])
        if vtid == home_id:
            as_is[0] += 1
            flipped[1 if is_og else 0] += 1
        elif vtid == away_id:
            as_is[1] += 1
            flipped[0 if is_og else 1] += 1
    target = [int(home_score), int(away_score)]
    if as_is == target or flipped != target:
        return events
    out = []
    for e in events:
        if e[3] == "goal" and e[8] and e[5] != "penalties" and e[2] in (home_id, away_id):
            new_tid = away_id if e[2] == home_id else home_id
            out.append((e[0], e[1], new_tid, *e[3:]))
        else:
            out.append(e)
    return out

# Nationality text/ISO2 -> ISO3 (best-effort normalization for opta_players.nationality)
COUNTRY_NAME_TO_ISO3 = {
    "england": "ENG", "france": "FRA", "spain": "ESP", "germany": "GER", "italy": "ITA",
    "portugal": "POR", "netherlands": "NED", "belgium": "BEL", "brazil": "BRA", "argentina": "ARG",
    "scotland": "SCO", "wales": "WAL", "ireland": "IRL", "republic of ireland": "IRL",
    "northern ireland": "NIR", "switzerland": "SUI", "austria": "AUT", "denmark": "DEN",
    "sweden": "SWE", "norway": "NOR", "finland": "FIN", "poland": "POL", "croatia": "CRO",
    "serbia": "SRB", "czech republic": "CZE", "czechia": "CZE", "turkey": "TUR", "turkiye": "TUR",
    "greece": "GRE", "ukraine": "UKR", "romania": "ROU", "hungary": "HUN", "slovakia": "SVK",
    "slovenia": "SVN", "bulgaria": "BUL", "iceland": "ISL", "israel": "ISR", "russia": "RUS",
    "usa": "USA", "united states": "USA", "canada": "CAN", "mexico": "MEX", "colombia": "COL",
    "uruguay": "URU", "chile": "CHL", "ecuador": "ECU", "peru": "PER", "paraguay": "PAR",
    "venezuela": "VEN", "bolivia": "BOL", "japan": "JPN", "south korea": "KOR", "korea republic": "KOR",
    "australia": "AUS", "saudi arabia": "KSA", "morocco": "MAR", "senegal": "SEN", "nigeria": "NGA",
    "egypt": "EGY", "algeria": "ALG", "tunisia": "TUN", "cameroon": "CMR", "ghana": "GHA",
    "ivory coast": "CIV", "cote d'ivoire": "CIV", "mali": "MLI", "guinea": "GUI", "south africa": "RSA",
}


def camel_to_snake(name: str) -> str:
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name).lower()


def normalize_country_code(raw) -> str | None:
    if not raw or not isinstance(raw, str):
        return None
    val = raw.strip()
    if not val:
        return None
    if len(val) == 3 and val.isalpha():
        return val.upper()
    return COUNTRY_NAME_TO_ISO3.get(val.lower())


def parse_date(raw) -> date | None:
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    text = str(raw).strip()
    if not text or text.lower() in ("nan", "nat", "none", "null"):
        return None
    text = text[:10]
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def safe_int(val, *, lo: int | None = None, hi: int | None = None, strict_exact: bool = False) -> int | None:
    if val is None:
        return None
    if isinstance(val, bool):
        return int(val)
    if isinstance(val, int):
        out = val
    elif isinstance(val, float):
        if not math.isfinite(val):
            return None
        if strict_exact and not val.is_integer():
            raise ValueError(f"LOSSY_INT_CONVERSION: {val}")
        out = int(round(val))
    else:
        s = str(val).strip()
        if not s or s.lower() in ("nan", "none", "null", "na", ""):
            return None
        try:
            f = float(s)
        except ValueError:
            return None
        if not math.isfinite(f):
            return None
        if strict_exact and not f.is_integer():
            raise ValueError(f"LOSSY_INT_CONVERSION: {s}")
        out = int(round(f))
    if lo is not None and out < lo:
        return None
    if hi is not None and out > hi:
        return None
    return out


def safe_smallint(val, *, strict_exact: bool = False) -> int | None:
    return safe_int(val, lo=-32768, hi=32767, strict_exact=strict_exact)


def safe_bigint(val, *, strict_exact: bool = False) -> int | None:
    return safe_int(val, lo=-(1 << 63), hi=(1 << 63) - 1, strict_exact=strict_exact)


def safe_real(val) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f):
        return None
    return f


def safe_str(val) -> str | None:
    if val is None:
        return None
    if isinstance(val, float) and not math.isfinite(val):
        return None
    s = str(val).strip()
    if not s or s.lower() in ("nan", "none", "null", "na"):
        return None
    return s


def competition_meta(code: str) -> tuple[str, str | None, str, int, bool, bool, tuple[str, ...]]:
    """Return (name, country_code, kind, tier, calendar_year, is_national, aliases)."""
    if code in COMPETITIONS:
        return COMPETITIONS[code]
    human = code.replace("_", " ").strip()
    is_nat = bool(DATED_NAME_RE.search(code) or "world_cup" in code.lower() or "nations" in code.lower())
    kind = "international" if is_nat else ("cup" if "cup" in code.lower() or "pokal" in code.lower() or "copa" in code.lower() or "coupe" in code.lower() or "trophee" in code.lower() else "league")
    return (human, None, kind, 3, False, is_nat, (human,))


def resolve_season_id(competition: str | None, season_raw: str | None, match_day: date | None = None) -> int | None:
    """Resolve Vega season_id (starting year, e.g. 2021 for 2021/2022) or None if before 2021/2022."""
    comp = (competition or "").strip()
    raw = (str(season_raw or "")).strip()
    if comp in DATED_COMPETITIONS or DATED_NAME_RE.search(comp):
        if match_day is None:
            return None
        if match_day < FIRST_DAY:
            return None
        sid = match_day.year if match_day.month >= 7 else match_day.year - 1
        return sid if sid >= FIRST_SEASON else None

    # Normalize "2024-2025" -> "2024/2025", "2022 Qatar" -> "2022"
    m_split = re.match(r"^([12]\d{3})[-/]([12]\d{3})$", raw)
    if m_split:
        y1, y2 = int(m_split.group(1)), int(m_split.group(2))
        if y2 == y1 + 1:
            return y1 if y1 >= FIRST_SEASON else None
    m_year = re.match(r"^([12]\d{3})(?:\s.*)?$", raw)
    if m_year:
        y = m_year.group(1)
        t_name = TOURNAMENT_NAMES.get(comp)
        label = sporting_season(y, league_name=t_name)
        if label:
            sid = int(label.split("/")[0])
            return sid if sid >= FIRST_SEASON else None

    # Fallback on match_date when season label is malformed
    if match_day is not None and match_day >= FIRST_DAY:
        sid = match_day.year if match_day.month >= 7 else match_day.year - 1
        return sid if sid >= FIRST_SEASON else None
    return None


def classify_asset(release_tag: str, name: str) -> str | None:
    """Return handler key if asset belongs to A+B+C+D scope, else None (skip Bloc E / R binaries)."""
    if release_tag == "opta-latest":
        if name in OPTA_CORE_ASSETS:
            return name.removesuffix(".parquet")
        if OPTA_EVENTS_RE.fullmatch(name):
            return "opta_match_actions"
        return None
    if release_tag == "fbref-latest" and name in FBREF_ASSETS:
        return f"fbref_{name.removesuffix('.parquet')}"
    if release_tag == "understat-latest" and name in UNDERSTAT_ASSETS:
        return name.removesuffix(".parquet")
    return None


def asset_sort_key(asset: dict) -> tuple[int, str]:
    """Deterministic processing order: fixtures -> players/squads -> lineups -> events/shots -> stats -> xmetrics -> actions -> fbref -> understat."""
    tag = asset["release_tag"]
    name = asset["name"]
    order = {
        ("opta-latest", "opta_fixtures.parquet"): 10,
        ("opta-latest", "opta_players.parquet"): 20,
        ("opta-latest", "squads.parquet"): 25,
        ("opta-latest", "opta_lineups.parquet"): 30,
        ("opta-latest", "opta_events.parquet"): 40,
        ("opta-latest", "opta_shot_events.parquet"): 50,
        ("opta-latest", "opta_shots.parquet"): 55,
        ("opta-latest", "opta_player_stats.parquet"): 60,
        ("opta-latest", "opta_xmetrics_bymatch.parquet"): 70,
        ("fbref-latest", "metadata.parquet"): 200,
        ("fbref-latest", "summary.parquet"): 210,
        ("fbref-latest", "passing.parquet"): 220,
        ("fbref-latest", "passing_types.parquet"): 225,
        ("fbref-latest", "defense.parquet"): 230,
        ("fbref-latest", "possession.parquet"): 240,
        ("fbref-latest", "misc.parquet"): 250,
        ("fbref-latest", "keeper.parquet"): 260,
        ("fbref-latest", "shots.parquet"): 270,
        ("understat-latest", "understat_metadata.parquet"): 300,
        ("understat-latest", "understat_roster.parquet"): 310,
        ("understat-latest", "understat_shots.parquet"): 320,
    }
    if (tag, name) in order:
        return (order[(tag, name)], name)
    if tag == "opta-latest" and OPTA_EVENTS_RE.fullmatch(name):
        return (100, name)
    return (999, name)


def discover_github_assets(token: str | None = None, releases: tuple[str, ...] = ("opta-latest", "fbref-latest", "understat-latest")) -> list[dict]:
    """Fetch release metadata from GitHub API and return A+B+C+D assets in dependency order."""
    headers = {"User-Agent": "vega-sport-panna-sync", "Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    found = []
    for tag in releases:
        url = f"{GITHUB_API}/repos/{REPO}/releases/tags/{tag}"
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=30) as resp:
            rel = json.loads(resp.read().decode("utf-8"))
        for a in rel.get("assets", []):
            name = a.get("name", "")
            if classify_asset(tag, name) is None:
                continue
            raw_d = (a.get("digest") or "").strip()
            digest = raw_d or None
            found.append({
                "release_tag": tag,
                "name": name,
                "size": int(a.get("size") or 0),
                "updated_at": a.get("updated_at"),
                "sha256": digest,
                "url": a.get("browser_download_url"),
            })
    found.sort(key=asset_sort_key)
    return found
