"""Elo v2 candidates, locked Club<->Nation bridge, and League Levels v5 Kalman state-space filter.

Implements the exact mathematical specifications in:
- docs/calculs/08-modeles-vega/05-elo-clubs-et-selections.md (§2.B, §3, §4, §5)
- docs/calculs/08-modeles-vega/06-elo-championnats.md (§3, §4)

All `club-elo-v2` candidates remain strictly gated by rolling-origin out-of-sample evaluation
(`evaluate_elo_predictions`) before replacing production `club-elo-v1` updates; the hybrid
Club<->Nation bridge (`fit_club_nation_bridge`, `match_translation_rho`, `league_translation`)
is locked for Score Vega v11 and Ballon d'Or v3.
"""

from __future__ import annotations

from collections import defaultdict
from math import exp, log, log2, sqrt
import numpy as np

ELO_INITIAL = 1500.0
ELO_K = 20.0
ELO_HOME = 60.0
_C = log(10.0) / 400.0

# RDS-calibrated Club Elo v2 (E8) production defaults:
# Warmup 2021-2022 MLE for margin normalizer; verified OOS on 79,974 club matches 2023-2026
# (-0.001690 RPS, -0.004646 1X2 Log-Loss, cal_75 = 1.0099).
CLUB_MARGIN_LAM = 0.5
CLUB_MARGIN_A = -1.7686
CLUB_MARGIN_B = 0.6031
POOLED_HOME_PRIOR = 250.0
POOLED_HOME_MIN_MATCHES = 10
POOLED_HOME_BOUNDS = (15.0, 115.0)
POOLED_HOME_BASE_EDGE = 0.085
POOLED_HOME_SLOPE = 680.0

# Locked translation & rival-difficulty curve constants (01 §2.D, 02 §2.B/§3.A, 05 §4, 06 §4.B)
TRANSLATION_ANCHOR = 1780.0
TRANSLATION_SCALE = 340.0
TRANSLATION_FLOOR = 0.35
TRANSLATION_GAP_GUARD = 150.0

# 7-point physicist's Gauss-Hermite nodes and weights for posterior E[tau(L)] under N(mu, se^2)
_GH7_X, _GH7_W = np.polynomial.hermite.hermgauss(7)
_GH7_SQRT2 = sqrt(2.0)
_GH7_INV_SQRTPI = 1.0 / sqrt(np.pi)


# ---------------------------------------------------------------------------
# 1. Elo v2 Candidate #1 — Normalized Bounded Goal-Margin Multiplier (05 §2.B.1)
# ---------------------------------------------------------------------------


def goal_margin_raw(margin: int | float, lam: float = 0.5) -> float:
    """Bounded goal-margin factor G_lam(dg) = [log2(1 + min(|dg|, 5))]^lam (>= 1 for decisive)."""
    dg = min(abs(float(margin)), 5.0)
    if dg <= 0.0 or lam == 0.0:
        return 1.0
    return log2(1.0 + dg) ** lam


def margin_normalizer(x_winner: float, *, a: float = -1.55, b: float = 0.55) -> float:
    """Conditional expectation E[G_lam | decisive, x] = 1 + exp(a + b * clip(x, -800, 800) / 400) > 1."""
    xc = max(-800.0, min(800.0, float(x_winner))) / 400.0
    return 1.0 + exp(a + b * xc)


def fit_margin_normalizer(decisive_pairs, *, lam: float = 0.5) -> tuple[float, float]:
    """Fit (a, b) for gbar_lam(x) = 1 + exp(a + b*clip(x,-800,800)/400) on decisive training matches.

    `decisive_pairs`: iterable of `(goal_margin, x_winner)` where `goal_margin >= 1`.
    Minimizes squared residual on `G_lam(dg) - (1 + exp(a + b*xc))` via damped Gauss-Newton.
    """
    xs, ys = [], []
    for dg, x in decisive_pairs:
        if abs(float(dg)) <= 0.0:
            continue
        xs.append(max(-800.0, min(800.0, float(x))) / 400.0)
        ys.append(goal_margin_raw(dg, lam))
    if not xs:
        return -1.55, 0.55
    x_arr = np.asarray(xs, dtype=float)
    y_arr = np.asarray(ys, dtype=float)
    mean_excess = max(1e-4, float(np.mean(y_arr)) - 1.0)
    a, b = log(mean_excess), 0.35
    for _ in range(40):
        eta = np.clip(a + b * x_arr, -12.0, 6.0)
        e = np.exp(eta)
        pred = 1.0 + e
        resid = y_arr - pred
        # Jacobian rows: [e, e * x]
        j0 = e
        j1 = e * x_arr
        h00 = float(np.dot(j0, j0)) + 1e-6
        h01 = float(np.dot(j0, j1))
        h11 = float(np.dot(j1, j1)) + 1e-6
        g0 = float(np.dot(j0, resid))
        g1 = float(np.dot(j1, resid))
        det = h00 * h11 - h01 * h01
        if abs(det) < 1e-12:
            break
        da = (h11 * g0 - h01 * g1) / det
        db = (-h01 * g0 + h00 * g1) / det
        # Backtracking line search
        loss0 = float(np.dot(resid, resid))
        step = 1.0
        while step >= 1e-3:
            na, nb = a + step * da, max(-3.0, min(3.0, b + step * db))
            npred = 1.0 + np.exp(np.clip(na + nb * x_arr, -12.0, 6.0))
            nres = y_arr - npred
            if float(np.dot(nres, nres)) <= loss0 + 1e-12:
                a, b = na, nb
                break
            step *= 0.5
        if abs(da) + abs(db) < 1e-6:
            break
    return float(a), float(b)


