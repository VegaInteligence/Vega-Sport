"""Unified 9-role football scoring engine shared by Score Vega v11, Ballon d'Or v3,
Joueur de la saison, and Note du match v2.

Single source of truth implementing the exact specifications in:
- docs/calculs/08-modeles-vega/01-score-vega.md
- docs/calculs/08-modeles-vega/02-ballon-dor.md
- docs/calculs/08-modeles-vega/03-joueur-de-la-saison.md
- docs/calculs/08-modeles-vega/04-note-du-match.md
"""

from __future__ import annotations

from collections import defaultdict
from functools import lru_cache
from math import cos, exp, lgamma, log, pi, sqrt, tanh
import re
from statistics import NormalDist

import numpy as np

from .elo_v2 import league_translation  # noqa: F401 — re-exported for unified engine callers

_NORMAL = NormalDist()

# ---------------------------------------------------------------------------
# 1. Unified 9 Positions & Exact Block Weight Grids (01 §3.B–C, 02 §2.E, 04 §2.C)
# ---------------------------------------------------------------------------

CENTRE_FORWARD = "centre_forward"
ATTACKING_MIDFIELDER = "attacking_midfielder"
WINGER = "winger"
WIDE_MIDFIELDER = "wide_midfielder"
CENTRAL_MIDFIELDER = "central_midfielder"
DEFENSIVE_MIDFIELDER = "defensive_midfielder"
FULL_BACK = "full_back"
CENTRE_BACK = "centre_back"
GOALKEEPER = "goalkeeper"

OUTFIELD_9 = (
    CENTRE_FORWARD,
    ATTACKING_MIDFIELDER,
    WINGER,
    WIDE_MIDFIELDER,
    CENTRAL_MIDFIELDER,
    DEFENSIVE_MIDFIELDER,
    FULL_BACK,
    CENTRE_BACK,
)
POSITIONS_9 = OUTFIELD_9 + (GOALKEEPER,)

OUTFIELD_BLOCK_NAMES = ("ledger", "progression", "defence", "retention")
GK_BLOCK_NAMES = ("ledger", "distribution", "aerial", "depth")

# Unified 9-role grid shared identically across 01, 02, 03, and 04
ROLE_BLOCK_WEIGHTS: dict[str, dict[str, float]] = {
    CENTRE_FORWARD:       {"ledger": 0.80, "progression": 0.10, "defence": 0.05,  "retention": 0.05},
    WINGER:               {"ledger": 0.80, "progression": 0.10, "defence": 0.05,  "retention": 0.05},
    ATTACKING_MIDFIELDER: {"ledger": 0.55, "progression": 0.25, "defence": 0.10,  "retention": 0.10},
    WIDE_MIDFIELDER:      {"ledger": 0.55, "progression": 0.20, "defence": 0.125, "retention": 0.125},
    FULL_BACK:            {"ledger": 0.35, "progression": 0.30, "defence": 0.25,  "retention": 0.10},
    CENTRAL_MIDFIELDER:   {"ledger": 0.35, "progression": 0.25, "defence": 0.20,  "retention": 0.20},
    DEFENSIVE_MIDFIELDER: {"ledger": 0.20, "progression": 0.20, "defence": 0.40,  "retention": 0.20},
    CENTRE_BACK:          {"ledger": 0.10, "progression": 0.15, "defence": 0.55,  "retention": 0.20},
    GOALKEEPER:           {"ledger": 0.60, "distribution": 0.20, "aerial": 0.10,  "depth": 0.10},
}

# Anti-bias Progression weights integrating xt_total + xg_buildup (core.player_match_advanced)
_PROG_MID_CB = {
    "xt_total": 0.25,
    "xg_buildup": 0.20,
    "progressive_passes": 0.20,
    "progressive_carries": 0.15,
    "passes_into_final_third": 0.10,
    "dribbles_conditional": 0.10,
}
_PROG_ATT = {
    "xt_total": 0.20,
    "xg_buildup": 0.15,
    "progressive_carries": 0.20,
    "progressive_passes": 0.15,
    "passes_into_final_third": 0.10,
    "net_dribble": 0.20,  # dribbles_succeeded - 0.35 * dribbles_total
}
_PROG_FB = {
    "progressive_carries": 0.25,
    "xt_total": 0.20,
    "dribbles_succeeded": 0.15,
    "passes_into_final_third": 0.15,
    "progressive_passes": 0.10,
    "touches_opp_box": 0.10,
    "xg_buildup": 0.05,
}
PROGRESSION_WEIGHTS: dict[str, dict[str, float]] = {
    CENTRAL_MIDFIELDER: dict(_PROG_MID_CB),
    DEFENSIVE_MIDFIELDER: dict(_PROG_MID_CB),
    CENTRE_BACK: dict(_PROG_MID_CB),
    WINGER: dict(_PROG_ATT),
    ATTACKING_MIDFIELDER: dict(_PROG_ATT),
    WIDE_MIDFIELDER: dict(_PROG_ATT),
    CENTRE_FORWARD: dict(_PROG_ATT),
    FULL_BACK: dict(_PROG_FB),
}

