"""The Ballon d'Or race on the Score Vega v9.1 with the three criteria, stage 1 (issue #105,
docs/calculs/09-audit-2026-11/FAILURE_MODES.md §60, docs/calculs/10-score-vega-v9/04).

The owner's weights: individual performance 60 %, collective performances and trophies 30 %,
class and fair play 10 %. Stage 1 computes the race and stores it beside the v8 race
(power.award_race, agg.player_award_ranking, /api/rankings/power?kind=players), which it never
writes; the new race is served by its own reads (/api/rankings/award).

- I, the individual part: the award year's v9.1 level alone (no year before), each match's block
  values times its stakes, the national teams' matches included (level.read(..., stakes=)).
- C, the collective part: Σ share × value over the player's honours of the year (league,
  national cup, international competition), one per player, team and edition.
- F, fair play: minus the FIFA team conduct points per 90 of his covered matches, pulled to his
  position's mean by CARD_PRIOR_MINUTES.
- z_I and z_F over the year's men's reference players (eligible, linked), z_F within ± Z_CAP; z_C = k × C,
  k = mean of the SCALE_TOP highest z_I / mean of the SCALE_TOP highest C of the ranked players (§60.3, stage 1.1;
  a year that is not its own reference takes its reference year's k); B = 0.6 z_I + 0.3 z_C + 0.1 z_F; A = μ_I + σ_I B / 0.6; score on the level's curve around the
  median I of the year's reference players.

write() runs inside power.refresh_players' write transaction; refresh() computes C, F, the z and
the race again from the stored rows without reading a match; reread() reads the honours and the
cards again (results and events, not the player statistics), then stores; due() lists the years
whose editions changed after their race; stale() the years whose race is missing or out of date.
"""

from collections import defaultdict
from datetime import date
from hashlib import sha256
from math import exp, log, sqrt
import re

from . import elo_v2, level, power, unified_engine

AWARD_VERSION = "vega-award-v3"  # a race of another version is computed again (stale)
COMPATIBLE_INDIVIDUAL_VERSIONS = frozenset({AWARD_VERSION})
WEIGHTS = {"individual": 0.6, "collective": 0.3, "fair_play": 0.1}
Z_CAP = 4.0  # standard deviations, for z_F
REPLACEMENT_RATE = -6.0  # fixed global replacement level in Elo points per 90 minutes (reduced from -12 to remove minutes subsidy)
GK_VOR_SCALE_DEFAULT = 35.0  # fallback Elo-per-dampened-GP multiplier matched to outfield match-VOR SD
GK_VOR_SCALE_BOUNDS = (15.0, 60.0)  # bounds on empirically matched goalkeeper match-VOR scale K_gk
MIN_BLOCK_WEIGHT_SHARE = 0.50  # minimum fraction of position price weight required to rescale partial match blocks
COLLECTIVE_SCALE_C = 1.00  # concave saturation scale: C* = 1 - exp(-H / c) in [0, 1); 1 World Cup = 1 - 1/e = 0.632
INDIVIDUAL_CENTER_Z = 1.5  # tail-calibrated logistic center so +3..+5 SD candidates stay clearly separated
INDIVIDUAL_SCALE_Z = 1.8
FAIR_PLAY_SCALE_Z = 1.8
SCALE_TOP = 30  # retained for diagnostic metadata
NATIONAL_CUP_COUNTRIES = ("ENG", "ESP", "GER", "ITA", "FRA")  # legacy reference list; v2 auto-weights every national cup by top-flight league factor
LEAGUE_VALUE = 0.50  # a top division's title, its factor 1 and the season complete
CUP_VALUE = 0.10  # a national cup won, its factor 1 (country top-flight)
LEAGUE_SCALE = 240.0  # smooth Gaussian Elo scale for domestic league_factor: exp(-((gap / 240)^2))
LEAGUE_RANKS = {1: 1.0, 2: 0.4, 3: 0.2, 4: 0.1}  # a league's value by final rank; any other rank 0
ROUNDS = ("round_of_16", "quarter_final", "semi_final", "final", "winner")  # the best last
ROUND_VALUE = {"winner": 1.0, "final": 0.6, "semi_final": 0.4, "quarter_final": 0.25, "round_of_16": 0.15}
# Dedicated national-cup stage schedule (Ballon d'Or v3, 02-ballon-dor.md §3.A):
# quarter-finals and earlier receive 0.0 (no free credit for early rounds vs amateur/lower-tier clubs).
ROUND_VALUE_NATIONAL_CUP = {"winner": 1.0, "final": 0.35, "semi_final": 0.10}
TOP_RIVALS_COUNT = 3
DEFAULT_MAX_RIVALS_ELO = 1920.0
B2B_MIN_SHARE = 0.15
B2B_FULL_SHARE = 0.50
B2B_MAX_BONUS = 0.15
TOP_PRESTIGE = 1.30  # legacy prestige normalization anchor (decoupled from power.PRESTIGE)
CARD_PRIOR_MINUTES = 900  # minutes of the position's mean a player's card rate is pulled with
NATIONAL_MATCHES = True  # the national teams' matches enter I, with their stakes
NATIONAL_PROXY_SHARE = 0.0  # v2: no blind 50% participation gift without verified minutes
KEEPER_IN_RACE = False  # a keeper not measured (level.keeper_measured) is computed, not ranked
LEAGUE, NATIONAL_CUP, INTERNATIONAL = "league", "national_cup", "international"

# Award v3 canonical competition-family trophy values (0..1, decoupled from power.PRESTIGE match stakes).
COMPETITION_VALUE = {
    # National teams
    "world_cup": 1.00,
    "euro": 0.75,
    "copa_america": 0.55,
    "afcon": 0.35,
    "asian_cup": 0.22,
    "gold_cup": 0.20,
    "nations_league": 0.15,
    # International club competitions
    "champions_league": 0.78,
    "europa_league": 0.36,
    "club_world_cup": 0.36,           # 32-team expanded FIFA Club World Cup (award year >= 2024, i.e. 2025+)
    "copa_libertadores": 0.32,
    "conference_league": 0.20,
    "caf_champions_league": 0.16,
    "afc_champions_league": 0.16,
    "copa_sudamericana": 0.14,
    "concacaf_champions": 0.12,
    "club_world_cup_legacy": 0.12,    # Pre-2025 7-team Club World Cup & annual FIFA Intercontinental Cup
}

# Explicitly excluded competitions (single-match supercups, qualifiers, friendlies): value 0.0, never national cups.
EXCLUDED_FAMILIES = frozenset({
    "uefa_super_cup",
    "super_cup",
    "community_shield",
    "trophee_des_champions",
    "supercopa",
    "supercoppa",
    "dfl_supercup",
    "recopa_sudamericana",
    "finalissima",
    "qualifiers",
    "friendlies",
})

PITCHAPI_FAMILY = {
    "l_1XLtP0": "world_cup",
    "l_0bfbkO": "champions_league",
    "l_38d9HA": "europa_league",
    "l_2WZ2tt": "conference_league",
}

OPTA_FAMILY = {
    "World_Cup": "world_cup",
    "FIFA_World_Cup": "world_cup",
    "UEFA_Euros": "euro",
    "Copa_America": "copa_america",
    "AFCON": "afcon",
    "AFC_Asian_Cup": "asian_cup",
    "CONCACAF_Gold_Cup": "gold_cup",
    "UCL": "champions_league",
    "UEFA_Champions_League": "champions_league",
    "Club_World_Cup": "club_world_cup",
    "Intercontinental_Cup": "club_world_cup_legacy",
    "CONMEBOL_Libertadores": "copa_libertadores",
    "Copa_Libertadores": "copa_libertadores",
    "AFC_Champions_League_Elite": "afc_champions_league",
    "CAF_CL": "caf_champions_league",
    "CAF_Champions_League": "caf_champions_league",
    "Concacaf_Champions_Cup": "concacaf_champions",
    "CONCACAF_Champions_Cup": "concacaf_champions",
    "UEL": "europa_league",
    "UEFA_Europa_League": "europa_league",
    "CONMEBOL_Sudamericana": "copa_sudamericana",
    "UEFA_Nations_League": "nations_league",
    "Conference_League": "conference_league",
    "UEFA_Conference_League": "conference_league",
    "UEFA_Super_Cup": "uefa_super_cup",
    "Finalissima": "finalissima",
    "Intl_Friendlies": "friendlies",
}

CUP_FAMILY = {
    "world-cup-history": "world_cup",
    "euro": "euro",
    "copa-america": "copa_america",
    "afcon": "afcon",
    "asian-cup": "asian_cup",
    "gold-cup": "gold_cup",
    "nations-league": "nations_league",
    "club-world-cup": "club_world_cup",
    "UEFA_1_champions-league": "champions_league",
    "UEFA_1_europa-league": "europa_league",
    "UEFA_1_conference-league": "conference_league",
    "copa-libertadores": "copa_libertadores",
    "copa-sudamericana": "copa_sudamericana",
    "caf-champions-league": "caf_champions_league",
    "afc-champions-league": "afc_champions_league",
    "concacaf-champions": "concacaf_champions",
}

_SUPERCUP_NAME_RULES = (
    (re.compile(r"\buefa\s+super\s*cup\b", re.I), "uefa_super_cup"),
    (re.compile(r"\bcommunity\s+shield\b", re.I), "community_shield"),
    (re.compile(r"troph[eé]e\s+des\s+champions", re.I), "trophee_des_champions"),
    (re.compile(r"\bjohan\s+cru(?:ij|y)ff\s+(?:schaal|shield)\b", re.I), "super_cup"),
    (re.compile(r"\bsuperta[cç]a\b", re.I), "super_cup"),
    (re.compile(r"\bs[uü]per\s+kupa\b", re.I), "super_cup"),
    (re.compile(r"\btrofeo\s+de\s+campeones\b", re.I), "super_cup"),
    (re.compile(r"\bsupercopa\b", re.I), "supercopa"),
    (re.compile(r"\bsupercoppa\b", re.I), "supercoppa"),
    (re.compile(r"\bdfl[- ]?supercup\b", re.I), "dfl_supercup"),
    (re.compile(r"\brecopa\b", re.I), "recopa_sudamericana"),
    (re.compile(r"\bfinalissima\b", re.I), "finalissima"),
    (re.compile(r"\bsuper\s*cup\b|\bsupercup\b|\bsupercoupe\b", re.I), "super_cup"),
)
_FIFA_INTERCONTINENTAL_RE = re.compile(r"\bfifa\s+intercontinental\s+cup\b", re.I)
_QUALIFIER_RE = re.compile(r"qualif", re.I)
_FRIENDLY_RE = re.compile(r"friendl", re.I)
_INDIVIDUAL_SETTINGS_KEYS = (
    "individual_mode",
    "partial_block_imputation",
    "stationary_group_tau",
    "replacement_rate",
    "gk_vor_scale_default",
    "gk_vor_scale_bounds",
    "min_block_weight_share",
    "national_matches",
    "level_version",
)

# Derived legacy prestige map for Opta tournament keys (for backwards-compatible introspection;
# award v2.2 scoring always uses canonical COMPETITION_VALUE[family] directly).
OPTA_PRESTIGE = {
    key: round(1.0 + 0.30 * COMPETITION_VALUE[fam], 4)
    for key, fam in OPTA_FAMILY.items()
    if fam in COMPETITION_VALUE
}
_CONTINENTAL_CODES = frozenset({"INT", "EUR", "SAM", "NAM", "AFR", "ASI", "OCE"})


def settings():
    """The settings a run keeps (agg.award_runs.settings) and stale() compares, read from the
    tables above each time: a table changed is a race to compute again."""
    return {
        "weights": dict(WEIGHTS),
        "z_cap": Z_CAP,
        "collective_scale": "concave_bounded",
        "collective_scale_c": COLLECTIVE_SCALE_C,
        "individual_mode": "stationary_v3",
        "partial_block_imputation": "zero",
        "stationary_group_tau": True,
        "replacement_rate": REPLACEMENT_RATE,
        "gk_vor_scale_default": GK_VOR_SCALE_DEFAULT,
        "gk_vor_scale_bounds": list(GK_VOR_SCALE_BOUNDS),
        "min_block_weight_share": MIN_BLOCK_WEIGHT_SHARE,
        "individual_center_z": INDIVIDUAL_CENTER_Z,
        "individual_scale_z": INDIVIDUAL_SCALE_Z,
        "fair_play_scale_z": FAIR_PLAY_SCALE_Z,
        "fair_play_mode": "symmetric_v3",
        "national_cups_mode": "country_top_flight_gaussian",
        "league_value": LEAGUE_VALUE,
        "cup_value": CUP_VALUE,
        "league_scale": LEAGUE_SCALE,
        "competition_value": dict(COMPETITION_VALUE),
        "league_ranks": {str(rank): value for rank, value in sorted(LEAGUE_RANKS.items())},
        "round_value": dict(ROUND_VALUE),
        "round_value_national_cup": dict(ROUND_VALUE_NATIONAL_CUP),
        "league_factor_mode": "top3_rivals_gaussian",
        "card_prior_minutes": CARD_PRIOR_MINUTES,
        "national_matches": NATIONAL_MATCHES,
        "national_proxy_share": NATIONAL_PROXY_SHARE,
        "keeper_in_race": KEEPER_IN_RACE,
        "level_version": level.LEVEL_VERSION,
    }


SETTINGS = settings()


# Formulas ----------------------------------------------------------------------


def family_of(*, db_family=None, provider_key=None, opta_key=None, cup_key=None, name=None, season=None):
    """Resolve canonical competition family across PitchAPI, Opta, open-cups, and competition names.
    Never reads numeric prestige; splits Club World Cup into expanded 32-team (award year >= 2024)
    vs pre-2025 legacy/Intercontinental format; maps supercups/qualifiers/friendlies to EXCLUDED_FAMILIES."""
    for raw_key in (opta_key, provider_key):
        if raw_key:
            low = str(raw_key).lower()
            if _QUALIFIER_RE.search(low):
                return "qualifiers"
            if _FRIENDLY_RE.search(low):
                return "friendlies"
            spaced = low.replace("_", " ").replace("-", " ")
            for pattern, ex_fam in _SUPERCUP_NAME_RULES:
                if pattern.search(spaced):
                    return ex_fam

    if name:
        low_name = str(name).strip().lower()
        if _FIFA_INTERCONTINENTAL_RE.search(low_name):
            return "club_world_cup_legacy"
        for pattern, fam in _SUPERCUP_NAME_RULES:
            if pattern.search(low_name):
                return fam

    fam = None
    if db_family:
        norm = str(db_family).strip().lower()
        if norm in COMPETITION_VALUE or norm in EXCLUDED_FAMILIES:
            fam = norm
    if fam is None and provider_key:
        fam = PITCHAPI_FAMILY.get(provider_key) or OPTA_FAMILY.get(provider_key)
    if fam is None and opta_key:
        fam = OPTA_FAMILY.get(opta_key)
    if fam is None and cup_key:
        parts = str(cup_key).split(":")
        if len(parts) == 3:
            slug = parts[1]
            fam = CUP_FAMILY.get(slug)
            if fam is None:
                for pattern, ex_fam in _SUPERCUP_NAME_RULES:
                    if pattern.search(slug.replace("-", " ").replace("_", " ")):
                        fam = ex_fam
                        break

    if fam == "club_world_cup" and season is not None and int(season) < 2024:
        return "club_world_cup_legacy"
    return fam


def competition_value(prestige_or_family):
    """An international competition's value on 0..1: canonical family lookup when given a string,
    else legacy prestige scaling (prestige - 1) / (1.30 - 1)."""
    if isinstance(prestige_or_family, str):
        if prestige_or_family in EXCLUDED_FAMILIES:
            return 0.0
        return float(COMPETITION_VALUE.get(prestige_or_family, 0.0))
    return max(0.0, (float(prestige_or_family) - 1.0) / (TOP_PRESTIGE - 1.0))


def league_factor(league, strongest):
    """A league's weight against the strongest men's top division: smooth Gaussian exp(-((gap / 240)^2))."""
    gap = max(0.0, float(strongest) - float(league))
    return exp(-((gap / LEAGUE_SCALE) ** 2))