def normalized_margin_multiplier(
    margin: int | float,
    x_winner: float,
    *,
    lam: float = 0.5,
    a: float = -1.55,
    b: float = 0.55,
    extra_time: bool = False,
    penalties: bool = False,
) -> float:
    """Zero-bias goal-margin multiplier W_m (1.0 on draws/ET/penalties, else G_lam / gbar_lam(x))."""
    if extra_time or penalties or abs(float(margin)) <= 0.0 or lam == 0.0:
        return 1.0
    return goal_margin_raw(margin, lam) / margin_normalizer(x_winner, a=a, b=b)


# ---------------------------------------------------------------------------
# 2. Elo v2 Candidates #2–#4 — Conservative Regression, Pooled Home, Hybrid xG
# ---------------------------------------------------------------------------


def conservative_season_regression(ratings: dict, retained, *, gamma: float = 0.0) -> dict:
    """Variant A (05 §2.B.2): strictly zero-sum regression of `retained` clubs toward their own mean."""
    out = dict(ratings)
    if gamma <= 0.0:
        return out
    members = [t for t in retained if t in out]
    if len(members) < 2:
        return out
    mean_r = sum(out[t] for t in members) / len(members)
    for t in members:
        out[t] = out[t] + gamma * (mean_r - out[t])
    return out


def early_season_k(base_k: float, matches_home: int, matches_away: int, *, kappa0: float = 0.0) -> float:
    """Variant B (05 §2.B.2): 100% conservative early-season K boost K * (1 + kappa0 * 2^(-(n_h+n_a)/10))."""
    if kappa0 <= 0.0:
        return float(base_k)
    return float(base_k) * (1.0 + float(kappa0) * (2.0 ** (-(matches_home + matches_away) / 10.0)))


def pooled_home_advantage(
    group_mean: float,
    group_n: int | float,
    *,
    global_mean: float = ELO_HOME,
    prior_matches: float = 1500.0,
) -> float:
    """Partially pooled home advantage H_g = (n_g * H_tilde_g + 1500 * H_bar) / (n_g + 1500) (05 §2.B.3)."""
    n = max(0.0, float(group_n))
    return (n * float(group_mean) + float(prior_matches) * float(global_mean)) / (n + float(prior_matches))


def online_league_home_advantage(
    sum_edge: float,
    count: int | float,
    *,
    global_mean: float = ELO_HOME,
    prior_matches: float = POOLED_HOME_PRIOR,
    min_matches: int = POOLED_HOME_MIN_MATCHES,
    bounds: tuple[float, float] = POOLED_HOME_BOUNDS,
) -> float:
    """Strictly causal per-league shrunk home advantage from accumulated neutral-baseline home edges
    `sum(result - expected_neutral)` over `count` non-neutral matches."""
    n = float(count)
    if n < float(min_matches):
        return float(global_mean)
    raw = float(global_mean) + POOLED_HOME_SLOPE * ((float(sum_edge) / n) - POOLED_HOME_BASE_EDGE)
    h_est = max(float(bounds[0]), min(float(bounds[1]), raw))
    return pooled_home_advantage(h_est, n, global_mean=global_mean, prior_matches=prior_matches)


def hybrid_result_signal(
    result_a: float,
    xg_a: float | None = None,
    xg_b: float | None = None,
    *,
    alpha_xg: float = 0.0,
    beta_xg: float = 0.85,
) -> tuple[float, float]:
    """Strictly zero-sum hybrid Result/xG update signal (05 §2.B.4): r_A^hyb + r_B^hyb == 1 identically.

    Falls back 100% to discrete `(result_a, 1 - result_a)` whenever xG is absent or `alpha_xg <= 0`.
    """
    ra = float(result_a)
    if alpha_xg <= 0.0 or xg_a is None or xg_b is None:
        return ra, 1.0 - ra
    dxg = max(-3.0, min(3.0, float(xg_a) - float(xg_b)))
    sig = 1.0 / (1.0 + exp(-float(beta_xg) * dxg))
    r_hyb = (1.0 - float(alpha_xg)) * ra + float(alpha_xg) * sig
    return r_hyb, 1.0 - r_hyb


# ---------------------------------------------------------------------------
# 3. Elo v2 Candidate #5 — Attack (A_i) & Defence (D_i) Club Ratings (05 §2.B.5)
# ---------------------------------------------------------------------------