# Native PitchAPI fallback when core.player_match_advanced is absent (substitutes line_breaking_passes)
_PROG_NATIVE_MID_CB = {"line_breaking_passes": 0.50, "passes_into_final_third": 0.30, "dribbles_conditional": 0.20}
_PROG_NATIVE_ATT = {"line_breaking_passes": 0.35, "passes_into_final_third": 0.25, "net_dribble": 0.40}
_PROG_NATIVE_FB = {"line_breaking_passes": 0.25, "dribbles_succeeded": 0.30, "passes_into_final_third": 0.25, "touches_opp_box": 0.20}
PROGRESSION_NATIVE_FALLBACK: dict[str, dict[str, float]] = {
    CENTRAL_MIDFIELDER: dict(_PROG_NATIVE_MID_CB),
    DEFENSIVE_MIDFIELDER: dict(_PROG_NATIVE_MID_CB),
    CENTRE_BACK: dict(_PROG_NATIVE_MID_CB),
    WINGER: dict(_PROG_NATIVE_ATT),
    ATTACKING_MIDFIELDER: dict(_PROG_NATIVE_ATT),
    WIDE_MIDFIELDER: dict(_PROG_NATIVE_ATT),
    CENTRE_FORWARD: dict(_PROG_NATIVE_ATT),
    FULL_BACK: dict(_PROG_NATIVE_FB),
}

# Anti-bias role-weighted Defence weights with conditional challenge_rate = tackles/(tackles+dribbled_past)
_DEF_CB = {
    "aerials": 0.22, "duels": 0.18, "challenge_rate": 0.16, "interceptions": 0.15,
    "recoveries": 0.10, "tackles": 0.07, "clearances": 0.05, "shot_blocks": 0.04, "errors_led_to_goal": 0.03,
}
_DEF_FB = {
    "challenge_rate": 0.22, "tackles": 0.16, "interceptions": 0.16, "duels": 0.16,
    "recoveries": 0.14, "aerials": 0.08, "clearances": 0.03, "errors_led_to_goal": 0.03, "shot_blocks": 0.02,
}
_DEF_MID = {
    "recoveries": 0.22, "interceptions": 0.20, "duels": 0.18, "challenge_rate": 0.18,
    "tackles": 0.12, "aerials": 0.06, "errors_led_to_goal": 0.02, "clearances": 0.01, "shot_blocks": 0.01,
}
_DEF_ATT = {
    "recoveries": 0.25, "interceptions": 0.20, "tackles": 0.20, "duels": 0.15,
    "challenge_rate": 0.10, "aerials": 0.08, "errors_led_to_goal": 0.02,
}
DEFENCE_WEIGHTS: dict[str, dict[str, float]] = {
    CENTRE_BACK: dict(_DEF_CB),
    FULL_BACK: dict(_DEF_FB),
    DEFENSIVE_MIDFIELDER: dict(_DEF_MID),
    CENTRAL_MIDFIELDER: dict(_DEF_MID),
    CENTRE_FORWARD: dict(_DEF_ATT),
    WINGER: dict(_DEF_ATT),
    ATTACKING_MIDFIELDER: dict(_DEF_ATT),
    WIDE_MIDFIELDER: dict(_DEF_ATT),
}

# Pass-difficulty & touch-conditioned Retention + GK secondary weights
RETENTION_WEIGHTS: dict[str, float] = {
    "accurate_passes_difficulty": 0.50,
    "ball_security_touches": 0.25,
    "touches": 0.25,
}
GK_SECONDARY_WEIGHTS: dict[str, dict[str, float]] = {
    "distribution": {"accurate_passes": 0.50, "long_balls_accurate": 0.50},
    "aerial": {"high_claims": 0.70, "punches": 0.30},
    "depth": {"sweeper_actions": 1.00},
}


# ---------------------------------------------------------------------------
# 2. Continuous Temporal Window (H = 240 d, cosine taper 545-730 d) (01 §1)
# ---------------------------------------------------------------------------

HALF_LIFE_DAYS = 240.0
TAPER_START_DAYS = 545.0
TAPER_END_DAYS = 730.0
ROLLING_ELIGIBLE_DAYS = 365.0
ROLLING_ELIGIBLE_MINUTES = 450.0


def time_weight(age_days: float) -> float:
    """Smooth 24-month exponential decay with C1 cosine taper on (545, 730) days (01 §1)."""
    d = max(0.0, float(age_days))
    if d >= TAPER_END_DAYS:
        return 0.0
    base = 2.0 ** (-d / HALF_LIFE_DAYS)
    if d <= TAPER_START_DAYS:
        return base
    taper = 0.5 * (1.0 + cos(pi * (d - TAPER_START_DAYS) / (TAPER_END_DAYS - TAPER_START_DAYS)))
    return base * taper


# ---------------------------------------------------------------------------
# 3. Match Stakes Tables (SV Soft & Ballon d'Or Full) & KO Playoff Parsing
# ---------------------------------------------------------------------------