def max_rivals_reference(league_club_elos):
    """Reference top-3 rivals Elo across men's top divisions (02-ballon-dor.md §3.A).

    For each league with >= 4 clubs, computes what its #1 club faces: mean(elos[1:4]).
    Takes the maximum across leagues (naturally ~1920 Elo for Premier League in production,
    and guarantees factor == 1.0 for every club in the strongest or sole league).
    """
    refs = []
    for club_elos in (league_club_elos or {}).values():
        vals = sorted((float(e) for e in club_elos.values() if e is not None), reverse=True)
        if len(vals) >= TOP_RIVALS_COUNT + 1:
            top3 = vals[1 : 1 + TOP_RIVALS_COUNT]
            refs.append(sum(top3) / len(top3))
    return max(refs) if refs else DEFAULT_MAX_RIVALS_ELO


def facteur_rivaux(team_id, club_elos_in_league, *, max_rivals_elo=DEFAULT_MAX_RIVALS_ELO, scale=LEAGUE_SCALE):
    """Title difficulty factor based on the top-3 *other* clubs in the league (02-ballon-dor.md §3.A).

    Measures how strong the best domestic rivals are for a specific club without any hardcoded league
    names: a dominant club cruising over weaker rivals gets a lower factor, while an outsider who
    dethrones that dominant club faces it among its top-3 rivals and earns a higher factor.
    """
    items = club_elos_in_league.items() if hasattr(club_elos_in_league, "items") else club_elos_in_league
    rivals = sorted((float(elo) for tid, elo in items if tid != team_id and elo is not None), reverse=True)
    if not rivals:
        return 0.0
    top = rivals[:TOP_RIVALS_COUNT]
    e_riv = sum(top) / len(top)
    gap = max(0.0, float(max_rivals_elo) - e_riv)
    return exp(-((gap / float(scale)) ** 2))


def preseason_title_probabilities(
    opening_club_elos,
    *,
    home_adv=65.0,
    nu=None,
    n_sims=4000,
    seed=42,
):
    """Pre-season title probabilities p_champ(i) across a double round-robin league using the
    exact ternary Davidson match model on opening club Elos (zero Top-3 heuristic cutoff).
    """
    import numpy as np

    nu_eff = elo_v2.DAVIDSON_DEFAULT_NU if nu is None else float(nu)
    teams = sorted(
        ((tid, float(v)) for tid, v in opening_club_elos.items() if v is not None),
        key=lambda kv: str(kv[0]),
    )
    n = len(teams)
    if n == 0:
        return {}
    if n == 1:
        return {teams[0][0]: 1.0}
    ids = [t[0] for t in teams]
    elos = [t[1] for t in teams]
    rng = np.random.default_rng(int(seed))
    pts = np.zeros((int(n_sims), n), dtype=np.float64)
    for i in range(n):
        for j in range(n):
            if i == j:
                continue
            p_h, p_d, _ = elo_v2.davidson_outcome_probs(elos[i], elos[j], home_adv=home_adv, nu=nu_eff)
            u = rng.random(int(n_sims))
            h_win = u < p_h
            draw = (~h_win) & (u < (p_h + p_d))
            a_win = ~(h_win | draw)
            pts[:, i] += 3.0 * h_win + 1.0 * draw
            pts[:, j] += 3.0 * a_win + 1.0 * draw
    tie_score = pts + 1e-4 * np.asarray(elos, dtype=np.float64)[None, :] + rng.normal(0.0, 1e-5, size=pts.shape)
    winners = np.argmax(tie_score, axis=1)
    counts = np.bincount(winners, minlength=n)
    return {ids[k]: float(counts[k]) / float(n_sims) for k in range(n)}


def probabilistic_title_factor(
    team_id,
    opening_club_elos,
    *,
    max_league_elo=1826.0,
    league_elo=None,
    ref_p=0.35,
    scale=LEAGUE_SCALE,
    home_adv=65.0,
    nu=None,
    n_sims=4000,
    seed=42,
    probs=None,
):
    """Research helper: probabilistic title difficulty factor combining league plateau strength and
    pre-season log-surprise `-log(p_champ(team_id))` relative to a competitive benchmark (`ref_p`).

    NOTE: Must ONLY be evaluated on genuine pre-season `opening_club_elos` (feeding end-of-season
    `agg.team_power.elo` penalizes dominant champions for finishing with a high Elo). Production
    `honours_of()` uses deterministic, zero-look-ahead `facteur_rivaux()` (02-ballon-dor.md §3.A).
    """
    valid_elos = [float(v) for v in opening_club_elos.values() if v is not None]
    if not valid_elos or team_id not in opening_club_elos:
        return 1.0
    league_mean = float(league_elo) if league_elo is not None else (sum(valid_elos) / len(valid_elos))
    if probs is None:
        probs = preseason_title_probabilities(
            opening_club_elos, home_adv=home_adv, nu=nu, n_sims=n_sims, seed=seed
        )
    p_i = max(0.02, min(0.98, float(probs.get(team_id, ref_p))))
    gap = max(0.0, float(max_league_elo) - league_mean)
    base_factor = exp(-((gap / float(scale)) ** 2))
    surprise_ratio = (-log(p_i)) / (-log(float(ref_p)))
    competitive_mult = max(0.45, min(1.25, surprise_ratio ** 0.35))
    return max(0.0, min(1.0, base_factor * competitive_mult))


def back_to_back_bonus(share_prev):
    """Continuous individual back-to-back title bonus (02-ballon-dor.md §3.A):
      0.0 when share_prev < 0.15, else 0.15 * min(1.0, share_prev / 0.50)."""
    s = float(share_prev or 0.0)
    if s < B2B_MIN_SHARE:
        return 0.0
    return B2B_MAX_BONUS * min(1.0, s / B2B_FULL_SHARE)


def prev_won_digest_stale(stored_map, current_map):
    """Return True if any canonical family's previous-edition winner digest changed (N-1 / N-2 / N-4)."""
    stored = stored_map or {}
    current = current_map or {}
    if set(stored.keys()) != set(current.keys()):
        return True
    for fam in stored:
        a = stored[fam] or {}
        b = current[fam] or {}
        if (a.get("season"), a.get("run_id"), a.get("digest")) != (b.get("season"), b.get("run_id"), b.get("digest")):
            return True
    return False


def stakes_weighted_share(appearances):
    """Stakes-weighted edition participation share: min(1.0, sum(a_m * l_pm) / sum(a_m * d_m)).

    Identical to raw minutes/duration share in domestic leagues (a_m == 1.0) while rewarding
    knockout starters over group-stage-only players in international tournaments (02-ballon-dor.md §3.A).
    """
    num = 0.0
    den = 0.0
    for app in appearances:
        if isinstance(app, dict):
            mins = float(app.get("minutes") or 0.0)
            dur = float(app.get("duration") if app.get("duration") is not None else 90.0)
            stake = float(app.get("stake") if app.get("stake") is not None else 1.0)
        else:
            mins = float(app[0] if app[0] is not None else 0.0)
            dur = float(app[1] if app[1] is not None else 90.0)
            stake = float(app[2] if app[2] is not None else 1.0)
        if stake <= 0.0 or dur <= 0.0:
            continue
        num += stake * max(0.0, mins)
        den += stake * dur
    return min(1.0, num / den) if den > 0.0 else 0.0


def rank_secured(points_by_team, remaining_games_by_team, team_id):
    """Worst-case mathematically guaranteed league rank (02-ballon-dor.md §3.B):
      rank_secured(i) = 1 + #{j != i : P_j + 3 * g_j >= P_i}.

    Uses the wide >= inequality so tie-breakers (GD vs H2H) can never produce fictitious
    mid-season honours before a rank is genuinely locked.
    """
    p_i = int(points_by_team[team_id])
    threats = 0
    for other, p_j in points_by_team.items():
        if other == team_id:
            continue
        g_j = max(0, int(remaining_games_by_team.get(other, 0)))
        if int(p_j) + 3 * g_j >= p_i:
            threats += 1
    return 1 + threats


def stationary_individual_index(
    v_by_role,
    *,
    mean_w_by_role,
    mean_neff_by_role,
    s95_by_role,
    lambda_by_role,
    d0=30.0,
):
    """Stationary, zero-minutes-subsidy Ballon d'Or v3 individual index J_p (02-ballon-dor.md §2.F):
      S_r(t) = s_{r,95}(D_0) * sqrt((1 + lambda_r / (90 * max(3, bar_n_r))) / (1 + lambda_r / (90 * D_0)))
      J_p    = sum_r V_{pr} / (bar_N_r * S_r(t)).

    Anchored strictly at neutral 0 so V_{pr} == 0 -> J_p == 0.0 exactly at any exposure.
    """
    d0_f = float(d0)
    total = 0.0
    for role, v_pr in v_by_role.items():
        v = float(v_pr or 0.0)
        if v == 0.0:
            continue
        bar_n_vol = float(mean_w_by_role.get(role, 0.0))
        s95 = float(s95_by_role.get(role, 0.0))
        if bar_n_vol <= 0.0 or s95 <= 0.0:
            continue
        lam = max(0.0, float(lambda_by_role.get(role, 0.0)))
        bar_neff = max(3.0, float(mean_neff_by_role.get(role, 3.0)))
        sr_t = s95 * sqrt((1.0 + lam / (90.0 * bar_neff)) / (1.0 + lam / (90.0 * d0_f)))
        if sr_t > 0.0:
            total += v / (bar_n_vol * sr_t)
    return total


def honour_value(kind, *, reached=None, league_rank=None, progress=1.0, factor=1.0, prestige=1.0, family=None):
    """The value of one honour, before the player's share."""
    if family in EXCLUDED_FAMILIES:
        return 0.0
    factor = 1.0 if factor is None else factor
    if kind == LEAGUE:
        return LEAGUE_VALUE * factor * LEAGUE_RANKS.get(league_rank, 0.0) * (1.0 if progress is None else progress)
    if kind == NATIONAL_CUP:
        return CUP_VALUE * factor * ROUND_VALUE_NATIONAL_CUP.get(reached, 0.0)
    if kind == INTERNATIONAL:
        base = COMPETITION_VALUE.get(family, 0.0) if family is not None else competition_value(1.0 if prestige is None else prestige)
        return base * ROUND_VALUE.get(reached, 0.0)
    return 0.0


def share(minutes, matches):
    """A player's share of his team's edition: his minutes over its matches of 90, at most 1."""
    return min(1.0, minutes / (90 * matches)) if matches > 0 else 0.0


def national_share(seen):
    """A national tournament without player rows: NATIONAL_PROXY_SHARE for a player seen with that team."""
    return NATIONAL_PROXY_SHARE if seen else 0.0


def final_winner(score, extra, shootout):
    """'home', 'away' or None: the score, then extra time, then the shoot-out; each (home, away) or None."""
    if score is None or None in score:
        return None
    for pair in (score, extra, shootout):
        if pair is not None and None not in pair and pair[0] != pair[1]:
            return "home" if pair[0] > pair[1] else "away"
    return None


_QUARTER = ("1/4", "quarter", "viertelfinal", "quarts de finale")
_LAST_16 = ("1/8", "achtelfinal", "round of 16", "last 16", "huitièmes", "huitiemes")


def reached_round(stage, name):
    """The round of ROUNDS a match is of (the round of 16 or later), or None: power.round_of's
    reading of PitchAPI's stage and name or of a cup source's name."""
    kind = power.round_of(stage, name)
    if kind in ("semi_final", "final"):
        return kind
    if kind is None and stage != "regular" and (name or "").strip().lower() == "finals, final":
        return "final"  # OpenFootball's « Finals, Final », that name only (§60.3); power.round_of, the v8 stakes' reading, is not changed
    if kind == "knockout":
        name = (name or "").strip().lower()
        if any(word in name for word in _QUARTER):
            return "quarter_final"
        if any(word in name for word in _LAST_16):
            return "round_of_16"
    return None


def card_points(events):
    """The FIFA team conduct points of one player-match: yellow 1, second yellow (its red not
    counted again) 3, direct red 4, yellow and direct red 5. events: [(minute, kind)]."""
    return _points({kind for _, kind in events})


def _points(kinds):
    if "second_yellow" in kinds:
        return 3
    if "red_card" in kinds:
        return 5 if "yellow_card" in kinds else 4
    return 1 if "yellow_card" in kinds else 0


def pulled_rate(points, minutes, mean, prior=None):
    """Card points per 90, pulled to `mean` (the position's, per 90) by `prior` minutes."""
    prior = CARD_PRIOR_MINUTES if prior is None else prior
    return 90 * (points + mean * prior / 90) / (minutes + prior)


def zscore(x, mean, sd, cap=None):
    if not sd:
        return 0.0
    z = (x - mean) / sd
    return z if cap is None else max(-cap, min(cap, z))


def _gk_dampened_residual(goals_prevented, minutes, shots_faced=None, q0=None):
    """Shot-volume dampened goalkeeper residual u = r * sqrt((q0 * t) / max(q, q0 * t)).
    Keeps single-match variance proportional to minutes played (matching outfield blocks)
    without ever amplifying low-shot or short-cameo appearances."""
    if goals_prevented is None or not minutes or minutes <= 0.0:
        return None
    if shots_faced is None:
        return float(goals_prevented)
    q = float(shots_faced)
    if q <= 0.0:
        return 0.0
    t = float(minutes) / 90.0
    q_ref = float(level.KEEPER_DEFAULT_Q0 if q0 is None else q0)
    q_exp = max(q_ref * t, 1e-6)
    return float(goals_prevented) * sqrt(q_exp / max(q, q_exp))


def match_vor_value(*, position, minutes, block_elo, goals_prevented, env_elo, stakes=1.0,
                    shots_faced=None, q0=None, gk_scale=None):
    """Realized single-match Value Over Replacement (VOR) in common-scale Elo points, with
    ZERO predictive shrinkage and stakes multiplying the ENTIRE centered difference:
      w_m * (V_pm - (M_pm / 90) * r_rep)
    Goalkeepers use bias-centered, shot-volume-dampened residuals scaled by K_gk (matched
    to outfield match-VOR SD) rather than raw level.GOAL = 163.0.
    Unobserved matches (block_elo is None for outfield, or goals_prevented is None for GK)
    return 0.0 so missing data never earns free replacement credit."""
    if not minutes or minutes <= 0.0:
        return 0.0
    env = level.R_REF if env_elo is None else float(env_elo)
    psi = level.PSI_BY_POSITION.get(position, level.PSI)
    env_bonus = (minutes / 90.0) * psi * (env - level.R_REF) / 400.0
    rep_cost = (minutes / 90.0) * REPLACEMENT_RATE
    if position == level.GOALKEEPER:
        u = _gk_dampened_residual(goals_prevented, minutes, shots_faced=shots_faced, q0=q0)
        if u is None:
            return 0.0
        scale_gk = GK_VOR_SCALE_DEFAULT if gk_scale is None else float(gk_scale)
        v_pm = scale_gk * u + env_bonus
    else:
        if block_elo is None:
            return 0.0
        v_pm = float(block_elo) + env_bonus
    return float(stakes) * (v_pm - rep_cost)


def collective_score(raw_collective, scale_c=COLLECTIVE_SCALE_C):
    """Bounded concave collective criterion C* = 1 - exp(-H / c) in [0, 1)."""
    if not raw_collective or raw_collective <= 0.0:
        return 0.0
    return 1.0 - exp(-float(raw_collective) / float(scale_c))


def individual_score(z_i):
    """Tail-calibrated bounded individual criterion I* in (0, 1)."""
    x = max(-30.0, min(30.0, (float(z_i) - INDIVIDUAL_CENTER_Z) / INDIVIDUAL_SCALE_Z))
    return 1.0 / (1.0 + exp(-x))


def fair_play_score(z_f, covered=True):
    """Bounded fair-play criterion F* in (0, 1); strictly neutral 0.5 when card coverage is missing."""
    if not covered:
        return 0.5
    x = max(-30.0, min(30.0, float(z_f) / FAIR_PLAY_SCALE_Z))
    return 1.0 / (1.0 + exp(-x))


def asymmetric_fair_play_score(z_f, covered=True, *, upside_cap=0.08, penalty_scale=FAIR_PLAY_SCALE_Z):
    """Asymmetric Fair-Play curve F*: compresses zero-card upside into [0.50, 0.50 + upside_cap]
    (avoiding over-rewarding forwards who rarely tackle) while keeping full sigmoid penalty on
    repeated yellow/red cards (`z_f < 0`). Neutral 0.50 when card coverage is missing.
    """
    if not covered:
        return 0.5
    zf = float(z_f)
    if zf >= 0.0:
        s = 1.0 / (1.0 + exp(-min(30.0, zf / float(penalty_scale)))) - 0.5
        return 0.5 + 2.0 * float(upside_cap) * s
    x = max(-30.0, zf / float(penalty_scale))
    return 1.0 / (1.0 + exp(-x))