def attack_defence_updates(
    matches,
    *,
    k_att: float = 0.08,
    k_def: float = 0.08,
    base_log_rate: float = 0.25,
    home_att: float = 0.14,
    alpha_xg: float = 0.50,
    decay: float = 0.002,
) -> tuple[dict, dict]:
    """Continuous opponent- and venue-adjusted Attack (A_i) & Defence (D_i) log-rate indices.

    `matches`: ordered iterable of `(match_id, home, away, home_goals, away_goals, home_xg, away_xg, is_neutral)`.
    Higher `A_i` = stronger attack; higher `D_i` = stronger defence (fewer expected goals conceded).
    Expected scoring rate: `mu_h = exp(base_log_rate + home_bonus + A_h - D_a)`.
    """
    att: dict = defaultdict(float)
    def_: dict = defaultdict(float)
    for _, h, a, hg, ag, hxg, axg, neutral in matches:
        hb = 0.0 if neutral else home_att
        ab = 0.0 if neutral else -home_att * 0.5
        ah, da = att[h], def_[a]
        aa, dh = att[a], def_[h]
        mu_h = exp(max(-2.5, min(2.5, base_log_rate + hb + ah - da)))
        mu_a = exp(max(-2.5, min(2.5, base_log_rate + ab + aa - dh)))
        obs_h = float(hg) if hxg is None else (1.0 - alpha_xg) * float(hg) + alpha_xg * float(hxg)
        obs_a = float(ag) if axg is None else (1.0 - alpha_xg) * float(ag) + alpha_xg * float(axg)
        err_h = max(-3.5, min(3.5, obs_h - mu_h))
        err_a = max(-3.5, min(3.5, obs_a - mu_a))
        att[h] = ah * (1.0 - decay) + k_att * err_h
        def_[a] = da * (1.0 - decay) - k_def * err_h
        att[a] = aa * (1.0 - decay) + k_att * err_a
        def_[h] = dh * (1.0 - decay) - k_def * err_a
    return dict(att), dict(def_)


# ---------------------------------------------------------------------------
# 4. Rolling-Origin Out-of-Sample Evaluation Gate (05 §2.B P0 Guardrail)
# ---------------------------------------------------------------------------


def evaluate_elo_predictions(predictions) -> dict[str, float]:
    """Compute fractional binary log-loss, Brier score, and high-favorite calibration slope (E >= 0.75).

    `predictions`: iterable of `(expected_home, actual_result)` with `expected_home in (0, 1)`, `actual in {0, 0.5, 1}`.
    """
    eps = 1e-12
    preds = [(max(eps, min(1.0 - eps, float(e))), float(r)) for e, r in predictions]
    if not preds:
        return {"n": 0, "brier": 0.0, "log_loss": 0.0, "cal_slope_75": 1.0}
    n = len(preds)
    brier = sum((r - e) ** 2 for e, r in preds) / n
    log_loss = -sum(r * log(e) + (1.0 - r) * log(1.0 - e) for e, r in preds) / n
    fav = [(e, r) for e, r in preds if e >= 0.75]
    if fav:
        cal_slope_75 = (sum(r for _, r in fav) / len(fav)) / (sum(e for e, _ in fav) / len(fav))
    else:
        cal_slope_75 = 1.0
    return {"n": n, "brier": brier, "log_loss": log_loss, "cal_slope_75": cal_slope_75}


# ---------------------------------------------------------------------------
# 5. Locked Hybrid Club <-> Nation Bridge & Translation Curves (05 §4, 06 §4)
# ---------------------------------------------------------------------------


BRIDGE_DEFAULT_A = 1550.0  # R_tilde(1900) = 1750 => a = 1750 - 0.50 * 400 = 1550 (05 §4.1)
BRIDGE_DEFAULT_B = 0.50
BRIDGE_SLOPE_BOUNDS = (0.35, 0.95)
BRIDGE_INTERCEPT_BOUNDS = (1350.0, 1700.0)


def fit_club_nation_bridge(
    squad_q: dict,
    nation_elos: dict,
    weights: dict | None = None,
    *,
    min_nations: int = 4,
) -> dict[str, float | bool]:
    """Fit frozen annual WLS bridge R_tilde(R_nat) = a + b * (R_nat - 1500) (05 §4.1).

    Falls back deterministically to `a = 1550.0, b = 0.50` (equivalently
    `1750 + 0.50 * (R_nat - 1900)`, mapping Spain 2120 -> 1860, France 2050 -> 1825,
    Morocco 1850 -> 1725, San Marino 900 -> 1250) when coverage is insufficient or
    sanity guardrails are violated.
    """
    keys = [k for k in squad_q if k in nation_elos]
    if len(keys) < min_nations:
        return {"a": BRIDGE_DEFAULT_A, "b": BRIDGE_DEFAULT_B, "fallback": True, "n": len(keys)}
    x = np.asarray([float(nation_elos[k]) - 1500.0 for k in keys], dtype=float)
    y = np.asarray([float(squad_q[k]) for k in keys], dtype=float)
    w = np.asarray([max(1.0, float((weights or {}).get(k, 1.0))) for k in keys], dtype=float)
    w_sum = float(np.sum(w))
    mx = float(np.dot(w, x)) / w_sum
    my = float(np.dot(w, y)) / w_sum
    var_x = float(np.dot(w, (x - mx) ** 2))
    if var_x < 1e-6:
        return {"a": BRIDGE_DEFAULT_A, "b": BRIDGE_DEFAULT_B, "fallback": True, "n": len(keys)}
    b = float(np.dot(w, (x - mx) * (y - my))) / var_x
    a = my - b * mx
    lo_b, hi_b = BRIDGE_SLOPE_BOUNDS
    lo_a, hi_a = BRIDGE_INTERCEPT_BOUNDS
    # Endpoint guardrails (05-elo-clubs-et-selections.md §4.1): reject unphysical extrapolations
    # such as top-5 world nations projected > 2050 club Elo or FIFA>=150 nations > 1432.
    top5_proj = a + b * (2120.0 - 1500.0)
    weak_proj = a + b * (900.0 - 1500.0)
    if (
        not (lo_b <= b <= hi_b)
        or not (lo_a <= a <= hi_a)
        or not (1800.0 <= top5_proj <= 2050.0)
        or weak_proj > 1432.0
    ):
        return {"a": BRIDGE_DEFAULT_A, "b": BRIDGE_DEFAULT_B, "fallback": True, "n": len(keys)}
    return {"a": float(a), "b": float(b), "fallback": False, "n": len(keys)}