SV_STAKES: dict[str, dict[str, float]] = {
    "world_cup":            {"round_of_32": 1.10, "round_of_16": 1.20, "quarter_final": 1.30, "semi_final": 1.45, "final": 1.60},
    "champions_league":     {"round_of_32": 1.08, "round_of_16": 1.15, "quarter_final": 1.25, "semi_final": 1.35, "final": 1.50},
    "euro":                 {"round_of_16": 1.10, "quarter_final": 1.20, "semi_final": 1.30, "final": 1.45},
    "copa_america":         {"round_of_16": 1.10, "quarter_final": 1.20, "semi_final": 1.30, "final": 1.45},
    "europa_league":        {"round_of_32": 1.03, "round_of_16": 1.05, "quarter_final": 1.10, "semi_final": 1.15, "final": 1.25},
    "copa_libertadores":    {"round_of_32": 1.03, "round_of_16": 1.05, "quarter_final": 1.10, "semi_final": 1.15, "final": 1.25},
    "club_world_cup":       {"round_of_32": 1.03, "round_of_16": 1.05, "quarter_final": 1.10, "semi_final": 1.15, "final": 1.25},
    "conference_league":    {"quarter_final": 1.05, "semi_final": 1.10, "final": 1.15},
    "nations_league":       {"quarter_final": 1.05, "semi_final": 1.10, "final": 1.15},
    "afcon":                {"quarter_final": 1.05, "semi_final": 1.10, "final": 1.15},
    "asian_cup":            {"quarter_final": 1.05, "semi_final": 1.10, "final": 1.15},
    "gold_cup":             {"quarter_final": 1.05, "semi_final": 1.10, "final": 1.15},
    "national_cup":         {"semi_final": 1.02, "final": 1.05},
}

AWARD_STAKES: dict[str, dict[str, float]] = {
    "world_cup":            {"round_of_32": 1.15, "round_of_16": 1.40, "quarter_final": 1.75, "semi_final": 2.15, "final": 2.75},
    "champions_league":     {"round_of_32": 1.15, "round_of_16": 1.35, "quarter_final": 1.65, "semi_final": 2.00, "final": 2.50},
    "euro":                 {"round_of_16": 1.25, "quarter_final": 1.55, "semi_final": 1.85, "final": 2.30},
    "copa_america":         {"round_of_16": 1.25, "quarter_final": 1.55, "semi_final": 1.85, "final": 2.30},
    "europa_league":        {"round_of_32": 1.05, "round_of_16": 1.10, "quarter_final": 1.25, "semi_final": 1.45, "final": 1.75},
    "copa_libertadores":    {"round_of_32": 1.05, "round_of_16": 1.10, "quarter_final": 1.25, "semi_final": 1.45, "final": 1.75},
    "club_world_cup":       {"round_of_32": 1.05, "round_of_16": 1.10, "quarter_final": 1.25, "semi_final": 1.45, "final": 1.75},
    "conference_league":    {"round_of_16": 1.05, "quarter_final": 1.10, "semi_final": 1.25, "final": 1.45},
    "nations_league":       {"round_of_16": 1.05, "quarter_final": 1.10, "semi_final": 1.25, "final": 1.45},
    "afcon":                {"round_of_16": 1.05, "quarter_final": 1.10, "semi_final": 1.25, "final": 1.45},
    "asian_cup":            {"round_of_16": 1.05, "quarter_final": 1.10, "semi_final": 1.25, "final": 1.45},
    "gold_cup":             {"round_of_16": 1.05, "quarter_final": 1.10, "semi_final": 1.25, "final": 1.45},
    "national_cup":         {"semi_final": 1.05, "final": 1.15},
}

_QUAL_RE = re.compile(r"qualif|prelim|group|league\s+phase|3rd\s+place|third\s+place|petite\s+finale", re.I)
_FINAL_RE = re.compile(r"(?:^|[^a-z])final(?:e)?(?:$|[^a-z])", re.I)
_SEMI_RE = re.compile(r"semi|demi|1/2", re.I)
_QUARTER_RE = re.compile(r"quarter|quart|1/4", re.I)
_R16_RE = re.compile(r"round\s+of\s+16|last\s+16|huiti[eè]me|1/8", re.I)
_R32_RE = re.compile(r"round\s+of\s+32|last\s+32|seizi[eè]me|1/16|knockout\s+round\s+play[- ]?offs?|barrages?\s+ko", re.I)


def stake_round_key(stage: str | None, round_name: str | None) -> str | None:
    """Map `(stage, round_name)` to canonical KO stake tier, recognizing KO round play-offs as `round_of_32`
    while strictly excluding preliminary qualifying rounds and 3rd-place matches (01 §2.B, 02 §2.A)."""
    st = (stage or "").strip().lower()
    nm = (round_name or "").strip()
    if st in ("qualifying", "group", "regular") or (nm and _QUAL_RE.search(nm)):
        return None
    if st in ("final", "semi_final", "quarter_final", "round_of_16", "round_of_32"):
        return st
    if nm:
        if _SEMI_RE.search(nm):
            return "semi_final"
        if _QUARTER_RE.search(nm):
            return "quarter_final"
        if _R16_RE.search(nm):
            return "round_of_16"
        if _R32_RE.search(nm):
            return "round_of_32"
        if _FINAL_RE.search(nm):
            return "final"
    if st in ("playoff", "playoffs", "knockout_playoff"):
        return "round_of_32"
    return None


def sv_match_stake(family: str | None, stage: str | None, round_name: str | None) -> float:
    """Soft KO stake multiplier a_m^SV (01 §2.B & 03 §2.A)."""
    if not family or family not in SV_STAKES:
        return 1.0
    rk = stake_round_key(stage, round_name)
    return SV_STAKES[family].get(rk, 1.0) if rk else 1.0


def award_match_stake(family: str | None, stage: str | None, round_name: str | None) -> float:
    """Full Ballon d'Or KO stake multiplier a_m (02 §2.A)."""
    if not family or family not in AWARD_STAKES:
        return 1.0
    rk = stake_round_key(stage, round_name)
    return AWARD_STAKES[family].get(rk, 1.0) if rk else 1.0