def combined(i_star, c_star, f_star):
    return WEIGHTS["individual"] * i_star + WEIGHTS["collective"] * c_star + WEIGHTS["fair_play"] * f_star


def award_level(b, mean, sd):
    """Monotonic Elo-equivalent level reconstructed from bounded B in (0, 1)."""
    b_clamped = max(1e-6, min(1.0 - 1e-6, float(b)))
    z_equiv = INDIVIDUAL_CENTER_Z + INDIVIDUAL_SCALE_Z * log(b_clamped / (1.0 - b_clamped))
    return mean + (sd if sd else 1.0) * z_equiv


def score(b_or_a, median=None):
    """Bounded 0..100 trophy score. When `median` is None, maps bounded B in [0, 1] -> 100 * B;
    when `median` is provided (legacy helper callers), evaluates logistic curve around `median`."""
    if median is None:
        return max(0.0, min(100.0, 100.0 * float(b_or_a)))
    return 100.0 / (1.0 + 10.0 ** (-(b_or_a - median) / level.SCALE))


def race_reason(person):
    """Why a men's player is out of the race, the first that holds, or None."""
    if not person.get("eligible"):
        return "minutes"
    if not person.get("linked"):
        return "league"
    if not person.get("top_division"):
        return "not_top_division"
    if not person.get("measured", True) and not KEEPER_IN_RACE:
        return "keeper_data"
    return None