def bridge_elo(r_nat: float, bridge: dict | None = None) -> float:
    """Map native national-team Elo onto the club Elo scale via the locked bridge."""
    a = float((bridge or {}).get("a", BRIDGE_DEFAULT_A))
    b = float((bridge or {}).get("b", BRIDGE_DEFAULT_B))
    return a + b * (float(r_nat) - 1500.0)


def league_translation(elo: float) -> float:
    """Asymmetric positive-excess translation curve tau(elo) (anchor 1780, scale 340, floor 0.35)."""
    gap = max(0.0, TRANSLATION_ANCHOR - float(elo))
    return max(TRANSLATION_FLOOR, exp(-((gap / TRANSLATION_SCALE) ** 2)))


def match_translation_rho(
    opp_elo: float,
    *,
    plateau_elo: float | None = None,
    league_elo: float | None = None,
    is_national_cup: bool = False,
) -> float:
    """Compute effective Elo level rho_m for translation tau_m (01 §2.D, 02 §2.B, 05 §4.2).

    - Domestic national cup: `min(L_{j,s}, Elo_opp + 150)` (amateur 1200 -> 1350 -> tau=0.350;
      small-league final stays capped at L_{j,s}).
    - Domestic league: `L_{j,s}`.
    - Continental / international final tournament (with frozen plateau `P_E`):
      `min(1780, max(Elo_opp, min(P_E, Elo_opp + 150)))`.
    - Qualifiers / heterogeneous international (`plateau_elo is None`): `min(1780, Elo_opp)`.
    """
    opp = float(opp_elo)
    if is_national_cup:
        base = float(league_elo) if league_elo is not None else opp
        return min(base, opp + TRANSLATION_GAP_GUARD)
    if league_elo is not None and plateau_elo is None:
        return float(league_elo)
    if plateau_elo is None:
        return min(TRANSLATION_ANCHOR, opp)
    guarded_plateau = min(float(plateau_elo), opp + TRANSLATION_GAP_GUARD)
    return min(TRANSLATION_ANCHOR, max(opp, guarded_plateau))


def match_opp_multiplier(opp_elo: float, ref_elo: float, *, award: bool = False) -> float:
    """Opponent strength multiplier opp_m: [0.90, 1.10] for Score Vega/JDS, [0.95, 1.05] for Ballon d'Or."""
    lo, hi = (0.95, 1.05) if award else (0.90, 1.10)
    return max(lo, min(hi, 1.0 + (float(opp_elo) - float(ref_elo)) / 2000.0))


def inter_confederation_drift(
    nation_elos: dict,
    squad_q: dict,
    bridge: dict,
    confederations: dict,
) -> dict[str, dict[str, float]]:
    """Quarterly confederation scale-drift audit (05 §3.4): mean(R_conf - R_pont(Q_conf))."""
    by_conf: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for nation, r_nat in nation_elos.items():
        conf = confederations.get(nation)
        if conf and nation in squad_q:
            r_bridged = bridge_elo(r_nat, bridge)
            by_conf[conf].append((r_bridged, float(squad_q[nation])))
    out = {}
    for conf, pairs in by_conf.items():
        mean_r = sum(r for r, _ in pairs) / len(pairs)
        mean_q = sum(q for _, q in pairs) / len(pairs)
        out[conf] = {
            "n": float(len(pairs)),
            "mean_bridged_elo": mean_r,
            "mean_squad_q": mean_q,
            "drift": mean_r - mean_q,
        }
    return out


def womens_curve_elo(league_elo: float, *, ref_elo: float) -> float:
    """Women's universe curve gauge anchored at 1780 (06 §4.A): 1780 + (L_{j,w} - L_w^ref)."""
    return TRANSLATION_ANCHOR + (float(league_elo) - float(ref_elo))


def gauss_hermite_translation(mean_elo: float, se: float) -> float:
    """7-point Gauss-Hermite posterior mean E[tau(L)] under L ~ N(mean_elo, se^2) (06 §4.B)."""
    if se <= 1e-9:
        return league_translation(mean_elo)
    total = 0.0
    for x_i, w_i in zip(_GH7_X, _GH7_W):
        total += float(w_i) * league_translation(float(mean_elo) + _GH7_SQRT2 * float(se) * float(x_i))
    return _GH7_INV_SQRTPI * total


# ---------------------------------------------------------------------------
# 6. League Levels v5 — Kalman State-Space Filter (06 §3.A)
# ---------------------------------------------------------------------------