# ---------------------------------------------------------------------------
# 4. Garbage Time, Momentum Timeline & Canonical Event Ordering
# ---------------------------------------------------------------------------

_PERIOD_ORDER = {
    "first_half": 1, "1": 1, 1: 1,
    "second_half": 2, "2": 2, 2: 2,
    "extra_time": 3, "extra_time_first": 3, "extra_time_second": 4, "3": 3, 3: 3, 4: 4,
    "penalties": 5, "5": 5, 5: 5,
}


def canonical_event_sort_key(period, minute: int | float | None, minute_added: int | float | None = 0, seq: int = 0) -> tuple:
    """Strict chronological sort key `(period_order, minute, coalesce(minute_added, 0), seq)` so 45+3' < 46'."""
    p_ord = _PERIOD_ORDER.get(period, 2)
    return (p_ord, int(minute or 0), int(minute_added or 0), int(seq or 0))


def sv_shot_weight(score_diff_before: int) -> float:
    """Raw Score Vega garbage-time weight c_s^SV (no division by c_bar: paired with t_tilde)."""
    return 0.60 if abs(int(score_diff_before)) >= 3 else 1.00


def sv_adjusted_exposure(t_m: float, garbage_share: float) -> float:
    """Garbage-time adjusted exposure t_tilde = t_m * (1 - 0.4 * g_pm) (01 §2.C)."""
    g = max(0.0, min(1.0, float(garbage_share)))
    return float(t_m) * (1.0 - 0.4 * g)


def award_shot_weight_raw(score_diff_before: int, minute: float, *, is_extra_time: bool = False) -> float:
    """Raw Ballon d'Or momentum/leverage weight c_s before seasonal xG-weighted mean normalization c_bar (02 §2.C)."""
    diff = abs(int(score_diff_before))
    if diff >= 3:
        return 0.50
    if diff == 2:
        return 1.00
    # Close match (|diff| <= 1)
    if is_extra_time or float(minute) >= 75.0:
        return 1.40
    if float(minute) >= 60.0:
        return 1.20
    return 1.00


# ---------------------------------------------------------------------------
# 5. Symmetric C1-Smooth Softcap & Group Scaling (01 §3.B, 02 §2.E, 03 §2.C, 04 §2.C)
# ---------------------------------------------------------------------------

SOFTCAP_THRESHOLD = 2.5
SOFTCAP_LIMIT = 4.0


def softcap(x: float, *, t: float = SOFTCAP_THRESHOLD, limit: float = SOFTCAP_LIMIT) -> float:
    """Symmetric C1-smooth tail compression: 1:1 on [-t, +t], smooth tanh approach to +-limit beyond."""
    val = float(x)
    ax = abs(val)
    if ax <= t:
        return val
    span = limit - t
    comp = t + span * tanh((ax - t) / span)
    return comp if val >= 0.0 else -comp


def softcap_group_parts(parts_by_group: dict, *, t: float = SOFTCAP_THRESHOLD, limit: float = SOFTCAP_LIMIT) -> dict:
    """Scale translation-group parts proportionally so `sum(out.values()) == softcap(sum(parts))` identically."""
    total = sum(float(v) for v in parts_by_group.values())
    if abs(total) <= 1e-12:
        return {g: 0.0 for g in parts_by_group}
    capped = softcap(total, t=t, limit=limit)
    ratio = capped / total
    return {g: float(v) * ratio for g, v in parts_by_group.items()}


# ---------------------------------------------------------------------------
# 6. Positive-Monotone Ledger, Two-Speed Shrinkage & GK Fisher Variance
# ---------------------------------------------------------------------------

PENALTY_FALLBACK_XGOT = 0.78
GK_FALLBACK_SHOT_VAR = 0.16
GK_DEFAULT_V90_REF = 0.56
GK_DEFAULT_V0 = 55.0
N_X_PRIOR = 6.0
N_Y_PRIOR = 35.0


def ledger_outfield_match(
    *,
    np_goals: float | None = None,
    npxg: float | None = None,
    shots_np: list[dict] | None = None,
    assists: float | None = None,
    assist_weights: list[float] | None = None,
    xa: float | None = None,
    pen_goals: float | None = None,
    pen_missed: float | None = None,
    pen_xg: float | None = None,
    pen_won: float | None = None,
    pen_conceded: float | None = None,
    own_goals: float | None = None,
    total_shots: float | None = None,
) -> float:
    """Positive-monotone outfield Ledger in goal-units (01 §3.A, 02 §2.D, 04 §2.B).

    `0.50 npG + 0.10 npxG + 0.25 A_weighted + 0.30 xA + (P - Q) + 0.55(PW - PC) - 0.65 OG`.
    Strictly masks `(P - Q)` unless penalty goals AND attempts/misses (or pen_xg) are jointly known.
    """
    total = 0.0
    if shots_np is not None:
        for s in shots_np:
            w = float(s.get("weight", 1.0))
            g = 1.0 if s.get("is_goal") else 0.0
            xg = float(s["xg"]) if s.get("xg") is not None else 0.10
            total += w * (0.50 * g + 0.10 * xg)
    elif np_goals is not None:
        eff_npxg = float(npxg) if npxg is not None else (0.10 * float(total_shots) if total_shots is not None else 0.0)
        total += 0.50 * float(np_goals) + 0.10 * eff_npxg

    if assist_weights is not None:
        total += 0.25 * sum(float(w) for w in assist_weights)
    elif assists is not None:
        total += 0.25 * float(assists)
    if xa is not None:
        total += 0.30 * float(xa)

    if pen_goals is not None:
        p = max(0.0, float(pen_goals))
        if pen_missed is not None:
            q = PENALTY_FALLBACK_XGOT * (p + max(0.0, float(pen_missed)))
            total += p - q
        elif pen_xg is not None:
            total += p - max(0.0, float(pen_xg))

    if pen_won is not None:
        total += 0.55 * float(pen_won)
    if pen_conceded is not None:
        total -= 0.55 * float(pen_conceded)
    if own_goals is not None:
        total -= 0.65 * float(own_goals)
    return total