def individual(cells, refs, people, award_matches=None, *, mode="stationary_v3"):
    """Retrospective individual criterion I_p over the award year alone (no previous season, no
    predictive shrinkage).

    - `mode="stationary_v3"` (default when `award_matches` is provided): executes the Ballon d'Or v3
      stationary individual index `J_p` (02-ballon-dor.md §2.G) anchored strictly at 0.0
      (`V_pr == 0 => J_p == 0`, zero minutes subsidy, zero `env_bonus`, season-stage invariant SD via
      `stationary_individual_index()`, men-only reference calibration for strict universe isolation).
    - `mode="vor"`: preserves legacy cumulative VOR path when explicitly requested.
    """
    if mode == "stationary_v3" and award_matches is not None:
        # Aggregate signed match values per (player, pos, env_group) BEFORE applying asymmetric tau
        # so positive/negative matches in the same translation band cancel neutrally without Jensen drag
        # (02-ballon-dor.md §2.B & §2.E). Track sum(w) and sum(w^2) for true Kish n_eff = (sum w)^2 / sum(w^2).
        v_by_prg = defaultdict(lambda: defaultdict(lambda: defaultdict(float)))
        tau_acc_by_prg = defaultdict(lambda: defaultdict(lambda: defaultdict(lambda: [0.0, 0.0])))
        w_by_pr = defaultdict(lambda: defaultdict(float))
        w_sq_by_pr = defaultdict(lambda: defaultdict(float))
        pos_mins = defaultdict(lambda: defaultdict(float))
        team_mins = defaultdict(lambda: defaultdict(float))
        gk_mins = defaultdict(lambda: [0.0, 0.0])
        for m in award_matches:
            p = m["player_id"]
            if p not in people:
                continue
            pos = m["position"]
            mins = float(m["minutes"])
            if mins <= 0.0:
                continue
            stakes = float(m.get("stakes", 1.0))
            env_elo = m.get("env_elo")
            if env_elo is not None:
                ef = float(env_elo)
                grp = round(ef / 25.0) * 25.0
                tau_m = unified_engine.league_translation(ef)
            else:
                grp = None
                tau_m = 1.0
            pos_mins[p][pos] += mins
            team_mins[p][m["team_id"]] += mins
            wm = stakes * (mins / 90.0)
            w_by_pr[p][pos] += wm
            w_sq_by_pr[p][pos] += wm * wm
            t_acc = tau_acc_by_prg[p][pos][grp]
            t_acc[0] += wm * tau_m
            t_acc[1] += wm
            if pos == level.GOALKEEPER:
                gp = m.get("goals_prevented")
                gk_mins[p][0] += mins
                if gp is not None:
                    gk_mins[p][1] += mins
                    raw_val = _gk_dampened_residual(gp, mins, shots_faced=m.get("shots_faced"), q0=m.get("q0"))
                    if raw_val is not None:
                        v_by_prg[p][pos][grp] += stakes * raw_val
            else:
                scores = m.get("scores")
                if scores is not None:
                    prices = refs["prices"].get(pos, [level.E * w for w in level.announced(pos)])
                    raw_elo = 0.0
                    weight_seen = 0.0
                    weight_total = sum(prices)
                    for b, x in enumerate(scores):
                        if x is None:
                            continue
                        sd = refs["sd"].get((pos, b), level.DEFAULT_SD) or level.DEFAULT_SD
                        raw_elo += prices[b] * (float(x) / sd)
                        weight_seen += prices[b]
                    if weight_total > 0.0 and weight_seen >= MIN_BLOCK_WEIGHT_SHARE * weight_total:
                        # Neutral 0.0 imputation for missing blocks: never rescale by weight_total / weight_seen
                        # (rescaling inflates variance on partial-coverage editions; 01-04 anti-inflation contract).
                        v_by_prg[p][pos][grp] += stakes * raw_elo
        v_by_pr = defaultdict(lambda: defaultdict(float))
        for p, by_pos in v_by_prg.items():
            for pos, by_grp in by_pos.items():
                total_v = 0.0
                for grp, raw_sum in by_grp.items():
                    t_num, t_den = tau_acc_by_prg[p][pos][grp]
                    tg = (t_num / t_den) if t_den > 0.0 else 1.0
                    total_v += tg * max(raw_sum, 0.0) + min(raw_sum, 0.0)
                v_by_pr[p][pos] = total_v
        # Calibrate role denominators strictly on men's reference pool (falling back to all men,
        # then all players only when a role has no men) so women's matches never shift men's scores.
        men_ref_vols, men_vols, all_vols = defaultdict(list), defaultdict(list), defaultdict(list)
        men_ref_neffs, men_neffs, all_neffs = defaultdict(list), defaultdict(list), defaultdict(list)
        for p, pm in w_by_pr.items():
            is_men = people[p].get("universe", "men") == "men"
            is_ref = is_men and bool(people[p].get("reference"))
            for pos, vol in pm.items():
                if vol <= 0.0:
                    continue
                w2 = w_sq_by_pr[p][pos]
                neff = (vol * vol / w2) if w2 > 0.0 else vol
                all_vols[pos].append((p, vol))
                all_neffs[pos].append(neff)
                if is_men:
                    men_vols[pos].append((p, vol))
                    men_neffs[pos].append(neff)
                if is_ref:
                    men_ref_vols[pos].append((p, vol))
                    men_ref_neffs[pos].append(neff)
        mean_w_by_role = {}
        mean_neff_by_role = {}
        s95_by_role = {}
        lambda_by_role = {}
        d0_ref = 30.0
        for pos in all_vols:
            pool_pairs = men_ref_vols.get(pos) or men_vols.get(pos) or all_vols[pos]
            vs = sorted(vol for _, vol in pool_pairs)
            med_vol = vs[len(vs) // 2]
            mean_w_by_role[pos] = max(3.0, sum(vs) / len(vs))
            neffs = men_ref_neffs.get(pos) or men_neffs.get(pos) or all_neffs[pos]
            bar_neff = max(3.0, sum(neffs) / len(neffs))
            mean_neff_by_role[pos] = bar_neff
            if pos == level.GOALKEEPER:
                lam_r = float(level.KEEPER_LAMBDA)
            else:
                lams = [float(refs["lam"].get((pos, b), level.DEFAULT_LAMBDA)) for b in range(level.NB)] if isinstance(refs.get("lam"), dict) else []
                lam_r = (sum(lams) / len(lams)) if lams else float(level.DEFAULT_LAMBDA)
            lambda_by_role[pos] = lam_r
            # Filter out tiny cameos (< max(1.0, 0.5 * median)) before estimating the cohort's P95 rate
            # over ALL eligible signed rates (02-ballon-dor.md §2.F: Q_0.95(R_r) / 1.644854; never filter
            # out negative rates before taking the 95th percentile, which would estimate Q_0.975 instead).
            min_vol = max(1.0, 0.5 * med_vol)
            eligible_pairs = [(p, vol) for p, vol in pool_pairs if vol >= min_vol] or pool_pairs
            signed_rates = sorted(v_by_pr[p][pos] / vol for p, vol in eligible_pairs)
            q95 = signed_rates[int(0.95 * (len(signed_rates) - 1))] if signed_rates else 0.0
            if q95 > 0.0:
                s95_emp = q95 / 1.644854
            else:
                abs_rates = sorted(abs(r) for r in signed_rates if r != 0.0)
                s95_emp = (abs_rates[int(0.95 * (len(abs_rates) - 1))] / 1.644854) if abs_rates else 1.0
            # Current-season empirical s95_emp already includes the season-stage noise factor
            # sqrt((1 + lam/(90*bar_neff)) / (1 + lam/(90*D0))); convert to D0-equivalent so
            # stationary_individual_index() does not apply the noise-inflation factor twice.
            stage_ratio = sqrt((1.0 + lam_r / (90.0 * bar_neff)) / (1.0 + lam_r / (90.0 * d0_ref)))
            s95_by_role[pos] = max(1e-6, s95_emp / stage_ratio)
        out = {}
        for p, person in people.items():
            if p not in pos_mins:
                continue
            main_pos = max(sorted(pos_mins[p]), key=lambda r: pos_mins[p][r])
            main_team = max(sorted(team_mins[p], key=str), key=lambda t: team_mins[p][t]) if team_mins[p] else None
            j_val = stationary_individual_index(
                v_by_pr[p],
                mean_w_by_role=mean_w_by_role,
                mean_neff_by_role=mean_neff_by_role,
                s95_by_role=s95_by_role,
                lambda_by_role=lambda_by_role,
                d0=d0_ref,
            )
            measured = True if main_pos != level.GOALKEEPER else level.keeper_measured(*gk_mins[p])
            out[p] = {
                **person,
                "position": main_pos,
                "team": main_team,
                "minutes": sum(pos_mins[p].values()),
                "level": j_val,
                "individual": j_val,
                "measured": measured,
            }
        return out
    if award_matches is not None:
        vor_by_player = defaultdict(float)
        mins_by_player = defaultdict(float)
        pos_mins = defaultdict(lambda: defaultdict(float))
        team_mins = defaultdict(lambda: defaultdict(float))
        gk_mins = defaultdict(lambda: [0.0, 0.0])
        parsed = []
        ref_out_by_pos, all_out_by_pos = defaultdict(list), defaultdict(list)
        ref_out, all_out = [], []
        ref_gk, all_gk = [], []
        for m in award_matches:
            p = m["player_id"]
            if p not in people:
                continue
            pos = m["position"]
            mins = float(m["minutes"])
            is_men = people[p].get("universe", "men") == "men"
            is_ref = is_men and bool(people[p].get("reference"))
            if pos == level.GOALKEEPER:
                gp = m.get("goals_prevented")
                u = _gk_dampened_residual(gp, mins, shots_faced=m.get("shots_faced"), q0=m.get("q0"))
                parsed.append((m, None, gp))
                if is_men and u is not None and mins >= level.FULL_MATCH:
                    norm_u = u / sqrt(mins / 90.0)
                    all_gk.append(norm_u)
                    if is_ref:
                        ref_gk.append(norm_u)
            else:
                scores = m.get("scores")
                block_elo = None
                if scores is not None:
                    prices = refs["prices"].get(pos, [level.E * w for w in level.announced(pos)])
                    # Realized match Elo contribution across measured blocks (no predictive shrinkage)
                    raw_elo = 0.0
                    weight_seen = 0.0
                    weight_total = sum(prices)
                    for b, x in enumerate(scores):
                        if x is None:
                            continue
                        sd = refs["sd"].get((pos, b), level.DEFAULT_SD) or level.DEFAULT_SD
                        # x is per-match scaled residual (~ minutes/90 * rate); convert to realized Elo points
                        raw_elo += prices[b] * (x / sd)
                        weight_seen += prices[b]
                    if weight_total > 0.0 and weight_seen >= MIN_BLOCK_WEIGHT_SHARE * weight_total:
                        if weight_seen < weight_total:
                            raw_elo *= weight_total / weight_seen
                        block_elo = raw_elo
                        if is_men and mins >= level.FULL_MATCH:
                            norm_b = block_elo / sqrt(mins / 90.0)
                            all_out.append(norm_b)
                            all_out_by_pos[pos].append(norm_b)
                            if is_ref:
                                ref_out.append(norm_b)
                                ref_out_by_pos[pos].append(norm_b)
                parsed.append((m, block_elo, None))
        k_gk = GK_VOR_SCALE_DEFAULT
        if len(ref_out) >= 20 and len(ref_gk) >= 20:
            cal_out_by_pos, cal_out, cal_gk = ref_out_by_pos, ref_out, ref_gk
        elif len(all_out) >= 20 and len(all_gk) >= 20:
            cal_out_by_pos, cal_out, cal_gk = all_out_by_pos, all_out, all_gk
        else:
            cal_out_by_pos = cal_out = cal_gk = None
        if cal_gk is not None:
            pos_sds = sorted(
                sd_v for vals in cal_out_by_pos.values()
                if len(vals) >= 10
                for sd_v in (_spread(vals)[1],) if sd_v > 1e-6
            )
            sd_out = pos_sds[len(pos_sds) // 2] if pos_sds else _spread(cal_out)[1]
            sd_gk = _spread(cal_gk)[1]
            if sd_out > 1e-6 and sd_gk > 1e-6:
                lo, hi = GK_VOR_SCALE_BOUNDS
                k_gk = max(lo, min(hi, sd_out / sd_gk))
        for m, block_elo, gp in parsed:
            p = m["player_id"]
            pos = m["position"]
            mins = float(m["minutes"])
            stakes = float(m.get("stakes", 1.0))
            env_elo = m.get("env_elo", level.R_REF)
            mins_by_player[p] += mins
            pos_mins[p][pos] += mins
            team_mins[p][m["team_id"]] += mins
            if pos == level.GOALKEEPER:
                gk_mins[p][0] += mins
                if gp is not None:
                    gk_mins[p][1] += mins
                vor_by_player[p] += match_vor_value(
                    position=pos, minutes=mins, block_elo=None, goals_prevented=gp, env_elo=env_elo,
                    stakes=stakes, shots_faced=m.get("shots_faced"), q0=m.get("q0"), gk_scale=k_gk,
                )
            else:
                if block_elo is None:
                    continue
                vor_by_player[p] += match_vor_value(
                    position=pos, minutes=mins, block_elo=block_elo, goals_prevented=None, env_elo=env_elo, stakes=stakes,
                )
        out = {}
        for p in sorted(vor_by_player):
            main_pos = max(sorted(pos_mins[p]), key=lambda r: pos_mins[p][r])
            main_team = max(sorted(team_mins[p], key=str), key=lambda t: team_mins[p][t]) if team_mins[p] else None
            out[p] = {
                "position": main_pos,
                "universe": people[p].get("universe", "men"),
                "team": main_team,
                "minutes": mins_by_player[p],
                "level": vor_by_player[p],
                "measured": main_pos != level.GOALKEEPER or level.keeper_measured(*gk_mins[p]),
            }
        return out

    # Fallback path when called directly from cells (no per-match list): unshrunk cumulative VOR
    out = {}
    by_player = defaultdict(list)
    for (p, pos, team), c in cells.items():
        if p in people:
            by_player[p].append((pos, team, c))
    for p, entries in by_player.items():
        person = people[p]
        env_elo = level.R_REF + 400.0 * float(person.get("league_level", person.get("club", 0.0)))
        total_vor = 0.0
        total_mins = 0.0
        pos_m = defaultdict(float)
        team_m = defaultdict(float)
        gk_m = [0.0, 0.0]
        for pos, team, c in entries:
            m = float(c[level.MINUTES])
            total_mins += m
            pos_m[pos] += m
            team_m[team] += m
            if pos == level.GOALKEEPER:
                gk_m[0] += m
                gk_m[1] += float(c[level.KEEPER_MINUTES])
                if c[level.KEEPER_MINUTES] > 0:
                    total_vor += match_vor_value(
                        position=pos, minutes=float(c[level.KEEPER_MINUTES]), block_elo=None,
                        goals_prevented=float(c[level.KEEPER_GOALS]), env_elo=env_elo, stakes=1.0,
                    )
            else:
                prices = refs["prices"].get(pos, [level.E * w for w in level.announced(pos)])
                block_elo = 0.0
                measured_mins = 0.0
                for b in range(level.NB):
                    bm = float(c[level.BLOCK_MINUTES + b])
                    if bm > 0:
                        sd = refs["sd"].get((pos, b), level.DEFAULT_SD) or level.DEFAULT_SD
                        block_elo += prices[b] * (float(c[level.BLOCK_SUMS + b]) / sd)
                        measured_mins = max(measured_mins, bm)
                if measured_mins > 0:
                    total_vor += match_vor_value(
                        position=pos, minutes=measured_mins, block_elo=block_elo,
                        goals_prevented=None, env_elo=env_elo, stakes=1.0,
                    )
        main_pos = max(sorted(pos_m), key=lambda r: pos_m[r])
        main_team = max(sorted(team_m, key=str), key=lambda t: team_m[t]) if team_m else None
        out[p] = {
            "position": main_pos,
            "universe": person.get("universe", "men"),
            "team": main_team,
            "minutes": total_mins,
            "level": total_vor,
            "measured": main_pos != level.GOALKEEPER or level.keeper_measured(*gk_m),
        }
    return out


def _spread(values):
    if not values:
        return [0.0, 0.0]
    mean = sum(values) / len(values)
    return [mean, (sum((v - mean) ** 2 for v in values) / len(values)) ** 0.5]


def _reference(people):
    return (
        [p for p, r in people.items() if r.get("reference") and r.get("measured", True)]
        or [p for p, r in people.items() if r.get("reference")]
        or [p for p, r in people.items() if r.get("eligible")]
        or list(people)
    )


def own_spreads(people):
    """The means and spreads of the year's men's reference players: I and C on all of them,
    F within the main position (a position no reference player holds: all its players)."""
    men = {p: r for p, r in people.items() if r.get("universe", "men") == "men"}
    reference = _reference(men)
    fair_play = {pos: _spread(values) for pos, values in _by_position(men, reference, lambda r: [r["fair_play"]]).items()}
    return {"individual": _spread([men[p]["individual"] for p in reference]),
            "collective": _spread([men[p]["collective"] for p in reference]), "fair_play": fair_play}


def combine(people, spreads=None, *, fair_play_mode="symmetric_v3"):
    """Award v3 race from each men's player's parts on explicit bounded [0, 1] scales:
      B = 0.60 * I* + 0.30 * C* + 0.10 * F*,  score = 100 * B.
    Missing fair-play coverage (fair_play_minutes == 0) receives neutral F* = 0.5 and
    fair_play_covered = False, explicitly separated from a verified clean 0-card season.
    Defaults to symmetric smooth `fair_play_score()` matching 02-ballon-dor.md & Read API
    `rankings.mjs:awardCriteriaScores()`; pass `fair_play_mode="asymmetric_v3"` for opt-in testing."""
    men = {p: r for p, r in people.items() if r.get("universe", "men") == "men"}
    own = own_spreads(men)
    missing_reference = spreads is not None and not spreads
    used = own if not spreads else {**own, **{k: v for k, v in spreads.items() if k != "reference_used"}}
    individual_spread = used.get("individual") or own["individual"]
    z_individual = {p: zscore(r["individual"], individual_spread[0], individual_spread[1]) for p, r in men.items()}
    scale = {"mode": "concave_bounded", "c": COLLECTIVE_SCALE_C, "source": "fixed"}
    used = {**used, "collective_scale": scale}
    if missing_reference:
        used["reference_used"] = False
    out = {}
    for p, r in men.items():
        fair = (used.get("fair_play") or {}).get(r["position"]) or own["fair_play"].get(r["position"], [0.0, 0.0])
        zi = z_individual[p]
        if "fair_play_covered" in r:
            covered = bool(r["fair_play_covered"])
        elif "fair_play_minutes" in r:
            covered = float(r.get("fair_play_minutes") or 0.0) > 0.0
        else:
            covered = r.get("fair_play") is not None
        zf = zscore(r["fair_play"], fair[0], fair[1], cap=Z_CAP) if covered else 0.0
        i_star = individual_score(zi)
        c_star = collective_score(r["collective"])
        f_star = (
            asymmetric_fair_play_score(zf, covered=covered)
            if fair_play_mode == "asymmetric_v3"
            else fair_play_score(zf, covered=covered)
        )
        b = combined(i_star, c_star, f_star)
        lvl = award_level(b, individual_spread[0], individual_spread[1])
        out[p] = {
            "z_individual": zi,
            "z_collective": c_star,
            "z_fair_play": zf,
            "individual_score": i_star,
            "collective_score": c_star,
            "fair_play_score": f_star,
            "fair_play_covered": covered,
            "level": lvl,
            "score": score(b),
            "rank": None,
            "reason": race_reason(r),
        }
    for rank, p in enumerate(sorted((p for p, r in out.items() if r["reason"] is None), key=lambda p: (-out[p]["score"], -out[p]["level"], p)), 1):
        out[p]["rank"] = rank
    return out, used


def collective_scale(top_individual, top_collective, size=None):
    """z_C's slope (§60.3): k = mean of the `size` (SCALE_TOP) highest z_I / mean of the `size` highest C, the two taken
    separately among the year's ranked players (all of them when fewer); 0 when either mean is not positive."""
    size = SCALE_TOP if size is None else size
    zi, c = sorted(top_individual, reverse=True)[:size], sorted(top_collective, reverse=True)[:size]
    mean_i, mean_c = (sum(zi) / len(zi) if zi else 0.0), (sum(c) / len(c) if c else 0.0)
    k = mean_i / mean_c if mean_i > 0 and mean_c > 0 else 0.0
    return {"k": k, "mean_top_individual": mean_i, "mean_top_collective": mean_c, "top": len(zi)}


def _by_position(people, reference, values):
    """{position: the values of its reference players}, a position no reference player holds
    read on all its players."""
    out = defaultdict(list)
    for p in reference:
        out[people[p]["position"]].extend(values(people[p]))
    wide = defaultdict(list)
    for p, r in people.items():
        if r["position"] not in out:
            wide[r["position"]].extend(values(r))
    return {**out, **wide}


def card_means(people, cards):
    """{position: the mean card points per 90 of its reference players' covered minutes}.
    cards: {player: (points, covered minutes)}."""
    men = {p: {**r, "cards": cards.get(p, (0, 0.0))} for p, r in people.items() if r.get("universe", "men") == "men"}
    out = {}
    for pos, pairs in _by_position(men, _reference(men), lambda r: [r["cards"]]).items():
        points, minutes = sum(x for x, _ in pairs), sum(m for _, m in pairs)
        out[pos] = 90 * points / minutes if minutes > 0 else 0.0
    return out


def evaluate(people, honours, cards, spreads=None):
    """The year's race from its people (their individual part, position and flags), honours
    (their parameters and shares) and cards ({player: (points, covered minutes)}). Each honour
    is given its value from the present tables. spreads: combine()'s three cases (None: the
    year's own spreads and k; a reference run's spreads: that run's spreads and k; {}: placed on
    a reference year without a published run of this version, k = 0, `source` none); the card
    rates are pulled to the reference run's position means when it kept them, else the year's own.
    -> (rows, honours, spreads), the spreads those used (the reference year's, else the year's
    own, each position's mean card rate third)."""
    collective = defaultdict(float)
    for h in honours:
        base_val = honour_value(
            h["kind"],
            reached=h["reached"],
            league_rank=h["league_rank"],
            progress=h["progress"],
            factor=h["factor"],
            prestige=h["prestige"],
            family=h.get("family"),
        )
        b2b = float(h.get("b2b_bonus") or 0.0)
        if h["kind"] == INTERNATIONAL and h["reached"] == "winner" and b2b > 0.0:
            base_val *= 1.0 + b2b
        h["value"] = h["share"] * base_val
        collective[h["player"]] += h["value"]
    own_means = card_means(people, cards)
    given = (spreads or {}).get("fair_play") or {}
    means = {pos: (given[pos][2] if pos in given and len(given[pos]) > 2 else m) for pos, m in own_means.items()}
    parts = {}
    for p, r in people.items():
        points, minutes = cards.get(p, (0, 0.0))
        parts[p] = {**r, "collective": collective.get(p, 0.0), "card_points": points, "fair_play_minutes": minutes,
                    "fair_play": -pulled_rate(points, minutes, means.get(r["position"], 0.0))}
    rows, used = combine(parts, spreads)
    if not spreads:
        used = {**used, "fair_play": {pos: [*v[:2], own_means.get(pos, 0.0)] for pos, v in used["fair_play"].items()}}
    for p, r in rows.items():
        r.update({k: parts[p][k] for k in ("collective", "card_points", "fair_play_minutes", "fair_play")})
    return rows, honours, used


# Reading the year's honours and cards ---------------------------------------------

def _prestige(provider_key, cup_key, db_prestige=None, opta_key=None, db_family=None, name=None, season=None):
    """Equivalent award prestige derived from canonical family_of() and COMPETITION_VALUE.
    Never lets stale numeric db_prestige override the calibrated v2.2 family table."""
    fam = family_of(db_family=db_family, provider_key=provider_key, opta_key=opta_key, cup_key=cup_key, name=name, season=season)
    if fam in EXCLUDED_FAMILIES or fam is None:
        return 1.0
    val = COMPETITION_VALUE.get(fam, 0.0)
    return round(1.0 + 0.30 * val, 4) if val > 0.0 else 1.0


def _national_cup_country(cup_key, country_code):
    c = power._cup_country(cup_key)
    if c:
        return c
    if country_code and not str(country_code).startswith("INT") and country_code not in _CONTINENTAL_CODES:
        return country_code
    return None


# The editions of the award year: those whose last match, played or to play, falls in it.
# Reads each edition's own season league Elo (agg.league_level_seasons on cs.season_id), falling back to agg.league_levels.
EDITIONS = """
SELECT cs.id, cs.competition_id, c.kind::text, cs.cup_key, cp.provider_key, coalesce(ls.level, l.level),
  coalesce(l.tier, 1) = 1 AND l.universe = 'men', c.country_code, pr.family, op.provider_key, c.name
FROM core.competition_seasons cs
JOIN core.competitions c ON c.id = cs.competition_id
LEFT JOIN core.provider_ids cp ON cp.entity_type = 'competition' AND cp.provider = 'pitchapi' AND cp.is_current AND cp.entity_id = cs.competition_id
LEFT JOIN core.provider_ids op ON op.entity_type = 'competition' AND op.provider = 'opta' AND op.is_current AND op.entity_id = cs.competition_id
LEFT JOIN core.competition_prestige pr ON pr.competition_id = cs.competition_id
LEFT JOIN agg.league_levels l ON l.competition_id = cs.competition_id
LEFT JOIN agg.league_level_seasons ls ON ls.competition_id = cs.competition_id AND ls.season_id = cs.season_id
JOIN LATERAL (SELECT max(m.match_date) AS last FROM core.matches m
              WHERE m.competition_season_id = cs.id AND m.status <> 'canceled') e ON true
WHERE cs.season_id = ANY(%(seasons)s) AND cs.archive_key IS NULL AND e.last >= %(start)s AND e.last < %(end)s"""
# Strongest measured (linked) top-division Elo for each country in the award season: prefer historical season rows
# consistently (falling back to current league_levels only for countries missing from season rows).
COUNTRY_LEAGUES = """
WITH season_levels AS (
  SELECT c.country_code, max(ls.level) AS level
  FROM agg.league_level_seasons ls
  JOIN agg.league_levels l ON l.competition_id = ls.competition_id
  JOIN core.competitions c ON c.id = l.competition_id
  WHERE ls.season_id = %(season)s AND coalesce(l.tier, 1) = 1 AND l.universe = 'men' AND l.linked AND c.country_code IS NOT NULL
  GROUP BY 1
), fallback_levels AS (
  SELECT c.country_code, max(l.level) AS level
  FROM agg.league_levels l
  JOIN core.competitions c ON c.id = l.competition_id
  WHERE coalesce(l.tier, 1) = 1 AND l.universe = 'men' AND l.linked AND c.country_code IS NOT NULL
  GROUP BY 1
)
SELECT coalesce(s.country_code, f.country_code), coalesce(s.level, f.level)
FROM fallback_levels f
FULL JOIN season_levels s USING (country_code)"""
# Each team's matches of those editions: finished, all, the first and the last.
TEAM_MATCHES = """
SELECT m.competition_season_id, t.team, count(*) FILTER (WHERE m.status = 'finished'), count(*), min(m.match_date), max(m.match_date),
  bool_or(tm.is_national)
FROM core.matches m
CROSS JOIN LATERAL (VALUES (m.home_team_id), (m.away_team_id)) t(team)
JOIN core.teams tm ON tm.id = t.team
WHERE m.competition_season_id = ANY(%(editions)s) AND m.status <> 'canceled'
GROUP BY 1, 2"""
# The rounds of the cups and the international competitions (the match's id last: §60.3's shoot-outs).
KNOCKOUTS = """
SELECT m.competition_season_id, m.match_date, m.home_team_id, m.away_team_id, m.status = 'finished', m.home_score, m.away_score,
  m.home_score_et, m.away_score_et, m.home_penalty_score, m.away_penalty_score, r.stage::text, r.name, m.id
FROM core.matches m JOIN core.rounds r ON r.id = m.round_id
WHERE m.competition_season_id = ANY(%(editions)s) AND m.status <> 'canceled'"""
# The final tables of the leagues, from the base tables of these editions alone (the table of the whole league first):
# the official one (sportscore) when its ranks do not contradict themselves (api.standings's rule) and it counts, club
# by club, the matches Vega's own table counts when Vega has one; else Vega's. api.standings reads every official
# table through that rule whatever edition is asked (§60, 60ad): the race reads nothing of the api schema.
STANDINGS = """
WITH official AS (
  SELECT o.competition_season_id, o.team_id, o.group_name, o.position, o.played,
    min(o.points) OVER (PARTITION BY o.competition_season_id, o.group_name, o.position)
      <> max(o.points) OVER (PARTITION BY o.competition_season_id, o.group_name, o.position)
    OR (bool_and(o.group_name IS NULL) OVER w AND max(o.position) OVER w > count(*) OVER w) AS conflict
  FROM core.standings_official o
  WHERE o.competition_season_id = ANY(%(editions)s) AND o.source = 'sportscore' AND o.stage IS NULL
  WINDOW w AS (PARTITION BY o.competition_season_id)
), own AS (
  SELECT a.competition_season_id, a.team_id, a.group_name, a.position, a.played
  FROM agg.standings a WHERE a.competition_season_id = ANY(%(editions)s) AND a.stage IS NULL
), trusted AS (
  SELECT coalesce(o.competition_season_id, a.competition_season_id) AS competition_season_id
  FROM official o FULL JOIN own a ON a.competition_season_id = o.competition_season_id AND a.team_id = o.team_id
    AND a.group_name IS NOT DISTINCT FROM o.group_name
  GROUP BY 1
  HAVING bool_and(o.team_id IS NOT NULL) AND NOT bool_or(coalesce(o.conflict, false))
     AND (bool_and(a.team_id IS NULL) OR coalesce(bool_and(o.played = a.played), false))
)
SELECT DISTINCT ON (competition_season_id, team_id) competition_season_id, team_id, position FROM (
  SELECT o.competition_season_id, o.team_id, o.group_name, o.position FROM official o
  WHERE o.competition_season_id IN (SELECT competition_season_id FROM trusted)
  UNION ALL
  SELECT a.competition_season_id, a.team_id, a.group_name, a.position FROM own a
  WHERE a.competition_season_id NOT IN (SELECT competition_season_id FROM trusted)
) t
WHERE position IS NOT NULL
ORDER BY competition_season_id, team_id, (group_name IS NULL) DESC, position"""
# A club's league of the year: the measured league it played most finished matches of.
CLUB_LEAGUES = """
SELECT DISTINCT ON (t.team) t.team, coalesce(ls.level, l.level)
FROM core.matches m
JOIN core.competition_seasons cs ON cs.id = m.competition_season_id AND cs.archive_key IS NULL
JOIN agg.league_levels l ON l.competition_id = cs.competition_id
LEFT JOIN agg.league_level_seasons ls ON ls.competition_id = cs.competition_id AND ls.season_id = cs.season_id
CROSS JOIN LATERAL (VALUES (m.home_team_id), (m.away_team_id)) t(team)
WHERE m.season_id = ANY(%(seasons)s) AND m.status = 'finished' AND m.match_date >= %(start)s AND m.match_date < %(end)s
  AND t.team = ANY(%(teams)s)
GROUP BY t.team, cs.competition_id, ls.level, l.level
ORDER BY t.team, count(*) DESC, cs.competition_id"""
# Club Elo ratings of top-flight league editions for live facteur_rivaux (02-ballon-dor.md §3.A).
# Join tp.season_id = m.season_id so editions stored in season + 1 read their own physical season's Elo.
LEAGUE_CLUB_ELOS = """
SELECT m.competition_season_id, tp.team_id, tp.elo::float8
FROM agg.team_power tp
JOIN (
  SELECT DISTINCT m.competition_season_id, m.season_id, t.team_id
  FROM core.matches m
  CROSS JOIN LATERAL (VALUES (m.home_team_id), (m.away_team_id)) t(team_id)
  WHERE m.season_id = ANY(%(seasons)s) AND m.competition_season_id = ANY(%(editions)s) AND m.status = 'finished'
) m ON m.team_id = tp.team_id AND m.season_id = tp.season_id
WHERE tp.season_id = ANY(%(seasons)s) AND tp.scope = 'clubs' AND tp.elo IS NOT NULL"""
# Live points and remaining games per team for unfinished leagues (rank_secured, 02-ballon-dor.md §3.B).
LEAGUE_POINTS_REMAINING = """
SELECT m.competition_season_id, t.team_id,
  sum(CASE
    WHEN m.status IN ('finished', 'awarded') AND m.home_score IS NOT NULL AND m.away_score IS NOT NULL THEN
      CASE WHEN t.won THEN 3 WHEN m.home_score = m.away_score THEN 1 ELSE 0 END
    ELSE 0 END)::int AS pts,
  count(*) FILTER (WHERE m.status NOT IN ('finished', 'awarded', 'canceled'))::int AS rem
FROM core.matches m
CROSS JOIN LATERAL (VALUES
  (m.home_team_id, m.home_score > m.away_score),
  (m.away_team_id, m.away_score > m.home_score)
) t(team_id, won)
WHERE m.season_id = ANY(%(seasons)s) AND m.competition_season_id = ANY(%(editions)s) AND m.status <> 'canceled'
GROUP BY 1, 2"""
# Finished international matches with round metadata for stakes-weighted participation share (02-ballon-dor.md §3.A).
INTL_TEAM_MATCH_STAKES = """
SELECT m.competition_season_id, t.team_id, m.id, r.stage::text, r.name,
  (m.home_score_et IS NOT NULL AND m.away_score_et IS NOT NULL)
FROM core.matches m
LEFT JOIN core.rounds r ON r.id = m.round_id
CROSS JOIN LATERAL (VALUES (m.home_team_id), (m.away_team_id)) t(team_id)
WHERE m.season_id = ANY(%(seasons)s) AND m.competition_season_id = ANY(%(editions)s) AND m.status = 'finished'"""
INTL_PLAYER_MINUTES = """
SELECT m.competition_season_id, s.team_id, s.player_id, m.id, s.minutes_played::float8
FROM core.player_match_stats s
JOIN core.matches m ON m.id = s.match_id AND m.season_id = s.season_id AND m.status = 'finished'
WHERE s.season_id = ANY(%(seasons)s) AND m.competition_season_id = ANY(%(editions)s) AND s.minutes_played > 0"""
# Latest published international winner honours before `season` per canonical family (N-1 / N-2 / N-4 back-to-back).
PREV_WON_HONOURS = """
WITH latest AS (
  SELECT DISTINCT ON (h.family) h.family, h.season_id, h.run_id
  FROM agg.player_award_honours h
  JOIN agg.award_runs r ON r.id = h.run_id AND r.status = 'published'
  WHERE h.kind = 'international' AND h.reached = 'winner'
    AND h.family IS NOT NULL AND h.season_id < %(season)s
  ORDER BY h.family, h.season_id DESC, h.run_id DESC
)
SELECT l.family, l.season_id, l.run_id, h.player_id, h.share::float8
FROM latest l
JOIN agg.player_award_honours h
  ON h.run_id = l.run_id AND h.season_id = l.season_id
 AND h.family = l.family AND h.kind = 'international' AND h.reached = 'winner'
ORDER BY l.family, h.player_id"""


def _read_prev_won(conn, season):
    """Read latest published previous-edition international winners per canonical family (N-1/N-2/N-4).
    Returns (prev_won_shares {(family, player_id): share}, prev_won_digest {family: {season, run_id, digest}})."""
    rows = conn.execute(PREV_WON_HONOURS, {"season": season}).fetchall()
    by_fam = defaultdict(list)
    meta = {}
    shares = {}
    for fam, prev_season, run_id, player_id, sh in rows:
        sh_f = float(sh or 0.0)
        by_fam[fam].append((int(player_id), sh_f))
        meta[fam] = (int(prev_season), int(run_id))
        key = (fam, int(player_id))
        if sh_f > shares.get(key, 0.0):
            shares[key] = sh_f
    digest_map = {}
    for fam, entries in sorted(by_fam.items()):
        payload = "|".join(f"{pid}:{sh:.6f}" for pid, sh in sorted(entries))
        prev_season, run_id = meta[fam]
        digest_map[fam] = {
            "season": prev_season,
            "run_id": run_id,
            "digest": sha256(payload.encode("utf-8")).hexdigest()[:16],
        }
    return shares, digest_map


# Each player's minutes for his team in the editions' player rows.
EDITION_MINUTES = """
SELECT m.competition_season_id, s.team_id, s.player_id, sum(s.minutes_played)::float8
FROM core.player_match_stats s
JOIN core.matches m ON m.id = s.match_id AND m.season_id = s.season_id AND m.status = 'finished'
WHERE s.season_id = ANY(%(seasons)s) AND m.competition_season_id = ANY(%(editions)s) AND s.minutes_played > 0
GROUP BY 1, 2, 3"""
# A club edition without player rows: the club's PitchAPI matches between its first and last match of the edition.
WINDOW_MINUTES = """
WITH w AS (SELECT * FROM unnest(%(editions)s::integer[], %(teams)s::integer[], %(firsts)s::date[], %(lasts)s::date[]) AS w(edition, team, first, last)),
g AS (SELECT w.edition, w.team, m.id, m.season_id
      FROM core.matches m
      JOIN core.competition_seasons cs ON cs.id = m.competition_season_id AND cs.cup_key IS NULL AND cs.archive_key IS NULL
      CROSS JOIN LATERAL (VALUES (m.home_team_id), (m.away_team_id)) t(team)
      JOIN w ON w.team = t.team AND m.match_date BETWEEN w.first AND w.last
      WHERE m.season_id = ANY(%(seasons)s) AND m.status = 'finished'),
n AS (SELECT edition, team, count(*) AS games FROM g GROUP BY 1, 2)
SELECT g.edition, g.team, s.player_id, sum(s.minutes_played)::float8, n.games
FROM g JOIN n USING (edition, team)
JOIN core.player_match_stats s ON s.season_id = g.season_id AND s.match_id = g.id AND s.team_id = g.team AND s.minutes_played > 0
GROUP BY 1, 2, 3, 5"""
# The players seen with a national team: a PitchAPI match for it, or a linked scorer of the tournament (§57).
SEEN = """
SELECT DISTINCT s.team_id, s.player_id
FROM core.player_match_stats s
JOIN core.matches m ON m.season_id = s.season_id AND m.id = s.match_id
WHERE s.season_id = ANY(%(seasons)s) AND s.team_id = ANY(%(nations)s)
  AND (m.home_team_id = ANY(%(nations)s) OR m.away_team_id = ANY(%(nations)s))
UNION
SELECT CASE g.side WHEN 'home' THEN m.home_team_id ELSE m.away_team_id END, g.player_id
FROM core.international_goals g JOIN core.matches m ON m.id = g.match_id
WHERE m.season_id = ANY(%(seasons)s) AND m.competition_season_id = ANY(%(editions)s) AND g.player_id IS NOT NULL AND NOT g.own_goal"""
# The cards of the covered player-matches of the year, and each player's covered minutes.
CARDS = """
SELECT e.player_id, bool_or(e.event_type::text = 'yellow_card'), bool_or(e.event_type::text = 'second_yellow'), bool_or(e.event_type::text = 'red_card')
FROM core.match_events e
JOIN core.match_coverage mc ON mc.season_id = e.season_id AND mc.match_id = e.match_id AND mc.events = 'ok'
JOIN core.matches m ON m.id = e.match_id AND m.season_id = e.season_id AND m.status = 'finished' AND m.match_date >= %(start)s AND m.match_date < %(end)s
JOIN core.competition_seasons cs ON cs.id = m.competition_season_id AND cs.archive_key IS NULL
WHERE e.season_id = ANY(%(seasons)s) AND e.player_id IS NOT NULL AND e.event_type::text IN ('yellow_card', 'second_yellow', 'red_card')
GROUP BY e.player_id, e.match_id"""
COVERED = """
SELECT s.player_id, sum(s.minutes_played)::float8
FROM core.player_match_stats s
JOIN core.match_coverage mc ON mc.season_id = s.season_id AND mc.match_id = s.match_id AND mc.events = 'ok'
JOIN core.matches m ON m.id = s.match_id AND m.season_id = s.season_id AND m.status = 'finished' AND m.match_date >= %(start)s AND m.match_date < %(end)s
JOIN core.competition_seasons cs ON cs.id = m.competition_season_id AND cs.archive_key IS NULL
WHERE s.season_id = ANY(%(seasons)s) AND s.minutes_played > 0
GROUP BY 1"""


# The copies of the finals without a shoot-out (§60.3): a finished match of another edition, any year, of the same two
# teams, at most a day apart, with both shoot-out scores; award.lent_shootouts keeps those of the same real competition
# and score. Through the teams' indexes (matches_home_season, matches_away_season).
COPIES = """
WITH f AS (SELECT * FROM unnest(%(ids)s::integer[], %(editions)s::integer[], %(homes)s::integer[], %(aways)s::integer[], %(days)s::date[])
           AS f(final, edition, home, away, day))
SELECT f.final, m.competition_season_id, cs.cup_key, coalesce(cp.provider_key, op.provider_key), m.match_date, m.home_team_id, m.away_team_id, m.home_score, m.away_score,
  m.home_score_et, m.away_score_et, m.home_penalty_score, m.away_penalty_score
FROM f
JOIN core.matches m ON m.home_team_id IN (f.home, f.away) AND m.away_team_id IN (f.home, f.away) AND m.home_team_id <> m.away_team_id
  AND m.match_date BETWEEN f.day - 1 AND f.day + 1 AND m.id <> f.final AND m.competition_season_id <> f.edition AND m.status = 'finished'
  AND m.home_penalty_score IS NOT NULL AND m.away_penalty_score IS NOT NULL
JOIN core.competition_seasons cs ON cs.id = m.competition_season_id
LEFT JOIN core.provider_ids cp ON cp.entity_type = 'competition' AND cp.provider = 'pitchapi' AND cp.is_current AND cp.entity_id = cs.competition_id
LEFT JOIN core.provider_ids op ON op.entity_type = 'competition' AND op.provider = 'opta' AND op.is_current AND op.entity_id = cs.competition_id"""
# The PitchAPI key and the two teams' names of the finals REVIEWED_SHOOTOUTS may name (§60.3).
LISTED = """
SELECT m.id, p.provider_key, h.name, a.name
FROM core.matches m
JOIN core.provider_ids p ON p.entity_type = 'match' AND p.provider = 'pitchapi' AND p.is_current AND p.entity_id = m.id
JOIN core.teams h ON h.id = m.home_team_id
JOIN core.teams a ON a.id = m.away_team_id
WHERE m.id = ANY(%(ids)s) AND p.provider_key = ANY(%(keys)s)"""

# Shoot-outs a reviewed list gives the race (§60.3; hugo, 24 Nov 2026, 21:05 Paris, decision card « Donner par une liste
# relue le vainqueur de trois finales européennes ? »: « Oui, une liste relue »: these three finals and no other). PitchAPI's
# rows hold no shoot-out, their events no shoot-out goal, and no other edition holds a copy. The shape of
# archives.VERIFIED_SHOOTOUTS (date, team1, team2, score, kicks, the source), which types a goal-only archive's rows at
# import: the race writes no match row, so it keeps its own list. Keyed by PitchAPI's match key (the source's own id,
# api.public_id's), bound to its competition, its date, the two teams by name (team1's kicks first, as OpenFootball's
# line reads: the base may put the other at home) and the score after extra time: an entry is used only for that
# match, when its row holds no shoot-out and no copy lends one. Values read in OpenFootball's files on 24 Nov 2026
# (/mnt/project-files/vega-ballon-dor/evidence/shootouts_openfootball_2026-11-24.txt).
OPENFOOTBALL_UEFA = "https://raw.githubusercontent.com/openfootball/champions-league/master/"
REVIEWED_SHOOTOUTS = {
    key: {"competition": competition, "date": day, "team1": team1, "team2": team2, "score": score, "kicks": kicks,
          "source": OPENFOOTBALL_UEFA + path, "line": line}
    for key, competition, day, team1, team2, score, kicks, path, line in (
        ("m_0mZCDy", "l_38d9HA", "2022-05-18", "Eintracht Frankfurt", "Rangers FC", [1, 1], [5, 4], "2021-22/el.txt",
         "Eintracht Frankfurt (GER) v Rangers FC (SCO)         5-4 pen. 1-1 a.e.t. (1-1, 0-0)"),
        ("m_2JTU0J", "l_38d9HA", "2023-05-31", "Sevilla FC", "AS Roma", [1, 1], [4, 1], "2022-23/el.txt",
         "Sevilla FC (ESP)        v AS Roma (ITA)            4-1 pen. 1-1 a.e.t. (1-1, 0-1)"),
        ("m_0DIsqq", "l_0bfbkO", "2026-05-30", "Paris Saint-Germain FC", "Arsenal FC", [1, 1], [4, 3], "2025-26/cl.txt",
         "Paris Saint-Germain FC (FRA) v Arsenal FC (ENG)         4-3 pen. 1-1 a.e.t. (1-1, 0-1)"),
    )
}


def _played(score, extra):
    """A match's score after extra time when it has one, else its score: (home, away)."""
    return tuple(extra) if extra is not None and None not in extra else tuple(score)


def _same_competition_for_shootout(copy_key, final_key, provider_key, cup_key):
    """Match a shootout copy against a final across raw provider keys OR canonical international families
    (e.g. Opta UEFA_Euros <-> open-cups:euro so deduplicating open-cups never drops penalty shootouts)."""
    if copy_key == final_key:
        return True
    fam_copy = family_of(provider_key=provider_key, cup_key=cup_key)
    if fam_copy is None:
        return False
    if isinstance(final_key, tuple) and len(final_key) == 2 and final_key[0] == "family":
        fam_final = final_key[1]
    elif isinstance(final_key, str):
        fam_final = family_of(provider_key=final_key) or family_of(cup_key=f"{final_key}:-")
    else:
        fam_final = None
    return fam_final is not None and fam_copy == fam_final


def lent_shootouts(finals, copies, competitions):
    """{final: (home, away) shoot-out} its copy lends (§60.3, the copy test of rule 43.2). finals: [(match, edition,
    home, away, day, score home, score away, extra home, extra away)] without a shoot-out; copies: [(final, edition,
    cup key, PitchAPI/Opta key, day, home, away, score home, score away, extra home, extra away, kicks home, kicks away)];
    competitions: {edition: _competition()} of the finals' editions. Copies that disagree lend nothing."""
    out = {}
    for match, edition, home, away, day, hs, as_, he, ae in finals:
        played = _played((hs, as_), (he, ae))
        lent = set()
        for final, c_edition, cup_key, provider_key, c_day, c_home, c_away, chs, cas, che, cae, chp, cap in copies:
            if final != match or c_edition == edition or {c_home, c_away} != {home, away} or day is None or c_day is None:
                continue
            copy_comp = _competition(c_edition, provider_key, cup_key)[0]
            if abs((c_day - day).days) > 1 or None in (chp, cap) or chp == cap or not _same_competition_for_shootout(copy_comp, competitions[edition][0], provider_key, cup_key):
                continue
            c_played = _played((chs, cas), (che, cae))
            same = c_home == home
            if (c_played if same else c_played[::-1]) != played:
                continue
            lent.add((chp, cap) if same else (cap, chp))
        if len(lent) == 1:
            out[match] = lent.pop()
    return out


_NAME_NOISE = {"fc", "cf", "sc", "as", "ac", "afc", "club", "de"}


def _name(text):
    import unicodedata

    plain = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode().lower()
    return frozenset(w for w in plain.replace("-", " ").replace(".", " ").split() if w not in _NAME_NOISE)


def same_team(listed, base):
    """Whether a list's team name and the base's name one club: their words, less « FC », « AS »…, equal or one within the other."""
    a, b = _name(listed), _name(base)
    return bool(a and b) and (a <= b or b <= a)


def listed_shootouts(finals, keys, competitions, entries=None):
    """{final: (home, away) shoot-out} REVIEWED_SHOOTOUTS gives (§60.3). finals as lent_shootouts'; keys: {match:
    (PitchAPI key, home's name, away's name)}. An entry is used for its match alone, when its competition, date, the two
    teams (by name, either at home) and the score after extra time agree."""
    entries = REVIEWED_SHOOTOUTS if entries is None else entries
    out = {}
    for match, edition, home, away, day, hs, as_, he, ae in finals:
        key, home_name, away_name = keys.get(match, (None, None, None))
        entry = entries.get(key)
        if entry is None or competitions[edition][0] != entry["competition"] or day is None or day.isoformat() != entry["date"]:
            continue
        straight = same_team(entry["team1"], home_name) and same_team(entry["team2"], away_name)
        crossed = same_team(entry["team1"], away_name) and same_team(entry["team2"], home_name)
        if straight == crossed:
            continue  # neither orientation, or both: not this match
        score, kicks = (entry["score"], entry["kicks"]) if straight else (entry["score"][::-1], entry["kicks"][::-1])
        if _played((hs, as_), (he, ae)) != tuple(score):
            continue  # the base wins: another score, the entry ignored
        out[match] = tuple(kicks)
    return out


def national_cups(held):
    """Award v2 national cups summary: every domestic cup is auto-weighted by its club's
    domestic league factor (no hardcoded 5-country all-or-nothing gate)."""
    held = sorted(c for c in held if c)
    return {"counted": bool(held), "held": held, "mode": "auto_league_factor"}


# One real competition two sources hold for the same year (§60, 60ae): an edition of the left source is the right one's
# competition. open-matchday's copies of PitchAPI's leagues and UEFA competitions (open_matchday.COVERED) are added by
# _competition.
SAME_COMPETITION = {
    "open-cups:world-cup-history": "l_1XLtP0",  # OpenFootball's World Cup (2022, 2026) is PitchAPI's
    "open-matchday:GER_CUP_dfb-pokal": "openligadb:germany-cup",  # power.SUPERSEDED: the German cup is OpenLigaDB's
}


SOURCE_ORDER = {"openligadb": 1, "open-cups": 2}  # PitchAPI 0; open-matchday, International Results and the others 3


def _cup_groups():
    """{family: the family of the group's source read first}: the national cups curated.CUP_LOGO_ALSO names as one cup
    (§60.3; a group with a key power._cup_country names: the Nations League pair is no national cup)."""
    from .sources.curated import CUP_LOGO_ALSO

    out = {}
    for site, also in CUP_LOGO_ALSO.items():
        members = [site, *(key.removeprefix("cup:") for key in also)]
        if not any(power._cup_country(f"{m}:-") for m in members):
            continue
        first = min(members, key=lambda m: (SOURCE_ORDER.get(m.split(":")[0], 3), m))
        out.update({m: first for m in members})
    return out


def _competition(edition, provider_key, cup_key):
    """(the real competition an edition is of, the order its source is read in: PitchAPI's 0, OpenLigaDB's 1,
    OpenFootball's 2, the others 3). An edition of no named source is a competition of its own."""
    from .sources.open_matchday import COVERED

    if provider_key:
        return provider_key, 0
    parts = str(cup_key or "").split(":")
    if len(parts) != 3:
        return ("edition", edition), 0
    family = f"{parts[0]}:{parts[1]}"
    same = SAME_COMPETITION.get(family) or (COVERED.get(parts[1]) if parts[0] == "open-matchday" else None) or _cup_groups().get(family)
    return same or family, SOURCE_ORDER.get(parts[0], 3)


def _edition_rank(edition, team, facts, order, honoured, minutes, fin_idx, max_fin):
    """Priority tuple (smaller is better) to choose strictly one edition per (competition_key, team):
    1. Completed/active coverage beats empty fixture-only shells (played == 0 and no reached round)
       AND beats stale pending rounds (an unplayed scheduled round when another copy already holds a
       finished knockout outcome at or beyond that round).
    2. Source priority order (PitchAPI 0 < Opta 1 < OpenLigaDB 2 < OpenFootball 3 < other 4):
       an authoritative source with a genuinely finished outcome is never overridden by a contradicting
       lower-priority copy.
    3. Tie-breakers within the same source tier: furthest resolved round, direct minutes, matches played, edition id."""
    played = int((facts or {}).get("played") or 0)
    reached, reason = (honoured or {}).get((edition, team), (None, None))
    reached_idx = ROUNDS.index(reached) if reached in ROUNDS else -1
    resolved = 0 if (reached is not None and reason is None) else 1
    has_minutes = 0 if bool((minutes or {}).get((edition, team))) else 1
    is_round_finished = reached_idx >= 0 and fin_idx >= reached_idx
    stale_pending = reached_idx >= 0 and not is_round_finished and max_fin >= reached_idx
    empty_shell = played == 0 and reached_idx < 0
    return (1 if (empty_shell or stale_pending) else 0, order, -reached_idx, resolved, has_minutes, -played, edition)


def one_per_competition(teams, competitions, *, honoured=None, minutes=None, finished_rounds=None):
    """`teams` ({(edition, team): facts}) reduced to strictly ONE edition per `(competition_key, team)`,
    preferring genuinely completed copies over empty fixture shells or stale scheduled knockout rounds,
    while preserving higher-priority authoritative sources when outcomes are finished."""
    fin_by_pair = {}
    max_fin_by_group = {}
    for (edition, team), facts in teams.items():
        key, _order = competitions[edition]
        if finished_rounds is not None:
            fin_idx = int(finished_rounds.get((edition, team), -1))
        else:
            played = int((facts or {}).get("played") or 0)
            reached, _ = (honoured or {}).get((edition, team), (None, None))
            fin_idx = ROUNDS.index(reached) if (played > 0 and reached in ROUNDS) else -1
        fin_by_pair[(edition, team)] = fin_idx
        prev_max = max_fin_by_group.get((key, team), -1)
        if fin_idx > prev_max:
            max_fin_by_group[(key, team)] = fin_idx

    chosen = {}
    for (edition, team), facts in teams.items():
        key, order = competitions[edition]
        rank = _edition_rank(
            edition,
            team,
            facts,
            order,
            honoured,
            minutes,
            fin_by_pair[(edition, team)],
            max_fin_by_group.get((key, team), -1),
        )
        prev = chosen.get((key, team))
        if prev is None or rank < prev[0]:
            chosen[(key, team)] = (rank, edition)
    winners = {(edition, team) for (_, team), (_, edition) in chosen.items()}
    return {k: v for k, v in teams.items() if k in winners}


def _international_key(family, *, provider_key=None, opta_key=None, cup_key=None):
    """Canonical deduplication key for international competitions: collapses PitchAPI, Opta,
    open-cups, and open-matchday copies of the same tournament family in an award year,
    preferring sources with player-minute coverage (PitchAPI 0 < Opta 1 < OpenLigaDB 2 < OpenFootball 3 < other 4)."""
    if provider_key:
        order = 0
    elif opta_key:
        order = 1
    else:
        src = str(cup_key or "").split(":")[0]
        order = {"openligadb": 2, "open-cups": 3}.get(src, 4)
    return ("family", family), order


def read_inputs(conn, season):
    """The year's honours, before the players' shares are kept, and its cards: set-based reads of
    the results, the rounds, the tables and the events (a dozen queries whatever the year's size)."""
    start, end = power.award_year(season)
    seasons = [season, season + 1]
    window = {"season": season, "seasons": seasons, "start": start, "end": end}
    editions, competitions, dedup_competitions, held = {}, {}, {}, set()
    for edition, competition, kind, cup_key, provider_key, league_level, top, country_code, db_family, opta_key, comp_name in conn.execute(EDITIONS, window).fetchall():
        raw_comp = _competition(edition, provider_key or opta_key, cup_key)
        competitions[edition] = raw_comp
        dedup_competitions[edition] = raw_comp
        fam = family_of(db_family=db_family, provider_key=provider_key, opta_key=opta_key, cup_key=cup_key, name=comp_name, season=season)
        if fam in EXCLUDED_FAMILIES:
            continue
        if fam in COMPETITION_VALUE:
            prestige = round(1.0 + 0.30 * COMPETITION_VALUE[fam], 4)
            editions[edition] = (INTERNATIONAL, None, prestige, cup_key, fam, None)
            dedup_competitions[edition] = _international_key(fam, provider_key=provider_key, opta_key=opta_key, cup_key=cup_key)
        elif kind == "cup" or power._cup_country(cup_key):
            cup_country = _national_cup_country(cup_key, country_code)
            if cup_country:
                editions[edition] = (NATIONAL_CUP, None, None, cup_key, None, cup_country)
                held.add(cup_country)
        elif league_level is not None and top and cup_key is None and kind != "international":
            editions[edition] = (LEAGUE, float(league_level), None, cup_key, None, country_code)
    cups = national_cups(held)
    ids = sorted(editions)
    teams, progress = {}, defaultdict(lambda: [0, 0])
    for edition, team, finished, total, first, last, national in conn.execute(TEAM_MATCHES, {"editions": ids}).fetchall():
        teams[(edition, team)] = {"played": finished, "matches": total, "first": first, "last": last, "national": bool(national)}
    knockouts = with_shootouts(conn, editions, competitions, conn.execute(KNOCKOUTS, {"editions": [e for e in ids if editions[e][0] != LEAGUE]}).fetchall())
    honoured = _reached(editions, knockouts)
    finished_rounds = _reached_finished(editions, knockouts, honoured)
    minutes = defaultdict(dict)
    for edition, team, player, total in conn.execute(EDITION_MINUTES, {"seasons": seasons, "editions": ids}).fetchall():
        minutes[(edition, team)][player] = total
    all_teams = dict(teams)
    teams = one_per_competition(teams, dedup_competitions, honoured=honoured, minutes=minutes, finished_rounds=finished_rounds)
    # If a completed lower-priority copy won over an incomplete higher-priority copy that had player minutes,
    # carry over the team's direct tournament minutes so verified minutes are not lost.
    by_key_team = defaultdict(list)
    for e, t in all_teams:
        by_key_team[(dedup_competitions[e][0], t)].append(e)
    for e_win, t in teams:
        if (e_win, t) not in minutes:
            donor = min(
                (e for e in by_key_team[(dedup_competitions[e_win][0], t)] if (e, t) in minutes),
                key=lambda e: (dedup_competitions[e][1], -int(all_teams[(e, t)].get("played") or 0), e),
                default=None,
            )
            if donor is not None:
                minutes[(e_win, t)] = dict(minutes[(donor, t)])
    leagues = [e for e in ids if editions[e][0] == LEAGUE]
    for edition, finished, total in conn.execute(
            "SELECT competition_season_id, count(*) FILTER (WHERE status IN ('finished', 'awarded')), count(*) FROM core.matches "
            "WHERE season_id = ANY(%s) AND competition_season_id = ANY(%s) AND status <> 'canceled' GROUP BY 1",
            (seasons, leagues)).fetchall():
        progress[edition] = [finished, total]
    ranks = {(e, t): pos for e, t, pos in conn.execute(STANDINGS, {"editions": leagues}).fetchall()} if leagues else {}
    # Unfinished single-table league editions: read points and remaining games for worst-case rank_secured (02 §3.B).
    # Exclude split / playoff / multi-group leagues (MLS, Belgium, Scotland, Liga MX) until officially finished
    # (and propagate the exclusion to honours_of so they receive strictly 0 credit rather than falling back to ranks).
    unfinished_leagues = [e for e in leagues if progress.get(e, [0, 0])[0] < progress.get(e, [0, 0])[1]]
    excluded_unfinished_leagues = set()
    league_tables = {}
    if unfinished_leagues:
        excluded_unfinished_leagues = {
            ed for (ed,) in conn.execute(
                """SELECT DISTINCT competition_season_id FROM core.rounds
                   WHERE competition_season_id = ANY(%s) AND stage IN ('playoff', 'knockout')
                   UNION
                   SELECT DISTINCT competition_season_id FROM agg.standings
                   WHERE competition_season_id = ANY(%s) AND (group_name IS NOT NULL OR stage IS NOT NULL)""",
                (unfinished_leagues, unfinished_leagues),
            ).fetchall()
        }
        flat_unfinished = [e for e in unfinished_leagues if e not in excluded_unfinished_leagues]
        if flat_unfinished:
            pts_by_ed = defaultdict(dict)
            rem_by_ed = defaultdict(dict)
            for ed, tid, pts, rem in conn.execute(LEAGUE_POINTS_REMAINING, {"seasons": seasons, "editions": flat_unfinished}).fetchall():
                pts_by_ed[ed][tid] = int(pts)
                rem_by_ed[ed][tid] = int(rem)
            for ed in flat_unfinished:
                if pts_by_ed[ed]:
                    league_tables[ed] = (dict(pts_by_ed[ed]), dict(rem_by_ed[ed]))
    # Top-flight club Elo maps for facteur_rivaux (02 §3.A).
    league_club_elos = defaultdict(dict)
    if leagues:
        for ed, tid, elo_val in conn.execute(LEAGUE_CLUB_ELOS, {"seasons": seasons, "editions": leagues}).fetchall():
            league_club_elos[ed][tid] = float(elo_val)
    country_club_elos = {}
    for ed in leagues:
        cc = editions[ed][5]
        if cc and len(league_club_elos.get(ed, {})) >= TOP_RIVALS_COUNT + 1:
            cur_ref = max_rivals_reference({ed: league_club_elos[ed]})
            prev_ed = country_club_elos.get(cc)
            if prev_ed is None or cur_ref > prev_ed[0]:
                country_club_elos[cc] = (cur_ref, league_club_elos[ed])
    country_club_elos = {cc: elos for cc, (_, elos) in country_club_elos.items()}
    max_rivals_elo = max_rivals_reference(league_club_elos) if league_club_elos else DEFAULT_MAX_RIVALS_ELO
    # Stakes-weighted participation share for international knockout competitions (02 §3.A).
    intl_editions = [e for e in ids if editions[e][0] == INTERNATIONAL]
    staked_shares = {}
    if intl_editions:
        team_match_info = defaultdict(dict)
        for ed, tid, mid, stg, rname, has_et in conn.execute(INTL_TEAM_MATCH_STAKES, {"seasons": seasons, "editions": intl_editions}).fetchall():
            fam = editions[ed][4]
            # Complementary cups (cup_key IS NOT NULL) store default stage='regular'; rely on round name like reached_round().
            eff_stg = None if editions[ed][3] else stg
            st = unified_engine.award_match_stake(fam, eff_stg, rname)
            team_match_info[(ed, tid)][mid] = (bool(has_et), float(st))
        player_match_mins = defaultdict(lambda: defaultdict(dict))
        max_by_match = {}
        for ed, tid, pid, mid, mins in conn.execute(INTL_PLAYER_MINUTES, {"seasons": seasons, "editions": intl_editions}).fetchall():
            mv = float(mins)
            player_match_mins[(ed, tid)][pid][mid] = mv
            if mv > max_by_match.get(mid, 0.0):
                max_by_match[mid] = mv
        for key, match_map in team_match_info.items():
            if not match_map or key not in player_match_mins:
                continue
            # Use 120 min denominator on ET matches once ANY player on the fixture records >95 min,
            # guaranteeing identical match duration for both sides while respecting 90-capped providers.
            by_p = {}
            for pid, pmins in player_match_mins[key].items():
                apps = [
                    (pmins.get(mid, 0.0), 120.0 if (has_et and max_by_match.get(mid, 0.0) > 95.0) else 90.0, st)
                    for mid, (has_et, st) in match_map.items()
                ]
                sh_val = stakes_weighted_share(apps)
                if sh_val > 0.0:
                    by_p[pid] = sh_val
            if by_p:
                staked_shares[key] = by_p
        # Carry over stakes-weighted shares from a dedup donor ONLY when the donor covers at least as many
        # matches as the winning copy (otherwise keep minutes / winning_played so an incomplete 6-game donor
        # never inflates a player to share=1.0 on a 13-game tournament winner).
        for e_win, t in teams:
            if (e_win, t) not in staked_shares:
                win_played = int(all_teams[(e_win, t)].get("played") or 0)
                donor = min(
                    (
                        e for e in by_key_team[(dedup_competitions[e_win][0], t)]
                        if (e, t) in staked_shares and len(team_match_info.get((e, t), {})) >= win_played
                    ),
                    key=lambda e: (dedup_competitions[e][1], -int(all_teams[(e, t)].get("played") or 0), e),
                    default=None,
                )
                if donor is not None:
                    staked_shares[(e_win, t)] = dict(staked_shares[(donor, t)])
    prev_won_shares, prev_won_digest = _read_prev_won(conn, season)
    strongest = conn.execute(
        """SELECT coalesce(
             (SELECT max(ls.level) FROM agg.league_level_seasons ls
              JOIN agg.league_levels l ON l.competition_id = ls.competition_id
              WHERE ls.season_id = %(season)s AND coalesce(l.tier, 1) = 1 AND l.universe = 'men'),
             (SELECT max(l.level) FROM agg.league_levels l
              WHERE coalesce(l.tier, 1) = 1 AND l.universe = 'men')
           )""",
        {"season": season},
    ).fetchone()[0]
    country_leagues = {c: float(lv) for c, lv in conn.execute(COUNTRY_LEAGUES, {"season": season}).fetchall() if lv is not None}
    cup_clubs = sorted({t for (e, t), x in teams.items() if editions[e][0] == NATIONAL_CUP and not x["national"]})
    club_leagues = dict(conn.execute(CLUB_LEAGUES, {**window, "teams": cup_clubs}).fetchall()) if cup_clubs else {}
    wanted = [(e, t) for (e, t), x in teams.items() if (e, t) not in minutes and (editions[e][0] == LEAGUE or (e, t) in honoured)]
    window_rows = [(e, t) for e, t in wanted if not teams[(e, t)]["national"]]
    windows = {}
    if window_rows:
        for edition, team, player, total, games in conn.execute(WINDOW_MINUTES, {
                "seasons": seasons, "editions": [e for e, _ in window_rows], "teams": [t for _, t in window_rows],
                "firsts": [teams[k]["first"] for k in window_rows], "lasts": [teams[k]["last"] for k in window_rows]}).fetchall():
            windows.setdefault((edition, team), [games, {}])[1][player] = total
    nations = sorted({t for e, t in wanted if teams[(e, t)]["national"]})
    seen = set()
    if nations:
        seen = {(t, p) for t, p in conn.execute(SEEN, {"seasons": seasons, "nations": nations, "editions": [e for e, _ in wanted]}).fetchall()}
    cards = defaultdict(int)
    for player, yellow, second, red in conn.execute(CARDS, window).fetchall():
        cards[player] += _points({k for k, on in (("yellow_card", yellow), ("second_yellow", second), ("red_card", red)) if on})
    covered = dict(conn.execute(COVERED, window).fetchall())
    return {"editions": editions, "teams": teams, "progress": dict(progress), "ranks": ranks, "strongest": strongest,
            "country_leagues": country_leagues, "club_leagues": club_leagues,
            "league_club_elos": dict(league_club_elos), "country_club_elos": country_club_elos,
            "max_rivals_elo": max_rivals_elo, "league_tables": league_tables,
            "excluded_unfinished_leagues": excluded_unfinished_leagues,
            "staked_shares": staked_shares, "prev_won_shares": prev_won_shares, "prev_won_digest": prev_won_digest,
            "minutes": dict(minutes), "honoured": honoured, "windows": windows, "seen": seen, "national_cups": cups,
            "cards": {p: (cards.get(p, 0), covered.get(p, 0.0)) for p in set(cards) | set(covered)}}


EVENT_SHOOTOUTS = """
SELECT m.id,
  count(*) FILTER (WHERE s.team_id = m.home_team_id AND s.outcome = 'goal'),
  count(*) FILTER (WHERE s.team_id = m.away_team_id AND s.outcome = 'goal')
FROM core.matches m
JOIN core.shots s ON s.season_id = m.season_id AND s.match_id = m.id AND s.period = 'penalties'
WHERE m.id = ANY(%(ids)s)
GROUP BY m.id
HAVING count(*) FILTER (WHERE s.team_id = m.home_team_id AND s.outcome = 'goal')
    <> count(*) FILTER (WHERE s.team_id = m.away_team_id AND s.outcome = 'goal')"""


def with_shootouts(conn, editions, competitions, rows):
    """KNOCKOUTS' rows, less the match id: a finished final without home/away penalty scores
    checks (1) penalty-period shot goals in core.shots, (2) a lent copy in COPIES, and only
    then (3) the residual REVIEWED_SHOOTOUTS list. Nothing is written to match rows."""
    finals = [(r[13], r[0], r[2], r[3], r[1], r[5], r[6], r[7], r[8]) for r in rows
              if r[4] and (r[9] is None or r[10] is None) and reached_round(None if editions[r[0]][3] else r[11], r[12]) == "final"]
    lent = {}
    if finals:
        try:
            for mid, hp, ap in conn.execute(EVENT_SHOOTOUTS, {"ids": [f[0] for f in finals]}).fetchall():
                if hp is not None and ap is not None and hp != ap:
                    lent[mid] = (int(hp), int(ap))
        except Exception:
            pass
        need_copy = [f for f in finals if f[0] not in lent]
        if need_copy:
            copies = conn.execute(COPIES, {"ids": [f[0] for f in need_copy], "editions": [f[1] for f in need_copy],
                                           "homes": [f[2] for f in need_copy], "aways": [f[3] for f in need_copy],
                                           "days": [f[4] for f in need_copy]}).fetchall()
            lent.update(lent_shootouts(need_copy, copies, competitions))
        rest = [f for f in finals if f[0] not in lent]
        if rest and REVIEWED_SHOOTOUTS:
            keys = {m: (key, h, a) for m, key, h, a in conn.execute(LISTED, {"ids": [f[0] for f in rest], "keys": sorted(REVIEWED_SHOOTOUTS)}).fetchall()}
            lent.update(listed_shootouts(rest, keys, competitions))
    return [(*r[:9], *lent[r[13]], *r[11:13]) if r[13] in lent else tuple(r[:13]) for r in rows]


def _reached(editions, knockouts):
    """{(edition, team): (reached, reason)} of the cups and international competitions: the furthest
    round a team has a match of, played or to play; the winner of the last final played."""
    best, finals = {}, defaultdict(list)
    for edition, day, home, away, finished, hs, as_, he, ae, hp, ap, stage, name in knockouts:
        reached = reached_round(None if editions[edition][3] else stage, name)  # a cup source's round: its name alone
        if reached is None:
            continue
        for team in (home, away):
            if team is not None and ((edition, team) not in best or ROUNDS.index(reached) > ROUNDS.index(best[(edition, team)][0])):
                best[(edition, team)] = (reached, None)
        if reached == "final":
            finals[edition].append((day, finished, home, away, (hs, as_), (he, ae), (hp, ap)))
    for edition, matches in finals.items():
        day, finished, home, away, score_, extra, shootout = max(matches, key=lambda m: (m[1], m[0] is not None, m[0] or date.min))
        legs = sorted((m for m in matches if {m[2], m[3]} == {home, away}), key=lambda m: m[0] or date.min)
        if len(legs) == 2 and legs[0][2] == legs[1][3]:
            # A final of two legs, each side at home once: won on aggregate, then the second leg's shoot-out.
            if not all(m[1] for m in legs):
                continue  # a leg still to play: no winner yet
            winner = aggregate_winner(legs)
            if winner is None:
                best[(edition, home)] = best[(edition, away)] = ("final", "no_winner")
            else:
                best[(edition, winner)] = ("winner", None)
            continue
        if not finished:
            continue
        winner = final_winner(score_, extra if None not in extra else None, shootout if None not in shootout else None)
        if winner is None:
            best[(edition, home)] = best[(edition, away)] = ("final", "no_winner")
        else:
            best[(edition, home if winner == "home" else away)] = ("winner", None)
    return best


def _reached_finished(editions, knockouts, honoured):
    """{(edition, team): highest ROUNDS index backed by a completely finished knockout tie (-1 if none)}.
    Requires every leg of a tie (including two-legged finals) to be finished before marking the round
    finished, so a stale unplayed second leg never suppresses a completed copy from another provider."""
    ties = defaultdict(list)
    for edition, _day, home, away, finished, _hs, _as, _he, _ae, _hp, _ap, stage, name in knockouts:
        reached = reached_round(None if editions[edition][3] else stage, name)
        if reached is None or home is None or away is None:
            continue
        ties[(edition, reached, frozenset((home, away)))].append(bool(finished))
    best = {}
    for (edition, reached, pair), states in ties.items():
        if not states or not all(states):
            continue
        idx = ROUNDS.index(reached)
        for team in pair:
            if idx > best.get((edition, team), -1):
                best[(edition, team)] = idx
    winner_idx = ROUNDS.index("winner")
    for key, (reached, _reason) in honoured.items():
        if reached == "winner":
            best[key] = winner_idx
    return best


def aggregate_winner(legs):
    """The team that wins a final of two legs [(day, finished, home, away, score, extra, shootout)], in order: the
    goals of both legs (a leg's score after extra time when it has one), then the second leg's shoot-out; None when
    level without one, or when a leg has no score."""
    total = defaultdict(int)
    for _, _, home, away, score_, extra, _ in legs:
        goals = extra if None not in extra else score_
        if None in goals:
            return None
        total[home] += goals[0]
        total[away] += goals[1]
    home, away = legs[1][2], legs[1][3]
    if total[home] != total[away]:
        return home if total[home] > total[away] else away
    shootout = legs[1][6]
    if None not in shootout and shootout[0] != shootout[1]:
        return home if shootout[0] > shootout[1] else away
    return None


def honours_of(inputs, players):
    """The honours of `players` (a set): one per player, team and edition, with its parameters and the
    player's share (no value yet: evaluate() gives it)."""
    out = []
    editions, teams = inputs["editions"], inputs["teams"]
    strongest = inputs["strongest"]
    country_leagues = inputs.get("country_leagues") or {}
    league_club_elos = inputs.get("league_club_elos") or {}
    country_club_elos = inputs.get("country_club_elos") or {}
    max_rivals_elo = inputs.get("max_rivals_elo")
    if max_rivals_elo is None and league_club_elos:
        max_rivals_elo = max_rivals_reference(league_club_elos)
    league_tables = inputs.get("league_tables") or {}
    excluded_unfinished = inputs.get("excluded_unfinished_leagues") or set()
    staked_shares = inputs.get("staked_shares") or {}
    prev_won_shares = inputs.get("prev_won_shares") or {}
    for (edition, team), facts in sorted(teams.items()):
        ed = editions[edition]
        kind, league_level, prestige = ed[0], ed[1], ed[2]
        family = ed[4] if len(ed) > 4 else None
        cup_country = ed[5] if len(ed) > 5 else None
        reason, reached, rank, progress, factor = None, None, None, None, None
        if kind == LEAGUE:
            finished, total = inputs["progress"].get(edition, (0, 0))
            raw_progress = finished / total if total else 0.0
            if finished < total and edition in excluded_unfinished:
                # Split / playoff / multi-group league still in progress: strictly 0 credit until finished (02 §3.B).
                rank, progress = None, 0.0
            elif finished < total and edition in league_tables:
                pts_map, rem_map = league_tables[edition]
                if team in pts_map:
                    secured = rank_secured(pts_map, rem_map, team)
                    rank = secured
                    progress = 1.0 if secured <= 4 else 0.0
                else:
                    rank, progress = None, 0.0
            else:
                rank, progress = inputs["ranks"].get((edition, team)), raw_progress
            club_elos = league_club_elos.get(edition)
            if club_elos and len(club_elos) >= TOP_RIVALS_COUNT + 1 and team in club_elos:
                factor = facteur_rivaux(
                    team,
                    club_elos,
                    max_rivals_elo=max_rivals_elo or DEFAULT_MAX_RIVALS_ELO,
                )
            else:
                factor = league_factor(league_level, strongest) if strongest is not None else 1.0
        else:
            if (edition, team) not in inputs["honoured"]:
                continue
            reached, reason = inputs["honoured"][(edition, team)]
            if kind == NATIONAL_CUP:
                if facts["national"]:
                    continue
                c_elos = country_club_elos.get(cup_country) if cup_country else None
                if c_elos and len(c_elos) >= TOP_RIVALS_COUNT + 1:
                    # Top-flight fairness: a top-flight club is judged against its top-3 domestic rivals;
                    # a lower-tier upset winner is judged against the country's top-3 top-flight clubs (incl. #1).
                    ref_team = team if team in c_elos else None
                    factor = facteur_rivaux(
                        ref_team,
                        c_elos,
                        max_rivals_elo=max_rivals_elo or DEFAULT_MAX_RIVALS_ELO,
                    )
                else:
                    top_flight = country_leagues.get(cup_country) if cup_country else None
                    lvl = top_flight if top_flight is not None else inputs["club_leagues"].get(team)
                    factor = league_factor(float(lvl), strongest) if lvl is not None and strongest is not None else 0.0
                    if lvl is None:
                        reason = reason or "no_league"
            else:
                factor = 1.0
        shares = {}
        if kind == INTERNATIONAL and (edition, team) in staked_shares:
            shares = {p: s for p, s in staked_shares[(edition, team)].items() if p in players}
        elif (edition, team) in inputs["minutes"]:
            shares = {p: share(m, facts["played"]) for p, m in inputs["minutes"][(edition, team)].items() if p in players}
        elif facts["national"]:
            shares = {p: national_share(True) for t, p in inputs["seen"] if t == team and p in players}
        elif (edition, team) in inputs["windows"]:
            games, mins = inputs["windows"][(edition, team)]
            shares = {p: share(m, games) for p, m in mins.items() if p in players}
        for p, s in sorted(shares.items()):
            if s > 0:
                b2b = (
                    back_to_back_bonus(prev_won_shares.get((family, p), 0.0))
                    if kind == INTERNATIONAL and reached == "winner" and family
                    else 0.0
                )
                out.append({"player": p, "team": team, "edition": edition, "kind": kind, "reached": reached, "league_rank": rank, "progress": progress,
                            "factor": factor, "prestige": prestige, "family": family, "share": s, "value": None, "reason": reason,
                            "b2b_bonus": b2b})
    return out


# Storing ------------------------------------------------------------------------

_ROW = ("player_id", "team_id", "position", "universe", "eligible", "linked", "top_division", "measured", "individual", "collective", "card_points",
        "fair_play_minutes", "fair_play", "z_individual", "z_collective", "z_fair_play", "level", "score", "rank", "reason",
        "fair_play_covered", "individual_score", "collective_score", "fair_play_score")
_HONOUR = ("player_id", "team_id", "competition_season_id", "kind", "reached", "league_rank", "progress", "factor", "prestige", "share", "value", "reason", "family")


def _compatible_individual_settings(old_settings, current=None, *, include_fair_play=False):
    if not isinstance(old_settings, dict):
        return False
    cur = settings() if current is None else current
    keys = _INDIVIDUAL_SETTINGS_KEYS + (("card_prior_minutes",) if include_fair_play else ())
    return all(old_settings.get(k) == cur[k] for k in keys)


def reference_spreads(conn, season, reference_season):
    """The spreads a year is placed on: None for a year that is its own reference (it measures its own); else those its
    reference year's published race of this version (or a compatible individual/fair-play version during mixed-version
    upgrades) kept, when that year has a race of players; else {} (§60.3): the year's own spreads, marked missing."""
    if reference_season == season:
        return None
    if reference_season is None:
        return {}
    row = conn.execute(
        """SELECT spreads, version, settings FROM agg.award_runs
           WHERE season_id = %s AND status = 'published' AND version = ANY(%s)
             AND reference_season = season_id AND players > 0
           ORDER BY (version = %s) DESC, id DESC LIMIT 1""",
        (reference_season, sorted(COMPATIBLE_INDIVIDUAL_VERSIONS), AWARD_VERSION),
    ).fetchone()
    if not row or not row[0]:
        return {}
    ref_spreads, ref_version, ref_settings = row
    if not _compatible_individual_settings(ref_settings, include_fair_play=True):
        return {}
    if ref_version == AWARD_VERSION:
        return ref_spreads
    return {k: ref_spreads[k] for k in ("individual", "fair_play") if k in ref_spreads}


def _store(conn, season, started, level_run, reference_season, people, rows, honours, spreads):
    from psycopg.types.json import Jsonb

    run = conn.execute(
        """INSERT INTO agg.award_runs(season_id, version, started_at, level_run_id, reference_season, players, settings, spreads)
           VALUES (%s, %s, coalesce(%s, clock_timestamp()), %s, %s, %s, %s, %s) RETURNING id""",
        (season, AWARD_VERSION, started, level_run, reference_season if rows else None, len(rows), Jsonb(settings()), Jsonb(spreads) if rows else None),
    ).fetchone()[0]
    conn.execute("DELETE FROM agg.player_award_honours WHERE season_id = %s", (season,))
    conn.execute("DELETE FROM agg.player_award WHERE season_id = %s", (season,))
    with conn.cursor().copy(f"COPY agg.player_award(season_id, {', '.join(_ROW)}, run_id) FROM STDIN") as copy:
        for p, r in rows.items():
            person = people[p]
            copy.write_row((season, p, person["team"], person["position"], person.get("universe", "men"), bool(person.get("eligible")),
                            bool(person.get("linked")), bool(person.get("top_division")), bool(person.get("measured", True)), person["individual"],
                            r["collective"], r["card_points"], r["fair_play_minutes"], r["fair_play"], r["z_individual"], r["z_collective"],
                            r["z_fair_play"], r["level"], r["score"], r["rank"], r["reason"],
                            bool(r.get("fair_play_covered", False)), r.get("individual_score"), r.get("collective_score"), r.get("fair_play_score"), run))
    with conn.cursor().copy(f"COPY agg.player_award_honours(season_id, {', '.join(_HONOUR)}, run_id) FROM STDIN") as copy:
        for h in honours:
            if h["player"] in rows:
                copy.write_row((season, h["player"], h["team"], h["edition"], h["kind"], h["reached"], h["league_rank"], h["progress"], h["factor"],
                                h["prestige"], h["share"], h["value"], h["reason"], h.get("family"), run))
    conn.execute("UPDATE agg.award_runs SET status = 'superseded' WHERE season_id = %s AND status = 'published'", (season,))
    conn.execute("UPDATE agg.award_runs SET status = 'published', finished_at = clock_timestamp() WHERE id = %s", (run,))
    return run


def people_of(individual_rows, level_rows, scored):
    """The race's men's players: those with an individual part and a level row of the year, at the
    level's main position and club, with the v8 ranking's flags (minutes bar, measured league, top
    division). No row for a player without a level row (national-team matches alone) or of another
    universe (§60, 60ac)."""
    out = {}
    for p, r in individual_rows.items():
        mine = level_rows.get(p)
        if mine is None or mine.get("universe", "men") != "men":
            continue
        v8 = scored.get(p, {})
        eligible, linked = bool(v8.get("eligible")), bool(v8.get("linked"))
        out[p] = {"individual": r["level"], "position": mine["position"], "team": mine.get("team"), "universe": "men", "reference": eligible and linked,
                  "eligible": eligible, "linked": linked, "top_division": bool(v8.get("top_division")),
                  "measured": bool(r.get("measured", mine.get("measured", True)))}
    return out


def compute(people, inputs, spreads):
    """The race of `people` from the year's read (read_inputs) and the spreads it is placed on."""
    if not people:
        return {}, [], {}
    rows, honours, used = evaluate(people, honours_of(inputs, set(people)), {p: inputs["cards"].get(p, (0, 0.0)) for p in people}, spreads)
    if inputs.get("national_cups") is not None:
        used = {**used, "national_cups": inputs["national_cups"]}
    if inputs.get("prev_won_digest"):
        used = {**used, "prev_won_digest": inputs["prev_won_digest"]}
    return rows, honours, used


def write(conn, season, started, people, computed, level_run, reference_season):
    """Store the race computed for the ranking's run, inside its write transaction (started: the
    run's start; people: people_of(); computed: compute()'s result)."""
    rows, honours, spreads = computed
    return _store(conn, season, started, level_run, reference_season, people, rows, honours, spreads)


def _stored(conn, season):
    """The published race's run (id, level run, reference year, its national_cups fact, version, settings, prev_won_digest) and its people as stored."""
    run = conn.execute("""SELECT id, level_run_id, reference_season, spreads -> 'national_cups', version, settings, spreads -> 'prev_won_digest'
                          FROM agg.award_runs
                          WHERE season_id = %s AND status = 'published'""", (season,)).fetchone()
    if run is None:
        return None, {}, {}
    people, cards = {}, {}
    for (p, team, position, universe, eligible, linked, top, measured, individual_part, card_points_, minutes) in conn.execute(
            """SELECT player_id, team_id, position, universe, eligible, linked, top_division, measured, individual, card_points, fair_play_minutes
               FROM agg.player_award WHERE season_id = %s""", (season,)).fetchall():
        people[p] = {"individual": individual_part, "position": position, "team": team, "universe": universe, "reference": eligible and linked,
                     "eligible": eligible, "linked": linked, "top_division": top, "measured": measured}
        cards[p] = (card_points_, minutes)
    return run, people, cards


def refresh(conn, season):
    """The race again from its stored rows (the individual parts, the honours' parameters and
    shares, the card points and covered minutes), with the present tables: no match is read. A
    run of another AWARD_VERSION or incompatible individual settings is left as it is (§60.3, 60au):
    nothing is stored and stale() goes on listing the year. Recovers persisted back-to-back bonus
    on international winners and preserves both national_cups and prev_won_digest."""
    run, people, cards = _stored(conn, season)
    if run is None or run[4] != AWARD_VERSION or not _compatible_individual_settings(run[5]):
        return 0
    old_settings = run[5] if isinstance(run[5], dict) else {}
    old_comp_vals = old_settings.get("competition_value") if isinstance(old_settings.get("competition_value"), dict) else COMPETITION_VALUE
    old_round_vals = old_settings.get("round_value") if isinstance(old_settings.get("round_value"), dict) else ROUND_VALUE
    names = ("player", "team", "edition", "kind", "reached", "league_rank", "progress", "factor", "prestige", "share", "reason", "family", "stored_value")
    honours = []
    for r in conn.execute(
        """SELECT player_id, team_id, competition_season_id, kind, reached, league_rank, progress, factor, prestige, share, reason, family, value
           FROM agg.player_award_honours WHERE season_id = %s ORDER BY player_id, competition_season_id, team_id""", (season,)).fetchall():
        h = dict(zip(names, r))
        stored_val = h.pop("stored_value")
        b2b = 0.0
        if h["kind"] == INTERNATIONAL and h["reached"] == "winner" and stored_val is not None and h["share"]:
            fam = h["family"]
            if fam in EXCLUDED_FAMILIES:
                old_comp = 0.0
            elif fam is not None:
                old_comp = float(old_comp_vals.get(fam, COMPETITION_VALUE.get(fam, 0.0)))
            else:
                old_comp = competition_value(1.0 if h["prestige"] is None else h["prestige"])
            old_round = float(old_round_vals.get(h["reached"], ROUND_VALUE.get(h["reached"], 0.0)))
            base_val = old_comp * old_round * float(h["share"])
            if base_val > 1e-9:
                b2b = max(0.0, min(B2B_MAX_BONUS, float(stored_val) / base_val - 1.0))
        h["b2b_bonus"] = b2b
        honours.append(h)
    _, level_run, reference_season, cups, _, _, prev_digest = run
    spreads = reference_spreads(conn, season, reference_season)
    rows, honours, used = evaluate(people, honours, cards, spreads) if people else ({}, [], {})
    used = {k: v for k, v in used.items() if k not in ("national_cups", "prev_won_digest")}  # never reference run's facts
    if people and cups is not None:
        used["national_cups"] = cups  # the published run's own fact: refresh reads no edition
    if people and prev_digest:
        used["prev_won_digest"] = prev_digest
    with conn.transaction():
        _store(conn, season, None, level_run, reference_season, people, rows, honours, used)
    return len(rows)


def reread(conn, season):
    """The race again with the year's honours and cards read again (results, rounds, tables,
    events), the individual parts as stored: the ranking and the level are not run again.
    Accepts compatible individual-VOR versions (e.g. v2.1 -> v2.2 trophy-weight upgrade) while
    refusing incompatible older versions or changed individual settings so stale() triggers a
    full recomputation."""
    run, people, _ = _stored(conn, season)
    if run is None or run[4] not in COMPATIBLE_INDIVIDUAL_VERSIONS:
        return 0
    _, level_run, reference_season, _, run_version, run_settings, _ = run
    if not _compatible_individual_settings(run_settings):
        return 0
    started = conn.execute("SELECT clock_timestamp()").fetchone()[0]
    inputs = read_inputs(conn, season)
    spreads = reference_spreads(conn, season, reference_season)
    rows, honours, used = compute(people, inputs, spreads)
    with conn.transaction():
        _store(conn, season, started, level_run, reference_season, people, rows, honours, used)
    return len(rows)


def upgradeable(conn):
    """Years whose published level is current (version AND settings) and whose published award run
    has identical individual-VOR settings on a compatible version: can be upgraded in seconds via
    award.reread() without re-running Score Vega."""
    from psycopg.types.json import Jsonb

    cur = settings()
    rows = conn.execute(
        """SELECT l.season_id, a.settings FROM agg.level_runs l
           JOIN agg.power_runs p ON p.season_id = l.season_id AND p.kind = 'players' AND p.status = 'published' AND p.players > 0
           JOIN agg.award_runs a ON a.season_id = l.season_id AND a.status = 'published' AND a.players > 0
           LEFT JOIN LATERAL (SELECT f.status, f.version, f.settings, f.started_at FROM agg.award_runs f
                              WHERE f.season_id = l.season_id ORDER BY f.id DESC LIMIT 1) last ON true
           WHERE l.status = 'published' AND l.version = %(level)s AND l.settings IS NOT DISTINCT FROM %(level_settings)s AND l.players > 0
             AND a.started_at >= l.started_at
             AND a.version = ANY(%(compat)s)
             AND (a.version <> %(version)s OR a.settings IS DISTINCT FROM %(settings)s
                  OR (a.reference_season <> a.season_id
                      AND coalesce((a.spreads ->> 'reference_used')::boolean, true) = false
                      AND EXISTS (SELECT 1 FROM agg.award_runs r WHERE r.season_id = a.reference_season AND r.status = 'published'
                                    AND r.version = %(version)s AND r.reference_season = r.season_id AND r.players > 0)))
             AND NOT coalesce(last.status = 'failed' AND last.version = %(version)s AND last.settings = %(settings)s
                              AND last.started_at >= l.started_at, false)
           ORDER BY 1""",
        {
            "level": level.LEVEL_VERSION,
            "level_settings": Jsonb(level.SETTINGS),
            "compat": sorted(COMPATIBLE_INDIVIDUAL_VERSIONS),
            "version": AWARD_VERSION,
            "settings": Jsonb(cur),
        },
    ).fetchall()
    return [season_id for season_id, old_settings in rows if _compatible_individual_settings(old_settings, cur)]


def prev_won_stale_seasons(conn):
    """Published award seasons whose multi-year (N-1 / N-2 / N-4) previous-winner digest drifted."""
    stale_seasons = []
    rows = conn.execute(
        """SELECT r.season_id, r.spreads -> 'prev_won_digest'
           FROM agg.award_runs r
           WHERE r.status = 'published' AND r.version = %s AND r.players > 0
           ORDER BY r.season_id""",
        (AWARD_VERSION,),
    ).fetchall()
    for season_id, stored in rows:
        _, current = _read_prev_won(conn, int(season_id))
        if (stored or current) and prev_won_digest_stale(stored or {}, current):
            stale_seasons.append(int(season_id))
    return stale_seasons


def due(conn):
    """The years whose published race has players and a match of the award year (of its season or the
    next, dated from 1 August to 31 July: power.award_year) or an event of such a match changed after
    the race started, or whose previous-edition international winner digest (N-1/N-2/N-4) changed:
    their honours and cards are read again (§60, 60y; 02-ballon-dor.md §3.A)."""
    match_due = {int(s) for (s,) in conn.execute(
        """SELECT r.season_id FROM agg.award_runs r
           CROSS JOIN LATERAL (SELECT make_date(r.season_id, 8, 1) AS start, make_date(r.season_id + 1, 8, 1) AS stop) y
           WHERE r.status = 'published' AND r.version = %s AND r.players > 0
             AND (EXISTS (SELECT 1 FROM core.matches m WHERE m.season_id IN (r.season_id, r.season_id + 1)
                            AND m.match_date >= y.start AND m.match_date < y.stop AND m.updated_at > r.started_at)
                  OR EXISTS (SELECT 1 FROM core.match_events e
                             JOIN core.matches m ON m.season_id = e.season_id AND m.id = e.match_id
                               AND m.match_date >= y.start AND m.match_date < y.stop
                             WHERE e.season_id IN (r.season_id, r.season_id + 1) AND e.updated_at > r.started_at))
           ORDER BY 1""", (AWARD_VERSION,)).fetchall()}
    return sorted(match_due | set(prev_won_stale_seasons(conn)))


def stale(conn):
    """The years whose published ranking and level of the present version have players and whose
    race is missing, of another AWARD_VERSION or other settings(), or started before that level; not
    a year whose last run failed with this version and these settings at or after that level's start
    (§60, 60z): the next level run, another version or other settings list it again. Also a year placed on another
    year whose reference spreads it did not obtain (reference_used = false or legacy collective_scale.source not
    in reference/fixed) once that year has a published race of this version with players."""
    from psycopg.types.json import Jsonb

    return [s for (s,) in conn.execute(
        """SELECT l.season_id FROM agg.level_runs l
           JOIN agg.power_runs p ON p.season_id = l.season_id AND p.kind = 'players' AND p.status = 'published' AND p.players > 0
           LEFT JOIN agg.award_runs a ON a.season_id = l.season_id AND a.status = 'published'
           LEFT JOIN LATERAL (SELECT f.status, f.version, f.settings, f.started_at FROM agg.award_runs f
                              WHERE f.season_id = l.season_id ORDER BY f.id DESC LIMIT 1) last ON true
           WHERE l.status = 'published' AND l.version = %(level)s AND l.players > 0
             AND (a.id IS NULL OR a.version <> %(version)s OR a.settings IS DISTINCT FROM %(settings)s OR a.started_at < l.started_at
                  OR (a.reference_season <> a.season_id
                      AND (coalesce((a.spreads ->> 'reference_used')::boolean, true) = false
                           OR coalesce(a.spreads #>> '{collective_scale,source}', '') NOT IN ('reference', 'fixed'))
                      AND EXISTS (SELECT 1 FROM agg.award_runs r WHERE r.season_id = a.reference_season AND r.status = 'published'
                                    AND r.version = %(version)s AND r.reference_season = r.season_id AND r.players > 0)))
             AND NOT coalesce(last.status = 'failed' AND last.version = %(version)s AND last.settings = %(settings)s
                              AND last.started_at >= l.started_at, false)
           ORDER BY 1""", {"level": level.LEVEL_VERSION, "version": AWARD_VERSION, "settings": Jsonb(settings())}).fetchall()]


def write_failed(conn, season, started, level_run):
    """Keep the run of a ranking whose race failed (§60, 60z): its version, settings, start and level
    run, no player. The race published before stays published."""
    from psycopg.types.json import Jsonb

    return conn.execute(
        """INSERT INTO agg.award_runs(season_id, version, status, started_at, finished_at, level_run_id, players, settings)
           VALUES (%s, %s, 'failed', %s, clock_timestamp(), %s, NULL, %s) RETURNING id""",
        (season, AWARD_VERSION, started, level_run, Jsonb(settings()))).fetchone()[0]