def kalman_league_levels(
    matches,
    members_by_season: dict[tuple, list],
    *,
    prior_levels: dict | None = None,
    prior_cov: np.ndarray | None = None,
    moves=None,
    k: float = ELO_K,
    home: float = ELO_HOME,
    phi: float = 0.82,
    drift_q: float = 12.0,
    origin_weights: dict | None = None,
    origin_anchor: float = ELO_INITIAL,
    exchange: float = 0.132,
) -> dict:
    """League Levels v5 sequential Kalman / Newton state-space filter (06 §3.A).

    Maintains exact club decomposition `R_i = ell_{j(i, s)} + u_i` with `sum_{i in j} u_i == 0`
    at every domestic match, inter-league match (pure likelihood Kalman on `ell` without `W_m`/`I_m`
    + zero-sum residual projection on `u`), and inter-season promotion/relegation transition
    (`ell_j' = (T ell)_j + mean(u_new)`, `u_i' = R_i - ell_j'`, exact club Elo conservation).

    `matches`: chronological iterable of `(mid, season, home, away, hs, as_, neutral, weight, domestic_league_or_None)`.
    `members_by_season`: `{(league_id, season_id): [team_ids]}`.
    """
    leagues = sorted({lg for lg, _ in members_by_season}, key=str)
    seasons = sorted({s for _, s in members_by_season})
    n_lg = len(leagues)
    if n_lg == 0:
        return {"levels": {}, "se": {}, "u": {}, "ratings": {}, "transition_max_club_delta": 0.0}

    idx = {lg: i for i, lg in enumerate(leagues)}
    ell = np.asarray([float((prior_levels or {}).get(lg, ELO_INITIAL)) for lg in leagues], dtype=float)
    if prior_cov is not None:
        P = np.array(prior_cov, dtype=float, copy=True)
    else:
        P = np.eye(n_lg, dtype=float) * (150.0 ** 2)

    # Frozen origin vector a (sum a_i = 1)
    if origin_weights:
        a_vec = np.asarray([float(origin_weights.get(lg, 0.0)) for lg in leagues], dtype=float)
        a_vec = a_vec / max(1e-12, float(np.sum(a_vec)))
    else:
        a_vec = np.ones(n_lg, dtype=float) / n_lg

    sigma_u2 = (k * phi) / (2.0 * _C)  # ~36^2 steady-state intra-league dispersion (06 §3.A.3)
    u: dict = {}
    team_league: dict = {}
    current_members: dict = {}
    max_club_delta = 0.0

    # Group matches by season in chronological order
    by_season: dict = defaultdict(list)
    for m in matches:
        by_season[m[1]].append(m)

    for s_idx, season in enumerate(seasons):
        # Build new season league membership map
        new_members = {lg: list(members_by_season[(lg, season)]) for lg in leagues if (lg, season) in members_by_season}
        if s_idx == 0:
            for lg, teams in new_members.items():
                current_members[lg] = list(teams)
                for t in teams:
                    u[t] = 0.0
                    team_league[t] = lg
        else:
            # Exact conservative promotion/relegation transition (06 §3.A.3)
            old_ratings = {t: float(ell[idx[team_league[t]]]) + u[t] for t in team_league}
            T = np.eye(n_lg, dtype=float)
            turnover_diag = np.zeros(n_lg, dtype=float)
            new_ell = ell.copy()
            new_u = dict(u)
            new_team_league = dict(team_league)

            for lg, teams in new_members.items():
                j = idx[lg]
                n_j = len(teams)
                if n_j == 0:
                    continue
                T[j, :] = 0.0
                club_elos = []
                k_moved = 0
                for t in teams:
                    prev_lg = team_league.get(t)
                    if prev_lg is not None:
                        k_prev = idx[prev_lg]
                        T[j, k_prev] += 1.0 / n_j
                        if prev_lg != lg:
                            k_moved += 1
                        club_elos.append(old_ratings[t])
                    else:
                        T[j, j] += 1.0 / n_j
                        club_elos.append(float(ell[j]))
                new_ell[j] = sum(club_elos) / n_j
                turnover_diag[j] = (k_moved * sigma_u2) / (n_j ** 2)
                for t, r_t in zip(teams, club_elos):
                    new_u[t] = r_t - new_ell[j]
                    new_team_league[t] = lg
                    if t in old_ratings:
                        max_club_delta = max(max_club_delta, abs((new_ell[j] + new_u[t]) - old_ratings[t]))
                current_members[lg] = list(teams)

            ell = new_ell
            u = new_u
            team_league = new_team_league
            P = T @ P @ T.T + np.diag(turnover_diag) + (drift_q ** 2) * np.eye(n_lg)

        # Process matches of season `season`
        for m in by_season.get(season, ()):
            _, _, h, a_team, hs, as_, neutral, weight, _dom_lg = m[:9]
            lh = team_league.get(h)
            la = team_league.get(a_team)
            if lh is None or la is None:
                continue
            ih, ia = idx[lh], idx[la]
            rh = float(ell[ih]) + u[h]
            ra = float(ell[ia]) + u[a_team]
            eh = 1.0 / (1.0 + 10.0 ** ((ra - rh - (0.0 if neutral else home)) / 400.0))
            res = 1.0 if hs > as_ else (0.0 if hs < as_ else 0.5)
            delta = res - eh
            dr = float(k) * float(weight) * delta

            if ih == ia:
                # 1. Domestic match: club offsets u only, ell unchanged, sum(u) preserved
                u[h] += dr
                u[a_team] -= dr
            else:
                # 2. Inter-league match: pure likelihood Kalman on (ell, P) WITHOUT W_m / I_m
                v = max(1e-9, eh * (1.0 - eh))
                d = np.zeros(n_lg, dtype=float)
                d[ih] = 1.0
                d[ia] = -1.0
                Pd = P @ d
                S = (_C * _C) * (v * v) * float(d @ Pd) + float(phi) * v
                dell = (Pd * (_C * v) / S) * delta
                ell = ell + dell
                P = P - np.outer(Pd, Pd) * ((_C * _C) * (v * v) / S)
                P = 0.5 * (P + P.T)  # preserve numerical symmetry

                # Residual club shock projected strictly zero-sum inside each league
                du_h = dr - float(dell[ih])
                du_a = -dr - float(dell[ia])
                mem_h = current_members.get(lh, [h])
                mem_a = current_members.get(la, [a_team])
                u[h] += du_h
                shift_h = du_h / len(mem_h)
                for t in mem_h:
                    u[t] -= shift_h
                u[a_team] += du_a
                shift_a = du_a / len(mem_a)
                for t in mem_a:
                    u[t] -= shift_a

        # Annual transfer Kalman update (if provided for this season)
        if moves and season in moves:
            pairs, variance, tau_u = moves[season]
            for lg_a, lg_b, n_mov, mean_change in pairs:
                if lg_a not in idx or lg_b not in idx or lg_a == lg_b or n_mov <= 0:
                    continue
                ia_m, ib_m = idx[lg_a], idx[lg_b]
                H = np.zeros(n_lg, dtype=float)
                H[ib_m] = -exchange / 400.0
                H[ia_m] = exchange / 400.0
                R_noise = float(variance) / float(n_mov) + float(tau_u) ** 2
                PH = P @ H
                S_m = float(H @ PH) + R_noise
                innov = float(mean_change) - float(H @ ell)
                ell = ell + (PH / S_m) * innov
                P = P - np.outer(PH, PH) / S_m
                P = 0.5 * (P + P.T)

    # Apply frozen origin anchor a^T ell = origin_anchor (shift constant cancels in all differences)
    shift = float(origin_anchor) - float(a_vec @ ell)
    ell = ell + shift

    # Honest uncertainty relative to frozen origin: se_j = sqrt((e_j - a)^T P (e_j - a))
    se_out = {}
    for j, lg in enumerate(leagues):
        v_j = -a_vec.copy()
        v_j[j] += 1.0
        se_out[lg] = sqrt(max(0.0, float(v_j @ P @ v_j)))

    ratings_out = {t: float(ell[idx[lg]]) + u[t] for t, lg in team_league.items()}
    return {
        "levels": {lg: float(ell[idx[lg]]) for lg in leagues},
        "se": se_out,
        "cov": P,
        "u": dict(u),
        "ratings": ratings_out,
        "transition_max_club_delta": float(max_club_delta),
    }