def ledger_gk_match(
    shots_on_target: list[dict] | None,
    *,
    t_m: float,
    beta_cs: float = 0.0,
    xgot_faced: float | None = None,
    saves: float | None = None,
    goals_conceded: float | None = None,
    og_on_pitch: float = 0.0,
) -> tuple[float, float]:
    """Goalkeeper Ledger `L_GK` (clipped +-3*sqrt(t_m)) and Fisher/Bernoulli shot variance `V_GK` (01 §3.A, 04 §2.B).

    Imputes `xgot_s = 0.78` on penalty shots with missing xGOT; falls back cleanly to aggregated
    `xgot_faced - (GC - og_on_pitch) - beta_cs * SoT` and `V_GK = 0.16 * SoT` when `core.shots` is absent.
    """
    bound = 3.0 * sqrt(max(1e-6, float(t_m)))
    if shots_on_target is not None:
        raw_sum = 0.0
        var_sum = 0.0
        for s in shots_on_target:
            if s.get("is_own_goal") or s.get("is_saved_off_line") or s.get("period") == "penalties":
                continue
            w = float(s.get("weight", 1.0))
            xgot = s.get("xgot")
            if xgot is None:
                if s.get("situation") == "penalty":
                    xgot = PENALTY_FALLBACK_XGOT
                else:
                    continue
            xgot_f = float(xgot)
            p_s = max(0.02, min(0.98, xgot_f))
            is_goal = 1.0 if s.get("is_goal") else 0.0
            raw_sum += w * (xgot_f - is_goal - float(beta_cs))
            # Weighted Fisher information / score sensitivity sum(w_s * p_s * (1 - p_s)):
            # under E[xGOT_s - 1_goal | theta] = theta * p_s * (1 - p_s), keeping the denominator
            # linear in w_s keeps gk_fisher_rate_by_group() asymptotically unbiased across garbage-time
            # (w=0.60), normal (w=1.00), and clutch (w=1.40) weights. (Using w_s^2 in the denominator
            # conflates score variance Var(sum w_s Y_s) with sensitivity and inflates garbage time by 1/w.)
            var_sum += w * p_s * (1.0 - p_s)
        clipped = max(-bound, min(bound, raw_sum))
        return 0.75 * clipped, var_sum

    # Aggregated fallback (exact parity with arrival_grades)
    if xgot_faced is None:
        return 0.0, 0.0
    gc_clean = max(0.0, float(goals_conceded or 0.0) - float(og_on_pitch or 0.0))
    sot = max(0.0, float(saves or 0.0)) + gc_clean
    raw = float(xgot_faced) - gc_clean - float(beta_cs) * sot
    clipped = max(-bound, min(bound, raw))
    return 0.75 * clipped, GK_FALLBACK_SHOT_VAR * sot


def two_speed_ledger_by_group(
    match_records: list[dict],
    *,
    n_x: float = N_X_PRIOR,
    n_y: float = N_Y_PRIOR,
    pad: float = 0.0,
) -> dict:
    """Two-speed Bayesian Ledger with shared global denominators across translation groups `g` (01 §3.A).

    Guarantees `sum(out.values()) == single_group_rate` identically (zero multi-competition double shrinkage).
    """
    den_x_shots = sum(float(r["omega"]) * float(r["t_tilde"]) for r in match_records) + float(n_x) + float(pad)
    den_x_other = sum(float(r["omega"]) * float(r["t"]) for r in match_records) + float(n_x) + float(pad)
    den_y_ev = sum(float(r["omega"]) * float(r["t_tilde"]) for r in match_records) + float(n_y) + float(pad)
    den_y_other = sum(float(r["omega"]) * float(r["t"]) for r in match_records) + float(n_y) + float(pad)

    by_g: dict = defaultdict(float)
    for r in match_records:
        g = r["group"]
        w = float(r["omega"])
        by_g[g] += (
            w * float(r.get("x_shots", 0.0)) / den_x_shots
            + w * float(r.get("x_other", 0.0)) / den_x_other
            + w * float(r.get("y_ev", 0.0)) / den_y_ev
            + w * float(r.get("y_other", 0.0)) / den_y_other
        )
    return dict(by_g)


def gk_fisher_rate_by_group(
    match_records: list[dict],
    *,
    v_0: float = GK_DEFAULT_V0,
    v90_ref: float = GK_DEFAULT_V90_REF,
    pad_var: float = 0.0,
) -> dict:
    """Goalkeeper Fisher/Bernoulli variance-shrunk rate by translation group `g` (01 §3.A)."""
    denom = sum(float(r["omega"]) * float(r["v_gk"]) for r in match_records) + float(v_0) + float(pad_var)
    if denom <= 1e-12:
        return {}
    by_g: dict = defaultdict(float)
    for r in match_records:
        by_g[r["group"]] += float(v90_ref) * float(r["omega"]) * float(r["l_gk"]) / denom
    return dict(by_g)


