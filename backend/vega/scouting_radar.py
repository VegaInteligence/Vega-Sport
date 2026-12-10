"""Lot C (Commercial B2B Scouting & Transfer Radar): shadow scouting, breakout-v4 & team-fit-v3.

Combines three orthogonal, externally validated signals strictly in SHADOW mode:
  1. Model 1 (`agg.player_lem_season`): `lem_vaep_eb_per_100` (LEM-VAEP SPADL EB, #1 Study B MV-growth
     signal, r=+0.0904, p_Holm=0.0036) + PR #487 linear-Fisher `gk_theta_eb` — EXPLICITLY EXCLUDING
     `choice_eb_per_100` (empirically null on transfers, p = 0.559).
  2. Model 2 (`agg.ctthssm_player_states`): strictly MV-free `A0_v3_PureOpta_NP` arm (`mu_off + mu_def`
     OU-decayed impact and epistemic uncertainty `sqrt(sd_off^2 + sd_def^2)` — zero MV->skill->MV
     circularity!), plus `<5 ms` counterfactual replacement `delta_xpts`.
  3. Transfermarkt (`core.player_market_values`, `core.player_contracts`, `core.player_injuries`):
     strictly dated, non-quarantined, non-absent valuations (with staleness tracking), active non-superseded
     contracts (without masking open-ended contracts behind older expired ones), and severity-capped
     union-merged 24m injury load.

Never mutates `agg.player_breakouts`, `agg.player_team_fit`, or any `api.*` view.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import math
import os
from typing import Any

import numpy as np

from . import breakout, ctthssm, lem_sync, level

MODEL_VERSION = "scouting-radar-v1"
BREAKOUT_SHADOW_VERSION = "breakout-v4-shadow"
TEAM_FIT_SHADOW_VERSION = "team-fit-v3-shadow"
BOSMAN_MONTHS_THRESHOLD = 9.0
MIN_FAIR_VALUE_MV_EUR = 500_000
MV_STALE_WARN_DAYS = 180
MV_STALE_MAX_FIT_DAYS = 365
MIN_EXPOSURE_MINUTES = 270.0
MIN_EXPOSURE_SPADL_ACTIONS = 150
ROLES = level.POSITIONS
UNKNOWN_ROLE = "unknown"


def _normal_cdf_upper(value: float, threshold: float, sd: float) -> float:
    """Posterior exceedance probability P(X >= threshold | X ~ N(value, sd^2))."""
    if sd <= 1e-9:
        return 1.0 if value >= threshold else 0.0
    z = (threshold - value) / (math.sqrt(2.0) * sd)
    return max(0.0, min(1.0, 0.5 * math.erfc(z)))


def _coarse_role_from_position_id(pos_id: int | None) -> str:
    if pos_id in ctthssm.GK_POSITION_IDS:
        return level.GOALKEEPER
    if pos_id == 1:
        return level.CENTRE_BACK
    if pos_id == 2:
        return level.CENTRAL_MIDFIELDER
    if pos_id == 3:
        return level.CENTRE_FORWARD
    return UNKNOWN_ROLE


def union_injury_days_24m(
    intervals: list[tuple[date, date | None] | tuple[date, date | None, str]],
    as_of_date: date,
    *,
    last_squad_date: date | None = None,
) -> int:
    """Strictly causal union-merged injury days over `[as_of_date - 730d, as_of_date)`.

    Open spells (`end_date is None`) are capped by `ctthssm.classify_injury_reason` severity caps
    and closed at `last_squad_date - 1d` if the player reappeared in a matchday squad after onset,
    preventing unclosed Transfermarkt entries from fabricating 500+ phantom injury days.
    """
    if not intervals:
        return 0
    win_start = as_of_date - timedelta(days=730)
    win_end = as_of_date - timedelta(days=1)
    clipped: list[tuple[date, date]] = []
    for item in intervals:
        s_d = item[0]
        e_d = item[1]
        label = item[2] if len(item) >= 3 else ""
        if s_d is None or s_d > win_end:
            continue
        if e_d is None:
            _, cap_days = ctthssm.classify_injury_reason(label)
            cap_end = s_d + timedelta(days=int(cap_days) - 1)
            if last_squad_date is not None and last_squad_date > s_d:
                cap_end = min(cap_end, last_squad_date - timedelta(days=1))
            eff_e = min(win_end, cap_end)
        else:
            eff_e = min(win_end, e_d)
        if eff_e < win_start or eff_e < s_d:
            continue
        clipped.append((max(s_d, win_start), eff_e))
    if not clipped:
        return 0
    clipped.sort()
    total = 0
    cur_s, cur_e = clipped[0]
    for s_i, e_i in clipped[1:]:
        if s_i <= cur_e:
            if e_i > cur_e:
                cur_e = e_i
        else:
            total += (cur_e - cur_s).days + 1
            cur_s, cur_e = s_i, e_i
    total += (cur_e - cur_s).days + 1
    return min(730, int(total))


def _zscore_by_group(
    records: list[dict[str, Any]],
    value_fn,
    *,
    min_group_n: int = 3,
) -> dict[int, float]:
    """Standardize a signal within each role cohort (falling back to universe cohort when role n < min_group_n)."""
    raw_all: dict[int, float] = {}
    by_role: dict[str, list[tuple[int, float]]] = defaultdict(list)
    for r in records:
        val = value_fn(r)
        if val is None:
            continue
        fval = float(val)
        if not math.isfinite(fval):
            continue
        pid = int(r["player_id"])
        raw_all[pid] = fval
        by_role[str(r.get("role") or UNKNOWN_ROLE)].append((pid, fval))
    if not raw_all:
        return {}
    g_arr = np.asarray(list(raw_all.values()), dtype=np.float64)
    g_mu = float(np.mean(g_arr))
    g_sd = float(np.std(g_arr))
    out: dict[int, float] = {}
    for role, pairs in by_role.items():
        if len(pairs) >= min_group_n:
            arr = np.asarray([v for _, v in pairs], dtype=np.float64)
            mu = float(np.mean(arr))
            sd = float(np.std(arr))
        else:
            mu, sd = g_mu, g_sd
        if sd < 1e-9:
            for pid, _ in pairs:
                out[pid] = 0.0
        else:
            for pid, v in pairs:
                out[pid] = float((v - mu) / sd)
    return out


def _estimate_corr_matrix(
    z_maps: dict[str, dict[int, float]],
    keys: tuple[str, ...],
) -> np.ndarray:
    """Empirical correlation matrix across co-observed players with Ledoit-Wolf shrinkage toward I."""
    k = len(keys)
    R = np.eye(k, dtype=np.float64)
    for i in range(k):
        mi = z_maps[keys[i]]
        for j in range(i + 1, k):
            mj = z_maps[keys[j]]
            common = [pid for pid in mi if pid in mj]
            n = len(common)
            if n < 5:
                continue
            xi = np.asarray([mi[p] for p in common], dtype=np.float64)
            xj = np.asarray([mj[p] for p in common], dtype=np.float64)
            si, sj = float(np.std(xi)), float(np.std(xj))
            if si > 1e-9 and sj > 1e-9:
                rho = float(np.mean((xi - np.mean(xi)) * (xj - np.mean(xj))) / (si * sj))
                rho = max(-0.95, min(0.95, rho))
                # Shrink gently toward identity on small cohorts so denominator stays well-conditioned
                alpha = n / (n + 15.0)
                R[i, j] = R[j, i] = alpha * rho
    return R


def _primary_outfield_lem_signal(rec: dict[str, Any]) -> float | None:
    """Primary Model-1 outfield signal: LEM-VAEP (SPADL) EB (#1 Study B), fallback to total_epv_eb."""
    if rec.get("role") == level.GOALKEEPER:
        return None
    if rec.get("lem_vaep_eb") is not None:
        return float(rec["lem_vaep_eb"])
    if rec.get("total_epv_eb") is not None:
        return float(rec["total_epv_eb"])
    # Backwards compatibility when only legacy arrival_eb is supplied in synthetic unit tests
    if rec.get("arrival_eb") is not None:
        return float(rec["arrival_eb"])
    return None


def compute_composite_scouting_skill(
    records: list[dict[str, Any]],
) -> dict[int, float]:
    """Compute variance-normalized, role-standardized composite scouting skill z-score (Choice EB excluded).

    Weights (normalized by `sqrt(w_S^T R_S w_S)` across available signals `S` so 1-signal and 3-signal
    players share unit variance — zero missing-signal tail inflation!):
      - Outfield: 0.45 * LEM-VAEP (SPADL) EB z + 0.30 * CT-THSSM A0 impact z + 0.25 * Score Vega v11 own z.
      - GK:       0.50 * PSxG linear-Fisher theta EB z + 0.25 * CT-THSSM A0 def/impact z + 0.25 * live own z.
    """
    z_lem = _zscore_by_group(records, _primary_outfield_lem_signal)
    z_gk = _zscore_by_group(
        records,
        lambda r: r.get("gk_theta_eb") if r.get("role") == level.GOALKEEPER else None,
    )
    z_ct = _zscore_by_group(
        records,
        lambda r: (
            r.get("ctthssm_mu_def")
            if (r.get("role") == level.GOALKEEPER and r.get("ctthssm_mu_def") is not None)
            else r.get("ctthssm_impact")
        ),
    )
    z_own = _zscore_by_group(records, lambda r: r.get("live_own_v11"))

    out_keys = ("lem", "ct", "own")
    gk_keys = ("gk", "ct", "own")
    R_out = _estimate_corr_matrix({"lem": z_lem, "ct": z_ct, "own": z_own}, out_keys)
    R_gk = _estimate_corr_matrix({"gk": z_gk, "ct": z_ct, "own": z_own}, gk_keys)

    out_w = (0.45, 0.30, 0.25)
    gk_w = (0.50, 0.25, 0.25)

    out: dict[int, float] = {}
    for r in records:
        pid = int(r["player_id"])
        is_gk = r.get("role") == level.GOALKEEPER
        if is_gk:
            maps = (z_gk, z_ct, z_own)
            weights = gk_w
            R_mat = R_gk
        else:
            maps = (z_lem, z_ct, z_own)
            weights = out_w
            R_mat = R_out
        idx_present = [i for i, m in enumerate(maps) if pid in m]
        if not idx_present:
            out[pid] = 0.0
            continue
        w_s = np.asarray([weights[i] for i in idx_present], dtype=np.float64)
        z_s = np.asarray([maps[i][pid] for i in idx_present], dtype=np.float64)
        R_s = R_mat[np.ix_(idx_present, idx_present)]
        denom = math.sqrt(max(1e-8, float(w_s @ R_s @ w_s)))
        out[pid] = float((w_s @ z_s) / denom)
    return out


def breakout_v4_probability(
    *,
    observed_own: float | None,
    own_threshold: float | None,
    minutes: float,
    own_prior_sd: float = breakout.POSTERIOR_PRIOR_SD,
    lem_vaep_eb: float | None = None,
    lem_vaep_threshold: float | None = None,
    lem_vaep_sd: float | None = None,
    n_spadl_actions: int = 0,
    gk_theta_eb: float | None = None,
    gk_theta_threshold: float | None = None,
    gk_theta_sd: float | None = None,
    arrival_eb: float | None = None,
    arrival_threshold: float | None = None,
    arrival_se: float | None = None,
    is_gk: bool = False,
) -> float | None:
    """Breakout-v4 posterior exceedance probability blending Score v11 own + Model 1 LEM-VAEP/PSxG EB.

    Explicitly excludes Choice EB (`p = 0.559` null on transfers) and never uses GK placeholder zeros.
    """
    p_own = breakout.exceedance_probability(
        observed_own,
        minutes,
        own_threshold,
        prior_sd=max(1e-6, float(own_prior_sd)),
    )
    p_m1: float | None = None
    if is_gk:
        if gk_theta_eb is not None and gk_theta_threshold is not None:
            sd = float(gk_theta_sd) if (gk_theta_sd is not None and gk_theta_sd > 1e-6) else 0.12
            p_m1 = _normal_cdf_upper(float(gk_theta_eb), float(gk_theta_threshold), sd)
    elif lem_vaep_eb is not None and lem_vaep_threshold is not None:
        base_sd = float(lem_vaep_sd) if (lem_vaep_sd is not None and lem_vaep_sd > 1e-6) else 0.25
        eff_sd = base_sd * math.sqrt(300.0 / (max(0, int(n_spadl_actions)) + 300.0))
        p_m1 = _normal_cdf_upper(float(lem_vaep_eb), float(lem_vaep_threshold), max(0.04, eff_sd))
    elif arrival_eb is not None and arrival_threshold is not None:
        sd = (
            float(arrival_se)
            if (arrival_se is not None and arrival_se > 1e-6)
            else max(0.08, 0.25 * math.sqrt(450.0 / (max(0.0, float(minutes)) + 450.0)))
        )
        p_m1 = _normal_cdf_upper(float(arrival_eb), float(arrival_threshold), sd)

    if p_own is not None and p_m1 is not None:
        return round(0.50 * p_own + 0.50 * p_m1, 6)
    if p_m1 is not None:
        return round(p_m1, 6)
    if p_own is not None:
        return round(p_own, 6)
    return None


def _has_exposure(rec: dict[str, Any]) -> bool:
    return (
        float(rec.get("minutes") or 0.0) >= MIN_EXPOSURE_MINUTES
        or int(rec.get("n_spadl_actions") or 0) >= MIN_EXPOSURE_SPADL_ACTIONS
        or int(rec.get("gk_shots_faced") or 0) >= 15
    )


def fit_fair_value_loo(
    records: list[dict[str, Any]],
    skill_map: dict[int, float],
    *,
    l2: float = 10.0,
    min_mv_eur: int = MIN_FAIR_VALUE_MV_EUR,
) -> tuple[dict[int, int], dict[int, float], float | None]:
    """Fit pure-NumPy standardized Ridge log-MV model with exact closed-form Leave-One-Out (LOO) predictions.

    Target: `y = log(1 + MV_EUR / 1e6)`
    Features: `[1, std(skill_z), std(age_z), std(age_z^2), std(league_z), std(injury_24m), role_one_hot...]`
    - Training rows receive exact Sherman-Morrison Ridge LOO predictions `y_hat_loo = (y_hat - h_ii * y) / (1 - h_ii)`
      so a player's own MV has ZERO influence on their fair value or `value_gap_log`!
    - Returns `(predicted_value_eur_by_pid, pred_log_by_pid, loo_r2)`.
    """
    role_idx = {r: i for i, r in enumerate(ROLES)}
    n_cont = 5
    n_feat = 1 + n_cont + len(ROLES)

    def _raw_cont(rec: dict[str, Any]) -> np.ndarray:
        age = float(rec["age_years"]) if rec.get("age_years") is not None else 25.0
        az = float(np.clip((age - 25.0) / 4.5, -2.5, 3.0))
        return np.array([
            float(skill_map.get(int(rec["player_id"]), 0.0)),
            az,
            az * az,
            float(rec.get("league_level_z") or 0.0),
            min(2.0, float(rec.get("injury_days_24m") or 0) / 180.0),
        ], dtype=np.float64)

    # Eligible training pool: MV >= min_mv_eur, non-stale (<=365d), preferring exposed players when available
    mv_valid = [
        rec for rec in records
        if rec.get("market_value_eur") is not None
        and float(rec["market_value_eur"]) >= float(min_mv_eur)
        and (rec.get("mv_staleness_days") is None or int(rec["mv_staleness_days"]) <= MV_STALE_MAX_FIT_DAYS)
    ]
    exposed_valid = [r for r in mv_valid if _has_exposure(r)]
    train_recs = exposed_valid if len(exposed_valid) >= 6 else mv_valid
    if len(train_recs) < 6:
        return {}, {}, None

    raw_tr_cont = np.vstack([_raw_cont(r) for r in train_recs])
    cont_mu = np.mean(raw_tr_cont, axis=0)
    cont_sd = np.std(raw_tr_cont, axis=0)
    cont_sd = np.where(cont_sd > 1e-8, cont_sd, 1.0)

    def _row_vec(rec: dict[str, Any]) -> np.ndarray:
        x = np.zeros(n_feat, dtype=np.float64)
        x[0] = 1.0
        x[1 : 1 + n_cont] = (_raw_cont(rec) - cont_mu) / cont_sd
        r_i = role_idx.get(str(rec.get("role") or ""))
        if r_i is not None:
            x[1 + n_cont + r_i] = 1.0
        return x

    X = np.vstack([_row_vec(r) for r in train_recs])
    y = np.asarray([math.log1p(float(r["market_value_eur"]) / 1e6) for r in train_recs], dtype=np.float64)
    reg = np.eye(n_feat, dtype=np.float64) * float(l2)
    reg[0, 0] = 1e-4
    M = X.T @ X + reg
    w = np.linalg.solve(M, X.T @ y)
    M_inv = np.linalg.solve(M, np.eye(n_feat, dtype=np.float64))

    y_hat_tr = X @ w
    h_diag = np.einsum("ij,jk,ik->i", X, M_inv, X)
    denom = np.maximum(0.05, 1.0 - h_diag)
    y_hat_loo = (y_hat_tr - h_diag * y) / denom

    ss_res = float(np.sum((y - y_hat_loo) ** 2))
    ss_tot = float(np.sum((y - float(np.mean(y))) ** 2))
    loo_r2 = round(1.0 - ss_res / ss_tot, 5) if ss_tot > 1e-12 else 0.0

    train_loo_by_pid = {int(r["player_id"]): float(y_hat_loo[i]) for i, r in enumerate(train_recs)}
    preds_eur: dict[int, int] = {}
    pred_logs: dict[int, float] = {}
    for rec in records:
        pid = int(rec["player_id"])
        raw_log = train_loo_by_pid[pid] if pid in train_loo_by_pid else float(_row_vec(rec) @ w)
        pred_log = float(np.clip(raw_log, 0.0, 6.0))
        pred_logs[pid] = pred_log
        # Conditional median on EUR scale (no Duan smearing explosion; log-gap used for ranking)
        preds_eur[pid] = int(round(max(0.0, math.expm1(pred_log) * 1e6)))
    return preds_eur, pred_logs, loo_r2


def fit_fair_value_model(
    records: list[dict[str, Any]],
    skill_map: dict[int, float],
    *,
    l2: float = 10.0,
) -> tuple[dict[int, int], float | None]:
    """Backwards-compatible wrapper returning `(loo_predicted_value_eur_by_pid, loo_r2)`."""
    preds_eur, _, loo_r2 = fit_fair_value_loo(records, skill_map, l2=l2)
    return preds_eur, loo_r2


def team_fit_v3_replacement_ranking(
    engine: ctthssm.CTTHSSMEngine,
    home_team_id: int | str,
    away_team_id: int | str,
    competition_key: int | str,
    match_date: date | str,
    home_xi: list[int | str],
    away_xi: list[int | str],
    *,
    side: str,
    out_player_id: int | str,
    candidates: list[dict[str, Any]],
    is_neutral: bool = False,
) -> list[dict[str, Any]]:
    """Rank transfer replacement targets by CT-THSSM counterfactual ΔxPts + LEM-VAEP EB + MV/Bosman."""
    active_xi = {str(p) for p in home_xi} | {str(p) for p in away_xi}
    out_s = str(out_player_id)
    ranked: list[dict[str, Any]] = []
    for cand in candidates:
        pid = cand["player_id"]
        pid_s = str(pid)
        if pid_s == out_s or pid_s in active_xi:
            continue
        cf = engine.simulate_counterfactual_swap(
            home_team_id, away_team_id, competition_key, match_date,
            home_xi, away_xi, side=side, out_player_id=out_player_id, in_player_id=pid,
            is_neutral=is_neutral,
        )
        mv = cand.get("market_value_eur")
        mv_f = float(mv) if (mv is not None and float(mv) >= MIN_FAIR_VALUE_MV_EUR) else None
        dxpts = float(cf["delta_xpts"])
        # Efficiency per 10M EUR is only defined for positive impact & MV >= 500k EUR (G-15)
        eff_per_10m = (dxpts / ((mv_f / 1e6) / 10.0)) if (mv_f is not None and dxpts > 0.0) else None
        lem_sig = cand.get("lem_vaep_eb") if cand.get("lem_vaep_eb") is not None else cand.get("arrival_eb")
        ranked.append({
            "player_id": pid,
            "name": cand.get("name"),
            "delta_xpts": round(dxpts, 5),
            "delta_win_prob": round(float(cf["delta_win_prob"]), 5),
            "delta_xg_for": round(float(cf["delta_xg_for"]), 5),
            "delta_xg_against": round(float(cf["delta_xg_against"]), 5),
            "lem_vaep_eb": cand.get("lem_vaep_eb"),
            "arrival_eb": cand.get("arrival_eb"),
            "def_epv_eb": cand.get("def_epv_eb"),
            "market_value_eur": mv,
            "delta_xpts_per_10m_eur": round(eff_per_10m, 5) if eff_per_10m is not None else None,
            "is_expiring_bosman": bool(cand.get("is_expiring_bosman", False)),
            "_tie_sig": float(lem_sig) if lem_sig is not None else -1e9,
        })
    ranked.sort(key=lambda r: (-r["delta_xpts"], -r["_tie_sig"]))
    for r in ranked:
        r.pop("_tie_sig", None)
    return ranked


# ---------------------------------------------------------------------------
# PostgreSQL Shadow Pipeline (IS DISTINCT FROM Upserts, Zero Live Touch)
# ---------------------------------------------------------------------------


def refresh_shadow(
    conn,
    season_id: int,
    *,
    as_of_date: date | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Compute and persist `agg.scouting_value_radar` strictly in shadow mode."""
    from psycopg.types.json import Jsonb

    sid = int(season_id)
    now_utc = now or datetime.now(timezone.utc)
    as_of = as_of_date or now_utc.date()

    # Bind strictly to MV-free CT-THSSM A0 arm (`A0_v3_PureOpta_NP`) per universe (zero MV circularity!)
    ct_runs_by_univ: dict[str, int] = {}
    for univ, rid in conn.execute(
        """SELECT universe, id FROM agg.ctthssm_runs
           WHERE version = %s AND arm_name = %s AND status = 'published'
           ORDER BY id DESC""",
        (ctthssm.MODEL_VERSION, ctthssm.A0_ARM_NAME),
    ).fetchall():
        ct_runs_by_univ.setdefault(str(univ), int(rid))
    ct_run_id = ct_runs_by_univ.get("men") or next(iter(ct_runs_by_univ.values()), None)

    lem_row = conn.execute(
        "SELECT id FROM agg.lem_runs WHERE version = %s AND status = 'published' ORDER BY id DESC LIMIT 1",
        (lem_sync.MODEL_VERSION,),
    ).fetchone()
    lem_run_id = int(lem_row[0]) if lem_row else None

    # Gather canonical player pool from live player_level, Lot B player_lem_season, and Lot A A0 ctthssm_player_states.
    # Every ID is canonicalized via core.players.merged_into BEFORE inserting into records_by_pid (kills KeyError A-16).
    records_by_pid: dict[int, dict[str, Any]] = {}
    for cpid, team_id, pos, univ, mins, own, league_lvl, elig, lnkd in conn.execute(
        """SELECT coalesce(p.merged_into, pl.player_id) AS canon_pid,
                  pl.team_id, pl.position, pl.universe, pl.minutes::float8,
                  pl.own::float8, coalesce(pl.league_level, 0.0)::float8,
                  coalesce(pl.eligible, false), coalesce(pl.linked, false)
           FROM agg.player_level pl
           LEFT JOIN core.players p ON p.id = pl.player_id
           WHERE pl.season_id = %s::smallint
           ORDER BY pl.minutes DESC NULLS LAST, pl.player_id""",
        (sid,),
    ).fetchall():
        pid = int(cpid)
        if pid in records_by_pid:
            continue
        records_by_pid[pid] = {
            "player_id": pid,
            "team_id": int(team_id) if team_id is not None else None,
            "role": str(pos),
            "universe": str(univ or "men"),
            "minutes": float(mins or 0.0),
            "live_own_v11": float(own) if own is not None else None,
            "league_level_z": float(league_lvl or 0.0),
            "eligible": bool(elig),
            "linked": bool(lnkd),
        }

    for (
        cpid, p_pos_id, n_spadl, vaep_eb, arr_eb, ns_arr_eb, def_eb, tot_eb,
        se_arr, gk_sh, gk_th,
    ) in conn.execute(
        """SELECT coalesce(p.merged_into, ls.player_id) AS canon_pid,
                  coalesce(pc.position_id, p.position_id) AS pos_id,
                  ls.n_spadl_actions,
                  ls.lem_vaep_eb_per_100::float8,
                  ls.arrival_eb_per_100::float8,
                  ls.epv_non_shot_arrival_eb_per_100::float8,
                  ls.epv_def_eb_per_100::float8,
                  ls.total_epv_eb_per_100::float8,
                  ls.se_arrival::float8,
                  ls.gk_shots_faced,
                  ls.gk_theta_eb::float8
           FROM agg.player_lem_season ls
           LEFT JOIN core.players p ON p.id = ls.player_id
           LEFT JOIN core.players pc ON pc.id = p.merged_into
           WHERE ls.season_id = %s::smallint AND ls.source = %s
           ORDER BY ls.n_spadl_actions DESC, ls.n_actions DESC, ls.gk_shots_faced DESC""",
        (sid, lem_sync.SOURCE_LABEL),
    ).fetchall():
        pid = int(cpid)
        if pid not in records_by_pid:
            inferred_role = level.GOALKEEPER if (gk_th is not None and int(gk_sh or 0) > 0) else _coarse_role_from_position_id(p_pos_id)
            records_by_pid[pid] = {
                "player_id": pid,
                "team_id": None,
                "role": inferred_role,
                "universe": "men",
                "minutes": 0.0,
                "live_own_v11": None,
                "league_level_z": 0.0,
                "eligible": False,
                "linked": False,
            }
        rec = records_by_pid[pid]
        if "n_spadl_actions" not in rec:
            rec["n_spadl_actions"] = int(n_spadl or 0)
            rec["lem_vaep_eb"] = vaep_eb
            rec["arrival_eb"] = arr_eb
            rec["non_shot_arrival_eb"] = ns_arr_eb
            rec["def_epv_eb"] = def_eb
            rec["total_epv_eb"] = tot_eb
            rec["se_arrival"] = se_arr
            rec["gk_shots_faced"] = int(gk_sh or 0)
            rec["gk_theta_eb"] = gk_th

    season_floor = date(sid, 7, 1)
    for univ, u_ct_run_id in sorted(ct_runs_by_univ.items()):
        seen_ct_canon: set[int] = set()
        for cpid, p_pos_id, ltid, mu_o, mu_d, sd_o, sd_d, last_sq_d in conn.execute(
            """SELECT coalesce(p.merged_into, cs.player_id) AS canon_pid,
                      coalesce(pc.position_id, p.position_id) AS pos_id,
                      cs.last_team_id, cs.mu_off::float8, cs.mu_def::float8,
                      cs.sd_off::float8, cs.sd_def::float8, cs.last_squad_date
               FROM agg.ctthssm_player_states cs
               LEFT JOIN core.players p ON p.id = cs.player_id
               LEFT JOIN core.players pc ON pc.id = p.merged_into
               WHERE cs.run_id = %s
               ORDER BY cs.last_squad_date DESC NULLS LAST, cs.appearances DESC""",
            (u_ct_run_id,),
        ).fetchall():
            pid = int(cpid)
            if pid in seen_ct_canon:
                continue
            seen_ct_canon.add(pid)
            if pid not in records_by_pid:
                if last_sq_d is None or last_sq_d < season_floor or last_sq_d > as_of:
                    continue
                records_by_pid[pid] = {
                    "player_id": pid,
                    "team_id": int(ltid) if ltid is not None else None,
                    "role": _coarse_role_from_position_id(p_pos_id),
                    "universe": univ,
                    "minutes": 0.0,
                    "live_own_v11": None,
                    "league_level_z": 0.0,
                    "eligible": False,
                    "linked": False,
                }
            rec = records_by_pid[pid]
            if rec["universe"] != univ:
                continue
            if rec.get("team_id") is None and ltid is not None:
                rec["team_id"] = int(ltid)
            rec["ctthssm_mu_off"] = mu_o
            rec["ctthssm_mu_def"] = mu_d
            rec["ctthssm_impact"] = float(mu_o + mu_d)
            rec["ctthssm_sd"] = math.sqrt(max(1e-10, sd_o * sd_o + sd_d * sd_d))
            if last_sq_d is not None:
                rec["last_squad_date"] = last_sq_d

    pids = sorted(records_by_pid.keys())
    if not pids:
        return {"run_id": None, "players_scored": 0, "valuation_r2": None}

    # DOB lookup on canonical player IDs
    for pid, dob in conn.execute(
        "SELECT id, birth_date FROM core.players WHERE id = ANY(%s::integer[]) AND birth_date IS NOT NULL",
        (pids,),
    ).fetchall():
        age_y = (as_of - dob).days / 365.2425
        if 14.0 <= age_y <= 48.0:
            records_by_pid[int(pid)]["age_years"] = round(age_y, 2)

    # Filter out players whose Transfermarkt link is quarantined (139_transfermarkt_history.sql)
    quarantined_tm_pids: set[int] = set()
    for (cpid,) in conn.execute(
        """WITH target_players AS (
             SELECT id, coalesce(merged_into, id) AS canon_id
             FROM core.players
             WHERE id = ANY(%s::integer[]) OR merged_into = ANY(%s::integer[])
           )
           SELECT DISTINCT tp.canon_id
           FROM target_players tp
           JOIN ops.provider_links d
             ON d.entity_type = 'player' AND d.provider = 'transfermarkt'
            AND d.quarantined_at IS NOT NULL
            AND (d.entity_id = tp.id OR d.provider_key IN (
              SELECT i.provider_key FROM core.provider_ids i
              WHERE i.entity_type = 'player' AND i.provider = 'transfermarkt'
                AND i.entity_id = tp.id AND i.is_current
            ))""",
        (pids, pids),
    ).fetchall():
        quarantined_tm_pids.add(int(cpid))
    tm_pids = [p for p in pids if p not in quarantined_tm_pids]

    if tm_pids:
        # Latest strictly as-of active Transfermarkt valuation (`valued_at <= as_of`, `as_of <= as_of`, `absent_since IS NULL`)
        for pid, vdate, val_eur in conn.execute(
            """WITH target_players AS (
                 SELECT id, coalesce(merged_into, id) AS canon_id
                 FROM core.players
                 WHERE id = ANY(%s::integer[]) OR merged_into = ANY(%s::integer[])
               )
               SELECT DISTINCT ON (tp.canon_id)
                      tp.canon_id AS pid,
                      v.valued_at,
                      v.value_eur
               FROM target_players tp
               JOIN core.player_market_values v ON v.player_id = tp.id
               WHERE v.source = 'transfermarkt'
                 AND v.absent_since IS NULL
                 AND v.valued_at <= %s
                 AND v.as_of <= %s
                 AND v.value_eur > 0
               ORDER BY tp.canon_id, v.valued_at DESC, v.as_of DESC""",
            (tm_pids, tm_pids, as_of, as_of),
        ).fetchall():
            rec = records_by_pid.get(int(pid))
            if rec is None:
                continue
            stale_d = max(0, (as_of - vdate).days)
            rec["market_value_eur"] = int(val_eur)
            rec["mv_staleness_days"] = stale_d
            rec["mv_is_stale"] = bool(stale_d > MV_STALE_WARN_DAYS)

        # Latest active non-superseded Transfermarkt contract FIRST (do NOT filter end_date IS NOT NULL in WHERE
        # so an active open-ended contract never falls back to an older expired contract — A-32!).
        for pid, end_d in conn.execute(
            """WITH target_players AS (
                 SELECT id, coalesce(merged_into, id) AS canon_id
                 FROM core.players
                 WHERE id = ANY(%s::integer[]) OR merged_into = ANY(%s::integer[])
               )
               SELECT DISTINCT ON (tp.canon_id)
                      tp.canon_id AS pid,
                      c.end_date
               FROM target_players tp
               JOIN core.player_contracts c ON c.player_id = tp.id
               WHERE c.source = 'transfermarkt'
                 AND c.as_of <= %s
                 AND (c.start_date IS NULL OR c.start_date <= %s)
                 AND (c.superseded_on IS NULL OR c.superseded_on > %s)
               ORDER BY tp.canon_id, c.as_of DESC, c.start_date DESC NULLS LAST""",
            (tm_pids, tm_pids, as_of, as_of, as_of),
        ).fetchall():
            rec = records_by_pid.get(int(pid))
            if rec is None or end_d is None:
                continue
            months_left = (end_d - as_of).days / 30.4375
            rec["contract_expires_on"] = end_d
            rec["contract_months_left"] = round(months_left, 2)
            rec["is_expiring_bosman"] = bool(0.0 <= months_left <= BOSMAN_MONTHS_THRESHOLD)

        # Trailing 24-month union-merged active Transfermarkt injuries (severity-capped for open end_date IS NULL)
        inj_by_pid: dict[int, list[tuple[date, date | None, str]]] = defaultdict(list)
        for pid, sd, ed, label in conn.execute(
            """WITH target_players AS (
                 SELECT id, coalesce(merged_into, id) AS canon_id
                 FROM core.players
                 WHERE id = ANY(%s::integer[]) OR merged_into = ANY(%s::integer[])
               )
               SELECT tp.canon_id AS pid, i.start_date, i.end_date, coalesce(i.label, i.kind::text, '')
               FROM target_players tp
               JOIN core.player_injuries i ON i.player_id = tp.id
               WHERE i.source = 'transfermarkt'
                 AND i.absent_since IS NULL
                 AND i.start_date IS NOT NULL
                 AND i.start_date < %s
                 AND i.as_of <= %s
                 AND (i.kind IS NULL OR i.kind <> 'suspension')""",
            (tm_pids, tm_pids, as_of, as_of),
        ).fetchall():
            inj_by_pid[int(pid)].append((sd, ed, str(label)))
        for pid, rec in records_by_pid.items():
            rec["injury_days_24m"] = union_injury_days_24m(
                inj_by_pid.get(pid, []),
                as_of,
                last_squad_date=rec.get("last_squad_date"),
            )
    else:
        for rec in records_by_pid.values():
            rec["injury_days_24m"] = 0

    records = [records_by_pid[p] for p in pids]
    # Fit skill z-scores and exact Ridge LOO log-MV models strictly within each universe (men vs women)
    by_universe: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for rec in records:
        by_universe[str(rec.get("universe") or "men")].append(rec)
    skill_map: dict[int, float] = {}
    pred_mv_map: dict[int, int] = {}
    pred_log_map: dict[int, float] = {}
    r2_by_universe: dict[str, float | None] = {}
    for univ, u_recs in sorted(by_universe.items()):
        u_skill = compute_composite_scouting_skill(u_recs)
        u_pred, u_plog, u_r2 = fit_fair_value_loo(u_recs, u_skill)
        skill_map.update(u_skill)
        pred_mv_map.update(u_pred)
        pred_log_map.update(u_plog)
        r2_by_universe[univ] = u_r2
    val_r2 = r2_by_universe.get("men")
    if val_r2 is None:
        val_r2 = next((v for v in r2_by_universe.values() if v is not None), None)

    # Compute per-(universe, role) 80th percentile thresholds & SDs for breakout-v4 strictly over regulars
    own_by_grp: dict[tuple[str, str], list[float]] = defaultdict(list)
    vaep_by_grp: dict[tuple[str, str], list[float]] = defaultdict(list)
    arr_by_grp: dict[tuple[str, str], list[float]] = defaultdict(list)
    gk_by_grp: dict[tuple[str, str], list[float]] = defaultdict(list)
    has_regulars = any(r.get("eligible") and r.get("linked") for r in records)
    for rec in records:
        if has_regulars and not (rec.get("eligible") and rec.get("linked")):
            continue
        if not has_regulars and any(_has_exposure(r) for r in records) and not _has_exposure(rec):
            continue
        grp = (rec["universe"], rec["role"])
        if rec.get("live_own_v11") is not None:
            own_by_grp[grp].append(float(rec["live_own_v11"]))
        if rec["role"] == level.GOALKEEPER:
            if rec.get("gk_theta_eb") is not None:
                gk_by_grp[grp].append(float(rec["gk_theta_eb"]))
        else:
            if rec.get("lem_vaep_eb") is not None:
                vaep_by_grp[grp].append(float(rec["lem_vaep_eb"]))
            if rec.get("arrival_eb") is not None:
                arr_by_grp[grp].append(float(rec["arrival_eb"]))

    own_thr = {g: float(np.percentile(vs, 80)) for g, vs in own_by_grp.items() if len(vs) >= 3}
    own_sd = {g: max(0.5, float(np.std(vs))) for g, vs in own_by_grp.items() if len(vs) >= 3}
    vaep_thr = {g: float(np.percentile(vs, 80)) for g, vs in vaep_by_grp.items() if len(vs) >= 3}
    vaep_sd = {g: max(0.05, float(np.std(vs))) for g, vs in vaep_by_grp.items() if len(vs) >= 3}
    arr_thr = {g: float(np.percentile(vs, 80)) for g, vs in arr_by_grp.items() if len(vs) >= 3}
    gk_thr = {g: float(np.percentile(vs, 80)) for g, vs in gk_by_grp.items() if len(vs) >= 3}
    gk_sd = {g: max(0.05, float(np.std(vs))) for g, vs in gk_by_grp.items() if len(vs) >= 3}

    rows_to_write = []
    for rec in records:
        pid = int(rec["player_id"])
        mv = rec.get("market_value_eur")
        pred_mv = pred_mv_map.get(pid)
        pred_log = pred_log_map.get(pid)
        if mv and pred_log is not None and mv > 0:
            obs_log = math.log1p(float(mv) / 1e6)
            v_gap_log = round(pred_log - obs_log, 5)
            v_gap_pct = round((pred_mv - mv) / float(mv), 5) if pred_mv is not None else None
        else:
            v_gap_log = None
            v_gap_pct = None
        grp = (rec["universe"], rec["role"])
        b_prob = None
        age_y = rec.get("age_years")
        if age_y is not None and age_y <= 23.5:
            is_gk = rec["role"] == level.GOALKEEPER
            b_prob = breakout_v4_probability(
                observed_own=rec.get("live_own_v11"),
                own_threshold=own_thr.get(grp),
                minutes=float(rec.get("minutes") or 0.0),
                own_prior_sd=own_sd.get(grp, breakout.POSTERIOR_PRIOR_SD),
                lem_vaep_eb=None if is_gk else rec.get("lem_vaep_eb"),
                lem_vaep_threshold=vaep_thr.get(grp),
                lem_vaep_sd=vaep_sd.get(grp),
                n_spadl_actions=int(rec.get("n_spadl_actions") or 0),
                gk_theta_eb=rec.get("gk_theta_eb") if is_gk else None,
                gk_theta_threshold=gk_thr.get(grp),
                gk_theta_sd=gk_sd.get(grp),
                arrival_eb=None if (is_gk or rec.get("lem_vaep_eb") is not None) else rec.get("arrival_eb"),
                arrival_threshold=arr_thr.get(grp),
                arrival_se=rec.get("se_arrival"),
                is_gk=is_gk,
            )
        # Composite scouting_score (0..100 scale centered at 50) using bounded LOO log-value gap
        sc_z = skill_map[pid] + (0.25 * max(-1.0, min(1.5, v_gap_log)) if v_gap_log is not None else 0.0)
        sc_score = round(100.0 / (1.0 + math.exp(-0.9 * sc_z)), 3)
        rows_to_write.append((
            sid, pid, rec.get("team_id"), rec["role"], rec["universe"],
            age_y, float(rec.get("minutes") or 0.0),
            int(rec.get("n_spadl_actions") or 0), rec.get("lem_vaep_eb"),
            rec.get("arrival_eb"), rec.get("non_shot_arrival_eb"), rec.get("def_epv_eb"),
            rec.get("total_epv_eb"), rec.get("gk_theta_eb"),
            rec.get("ctthssm_mu_off"), rec.get("ctthssm_mu_def"), rec.get("ctthssm_impact"), rec.get("ctthssm_sd"),
            rec.get("live_own_v11"), mv, rec.get("mv_staleness_days"), bool(rec.get("mv_is_stale", False)),
            pred_mv, v_gap_log, v_gap_pct,
            rec.get("contract_expires_on"), rec.get("contract_months_left"),
            bool(rec.get("is_expiring_bosman", False)),
            int(rec.get("injury_days_24m", 0)),
            b_prob, sc_score,
        ))

    fp_hasher = hashlib.sha256()
    fp_hasher.update(
        json.dumps(
            {
                "as_of": str(as_of),
                "ct_runs_by_univ": ct_runs_by_univ,
                "lem_run_id": lem_run_id,
                "r2_by_universe": r2_by_universe,
            },
            sort_keys=True,
        ).encode("utf-8")
    )
    for row in sorted(rows_to_write, key=lambda r: (r[0], r[1])):
        fp_hasher.update((repr(row) + "\n").encode("utf-8"))
    content_fingerprint = fp_hasher.hexdigest()
    meta_cfg = {
        "content_fingerprint": content_fingerprint,
        "ct_arm_name": ctthssm.A0_ARM_NAME,
        "ct_runs_by_univ": ct_runs_by_univ,
        "r2_by_universe": r2_by_universe,
    }

    with conn.transaction():
        existing = conn.execute(
            """SELECT id, as_of_date, ctthssm_run_id, lem_run_id, players_scored,
                      config_json ->> 'content_fingerprint'
               FROM agg.scouting_radar_runs
               WHERE season_id = %s::smallint AND version = %s AND status = 'published'
               ORDER BY id DESC LIMIT 1""",
            (sid, MODEL_VERSION),
        ).fetchone()
        same_run = (
            existing is not None
            and existing[1] == as_of
            and existing[2] == ct_run_id
            and existing[3] == lem_run_id
            and existing[4] == len(rows_to_write)
            and existing[5] == content_fingerprint
        )
        if same_run:
            run_id = int(existing[0])
        else:
            conn.execute(
                "UPDATE agg.scouting_radar_runs SET status = 'superseded' WHERE season_id = %s::smallint AND version = %s AND status = 'published'",
                (sid, MODEL_VERSION),
            )
            run_id = int(
                conn.execute(
                    """INSERT INTO agg.scouting_radar_runs
                         (season_id, version, status, as_of_date, ctthssm_run_id, lem_run_id,
                          config_json, players_scored, valuation_r2, started_at, finished_at)
                       VALUES (%s, %s, 'published', %s, %s, %s, %s, %s, %s, %s, clock_timestamp())
                       RETURNING id""",
                    (sid, MODEL_VERSION, as_of, ct_run_id, lem_run_id, Jsonb(meta_cfg), len(rows_to_write), val_r2, now_utc),
                ).fetchone()[0]
            )

        with conn.cursor() as cur:
            cur.executemany(
                """INSERT INTO agg.scouting_value_radar AS s
                     (season_id, player_id, team_id, role, universe, age_years, minutes,
                      n_spadl_actions, lem_vaep_eb,
                      arrival_eb, non_shot_arrival_eb, def_epv_eb, total_epv_eb, gk_theta_eb,
                      ctthssm_mu_off, ctthssm_mu_def, ctthssm_impact, ctthssm_sd, live_own_v11,
                      market_value_eur, mv_staleness_days, mv_is_stale,
                      predicted_value_eur, value_gap_log, value_gap_pct,
                      contract_expires_on, contract_months_left, is_expiring_bosman,
                      injury_days_24m, breakout_v4_prob, scouting_score, run_id)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                   ON CONFLICT (season_id, player_id) DO UPDATE SET
                     team_id = EXCLUDED.team_id, role = EXCLUDED.role, universe = EXCLUDED.universe,
                     age_years = EXCLUDED.age_years, minutes = EXCLUDED.minutes,
                     n_spadl_actions = EXCLUDED.n_spadl_actions, lem_vaep_eb = EXCLUDED.lem_vaep_eb,
                     arrival_eb = EXCLUDED.arrival_eb, non_shot_arrival_eb = EXCLUDED.non_shot_arrival_eb,
                     def_epv_eb = EXCLUDED.def_epv_eb, total_epv_eb = EXCLUDED.total_epv_eb,
                     gk_theta_eb = EXCLUDED.gk_theta_eb,
                     ctthssm_mu_off = EXCLUDED.ctthssm_mu_off, ctthssm_mu_def = EXCLUDED.ctthssm_mu_def,
                     ctthssm_impact = EXCLUDED.ctthssm_impact, ctthssm_sd = EXCLUDED.ctthssm_sd,
                     live_own_v11 = EXCLUDED.live_own_v11,
                     market_value_eur = EXCLUDED.market_value_eur,
                     mv_staleness_days = EXCLUDED.mv_staleness_days,
                     mv_is_stale = EXCLUDED.mv_is_stale,
                     predicted_value_eur = EXCLUDED.predicted_value_eur,
                     value_gap_log = EXCLUDED.value_gap_log,
                     value_gap_pct = EXCLUDED.value_gap_pct,
                     contract_expires_on = EXCLUDED.contract_expires_on,
                     contract_months_left = EXCLUDED.contract_months_left,
                     is_expiring_bosman = EXCLUDED.is_expiring_bosman,
                     injury_days_24m = EXCLUDED.injury_days_24m,
                     breakout_v4_prob = EXCLUDED.breakout_v4_prob,
                     scouting_score = EXCLUDED.scouting_score,
                     run_id = EXCLUDED.run_id, updated_at = now()
                   WHERE (s.team_id, s.role, s.universe, s.age_years, s.minutes,
                          s.n_spadl_actions, s.lem_vaep_eb,
                          s.arrival_eb, s.non_shot_arrival_eb, s.def_epv_eb, s.total_epv_eb, s.gk_theta_eb,
                          s.ctthssm_mu_off, s.ctthssm_mu_def, s.ctthssm_impact, s.ctthssm_sd, s.live_own_v11,
                          s.market_value_eur, s.mv_staleness_days, s.mv_is_stale,
                          s.predicted_value_eur, s.value_gap_log, s.value_gap_pct,
                          s.contract_expires_on, s.contract_months_left, s.is_expiring_bosman,
                          s.injury_days_24m, s.breakout_v4_prob, s.scouting_score)
                      IS DISTINCT FROM
                         (EXCLUDED.team_id, EXCLUDED.role, EXCLUDED.universe, EXCLUDED.age_years, EXCLUDED.minutes,
                          EXCLUDED.n_spadl_actions, EXCLUDED.lem_vaep_eb,
                          EXCLUDED.arrival_eb, EXCLUDED.non_shot_arrival_eb, EXCLUDED.def_epv_eb, EXCLUDED.total_epv_eb, EXCLUDED.gk_theta_eb,
                          EXCLUDED.ctthssm_mu_off, EXCLUDED.ctthssm_mu_def, EXCLUDED.ctthssm_impact, EXCLUDED.ctthssm_sd, EXCLUDED.live_own_v11,
                          EXCLUDED.market_value_eur, EXCLUDED.mv_staleness_days, EXCLUDED.mv_is_stale,
                          EXCLUDED.predicted_value_eur, EXCLUDED.value_gap_log, EXCLUDED.value_gap_pct,
                          EXCLUDED.contract_expires_on, EXCLUDED.contract_months_left, EXCLUDED.is_expiring_bosman,
                          EXCLUDED.injury_days_24m, EXCLUDED.breakout_v4_prob, EXCLUDED.scouting_score)""",
                [(*row, run_id) for row in rows_to_write],
            )
            # Prune stale/merged-away player rows for this season so obsolete IDs never linger (M-12)
            cur.execute(
                "DELETE FROM agg.scouting_value_radar WHERE season_id = %s::smallint AND player_id <> ALL(%s::integer[])",
                (sid, pids),
            )

    return {
        "run_id": run_id,
        "reused_run": same_run,
        "content_fingerprint": content_fingerprint,
        "players_scored": len(rows_to_write),
        "valuation_r2": val_r2,
        "ctthssm_run_id": ct_run_id,
        "lem_run_id": lem_run_id,
    }


def top_scouting_targets(conn, season_id: int, *, universe: str = "men", limit: int = 25) -> dict[str, Any]:
    """Produce Hugo's B2B scouting inspection report (undervalued LOO log-gap, Bosman/expiring, U23 breakouts)."""
    sid = int(season_id)
    undervalued = [
        {
            "player_id": r[0], "name": r[1], "role": r[2], "age": r[3],
            "market_value_eur": r[4], "predicted_value_eur": r[5],
            "value_gap_log": r[6], "value_gap_pct": r[7],
            "lem_vaep_eb": r[8], "arrival_eb": r[9], "ctthssm_impact": r[10], "scouting_score": r[11],
        }
        for r in conn.execute(
            """SELECT s.player_id, p.name, s.role, s.age_years, s.market_value_eur,
                      s.predicted_value_eur, s.value_gap_log, s.value_gap_pct,
                      s.lem_vaep_eb, s.arrival_eb, s.ctthssm_impact, s.scouting_score
               FROM agg.scouting_value_radar s
               JOIN core.players p ON p.id = s.player_id
               WHERE s.season_id = %s::smallint AND s.universe = %s
                 AND s.value_gap_log IS NOT NULL
                 AND s.market_value_eur >= %s
                 AND s.mv_is_stale IS FALSE
                 AND (s.minutes >= %s OR s.n_spadl_actions >= %s)
               ORDER BY s.value_gap_log DESC LIMIT %s""",
            (sid, universe, MIN_FAIR_VALUE_MV_EUR, MIN_EXPOSURE_MINUTES, MIN_EXPOSURE_SPADL_ACTIONS, int(limit)),
        ).fetchall()
    ]
    bosman = [
        {
            "player_id": r[0], "name": r[1], "role": r[2], "age": r[3],
            "contract_expires_on": str(r[4]), "contract_months_left": r[5],
            "market_value_eur": r[6], "scouting_score": r[7],
        }
        for r in conn.execute(
            """SELECT s.player_id, p.name, s.role, s.age_years, s.contract_expires_on,
                      s.contract_months_left, s.market_value_eur, s.scouting_score
               FROM agg.scouting_value_radar s
               JOIN core.players p ON p.id = s.player_id
               WHERE s.season_id = %s::smallint AND s.universe = %s AND s.is_expiring_bosman IS TRUE
               ORDER BY s.scouting_score DESC LIMIT %s""",
            (sid, universe, int(limit)),
        ).fetchall()
    ]
    u23_breakouts = [
        {
            "player_id": r[0], "name": r[1], "role": r[2], "age": r[3],
            "breakout_v4_prob": r[4], "lem_vaep_eb": r[5], "arrival_eb": r[6],
            "market_value_eur": r[7], "scouting_score": r[8],
        }
        for r in conn.execute(
            """SELECT s.player_id, p.name, s.role, s.age_years, s.breakout_v4_prob,
                      s.lem_vaep_eb, s.arrival_eb, s.market_value_eur, s.scouting_score
               FROM agg.scouting_value_radar s
               JOIN core.players p ON p.id = s.player_id
               WHERE s.season_id = %s::smallint AND s.universe = %s
                 AND s.age_years <= 23.5 AND s.breakout_v4_prob IS NOT NULL
               ORDER BY s.breakout_v4_prob DESC, s.scouting_score DESC LIMIT %s""",
            (sid, universe, int(limit)),
        ).fetchall()
    ]
    return {
        "season_id": sid,
        "universe": universe,
        "undervalued_targets": undervalued,
        "expiring_bosman_targets": bosman,
        "u23_breakout_v4_targets": u23_breakouts,
    }


def _resolve_dsn(explicit_dsn: str | None) -> str:
    dsn = explicit_dsn or os.environ.get("V2_DATABASE_URL") or os.environ.get("DATABASE_URL")
    if not dsn:
        raise SystemExit("V2_DATABASE_URL (or --dsn) is required")
    return dsn


def _main(argv: list[str] | None = None) -> int:
    from .worker import connect

    parser = argparse.ArgumentParser(description="Lot C B2B Scouting Value Radar shadow CLI")
    parser.add_argument("--dsn", default=None, help="PostgreSQL DSN (defaults to V2_DATABASE_URL)")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_ref = sub.add_parser("refresh")
    p_ref.add_argument("--season", type=int, required=True)
    p_ref.add_argument("--as-of", default=None)
    p_rep = sub.add_parser("report")
    p_rep.add_argument("--season", type=int, required=True)
    p_rep.add_argument("--universe", choices=("men", "women"), default="men")
    p_rep.add_argument("--limit", type=int, default=25)
    args = parser.parse_args(argv)

    with connect(_resolve_dsn(args.dsn)) as conn:
        if args.cmd == "refresh":
            as_of = date.fromisoformat(args.as_of) if args.as_of else None
            out = refresh_shadow(conn, args.season, as_of_date=as_of)
        else:
            out = top_scouting_targets(conn, args.season, universe=args.universe, limit=args.limit)
    print(json.dumps(out, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