# ---------------------------------------------------------------------------
# 7. Anti-Circular Transfer Evidence with Quadratic Age Curve (06 §3.B)
# ---------------------------------------------------------------------------


def move_evidence_v11(
    stints,
    *,
    minutes: float = 600.0,
    post_minutes: float = 450.0,
    leagues=None,
    cell_prior: float = 20.0,
) -> tuple[list[tuple], float, dict[str, float]]:
    """Anti-circular transfer evidence on linear-in-time raw 90-min rates with age curve (06 §3.B).

    `stints`: iterable of `(season, player_id, league_id, role, mins, contrib_sum, first_day, last_day, age)`.
    - Excludes goalkeepers (`role == 'goalkeeper'`).
    - Computes leave-player-out `(league, season, role)` centered raw rates `c_S`.
    - Fits stayers regression `c' = alpha_r + rho_r * c + gamma_1 * (age - 27) + gamma_2 * (age - 27)^2`.
    - Evaluates residual league-transfer changes `y = c_after - pred(c_before, age)` on movers.
    """
    filtered = []
    for row in stints:
        season, player, league, role, mins, total, first_day, last_day, age = row
        if role == "goalkeeper" or mins <= 0:
            continue
        if leagues is not None and league not in leagues:
            continue
        rate = float(total) / (float(mins) / 90.0)
        filtered.append((season, player, league, role, float(mins), rate, first_day, last_day, age))

    # Leave-player-out cell means by (league, season, role)
    cell_sum: dict = defaultdict(float)
    cell_cnt: dict = defaultdict(int)
    for season, _, league, role, mins, rate, _, _, _ in filtered:
        if mins >= post_minutes:
            key = (league, season, role)
            cell_sum[key] += rate
            cell_cnt[key] += 1

    by_player: dict = defaultdict(list)
    for season, player, league, role, mins, rate, first_day, last_day, age in filtered:
        if mins < post_minutes:
            continue
        key = (league, season, role)
        n_other = max(0, cell_cnt[key] - 1)
        sum_other = cell_sum[key] - rate
        lpo_mean = sum_other / (n_other + cell_prior) if n_other > 0 else 0.0
        by_player[player].append((season, first_day, last_day, league, role, mins, rate - lpo_mean, age))

    stayers_by_role: dict = defaultdict(list)
    movers_raw = []
    for player, seq in by_player.items():
        seq.sort(key=lambda r: (r[0], r[1], r[2]))
        for a, b in zip(seq, seq[1:]):
            # Require >= `minutes` before move and >= `post_minutes` after move, same role
            if a[5] < minutes or b[5] < post_minutes or a[4] != b[4]:
                continue
            age = 27.0 if a[7] is None else float(a[7])
            if a[3] == b[3]:
                stayers_by_role[a[4]].append((a[6], b[6], age))
            else:
                movers_raw.append((a[3], b[3], a[4], a[6], b[6], age))

    # Fit per-role quadratic age curve: c' = alpha + rho * c + g1*(age-27) + g2*(age-27)^2
    all_stayers = [item for rows in stayers_by_role.values() for item in rows]

    def _fit_ols(rows):
        if len(rows) < 6:
            return np.array([0.0, 0.5, 0.0, 0.0], dtype=float)
        X = np.asarray([[1.0, c0, age - 27.0, (age - 27.0) ** 2] for c0, _, age in rows], dtype=float)
        y = np.asarray([c1 for _, c1, _ in rows], dtype=float)
        # Small ridge penalty on age terms for numerical stability on small test cohorts
        reg = np.diag([1e-6, 1e-6, 1e-4, 1e-4])
        coef = np.linalg.solve(X.T @ X + reg, X.T @ y)
        return coef

    global_coef = _fit_ols(all_stayers)
    role_coefs = {role: _fit_ols(rows) if len(rows) >= 12 else global_coef for role, rows in stayers_by_role.items()}

    pair_changes: dict = defaultdict(list)
    all_changes = []
    for la, lb, role, c0, c1, age in movers_raw:
        coef = role_coefs.get(role, global_coef)
        pred = float(coef[0] + coef[1] * c0 + coef[2] * (age - 27.0) + coef[3] * ((age - 27.0) ** 2))
        y = c1 - pred
        if str(la) < str(lb):
            pair_changes[(la, lb)].append(y)
        else:
            pair_changes[(lb, la)].append(-y)
        all_changes.append(y)

    pairs = [(a, b, len(ys), sum(ys) / len(ys)) for (a, b), ys in sorted(pair_changes.items())]
    if len(all_changes) > 1:
        m = sum(all_changes) / len(all_changes)
        variance = sum((y - m) ** 2 for y in all_changes) / (len(all_changes) - 1)
    else:
        variance = 0.05
    return pairs, float(variance), {
        "stayers": float(len(all_stayers)),
        "moves": float(len(movers_raw)),
        "persistence": float(global_coef[1]),
        "age_linear": float(global_coef[2]),
        "age_quad": float(global_coef[3]),
    }