# ---------------------------------------------------------------------------
# 7. Exact Group Log-Rate Decomposition phi(z) & Translated Composite Score
# ---------------------------------------------------------------------------


def phi_log1p(z: float) -> float:
    """Analytic function phi(z) = log(1 + z) / z (Taylor 1 - z/2 + z^2/3 near z = 0)."""
    zv = float(z)
    if abs(zv) <= 1e-6:
        return 1.0 - 0.5 * zv + (zv * zv) / 3.0
    return log(1.0 + zv) / zv


def log_rate_by_group(obs_by_g: dict, exp_by_g: dict, *, alpha: float, h_pad: float = 0.0) -> dict:
    """Exact singularity-free group decomposition of `log((X + alpha + h_pad)/(H + alpha + h_pad))` (01 §3.B)."""
    groups = set(obs_by_g) | set(exp_by_g)
    x_tot = sum(float(obs_by_g.get(g, 0.0)) for g in groups) + float(h_pad)
    h_tot = sum(float(exp_by_g.get(g, 0.0)) for g in groups) + float(h_pad)
    denom = h_tot + float(alpha)
    if denom <= 1e-12:
        return {g: 0.0 for g in groups}
    z = (x_tot - h_tot) / denom
    scale = phi_log1p(z) / denom
    return {g: scale * (float(obs_by_g.get(g, 0.0)) - float(exp_by_g.get(g, 0.0))) for g in groups}


def combine_blocks_translated(
    role: str,
    ledger_by_g: dict,
    blocks_by_g: dict[str, dict],
    tau_by_g: dict,
    corr_matrix: np.ndarray | None = None,
    *,
    scale_e: float = 9.1,
) -> float:
    """Combine symmetrically softcapped Ledger + play blocks with composite parity `9.1/sqrt(w^T R w)`
    and asymmetric positive-excess translation `tau_g * max(Q_g, 0) + min(Q_g, 0)` (01 §3.C)."""
    weights_map = ROLE_BLOCK_WEIGHTS[role]
    names = GK_BLOCK_NAMES if role == GOALKEEPER else OUTFIELD_BLOCK_NAMES
    w_vec = np.asarray([weights_map[n] for n in names], dtype=float)
    R = np.eye(len(names), dtype=float) if corr_matrix is None else np.asarray(corr_matrix, dtype=float)
    comp_sd = sqrt(max(1e-9, float(w_vec @ R @ w_vec)))

    capped_ledger = softcap_group_parts(ledger_by_g)
    capped_blocks = {b: softcap_group_parts(blocks_by_g.get(b, {})) for b in names[1:]}
    groups = set(capped_ledger) | set(tau_by_g)
    for b_map in capped_blocks.values():
        groups |= set(b_map)

    total = 0.0
    for g in groups:
        q_g = weights_map["ledger"] * capped_ledger.get(g, 0.0)
        for b in names[1:]:
            q_g += weights_map[b] * capped_blocks[b].get(g, 0.0)
        q_g *= float(scale_e) / comp_sd
        tau_g = float(tau_by_g.get(g, 1.0))
        total += tau_g * max(q_g, 0.0) + min(q_g, 0.0)
    return total


def club_prior_v11(
    league_c: float,
    dom_c: float,
    league_elo: float,
    club_minute_share: float = 1.0,
    *,
    psi: float = 5.0,
) -> float:
    """Score Vega v11 light club context prior (PSI = 5.0, league-gated positive dominance 0.25..0.85) (01 §4.2)."""
    if dom_c > 0.0:
        frac = max(0.0, min(1.0, (float(league_elo) - 1400.0) / 300.0))
        w_dom = 0.25 + 0.60 * frac
    else:
        w_dom = 0.85
    return float(club_minute_share) * float(psi) * (float(league_c) + w_dom * float(dom_c))


def start_share_prior_v11(share: float | None, pos_mean_z: float, club_minute_share: float = 1.0) -> float:
    """Score Vega v11 position-centered start-share prior capped at +-2.5 Elo (01 §4.3)."""
    if share is None:
        return 0.0
    clipped = max(0.05, min(0.95, float(share)))
    raw = 2.0 * (_NORMAL.inv_cdf(clipped) - float(pos_mean_z))
    return float(club_minute_share) * max(-2.5, min(2.5, raw))


# ---------------------------------------------------------------------------
# 8. Note du Match v2 Exact Math (04-note-du-match.md)
# ---------------------------------------------------------------------------


@lru_cache(maxsize=4096)
def _exact_anscombe_quantized(e_milli: int) -> tuple[float, float]:
    e = e_milli / 1000.0
    if e <= 0.0:
        a = 2.0 * sqrt(0.375)
        return a, 0.0
    if e >= 60.0:
        # High-rate asymptotic expansion (error < 1e-7 for e >= 60)
        a = 2.0 * sqrt(e + 0.375) - 1.0 / (4.0 * sqrt(e + 0.375))
        v = max(1e-9, 4.0 * (e + 0.375) - a * a)
        return a, v
    # Exact Poisson sum over k in [0, ceil(e + 12*sqrt(e) + 25)]
    k_max = int(e + 12.0 * sqrt(e) + 25)
    log_e = log(e)
    mean_a = 0.0
    for k in range(k_max + 1):
        p = exp(k * log_e - e - lgamma(k + 1.0))
        mean_a += p * 2.0 * sqrt(k + 0.375)
    var_a = max(0.0, 4.0 * (e + 0.375) - mean_a * mean_a)
    return mean_a, var_a


