"""Lot C (Commercial B2B Scouting & Transfer Radar): shadow scouting, breakout-v4 & team-fit-v3.

Combines three orthogonal, externally validated signals strictly in SHADOW mode:
  1. Model 1 (`agg.player_lem_season`): `arrival_eb_per_100`, `epv_non_shot_arrival_eb_per_100`,
     `epv_def_eb_per_100`, `gk_theta_eb` — EXPLICITLY EXCLUDING `choice_eb_per_100`
     (empirically null on transfers, p = 0.559).
  2. Model 2 (`agg.ctthssm_player_states`): `mu_off + mu_def` impact and epistemic uncertainty
     `sqrt(sd_off^2 + sd_def^2)`, plus `<5 ms` counterfactual replacement `delta_xpts`.
  3. Transfermarkt (`core.player_market_values`, `core.player_contracts`, `core.player_injuries`):
     strictly dated as-of valuations, Bosman/expiring contract flags, and union-merged 24m injury load.

Never mutates `agg.player_breakouts`, `agg.player_team_fit`, or any `api.*` view.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import math
from typing import Any

import numpy as np

from . import breakout, ctthssm, lem_sync

MODEL_VERSION = "scouting-radar-v1"
BREAKOUT_SHADOW_VERSION = "breakout-v4-shadow"
TEAM_FIT_SHADOW_VERSION = "team-fit-v3-shadow"
BOSMAN_MONTHS_THRESHOLD = 9.0
ROLES = (
    "goalkeeper",
    "centre_back",
    "full_back",
    "defensive_midfielder",
    "central_midfielder",
    "winger",
    "centre_forward",
)


def _normal_cdf_upper(value: float, threshold: float, sd: float) -> float:
    """Posterior exceedance probability P(X >= threshold | X ~ N(value, sd^2))."""
    if sd <= 1e-9:
        return 1.0 if value >= threshold else 0.0
    z = (threshold - value) / (math.sqrt(2.0) * sd)
    return max(0.0, min(1.0, 0.5 * math.erfc(z)))


def union_injury_days_24m(
    intervals: list[tuple[date, date | None]],
    as_of_date: date,
) -> int:
    """Strictly causal union-merged injury days over `[as_of_date - 730d, as_of_date)`."""
    if not intervals:
        return 0
    win_start = as_of_date - timedelta(days=730)
    win_end = as_of_date - timedelta(days=1)
    clipped: list[tuple[date, date]] = []
    for s_d, e_d in intervals:
        if s_d is None or s_d > win_end:
            continue
        eff_e = win_end if (e_d is None or e_d > win_end) else e_d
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


def _zscore_map(values: dict[int, float]) -> dict[int, float]:
    if not values:
        return {}
    arr = np.asarray(list(values.values()), dtype=np.float64)
    mu = float(np.mean(arr))
    sd = float(np.std(arr))
    if sd < 1e-9:
        return {k: 0.0 for k in values}
    return {k: float((v - mu) / sd) for k, v in values.items()}


def compute_composite_scouting_skill(
    records: list[dict[str, Any]],
) -> dict[int, float]:
    """Compute orthogonal composite scouting skill z-score per player (STRICTLY excludes Choice EB).

    Weights:
      - Outfield: 0.45 * Arrival EB z + 0.30 * CT-THSSM impact z + 0.25 * Score Vega v11 own z
        (renormalized gracefully over whichever signals are present for the player).
      - GK:       0.50 * PSxG linear-Fisher theta EB z + 0.25 * CT-THSSM impact z + 0.25 * live own z.
    """
    arr_vals = {r["player_id"]: float(r["arrival_eb"]) for r in records if r.get("arrival_eb") is not None and r.get("role") != "goalkeeper"}
    gk_vals = {r["player_id"]: float(r["gk_theta_eb"]) for r in records if r.get("gk_theta_eb") is not None and r.get("role") == "goalkeeper"}
    ct_vals = {r["player_id"]: float(r["ctthssm_impact"]) for r in records if r.get("ctthssm_impact") is not None}
    own_vals = {r["player_id"]: float(r["live_own_v11"]) for r in records if r.get("live_own_v11") is not None}

    z_arr = _zscore_map(arr_vals)
    z_gk = _zscore_map(gk_vals)
    z_ct = _zscore_map(ct_vals)
    z_own = _zscore_map(own_vals)

    out: dict[int, float] = {}
    for r in records:
        pid = int(r["player_id"])
        is_gk = r.get("role") == "goalkeeper"
        parts: list[tuple[float, float]] = []
        if is_gk:
            if pid in z_gk:
                parts.append((0.50, z_gk[pid]))
            if pid in z_ct:
                parts.append((0.25, z_ct[pid]))
            if pid in z_own:
                parts.append((0.25, z_own[pid]))
        else:
            if pid in z_arr:
                parts.append((0.45, z_arr[pid]))
            if pid in z_ct:
                parts.append((0.30, z_ct[pid]))
            if pid in z_own:
                parts.append((0.25, z_own[pid]))
        if not parts:
            out[pid] = 0.0
        else:
            w_sum = sum(w for w, _ in parts)
            out[pid] = float(sum(w * v for w, v in parts) / w_sum)
    return out


def breakout_v4_probability(
    *,
    observed_own: float | None,
    own_threshold: float | None,
    minutes: float,
    arrival_eb: float | None = None,
    arrival_threshold: float | None = None,
    arrival_se: float | None = None,
) -> float | None:
    """Breakout-v4 posterior exceedance probability blending Score v11 own + Vega-LEM Arrival EB.

    Explicitly excludes Choice EB (`p = 0.559` null on transfers).
    """
    p_own = breakout.exceedance_probability(observed_own, minutes, own_threshold)
    p_arr: float | None = None
    if arrival_eb is not None and arrival_threshold is not None:
        sd = float(arrival_se) if (arrival_se is not None and arrival_se > 1e-6) else max(0.08, 0.25 * math.sqrt(450.0 / (max(0.0, float(minutes)) + 450.0)))
        p_arr = _normal_cdf_upper(float(arrival_eb), float(arrival_threshold), sd)

    if p_own is not None and p_arr is not None:
        return round(0.50 * p_own + 0.50 * p_arr, 6)
    if p_arr is not None:
        return round(p_arr, 6)
    if p_own is not None:
        return round(p_own, 6)
    return None


def fit_fair_value_model(
    records: list[dict[str, Any]],
    skill_map: dict[int, float],
    *,
    l2: float = 10.0,
) -> tuple[dict[int, int], float | None]:
    """Fit pure-NumPy L2-regularized cross-sectional log-market-value model.

    Target: `y = log(1 + MV_EUR / 1e6)`
    Features: `[1, skill_z, age_z, age_z^2, league_z, injury_24m_z, role_one_hot...]`
    Returns `(predicted_value_eur_by_pid, r2)`.
    """
    role_idx = {r: i for i, r in enumerate(ROLES)}
    n_feat = 6 + len(ROLES)

    def _row_vec(rec: dict[str, Any]) -> np.ndarray:
        x = np.zeros(n_feat, dtype=np.float64)
        age = float(rec["age_years"]) if rec.get("age_years") is not None else 25.0
        az = float(np.clip((age - 25.0) / 4.5, -2.5, 3.0))
        x[0] = 1.0
        x[1] = float(skill_map.get(int(rec["player_id"]), 0.0))
        x[2] = az
        x[3] = az * az
        x[4] = float(rec.get("league_level_z") or 0.0)
        x[5] = min(2.0, float(rec.get("injury_days_24m") or 0) / 180.0)
        r_i = role_idx.get(str(rec.get("role") or ""))
        if r_i is not None:
            x[6 + r_i] = 1.0
        return x

    train_X = []
    train_y = []
    for rec in records:
        mv = rec.get("market_value_eur")
        if mv is not None and float(mv) > 0:
            train_X.append(_row_vec(rec))
            train_y.append(math.log1p(float(mv) / 1e6))

    if len(train_X) < 6:
        return {}, None

    X = np.vstack(train_X)
    y = np.asarray(train_y, dtype=np.float64)
    reg = np.eye(n_feat, dtype=np.float64) * float(l2)
    reg[0, 0] = 1e-4
    w = np.linalg.solve(X.T @ X + reg, X.T @ y)

    y_hat_tr = X @ w
    ss_res = float(np.sum((y - y_hat_tr) ** 2))
    ss_tot = float(np.sum((y - float(np.mean(y))) ** 2))
    r2 = round(1.0 - ss_res / ss_tot, 5) if ss_tot > 1e-12 else 0.0

    preds: dict[int, int] = {}
    for rec in records:
        pid = int(rec["player_id"])
        pred_log = float(np.clip(_row_vec(rec) @ w, 0.0, 6.0))
        preds[pid] = int(round(max(0.0, math.expm1(pred_log) * 1e6)))
    return preds, r2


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
    """Rank transfer replacement targets by CT-THSSM counterfactual ΔxPts + Arrival EB + MV/Bosman."""
    ranked: list[dict[str, Any]] = []
    for cand in candidates:
        pid = cand["player_id"]
        if str(pid) == str(out_player_id):
            continue
        cf = engine.simulate_counterfactual_swap(
            home_team_id, away_team_id, competition_key, match_date,
            home_xi, away_xi, side=side, out_player_id=out_player_id, in_player_id=pid,
            is_neutral=is_neutral,
        )
        mv = cand.get("market_value_eur")
        mv_m = (float(mv) / 1e6) if (mv is not None and float(mv) > 0) else None
        dxpts = float(cf["delta_xpts"])
        eff_per_10m = (dxpts / max(0.5, mv_m / 10.0)) if mv_m is not None else None
        ranked.append({
            "player_id": pid,
            "name": cand.get("name"),
            "delta_xpts": round(dxpts, 5),
            "delta_win_prob": round(float(cf["delta_win_prob"]), 5),
            "delta_xg_for": round(float(cf["delta_xg_for"]), 5),
            "delta_xg_against": round(float(cf["delta_xg_against"]), 5),
            "arrival_eb": cand.get("arrival_eb"),
            "def_epv_eb": cand.get("def_epv_eb"),
            "market_value_eur": mv,
            "delta_xpts_per_10m_eur": round(eff_per_10m, 5) if eff_per_10m is not None else None,
            "is_expiring_bosman": bool(cand.get("is_expiring_bosman", False)),
        })
    ranked.sort(key=lambda r: (-r["delta_xpts"], -(r["arrival_eb"] or -1e9)))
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

    ct_row = conn.execute(
        "SELECT id FROM agg.ctthssm_runs WHERE version = %s AND status = 'published' ORDER BY id DESC LIMIT 1",
        (ctthssm.MODEL_VERSION,),
    ).fetchone()
    ct_run_id = int(ct_row[0]) if ct_row else None

    lem_row = conn.execute(
        "SELECT id FROM agg.lem_runs WHERE version = %s AND status = 'published' ORDER BY id DESC LIMIT 1",
        (lem_sync.MODEL_VERSION,),
    ).fetchone()
    lem_run_id = int(lem_row[0]) if lem_row else None

    # Gather unified player pool from live player_level, Lot B player_lem_season, and Lot A ctthssm_player_states
    records_by_pid: dict[int, dict[str, Any]] = {}
    for pid, team_id, pos, univ, mins, own, league_lvl in conn.execute(
        """SELECT pl.player_id, pl.team_id, pl.position, pl.universe, pl.minutes::float8,
                  pl.own::float8, coalesce(pl.league_level, 0.0)::float8
           FROM agg.player_level pl
           WHERE pl.season_id = %s::smallint""",
        (sid,),
    ).fetchall():
        records_by_pid[int(pid)] = {
            "player_id": int(pid),
            "team_id": int(team_id) if team_id is not None else None,
            "role": str(pos),
            "universe": str(univ or "men"),
            "minutes": float(mins or 0.0),
            "live_own_v11": float(own) if own is not None else None,
            "league_level_z": float(league_lvl or 0.0),
        }

    for pid, arr_eb, ns_arr_eb, def_eb, tot_eb, se_arr, gk_th in conn.execute(
        """SELECT ls.player_id, ls.arrival_eb_per_100::float8,
                  ls.epv_non_shot_arrival_eb_per_100::float8,
                  ls.epv_def_eb_per_100::float8,
                  ls.total_epv_eb_per_100::float8,
                  ls.se_arrival::float8,
                  ls.gk_theta_eb::float8
           FROM agg.player_lem_season ls
           WHERE ls.season_id = %s::smallint AND ls.source = %s""",
        (sid, lem_sync.SOURCE_LABEL),
    ).fetchall():
        rec = records_by_pid.setdefault(
            int(pid),
            {
                "player_id": int(pid),
                "team_id": None,
                "role": "goalkeeper" if gk_th is not None else "central_midfielder",
                "universe": "men",
                "minutes": 0.0,
                "live_own_v11": None,
                "league_level_z": 0.0,
            },
        )
        rec["arrival_eb"] = arr_eb
        rec["non_shot_arrival_eb"] = ns_arr_eb
        rec["def_epv_eb"] = def_eb
        rec["total_epv_eb"] = tot_eb
        rec["se_arrival"] = se_arr
        rec["gk_theta_eb"] = gk_th

    if ct_run_id is not None:
        season_floor = date(sid, 7, 1)
        seen_ct_canon: set[int] = set()
        for pid, ltid, mu_o, mu_d, sd_o, sd_d, last_sq_d in conn.execute(
            """SELECT coalesce(p.merged_into, cs.player_id) AS canon_pid,
                      cs.last_team_id, cs.mu_off::float8, cs.mu_def::float8,
                      cs.sd_off::float8, cs.sd_def::float8, cs.last_squad_date
               FROM agg.ctthssm_player_states cs
               LEFT JOIN core.players p ON p.id = cs.player_id
               WHERE cs.run_id = %s
               ORDER BY cs.last_squad_date DESC NULLS LAST, cs.appearances DESC""",
            (ct_run_id,),
        ).fetchall():
            cpid = int(pid)
            if cpid in seen_ct_canon:
                continue
            seen_ct_canon.add(cpid)
            if cpid not in records_by_pid:
                if last_sq_d is None or last_sq_d < season_floor or last_sq_d > as_of:
                    continue
                records_by_pid[cpid] = {
                    "player_id": cpid,
                    "team_id": int(ltid) if ltid is not None else None,
                    "role": "central_midfielder",
                    "universe": "men",
                    "minutes": 0.0,
                    "live_own_v11": None,
                    "league_level_z": 0.0,
                }
            rec = records_by_pid[cpid]
            if rec.get("team_id") is None and ltid is not None:
                rec["team_id"] = int(ltid)
            rec["ctthssm_mu_off"] = mu_o
            rec["ctthssm_mu_def"] = mu_d
            rec["ctthssm_impact"] = float(mu_o + mu_d)
            rec["ctthssm_sd"] = math.sqrt(max(1e-10, sd_o * sd_o + sd_d * sd_d))

    pids = sorted(records_by_pid.keys())
    if not pids:
        return {"run_id": None, "players_scored": 0, "valuation_r2": None}

    # DOB & canonical team fallback
    for pid, dob in conn.execute(
        "SELECT id, birth_date FROM core.players WHERE id = ANY(%s::integer[]) AND birth_date IS NOT NULL",
        (pids,),
    ).fetchall():
        age_y = (as_of - dob).days / 365.2425
        if 14.0 <= age_y <= 48.0:
            records_by_pid[int(pid)]["age_years"] = round(age_y, 2)

    # Latest strictly as-of market valuation (`valued_at <= as_of`), index-friendly via target_players
    for pid, val_eur in conn.execute(
        """WITH target_players AS (
             SELECT id, coalesce(merged_into, id) AS canon_id
             FROM core.players
             WHERE id = ANY(%s::integer[]) OR merged_into = ANY(%s::integer[])
           )
           SELECT DISTINCT ON (tp.canon_id)
                  tp.canon_id AS pid,
                  v.value_eur
           FROM target_players tp
           JOIN core.player_market_values v ON v.player_id = tp.id
           WHERE v.valued_at <= %s
             AND v.value_eur > 0
           ORDER BY tp.canon_id, v.valued_at DESC, v.as_of DESC""",
        (pids, pids, as_of),
    ).fetchall():
        records_by_pid[int(pid)]["market_value_eur"] = int(val_eur)

    # Latest contract end_date (`as_of <= as_of_date`), index-friendly via target_players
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
           WHERE c.end_date IS NOT NULL
             AND c.as_of <= %s
           ORDER BY tp.canon_id, c.as_of DESC, c.start_date DESC NULLS LAST""",
        (pids, pids, as_of),
    ).fetchall():
        months_left = (end_d - as_of).days / 30.4375
        records_by_pid[int(pid)]["contract_expires_on"] = end_d
        records_by_pid[int(pid)]["contract_months_left"] = round(months_left, 2)
        records_by_pid[int(pid)]["is_expiring_bosman"] = bool(0.0 <= months_left <= BOSMAN_MONTHS_THRESHOLD)

    # Trailing 24-month union-merged injury/illness days (strictly excluding suspensions)
    inj_by_pid: dict[int, list[tuple[date, date | None]]] = defaultdict(list)
    for pid, sd, ed in conn.execute(
        """WITH target_players AS (
             SELECT id, coalesce(merged_into, id) AS canon_id
             FROM core.players
             WHERE id = ANY(%s::integer[]) OR merged_into = ANY(%s::integer[])
           )
           SELECT tp.canon_id AS pid, i.start_date, i.end_date
           FROM target_players tp
           JOIN core.player_injuries i ON i.player_id = tp.id
           WHERE i.start_date IS NOT NULL
             AND i.start_date < %s
             AND (i.kind IS NULL OR i.kind <> 'suspension')""",
        (pids, pids, as_of),
    ).fetchall():
        inj_by_pid[int(pid)].append((sd, ed))
    for pid, rec in records_by_pid.items():
        rec["injury_days_24m"] = union_injury_days_24m(inj_by_pid.get(pid, []), as_of)

    records = [records_by_pid[p] for p in pids]
    # Fit skill z-scores and log-MV fair-value models strictly within each universe (men vs women)
    by_universe: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for rec in records:
        by_universe[str(rec.get("universe") or "men")].append(rec)
    skill_map: dict[int, float] = {}
    pred_mv_map: dict[int, int] = {}
    r2_by_universe: dict[str, float | None] = {}
    for univ, u_recs in sorted(by_universe.items()):
        u_skill = compute_composite_scouting_skill(u_recs)
        u_pred, u_r2 = fit_fair_value_model(u_recs, u_skill)
        skill_map.update(u_skill)
        pred_mv_map.update(u_pred)
        r2_by_universe[univ] = u_r2
    val_r2 = r2_by_universe.get("men")
    if val_r2 is None:
        val_r2 = next((v for v in r2_by_universe.values() if v is not None), None)

    # Compute per-(universe, role) 80th percentile thresholds for breakout-v4
    own_by_grp: dict[tuple[str, str], list[float]] = defaultdict(list)
    arr_by_grp: dict[tuple[str, str], list[float]] = defaultdict(list)
    for rec in records:
        grp = (rec["universe"], rec["role"])
        if rec.get("live_own_v11") is not None:
            own_by_grp[grp].append(float(rec["live_own_v11"]))
        if rec.get("arrival_eb") is not None:
            arr_by_grp[grp].append(float(rec["arrival_eb"]))
    own_thr = {g: float(np.percentile(vs, 80)) for g, vs in own_by_grp.items() if len(vs) >= 3}
    arr_thr = {g: float(np.percentile(vs, 80)) for g, vs in arr_by_grp.items() if len(vs) >= 3}

    rows_to_write = []
    for rec in records:
        pid = int(rec["player_id"])
        mv = rec.get("market_value_eur")
        pred_mv = pred_mv_map.get(pid)
        v_gap = round((pred_mv - mv) / float(mv), 5) if (mv and pred_mv is not None and mv > 0) else None
        grp = (rec["universe"], rec["role"])
        b_prob = None
        age_y = rec.get("age_years")
        if age_y is not None and age_y <= 23.5:
            b_prob = breakout_v4_probability(
                observed_own=rec.get("live_own_v11"),
                own_threshold=own_thr.get(grp),
                minutes=float(rec.get("minutes") or 0.0),
                arrival_eb=rec.get("arrival_eb"),
                arrival_threshold=arr_thr.get(grp),
                arrival_se=rec.get("se_arrival"),
            )
        # Composite scouting_score (0..100 scale centered at 50)
        sc_z = skill_map[pid] + (0.25 * max(-1.5, min(2.0, v_gap)) if v_gap is not None else 0.0)
        sc_score = round(100.0 / (1.0 + math.exp(-0.9 * sc_z)), 3)
        rows_to_write.append((
            sid, pid, rec.get("team_id"), rec["role"], rec["universe"],
            age_y, float(rec.get("minutes") or 0.0),
            rec.get("arrival_eb"), rec.get("non_shot_arrival_eb"), rec.get("def_epv_eb"),
            rec.get("total_epv_eb"), rec.get("gk_theta_eb"),
            rec.get("ctthssm_mu_off"), rec.get("ctthssm_mu_def"), rec.get("ctthssm_impact"), rec.get("ctthssm_sd"),
            rec.get("live_own_v11"), mv, pred_mv, v_gap,
            rec.get("contract_expires_on"), rec.get("contract_months_left"),
            bool(rec.get("is_expiring_bosman", False)),
            int(rec.get("injury_days_24m", 0)),
            b_prob, sc_score,
        ))

    fp_hasher = hashlib.sha256()
    fp_hasher.update(
        json.dumps(
            {"as_of": str(as_of), "ct_run_id": ct_run_id, "lem_run_id": lem_run_id, "r2_by_universe": r2_by_universe},
            sort_keys=True,
        ).encode("utf-8")
    )
    for row in sorted(rows_to_write, key=lambda r: (r[0], r[1])):
        fp_hasher.update((repr(row) + "\n").encode("utf-8"))
    content_fingerprint = fp_hasher.hexdigest()
    meta_cfg = {"content_fingerprint": content_fingerprint, "r2_by_universe": r2_by_universe}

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
                      arrival_eb, non_shot_arrival_eb, def_epv_eb, total_epv_eb, gk_theta_eb,
                      ctthssm_mu_off, ctthssm_mu_def, ctthssm_impact, ctthssm_sd, live_own_v11,
                      market_value_eur, predicted_value_eur, value_gap_pct,
                      contract_expires_on, contract_months_left, is_expiring_bosman,
                      injury_days_24m, breakout_v4_prob, scouting_score, run_id)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                   ON CONFLICT (season_id, player_id) DO UPDATE SET
                     team_id = EXCLUDED.team_id, role = EXCLUDED.role, universe = EXCLUDED.universe,
                     age_years = EXCLUDED.age_years, minutes = EXCLUDED.minutes,
                     arrival_eb = EXCLUDED.arrival_eb, non_shot_arrival_eb = EXCLUDED.non_shot_arrival_eb,
                     def_epv_eb = EXCLUDED.def_epv_eb, total_epv_eb = EXCLUDED.total_epv_eb,
                     gk_theta_eb = EXCLUDED.gk_theta_eb,
                     ctthssm_mu_off = EXCLUDED.ctthssm_mu_off, ctthssm_mu_def = EXCLUDED.ctthssm_mu_def,
                     ctthssm_impact = EXCLUDED.ctthssm_impact, ctthssm_sd = EXCLUDED.ctthssm_sd,
                     live_own_v11 = EXCLUDED.live_own_v11,
                     market_value_eur = EXCLUDED.market_value_eur,
                     predicted_value_eur = EXCLUDED.predicted_value_eur,
                     value_gap_pct = EXCLUDED.value_gap_pct,
                     contract_expires_on = EXCLUDED.contract_expires_on,
                     contract_months_left = EXCLUDED.contract_months_left,
                     is_expiring_bosman = EXCLUDED.is_expiring_bosman,
                     injury_days_24m = EXCLUDED.injury_days_24m,
                     breakout_v4_prob = EXCLUDED.breakout_v4_prob,
                     scouting_score = EXCLUDED.scouting_score,
                     run_id = EXCLUDED.run_id, updated_at = now()
                   WHERE (s.team_id, s.role, s.universe, s.age_years, s.minutes,
                          s.arrival_eb, s.non_shot_arrival_eb, s.def_epv_eb, s.total_epv_eb, s.gk_theta_eb,
                          s.ctthssm_mu_off, s.ctthssm_mu_def, s.ctthssm_impact, s.ctthssm_sd, s.live_own_v11,
                          s.market_value_eur, s.predicted_value_eur, s.value_gap_pct,
                          s.contract_expires_on, s.contract_months_left, s.is_expiring_bosman,
                          s.injury_days_24m, s.breakout_v4_prob, s.scouting_score)
                      IS DISTINCT FROM
                         (EXCLUDED.team_id, EXCLUDED.role, EXCLUDED.universe, EXCLUDED.age_years, EXCLUDED.minutes,
                          EXCLUDED.arrival_eb, EXCLUDED.non_shot_arrival_eb, EXCLUDED.def_epv_eb, EXCLUDED.total_epv_eb, EXCLUDED.gk_theta_eb,
                          EXCLUDED.ctthssm_mu_off, EXCLUDED.ctthssm_mu_def, EXCLUDED.ctthssm_impact, EXCLUDED.ctthssm_sd, EXCLUDED.live_own_v11,
                          EXCLUDED.market_value_eur, EXCLUDED.predicted_value_eur, EXCLUDED.value_gap_pct,
                          EXCLUDED.contract_expires_on, EXCLUDED.contract_months_left, EXCLUDED.is_expiring_bosman,
                          EXCLUDED.injury_days_24m, EXCLUDED.breakout_v4_prob, EXCLUDED.scouting_score)""",
                [(*row, run_id) for row in rows_to_write],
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
    """Produce Hugo's B2B scouting inspection report (undervalued, Bosman/expiring, U23 breakouts)."""
    from psycopg.types.json import Jsonb

    sid = int(season_id)
    undervalued = [
        {
            "player_id": r[0], "name": r[1], "role": r[2], "age": r[3],
            "market_value_eur": r[4], "predicted_value_eur": r[5], "value_gap_pct": r[6],
            "arrival_eb": r[7], "ctthssm_impact": r[8], "scouting_score": r[9],
        }
        for r in conn.execute(
            """SELECT s.player_id, p.name, s.role, s.age_years, s.market_value_eur,
                      s.predicted_value_eur, s.value_gap_pct, s.arrival_eb, s.ctthssm_impact, s.scouting_score
               FROM agg.scouting_value_radar s
               JOIN core.players p ON p.id = s.player_id
               WHERE s.season_id = %s::smallint AND s.universe = %s AND s.value_gap_pct IS NOT NULL
               ORDER BY s.value_gap_pct DESC LIMIT %s""",
            (sid, universe, int(limit)),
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
            "breakout_v4_prob": r[4], "arrival_eb": r[5], "market_value_eur": r[6], "scouting_score": r[7],
        }
        for r in conn.execute(
            """SELECT s.player_id, p.name, s.role, s.age_years, s.breakout_v4_prob,
                      s.arrival_eb, s.market_value_eur, s.scouting_score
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


def _main(argv: list[str] | None = None) -> int:
    from .store import connect

    parser = argparse.ArgumentParser(description="Lot C B2B Scouting Value Radar shadow CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_ref = sub.add_parser("refresh")
    p_ref.add_argument("--season", type=int, required=True)
    p_ref.add_argument("--as-of", default=None)
    p_rep = sub.add_parser("report")
    p_rep.add_argument("--season", type=int, required=True)
    p_rep.add_argument("--limit", type=int, default=25)
    args = parser.parse_args(argv)

    with connect() as conn:
        if args.cmd == "refresh":
            as_of = date.fromisoformat(args.as_of) if args.as_of else None
            out = refresh_shadow(conn, args.season, as_of_date=as_of)
        else:
            out = top_scouting_targets(conn, args.season, limit=args.limit)
    print(json.dumps(out, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