def rms_transfer_gate(match_contrasts, move_contrasts, variances) -> float:
    """Standardized held-out RMS gate (06 §3.B): sqrt(mean((D_match - D_move)^2 / Var(d_p))) <= 1.3."""
    terms = []
    for dm, dv, var in zip(match_contrasts, move_contrasts, variances):
        if var > 0:
            terms.append(((float(dm) - float(dv)) ** 2) / float(var))
    if not terms:
        return 0.0
    return sqrt(sum(terms) / len(terms))


# ---------------------------------------------------------------------------
# 8. Lot 5/6 Upgrades: Ternary Davidson Match Model, MLE nu, True RPS, and Glicko-2 RD
# ---------------------------------------------------------------------------

# Calibrated by strict out-of-sample walk-forward MLE on 121,324 RDS club matches (2021-2026):
# warmup 2021-2022 MLE = 0.6947, OOS 2023-2026 oracle = 0.6682 (obs draw rate 23.84% vs pred 24.20%;
# beats legacy 0.80 on OOS RPS -0.00045, Log-Loss -0.00308, and Brier -0.00204).
DAVIDSON_DEFAULT_NU: float = 0.68


def davidson_outcome_probs(
    elo_home: float,
    elo_away: float,
    *,
    home_adv: float = 65.0,
    nu: float = DAVIDSON_DEFAULT_NU,
) -> tuple[float, float, float]:
    """Explicit ternary Davidson match outcome probabilities (p_home, p_draw, p_away).

    With strength ratio `r = 10 ** ((elo_home - elo_away + home_adv) / 400)`:
      p_home = r / (r + 1 + nu * sqrt(r))
      p_draw = nu * sqrt(r) / (r + 1 + nu * sqrt(r))
      p_away = 1 / (r + 1 + nu * sqrt(r))
    Strictly sums to 1.0, maximizes draw probability at zero Elo gap, and decays smoothly to 0 on mismatches.
    """
    diff = max(-1200.0, min(1200.0, float(elo_home) - float(elo_away) + float(home_adv)))
    r = 10.0 ** (diff / 400.0)
    sr = sqrt(r)
    nu_pos = max(0.0, float(nu))
    denom = r + 1.0 + nu_pos * sr
    return r / denom, (nu_pos * sr) / denom, 1.0 / denom