def exact_anscombe_moments(e: float) -> tuple[float, float]:
    """Exact Poisson mean a(e) = E[2*sqrt(X+3/8)] and variance v(e) = 4(e+3/8) - a(e)^2 (04 §2.C)."""
    return _exact_anscombe_quantized(max(0, int(round(float(e) * 1000.0))))


def match_volume_deviation(
    x: float,
    e: float,
    t_m: float,
    *,
    direction: int = 1,
    v_min: float = 0.25,
    comp_cap: float = 4.0,
) -> float:
    """Single-match variance-stabilized deviation with v_min = 0.25 floor and +-4.0 cap (04 §2.C)."""
    a_e, v_e = exact_anscombe_moments(e)
    a_x = 2.0 * sqrt(max(0.0, float(x)) + 0.375)
    raw = float(direction) * sqrt(max(0.0, float(t_m))) * (a_x - a_e) / sqrt(max(v_e, float(v_min)))
    return max(-comp_cap, min(comp_cap, raw))


def match_blp_combine(
    role: str,
    observed_blocks: dict[str, float],
    sigma_matrix: np.ndarray,
    *,
    is_gk: bool = False,
    min_r2: float = 0.50,
) -> tuple[float, float, bool]:
    """BLP / MMSE block combination without variance inflation + R_M^2 >= 0.50 publishability gate (04 §2.D).

    For goalkeepers (`is_gk=True` or `role == 'goalkeeper'`), enforces Sigma_UM = 0 (exact 0.0
    imputation of missing secondary blocks, never 60->100% rescaling).
    """
    gk = is_gk or role == GOALKEEPER
    names = GK_BLOCK_NAMES if gk else OUTFIELD_BLOCK_NAMES
    w = np.asarray([ROLE_BLOCK_WEIGHTS[role][n] for n in names], dtype=float)
    sigma = np.asarray(sigma_matrix, dtype=float)
    full_var = float(w @ sigma @ w)
    if full_var <= 1e-12:
        return 0.0, 0.0, False

    m_idx = [i for i, n in enumerate(names) if n in observed_blocks and observed_blocks[n] is not None]
    u_idx = [i for i, n in enumerate(names) if i not in m_idx]
    if not m_idx or (gk and 0 not in m_idx):
        return 0.0, 0.0, False

    b_m = np.asarray([softcap(observed_blocks[names[i]]) for i in m_idx], dtype=float)
    w_m = w[m_idx]
    sigma_mm = sigma[np.ix_(m_idx, m_idx)]
    if gk or not u_idx:
        eff_w = w_m
    else:
        w_u = w[u_idx]
        sigma_mu = sigma[np.ix_(m_idx, u_idx)]
        eff_w = w_m + np.linalg.solve(sigma_mm + np.eye(len(m_idx)) * 1e-9, sigma_mu @ w_u)

    c0 = float(eff_w @ b_m)
    obs_var = float(eff_w @ sigma_mm @ eff_w)
    r2 = max(0.0, min(1.0, obs_var / full_var))
    return c0, r2, (r2 >= min_r2)


def align_sub_median(c0: float, m_r_t: float, m_r_1: float) -> float:
    """Align asymmetric short-appearance median to full-match median: C_adj = C_0 - m_r(t) + m_r(1) (04 §3.A)."""
    return float(c0) - float(m_r_t) + float(m_r_1)


def post_quantile_discipline_penalty(
    z0: float,
    *,
    red_minute: float | None = None,
    second_yellow_minute: float | None = None,
    match_duration: float = 90.0,
) -> tuple[float, float]:
    """Post-quantile minute-dependent discipline penalty (non-cumulative) + /100 grade (04 §3.C).

    Minute MUST come from `core.match_events.minute` (never `minutes_played` for substitutes).
    """
    T = max(90.0, float(match_duration))
    delta = 0.0
    if red_minute is not None:
        m = max(1.0, min(T, float(red_minute)))
        delta = 0.45 + 0.95 * (1.0 - m / T)
    elif second_yellow_minute is not None:
        m = max(1.0, min(T, float(second_yellow_minute)))
        delta = 0.33 + 0.70 * (1.0 - m / T)
    z_final = max(-4.5, min(4.5, float(z0) - delta))
    grade = 100.0 / (1.0 + 10.0 ** (-z_final / 4.0))
    return z_final, grade


def arrival_grade_ready(
    player_stats_status: str | None,
    advanced_players_status: str | None = None,
    *,
    edition_has_advanced: bool = False,
) -> bool:
    """Real-time parity gate before freezing `first_z` in `arrival_grades.py` (04 §3.D)."""
    if player_stats_status != "ok":
        return False
    if edition_has_advanced and advanced_players_status not in ("ok", "unavailable"):
        return False
    return True


# ---------------------------------------------------------------------------
# 9. Lot 5 Quantitative Upgrades (PAdj Defence, Covariance Parity, EB GK v0, Transfer FE)
# ---------------------------------------------------------------------------


def possession_adjusted_defence(
    count: float,
    team_possession: float | None,
    *,
    beta: float = 0.60,
    ref_possession: float = 0.50,
    min_poss: float = 0.25,
    max_poss: float = 0.78,
) -> float:
    """Possession-adjusted defensive action count (PAdj): corrects opportunity bias against
    CB/DM in dominant high-possession teams without exploding at extreme possession shares.

      count_adj = count * ((1 - ref_possession) / (1 - clip(team_possession, min_poss, max_poss))) ** beta
    """
    val = float(count)
    if team_possession is None:
        return val
    p = max(float(min_poss), min(float(max_poss), float(team_possession)))
    ratio = (1.0 - float(ref_possession)) / max(1e-6, 1.0 - p)
    return val * (ratio ** float(beta))


def covariance_normalized_blend(
    block_z,
    weights,
    cov_matrix=None,
) -> float:
    """Combine standardized block scores with exact inter-block variance normalization:
      score = (w^T z) / sqrt(w^T Sigma w)
    Eliminates variance inflation on correlated hybrid roles (AM/W/FB) vs orthogonal roles (CB).
    Falls back cleanly to Euclidean weight norm sqrt(sum w_i^2) when cov_matrix is None or non-PSD.
    """
    z = np.asarray(block_z, dtype=float)
    w = np.asarray(weights, dtype=float)
    if z.shape != w.shape or z.size == 0:
        return 0.0
    num = float(np.dot(w, z))
    denom_sq = float(np.dot(w, w))
    if cov_matrix is not None:
        sigma = np.asarray(cov_matrix, dtype=float)
        if sigma.shape == (w.size, w.size):
            quad = float(w @ sigma @ w)
            if quad > 1e-12:
                denom_sq = quad
    return num / sqrt(max(1e-12, denom_sq))


def estimate_gk_eb_v0(
    gk_observations,
    *,
    min_v0: float = 20.0,
    max_v0: float = 120.0,
    default_v0: float = GK_DEFAULT_V0,
) -> dict[str, float]:
    """Empirical Bayes (DerSimonian-Laird moment) estimator for the goalkeeper Fisher prior v_0.

    `gk_observations`: iterable of `(goals_prevented_sum, fisher_variance_sum)` where under the
    two-level model `gp_i | theta_i ~ N(V_i * theta_i, V_i)` and `theta_i ~ N(mu, tau^2)`,
    the Bayes-optimal shrinkage prior is `v_0 = 1 / tau^2`.
    """
    valid = [(float(gp), float(v)) for gp, v in gk_observations if v is not None and float(v) > 0.5]
    k = len(valid)
    if k < 5:
        return {"v0": float(default_v0), "tau_sq": 1.0 / float(default_v0), "n": float(k), "fallback": 1.0}
    thetas = np.asarray([gp / v for gp, v in valid], dtype=float)
    ws = np.asarray([v for _, v in valid], dtype=float)
    w_sum = float(np.sum(ws))
    w_sq_sum = float(np.sum(ws * ws))
    mu_hat = float(np.dot(ws, thetas)) / w_sum
    q_stat = float(np.dot(ws, (thetas - mu_hat) ** 2))
    c_denom = w_sum - (w_sq_sum / w_sum)
    if c_denom <= 1e-9:
        return {"v0": float(default_v0), "tau_sq": 1.0 / float(default_v0), "n": float(k), "fallback": 1.0}
    # Expected Q under tau^2 = 0 is (k - 1) because Var(theta_i | true) = 1 / V_i => w_i * Var = 1
    tau_sq = max(1e-6, (q_stat - (k - 1)) / c_denom)
    v0_raw = 1.0 / tau_sq
    v0_clamped = max(float(min_v0), min(float(max_v0), v0_raw))
    return {"v0": float(v0_clamped), "v0_raw": float(v0_raw), "tau_sq": float(tau_sq), "n": float(k), "fallback": 0.0}


def estimate_transfer_psi_tau(movers) -> dict[str, float]:
    """Within-player fixed-effects OLS on inter-club/inter-league transfers:
      delta_y = alpha + beta_league * delta_league_c + beta_dom * delta_dom_c + eps
    Identifies league-difficulty attenuation and club-context spillover free of player-selection bias.
    """
    rows = [
        (float(m["delta_y"]), float(m["delta_league_c"]), float(m["delta_dom_c"]))
        for m in movers
        if m.get("delta_y") is not None and m.get("delta_league_c") is not None and m.get("delta_dom_c") is not None
    ]
    n = len(rows)
    if n < 5:
        return {"n": n, "intercept": 0.0, "beta_league": 0.0, "beta_dom": 0.0, "se_league": 0.0, "se_dom": 0.0, "r2": 0.0}
    y = np.asarray([r[0] for r in rows], dtype=float)
    X = np.asarray([[1.0, r[1], r[2]] for r in rows], dtype=float)
    xtx = X.T @ X
    reg = np.diag([1e-9, 1e-9, 1e-9])
    xtx_inv = np.linalg.inv(xtx + reg)
    coef = xtx_inv @ (X.T @ y)
    resid = y - X @ coef
    dof = max(1, n - 3)
    s2 = float(np.dot(resid, resid)) / dof
    cov = s2 * xtx_inv
    ss_tot = float(np.sum((y - float(np.mean(y))) ** 2))
    r2 = 1.0 - float(np.dot(resid, resid)) / ss_tot if ss_tot > 1e-12 else 0.0
    return {
        "n": n,
        "intercept": float(coef[0]),
        "beta_league": float(coef[1]),
        "beta_dom": float(coef[2]),
        "se_league": float(sqrt(max(0.0, cov[1, 1]))),
        "se_dom": float(sqrt(max(0.0, cov[2, 2]))),
        "r2": float(r2),
    }