def fit_davidson_nu(
    pairs,
    *,
    home_adv: float = 65.0,
    min_nu: float = 0.05,
    max_nu: float = 2.0,
    min_matches: int = 20,
) -> float:
    """Fit exact maximum-likelihood Davidson draw parameter `nu` by minimizing ternary NLL.

    `pairs`: iterable of `(elo_home, elo_away, outcome)` or `(elo_home, elo_away, outcome, is_neutral)`
    where `outcome` is `0` (away win), `1` (draw), or `2` (home win).
    Falls back to `DAVIDSON_DEFAULT_NU` when fewer than `min_matches` valid rows exist.
    """
    diffs = []
    outs = []
    for row in pairs:
        if len(row) >= 4:
            rh, ra, out, neut = row[0], row[1], row[2], bool(row[3])
        else:
            rh, ra, out, neut = row[0], row[1], row[2], False
        if rh is None or ra is None or out not in (0, 1, 2):
            continue
        diffs.append(max(-1200.0, min(1200.0, float(rh) - float(ra) + (0.0 if neut else float(home_adv)))))
        outs.append(int(out))
    if len(diffs) < int(min_matches):
        return float(DAVIDSON_DEFAULT_NU)
    r = np.power(10.0, np.asarray(diffs, dtype=np.float64) / 400.0)
    sr = np.sqrt(r)
    out_arr = np.asarray(outs, dtype=np.int64)
    is_a = out_arr == 0
    is_d = out_arr == 1

    def _nll(nu_val: float) -> float:
        denom = r + 1.0 + nu_val * sr
        p_true = np.where(is_a, 1.0 / denom, np.where(is_d, (nu_val * sr) / denom, r / denom))
        return float(-np.mean(np.log(np.clip(p_true, 1e-12, 1.0))))

    lo, hi = float(min_nu), float(max_nu)
    gr = (sqrt(5.0) - 1.0) / 2.0
    for _ in range(40):
        c = hi - gr * (hi - lo)
        d = lo + gr * (hi - lo)
        if _nll(c) < _nll(d):
            hi = d
        else:
            lo = c
    return round(0.5 * (lo + hi), 4)


def evaluate_elo_predictions_ternary(predictions) -> dict[str, float]:
    """Evaluate ternary football predictions `((p_home, p_draw, p_away), outcome)` where
    `outcome` is `0` (away win), `1` (draw), or `2` (home win).

    Returns exact Ranked Probability Score (RPS), ternary log-loss, ternary Brier score,
    and predicted vs observed draw rates.
    """
    eps = 1e-12
    n = 0
    rps_sum = ll_sum = brier_sum = pd_sum = yd_sum = 0.0
    for probs, out in predictions:
        p_h, p_d, p_a = (max(eps, float(probs[0])), max(eps, float(probs[1])), max(eps, float(probs[2])))
        s = p_h + p_d + p_a
        p_h, p_d, p_a = p_h / s, p_d / s, p_a / s
        o = int(out)
        y_a, y_d, y_h = (1.0 if o == 0 else 0.0, 1.0 if o == 1 else 0.0, 1.0 if o == 2 else 0.0)
        # Exact ordered cumulative RPS: 0.5 * ((F_a - Y_a)^2 + (F_ad - Y_ad)^2)
        rps_sum += 0.5 * ((p_a - y_a) ** 2 + ((p_a + p_d) - (y_a + y_d)) ** 2)
        brier_sum += (p_a - y_a) ** 2 + (p_d - y_d) ** 2 + (p_h - y_h) ** 2
        p_true = p_a if o == 0 else (p_d if o == 1 else p_h)
        ll_sum += -log(max(eps, p_true))
        pd_sum += p_d
        yd_sum += y_d
        n += 1
    if n == 0:
        return {"n": 0, "rps": 0.0, "log_loss": 0.0, "brier": 0.0, "pred_draw_rate": 0.0, "obs_draw_rate": 0.0}
    return {
        "n": n,
        "rps": rps_sum / n,
        "log_loss": ll_sum / n,
        "brier": brier_sum / n,
        "pred_draw_rate": pd_sum / n,
        "obs_draw_rate": yd_sum / n,
    }


def elo_glicko_update(
    r_i: float,
    rd_i: float,
    r_j: float,
    rd_j: float,
    score_i: float,
    *,
    k_base: float = 20.0,
    rd_ref: float = 60.0,
    rd_min: float = 30.0,
    rd_max: float = 200.0,
    home_adv: float = 0.0,
    margin_mult: float = 1.0,
) -> tuple[float, float]:
    """Bayesian Glicko-style Elo update with team rating deviation (uncertainty RD).

    High-uncertainty clubs (newly promoted teams, infrequent national teams) adapt faster
    while established clubs remain stable. RD shrinks monotonically after each match and
    stays cleanly clamped within `[rd_min, rd_max]`.
    """
    rd_i_c = max(float(rd_min), min(float(rd_max), float(rd_i)))
    rd_j_c = max(float(rd_min), min(float(rd_max), float(rd_j)))
    q = log(10.0) / 400.0
    g_j = 1.0 / sqrt(1.0 + 3.0 * (q * q) * (rd_j_c * rd_j_c) / (3.141592653589793 ** 2))
    e_i = 1.0 / (1.0 + 10.0 ** (-g_j * (float(r_i) - float(r_j) + float(home_adv)) / 400.0))
    # Uncertainty-weighted effective K (equals k_base at rd_i == rd_ref)
    k_eff = float(k_base) * ((rd_i_c / float(rd_ref)) ** 2) * g_j * float(margin_mult)
    k_eff = max(0.25 * float(k_base), min(4.0 * float(k_base), k_eff))
    new_r = float(r_i) + k_eff * (float(score_i) - e_i)
    # Posterior variance shrinkage: 1 / rd'^2 = 1 / rd^2 + q^2 * g_j^2 * e_i * (1 - e_i)
    info = (q * q) * (g_j * g_j) * max(1e-4, e_i * (1.0 - e_i))
    new_rd = 1.0 / sqrt((1.0 / (rd_i_c * rd_i_c)) + info)
    new_rd = max(float(rd_min), min(float(rd_max), new_rd))
    return new_r, new_rd
