"""Lot A (Model 2): CT-THSSM v3.1 + NeighborProp shadow forecasting & counterfactual engine.

Pure NumPy + stdlib production port of Vega-MatchNet v3.1 (`CT-THSSM + NeighborProp`,
Proposition 4 local Schur covariance propagation, strictly causal Transfermarkt offsets,
J-2 K=16 Gumbel-top-k probable-XI scoreline mixture, T-60 confirmed-XI forecasts, and
<5 ms "Et si..." counterfactual player-swap simulation).

Runs strictly in SHADOW mode into `agg.ctthssm_*`, `agg.match_forecast_v5`, and
`agg.match_forecast_v5_log`. Never mutates `agg.match_forecasts`, `agg.match_forecast_log`,
or `api.match_forecasts`.
"""

from __future__ import annotations

import argparse
from bisect import bisect_right
from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path
from typing import Any

import numpy as np

MODEL_VERSION = "ctthssm-v3.1"
DEFAULT_ARM_NAME = "A0_v3_PureOpta_NP"
DEFAULT_EPOCH = date(2019, 1, 1)
MAX_GOALS = 10

_SEVERE_KEYWORDS: tuple[str, ...] = (
    "cruciate", "acl", "achilles", "fracture", "broken", "torn", "rupture", "surgery", "meniscus", "ligament",
)
_MUSCLE_JOINT_KEYWORDS: tuple[str, ...] = (
    "hamstring", "muscle", "muscular", "thigh", "calf", "groin", "adductor", "knee", "ankle", "back", "hip", "foot", "shoulder",
)
_ILLNESS_KNOCK_KEYWORDS: tuple[str, ...] = (
    "ill", "flu", "virus", "corona", "covid", "cold", "fever", "knock", "fitness", "rest", "fatigue", "bruise", "minor",
)


@dataclass(frozen=True)
class CTTHSSMConfig:
    """Frozen v3 NeighborProp hyperparameters (from Vega-Prediction `preregistration_v3.json`)."""

    mode: str = "neighbor_prop"
    q_inf_club: float = 0.022
    q_inf_player: float = 0.35
    disp_create: float = 0.32
    kappa_club: float = 0.0012
    kappa_player: float = 0.00085
    player_weight: float = 0.78
    q_inf_comp: float = 0.04
    kappa_comp: float = 0.00025
    init_mu: float = 0.20
    init_ha: float = 0.24
    use_conversion_channel: bool = True
    q_inf_conv_club: float = 0.04
    q_inf_conv_player: float = 0.08
    disp_conv: float = 1.35
    kappa_conv: float = 0.0008
    conv_player_weight: float = 0.70
    conv_rate_scale: float = 0.88
    beta_red_att: float = 0.34
    beta_red_def: float = 0.24
    normalize_stoppage_clock: bool = True
    max_cov_neighbors: int = 36
    max_prop_rest: int | None = 12
    use_stints: bool = True
    rho_dc: float = -0.055


@dataclass(frozen=True)
class TMOffsetConfig:
    """Strictly causal Transfermarkt cold-start / age / rust offset parameters."""

    arm_name: str = DEFAULT_ARM_NAME
    use_frozen_mv_offset: bool = False
    beta_mv_att: float = 0.0
    beta_mv_def: float = 0.0
    mv_lag_days: int = 7
    mv_within_squad: bool = True
    mv_high_cov_only: bool = True
    use_age_offset: bool = False
    beta_age1_att: float = 0.0
    beta_age2_att: float = 0.0
    beta_age1_def: float = 0.0
    beta_age2_def: float = 0.0
    use_squad_mv_offset: bool = False
    beta_squad_mv_att: float = 0.0
    beta_squad_mv_def: float = 0.0
    use_opta_gap_rust: bool = False
    beta_opta_rust_att: float = 0.0
    beta_opta_rust_def: float = 0.0
    use_tm_rust_offset: bool = False
    beta_tm_rust_att: float = 0.0
    beta_tm_rust_def: float = 0.0

    @property
    def any_active(self) -> bool:
        return (
            self.use_frozen_mv_offset
            or self.use_age_offset
            or self.use_squad_mv_offset
            or self.use_opta_gap_rust
            or self.use_tm_rust_offset
        )


def load_config_from_json(path: str | Path) -> tuple[CTTHSSMConfig, TMOffsetConfig]:
    """Load versioned CT-THSSM + calibrated TM offset config from a JSON artifact."""
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    core_raw = payload.get("core", payload.get("ctthssm", {}))
    tm_raw = payload.get("tm_offsets", payload.get("offsets", {}))
    core_fields = {f for f in CTTHSSMConfig.__dataclass_fields__}
    tm_fields = {f for f in TMOffsetConfig.__dataclass_fields__}
    core_cfg = CTTHSSMConfig(**{k: v for k, v in core_raw.items() if k in core_fields})
    tm_cfg = TMOffsetConfig(**{k: v for k, v in tm_raw.items() if k in tm_fields})
    return core_cfg, tm_cfg


# ---------------------------------------------------------------------------
# 1. Strictly Causal Transfermarkt Helpers (ZERO snapshot / ZERO J-2 end_date)
# ---------------------------------------------------------------------------


def _as_iso_date(val: date | datetime | str) -> str:
    if isinstance(val, datetime):
        return val.date().isoformat()
    if isinstance(val, date):
        return val.isoformat()
    return str(val)[:10]


def classify_injury_reason(reason: str | None) -> tuple[str, int]:
    """Map raw injury description to `(severity_group, max_open_cap_days)`."""
    s = str(reason or "").lower().strip()
    if any(kw in s for kw in _SEVERE_KEYWORDS):
        return "severe_ligament", 365
    if any(kw in s for kw in _MUSCLE_JOINT_KEYWORDS):
        return "muscle_joint", 120
    if any(kw in s for kw in _ILLNESS_KNOCK_KEYWORDS):
        return "illness_knock", 30
    return "other_unknown", 90


def get_causal_mv_asof(
    valuations: list[tuple[str, float]],
    match_date_iso: str,
    *,
    lag_days: int = 7,
) -> tuple[float | None, int | None]:
    """Return latest `(mv_eur, staleness_days)` strictly on or before `match_date - lag_days`."""
    if not valuations:
        return None, None
    md = date.fromisoformat(match_date_iso)
    cutoff = (md - timedelta(days=int(lag_days))).isoformat()
    lo, hi = 0, len(valuations)
    while lo < hi:
        mid = (lo + hi) // 2
        if valuations[mid][0] <= cutoff:
            lo = mid + 1
        else:
            hi = mid
    idx = lo - 1
    if idx < 0:
        return None, None
    vd, mv = valuations[idx]
    stale = max(0, (md - date.fromisoformat(vd)).days)
    return float(mv), stale


def get_causal_age(dob_iso: str | None, match_date_iso: str) -> float | None:
    if not dob_iso:
        return None
    try:
        age = (date.fromisoformat(match_date_iso) - date.fromisoformat(dob_iso)).days / 365.2425
    except ValueError:
        return None
    return float(age) if 14.0 <= age <= 48.0 else None


def get_causal_j2_open_injury(
    injuries: list[tuple[str, str | None, str]],
    match_date_iso: str,
    last_squad_iso: str | None,
    *,
    lag_days: int = 0,
    team_match_dates_upto_t3: list[str] | None = None,
) -> dict[str, Any]:
    """ZERO-`end_date` strictly causal J-2 open-injury detector (prefix-mutation-replay invariant).

    NEVER reads `end_date`! An episode with `start_date <= t - 2d - lag_days` is closed
    automatically as soon as the player appears in a matchday squad strictly after `start_date`
    (and `<= t - 3d`) or exceeds its conservative severity cap.
    """
    if not injuries:
        return {"is_open": False, "reason_group": "none", "elapsed_days": 0, "missed_matches": 0}
    md = date.fromisoformat(match_date_iso)
    s_date = md - timedelta(days=2)
    adm_iso = (s_date - timedelta(days=int(lag_days))).isoformat()

    latest_from: str | None = None
    latest_reason = ""
    for f_iso, _ignored_end, rsn in injuries:
        if f_iso <= adm_iso and (latest_from is None or f_iso > latest_from):
            latest_from = f_iso
            latest_reason = rsn

    if latest_from is None:
        return {"is_open": False, "reason_group": "none", "elapsed_days": 0, "missed_matches": 0}
    if last_squad_iso is not None and last_squad_iso > latest_from:
        return {"is_open": False, "reason_group": "closed_by_squad", "elapsed_days": 0, "missed_matches": 0}

    elapsed = (s_date - date.fromisoformat(latest_from)).days
    rgrp, cap_d = classify_injury_reason(latest_reason)
    if elapsed < 0 or elapsed > cap_d:
        return {"is_open": False, "reason_group": "expired_cap", "elapsed_days": max(0, elapsed), "missed_matches": 0}

    missed = 0
    if team_match_dates_upto_t3:
        missed = len(team_match_dates_upto_t3) - bisect_right(team_match_dates_upto_t3, latest_from)
    return {
        "is_open": True,
        "reason_group": rgrp,
        "elapsed_days": int(elapsed),
        "missed_matches": int(missed),
    }


def get_causal_t60_injury_history(
    injuries: list[tuple[str, str | None, str]],
    match_date_iso: str,
) -> dict[str, float]:
    """Strictly causal completed-episode past injury load (`end_date < t - 1d`, union-merged)."""
    if not injuries:
        return {"days_missed_365d": 0.0, "days_since_last_end": 999.0, "recent_return_rust": 0.0, "severe_365d": 0.0}
    md = date.fromisoformat(match_date_iso)
    end_cut_iso = (md - timedelta(days=1)).isoformat()
    win_start = md - timedelta(days=365)

    intervals: list[tuple[date, date]] = []
    last_end_d: date | None = None
    last_layoff_days = 0
    severe_flag = 0.0
    for f_iso, e_iso, rsn in injuries:
        if e_iso is None or e_iso >= end_cut_iso:
            continue
        fd = date.fromisoformat(f_iso)
        ed = date.fromisoformat(e_iso)
        if ed < fd:
            continue
        layoff = max(1, (ed - fd).days)
        if last_end_d is None or ed > last_end_d:
            last_end_d = ed
            last_layoff_days = layoff
        if ed >= win_start:
            intervals.append((max(fd, win_start), ed))
            rgrp, _ = classify_injury_reason(rsn)
            if rgrp == "severe_ligament" or layoff >= 45:
                severe_flag = 1.0

    days_365 = 0
    if intervals:
        intervals.sort()
        cur_s, cur_e = intervals[0]
        for s_i, e_i in intervals[1:]:
            if s_i <= cur_e:
                if e_i > cur_e:
                    cur_e = e_i
            else:
                days_365 += (cur_e - cur_s).days + 1
                cur_s, cur_e = s_i, e_i
        days_365 += (cur_e - cur_s).days + 1

    since_end = float((md - last_end_d).days) if last_end_d is not None else 999.0
    rust = 1.0 if (since_end <= 28.0 and last_layoff_days >= 14) else 0.0
    return {
        "days_missed_365d": float(min(365, days_365)),
        "days_since_last_end": since_end,
        "recent_return_rust": rust,
        "severe_365d": severe_flag,
    }


def _preindex_tm(tm_players: dict[Any, dict[str, Any]], epoch: date) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for raw_pid, rec in tm_players.items():
        pid = str(raw_pid)
        dob_s = rec.get("dob")
        dob_d: int | None = None
        if dob_s:
            try:
                dob_d = (date.fromisoformat(_as_iso_date(dob_s)) - epoch).days
            except ValueError:
                dob_d = None

        v_pairs = sorted(
            ((_as_iso_date(vd), float(mv)) for vd, mv in rec.get("valuations", []) if mv is not None and float(mv) > 0),
            key=lambda x: x[0],
        )
        v_days = [(date.fromisoformat(vd) - epoch).days for vd, _ in v_pairs]
        v_lmvs = [math.log1p(mv / 1e6) for _, mv in v_pairs]

        c_injs: list[tuple[int, int, int]] = []
        raw_injs: list[tuple[str, str | None, str]] = []
        for f_raw, e_raw, rsn in rec.get("injuries", []):
            if not f_raw:
                continue
            f_iso = _as_iso_date(f_raw)
            e_iso = _as_iso_date(e_raw) if e_raw else None
            raw_injs.append((f_iso, e_iso, str(rsn or "")))
            if e_iso is not None:
                fd = (date.fromisoformat(f_iso) - epoch).days
                ed = (date.fromisoformat(e_iso) - epoch).days
                if ed >= fd:
                    rgrp, _ = classify_injury_reason(rsn)
                    sev = 1 if (rgrp == "severe_ligament" or (ed - fd) >= 45) else 0
                    c_injs.append((ed, fd, sev))
        c_injs.sort()
        out[pid] = {
            "dob_d": dob_d,
            "v_days": v_days,
            "v_lmvs": v_lmvs,
            "c_injs": c_injs,
            "c_end_days": [x[0] for x in c_injs],
            "injuries": raw_injs,
        }
    return out


def _fast_mv_log1p(irec: dict[str, Any], cur_d: int, *, lag_days: int = 7) -> float | None:
    vd = irec["v_days"]
    if not vd:
        return None
    idx = bisect_right(vd, cur_d - int(lag_days)) - 1
    return irec["v_lmvs"][idx] if idx >= 0 else None


def _fast_t60_rust(irec: dict[str, Any], cur_d: int) -> float:
    c_ends = irec["c_end_days"]
    if not c_ends:
        return 0.0
    hi = bisect_right(c_ends, cur_d - 2)
    if hi <= 0:
        return 0.0
    last_ed, last_fd, _ = irec["c_injs"][hi - 1]
    return 1.0 if ((cur_d - last_ed) <= 28 and max(1, last_ed - last_fd) >= 14) else 0.0


# ---------------------------------------------------------------------------
# 2. Sparse-Block Continuous-Time OU State with Exact Rank-1 Schur NeighborProp
# ---------------------------------------------------------------------------


class SparseBlockOUState:
    """Continuous-time Ornstein-Uhlenbeck Gaussian state with exact Proposition 4 Schur NeighborProp."""

    def __init__(self, *, mode: str = "neighbor_prop", max_neighbors: int = 36, max_prop_rest: int | None = 12) -> None:
        if mode not in ("diag", "within_squad", "neighbor_prop"):
            raise ValueError(f"Unsupported mode: {mode}")
        self.mode = mode
        self.use_covariance = mode != "diag"
        self.max_neighbors = int(max_neighbors)
        self.max_prop_rest = int(max_prop_rest) if max_prop_rest is not None else None
        self.m: dict[str, float] = {}
        self.v: dict[str, float] = {}
        self.t: dict[str, int] = {}
        self.cov: dict[str, dict[str, float]] = {}

    def ensure_and_advance(
        self,
        key: str,
        cur_d: int,
        *,
        kappa: float,
        q_inf: float,
        init_mean: float = 0.0,
    ) -> None:
        if key not in self.m:
            self.m[key] = float(init_mean)
            self.v[key] = float(q_inf)
            self.t[key] = int(cur_d)
            self.cov[key] = {}
            return
        dt = max(0, int(cur_d) - self.t[key])
        if dt > 0:
            a = math.exp(-kappa * dt)
            a2 = a * a
            self.m[key] = init_mean + a * (self.m[key] - init_mean)
            self.v[key] = a2 * self.v[key] + q_inf * (1.0 - a2)
            if self.use_covariance:
                nbs = self.cov.get(key)
                if nbs:
                    for nb, cval in list(nbs.items()):
                        nv = cval * a
                        if abs(nv) < 1e-12:
                            del nbs[nb]
                            self.cov.get(nb, {}).pop(key, None)
                        else:
                            nbs[nb] = nv
                            nb_d = self.cov.get(nb)
                            if nb_d is not None:
                                nb_d[key] = nv
            self.t[key] = int(cur_d)

    def peek_decayed(
        self,
        keys: list[str],
        cur_d: int,
        *,
        kappa_fn: Any,
        q_inf_fn: Any,
        init_mean_fn: Any,
    ) -> tuple[np.ndarray, np.ndarray]:
        """Read-only decayed `(mu, P)` block at `cur_d` without mutating internal filter state."""
        m_len = len(keys)
        mu = np.zeros(m_len, dtype=np.float64)
        diag = np.zeros(m_len, dtype=np.float64)
        attenuations = np.ones(m_len, dtype=np.float64)
        for i, k in enumerate(keys):
            im = float(init_mean_fn(k))
            qi = float(q_inf_fn(k))
            if k not in self.m:
                mu[i] = im
                diag[i] = qi
                attenuations[i] = 0.0
            else:
                dt = max(0, int(cur_d) - self.t[k])
                a = math.exp(-float(kappa_fn(k)) * dt) if dt > 0 else 1.0
                mu[i] = im + a * (self.m[k] - im)
                diag[i] = (a * a) * self.v[k] + qi * (1.0 - a * a)
                attenuations[i] = a

        P = np.diag(diag)
        if self.use_covariance and m_len > 1:
            for i in range(m_len - 1):
                if attenuations[i] == 0.0:
                    continue
                nbs = self.cov.get(keys[i])
                if not nbs:
                    continue
                for j in range(i + 1, m_len):
                    if attenuations[j] == 0.0:
                        continue
                    cval = nbs.get(keys[j])
                    if cval is not None:
                        dec = cval * attenuations[i] * attenuations[j]
                        cap = 0.96 * math.sqrt(max(1e-12, float(diag[i] * diag[j])))
                        cv = max(-cap, min(cap, dec))
                        P[i, j] = P[j, i] = cv
            P = _ensure_spd(P)
        return mu, P

    def extract_block(self, keys: list[str]) -> tuple[np.ndarray, np.ndarray]:
        m_len = len(keys)
        mu = np.array([self.m[k] for k in keys], dtype=np.float64)
        diag = [self.v[k] for k in keys]
        P = np.zeros((m_len, m_len), dtype=np.float64)
        for i in range(m_len):
            P[i, i] = diag[i]
        if self.use_covariance and m_len > 1:
            for i in range(m_len - 1):
                nbs = self.cov.get(keys[i])
                if not nbs:
                    continue
                di = diag[i]
                for j in range(i + 1, m_len):
                    cval = nbs.get(keys[j])
                    if cval is not None:
                        cap = 0.96 * math.sqrt(max(1e-12, di * diag[j]))
                        cv = -cap if cval < -cap else (cap if cval > cap else cval)
                        P[i, j] = P[j, i] = cv
            P = _ensure_spd(P)
        return mu, P

    def write_back_diag_block(self, keys: list[str], mu_new: np.ndarray, P_new: np.ndarray) -> None:
        for i, ki in enumerate(keys):
            self.m[ki] = float(mu_new[i])
            nv = float(P_new[i, i])
            self.v[ki] = nv if nv > 1e-10 else 1e-10

    def write_back_rank1(
        self,
        keys: list[str],
        vs: np.ndarray,
        mu_new: np.ndarray,
        P_new: np.ndarray,
        Pv: np.ndarray,
        alpha: float,
        beta: float,
        grps: list[int],
        cur_d: int,
        kappa_lookup: Any,
        q_inf_lookup: Any,
    ) -> None:
        """Algebraically exact rank-1 Proposition 4 local Schur write-back (`<1e-14` vs dense solve).

        Because `P_b` is block-diagonal across `grps` (`-1`, `0`, `1`), `(P_b @ vs)[g_pos] == P_gg @ v_g`,
        so `P_rg P_gg^{-1} (alpha P_gg v_g) = alpha (P_rg v_g)` and
        `P_rg_new = P_rg - beta (P_rg v_g) (P_gg v_g)^T` without O(K^3) matrix inversion.
        """
        m_len = len(keys)
        if self.mode == "neighbor_prop" and m_len >= 1:
            for gid in (0, 1):
                g_pos = [i for i in range(m_len) if grps[i] == gid]
                if not g_pos:
                    continue
                g_keys = [keys[i] for i in g_pos]
                g_set = set(g_keys)
                rest_score: dict[str, float] = {}
                for kg in g_keys:
                    nb_d = self.cov.get(kg)
                    if not nb_d:
                        continue
                    for nb, cv in nb_d.items():
                        if nb not in g_set and nb in self.m:
                            av = abs(cv)
                            if av > rest_score.get(nb, 0.0):
                                rest_score[nb] = av
                if not rest_score:
                    continue
                if self.max_prop_rest is not None and len(rest_score) > self.max_prop_rest:
                    rest = [k for _, k in sorted(((-v, k) for k, v in rest_score.items()))[: self.max_prop_rest]]
                else:
                    rest = sorted(rest_score.keys())
                for kr in rest:
                    if self.t.get(kr) != cur_d:
                        self.ensure_and_advance(kr, cur_d, kappa=float(kappa_lookup(kr)), q_inf=float(q_inf_lookup(kr)))
                vg = [float(vs[i]) for i in g_pos]
                pvg = [float(Pv[i]) for i in g_pos]
                g_pairs = list(zip(g_keys, vg, pvg, [self.cov[kg] for kg in g_keys]))
                for kr in rest:
                    nb_r = self.cov[kr]
                    u_r = 0.0
                    for kg, vi, _, _ in g_pairs:
                        c_rk = nb_r.get(kg)
                        if c_rk is not None:
                            u_r += c_rk * vi
                    if u_r == 0.0:
                        continue
                    self.m[kr] += alpha * u_r
                    nv = self.v[kr] - beta * u_r * u_r
                    self.v[kr] = nv if nv > 1e-10 else 1e-10
                    bu = beta * u_r
                    for kg, _, pvi, nb_g in g_pairs:
                        nc = nb_r.get(kg, 0.0) - bu * pvi
                        if abs(nc) >= 1e-12:
                            nb_r[kg] = nc
                            nb_g[kr] = nc
                        else:
                            nb_r.pop(kg, None)
                            nb_g.pop(kr, None)

        for i, ki in enumerate(keys):
            self.m[ki] = float(mu_new[i])
            nv = float(P_new[i, i])
            self.v[ki] = nv if nv > 1e-10 else 1e-10
        if not self.use_covariance or m_len <= 1:
            return

        for i in range(m_len):
            gi = grps[i]
            if gi < 0:
                continue
            ki = keys[i]
            nbs_i = self.cov[ki]
            for j in range(i + 1, m_len):
                if grps[j] != gi:
                    continue
                kj = keys[j]
                cval = float(P_new[i, j])
                if abs(cval) >= 1e-12:
                    nbs_i[kj] = cval
                    self.cov[kj][ki] = cval
                else:
                    nbs_i.pop(kj, None)
                    self.cov[kj].pop(ki, None)

        if self.max_neighbors > 0:
            for i, ki in enumerate(keys):
                if grps[i] < 0:
                    continue
                nbs = self.cov[ki]
                if len(nbs) > self.max_neighbors:
                    ranked = sorted(((-abs(v), idx, k) for idx, (k, v) in enumerate(nbs.items())))
                    for _, _, dropped in ranked[self.max_neighbors :]:
                        nbs.pop(dropped, None)
                        self.cov.get(dropped, {}).pop(ki, None)


def _ensure_spd(P: np.ndarray) -> np.ndarray:
    try:
        np.linalg.cholesky(P)
        return P
    except np.linalg.LinAlgError:
        eigvals, eigvecs = np.linalg.eigh(P)
        if float(eigvals[0]) < 1e-8:
            eigvals = np.maximum(eigvals, 1e-8)
            P = (eigvecs * eigvals) @ eigvecs.T
            P = 0.5 * (P + P.T)
        return P


# ---------------------------------------------------------------------------
# 3. Dixon-Coles Scoreline Grid & Gumbel-Top-K Probable-XI Sampler
# ---------------------------------------------------------------------------


def _poisson_vec(lam: float, top: int = MAX_GOALS) -> np.ndarray:
    lam_c = max(1e-4, float(lam))
    out = np.zeros(top + 1, dtype=np.float64)
    p = math.exp(-lam_c)
    for k in range(top):
        out[k] = p
        p *= lam_c / (k + 1)
    out[top] = max(0.0, 1.0 - float(out[:top].sum()))
    return out


def dixon_coles_grid(lam_h: float, lam_a: float, rho: float = -0.055, top: int = MAX_GOALS) -> np.ndarray:
    """Normalized bivariate Poisson scoreline grid with Dixon-Coles low-score adjustment."""
    lh = max(0.05, float(lam_h))
    la = max(0.05, float(lam_a))
    grid = np.outer(_poisson_vec(lh, top), _poisson_vec(la, top))
    grid[0, 0] *= max(0.0, 1.0 - lh * la * rho)
    grid[0, 1] *= max(0.0, 1.0 + lh * rho)
    grid[1, 0] *= max(0.0, 1.0 + la * rho)
    grid[1, 1] *= max(0.0, 1.0 - rho)
    tot = float(grid.sum())
    if tot > 0.0:
        grid /= tot
    return grid


def summarize_score_grid(grid: np.ndarray) -> dict[str, Any]:
    """Extract `(home_win, draw, away_win, likely_home, likely_away)` from a scoreline grid."""
    n = grid.shape[0]
    i_idx, j_idx = np.indices((n, n))
    home_win = float(grid[i_idx > j_idx].sum())
    draw = float(np.trace(grid))
    away_win = float(grid[i_idx < j_idx].sum())
    tot = home_win + draw + away_win
    if tot > 0.0:
        home_win, draw, away_win = home_win / tot, draw / tot, away_win / tot
    flat_idx = int(np.argmax(grid))
    lh, la = divmod(flat_idx, n)
    return {
        "home_win": home_win,
        "draw": draw,
        "away_win": away_win,
        "likely_home": int(lh),
        "likely_away": int(la),
    }


def sample_valid_xis(
    pids: list[str],
    is_gk: list[bool],
    probs: np.ndarray,
    match_seed_key: str,
    *,
    k_samples: int = 16,
) -> list[list[str]]:
    """Deterministically sample K valid 11-player XIs (`1 GK + 10 outfield`) via `blake2b` seed."""
    seed_int = int.from_bytes(hashlib.blake2b(match_seed_key.encode("utf-8"), digest_size=8).digest(), "little")
    rng = np.random.default_rng(seed_int)
    p_arr = np.asarray(probs, dtype=np.float64)

    gk_idxs = [j for j, g in enumerate(is_gk) if g]
    of_idxs = [j for j, g in enumerate(is_gk) if not g]
    if not gk_idxs and len(pids) >= 1:
        gk_idxs = [0]
        of_idxs = list(range(1, len(pids)))

    p_gk = np.maximum(p_arr[gk_idxs], 1e-4) if gk_idxs else np.zeros(0, dtype=np.float64)
    if len(p_gk) > 0:
        p_gk = p_gk / float(p_gk.sum())

    p_of = np.clip(p_arr[of_idxs], 1e-4, 1.0 - 1e-4) if of_idxs else np.zeros(0, dtype=np.float64)
    logits_of = np.log(p_of / (1.0 - p_of)) if len(p_of) > 0 else np.zeros(0, dtype=np.float64)
    n_pick_of = min(10, len(of_idxs))

    xis: list[list[str]] = []
    for _ in range(max(1, int(k_samples))):
        chosen: list[str] = []
        if gk_idxs:
            chosen.append(pids[gk_idxs[int(rng.choice(len(gk_idxs), p=p_gk))]])
        if n_pick_of > 0:
            u = rng.uniform(1e-7, 1.0 - 1e-7, size=len(of_idxs))
            gumb = -np.log(-np.log(u))
            order = np.argsort(-(logits_of + gumb))[:n_pick_of]
            for oi in order:
                chosen.append(pids[of_idxs[int(oi)]])
        xis.append(chosen)
    return xis


# ---------------------------------------------------------------------------
# 4. Stint Reconstruction from Vega-Sport Events & Shots
# ---------------------------------------------------------------------------


def _event_clock(
    minute: int | None,
    minute_added: int | None,
    period: str | None,
    *,
    h1_end: float = 45.0,
) -> float:
    """Period-aware strictly monotonic match clock placing all 1st-half events before 2nd-half events."""
    m = max(0.0, float(minute or 0))
    a = max(0.0, float(minute_added or 0))
    if period == "first_half":
        return min(45.0, m) + a
    if period == "second_half":
        return h1_end + max(0.0, m - 45.0) + a
    # Fallback when period is missing: treat minute <= 45 as first half, > 45 as second half
    if m <= 45.0:
        return m + a
    return h1_end + (m - 45.0) + a


def build_match_stints(
    home_team_id: int,
    away_team_id: int,
    home_starters: list[str],
    away_starters: list[str],
    events: list[dict[str, Any]],
    shots: list[dict[str, Any]],
    *,
    default_duration: float = 95.0,
    has_xg_coverage: bool = True,
    fallback_home_goals: float | None = None,
    fallback_away_goals: float | None = None,
) -> list[dict[str, Any]]:
    """Reconstruct exact on-pitch stints (subs + red cards + stint xG) for a completed match.

    Uses a period-aware monotonic clock so first-half stoppage time (e.g. 45+6) always precedes
    second-half kick-off (minute 46). When `has_xg_coverage` is False, distributes regulation
    goals proportionally across stints rather than feeding fabricated zero xG.
    """
    h_on = list(dict.fromkeys(home_starters[:11]))
    a_on = list(dict.fromkeys(away_starters[:11]))

    # Pass 1: determine exact first-half end including stoppage time
    h1_end = 45.0
    for rec in (*events, *shots):
        if rec.get("period") == "first_half":
            t1 = min(45.0, max(0.0, float(rec.get("minute") or 0))) + max(0.0, float(rec.get("minute_added") or 0))
            if t1 > h1_end:
                h1_end = t1
    h1_end = min(60.0, h1_end)

    changes: list[tuple[float, int, str, int | None, str | None, str | None]] = []
    max_t = h1_end + 45.0
    for idx, ev in enumerate(events):
        if ev.get("period") in ("extra_time", "penalties"):
            continue
        t = _event_clock(ev.get("minute"), ev.get("minute_added"), ev.get("period"), h1_end=h1_end)
        if t > max_t:
            max_t = t
        etype = ev.get("event_type")
        if etype in ("substitution", "red_card"):
            tid = ev.get("team_id")
            p1 = str(ev["player_id"]) if ev.get("player_id") is not None else None
            p2 = str(ev["related_player_id"]) if ev.get("related_player_id") is not None else None
            changes.append((max(0.0, t), idx, str(etype), tid, p1, p2))

    shot_pts: list[tuple[float, int | None, float]] = []
    for sh in shots:
        if sh.get("period") in ("extra_time", "penalties") or sh.get("is_own_goal"):
            continue
        t = _event_clock(sh.get("minute"), sh.get("minute_added"), sh.get("period"), h1_end=h1_end)
        if t > max_t:
            max_t = t
        if has_xg_coverage and sh.get("xg") is not None:
            xg_val = float(sh["xg"])
            if xg_val > 0.0:
                shot_pts.append((max(0.0, t), sh.get("team_id"), xg_val))

    base_reg = h1_end + 45.0
    total_dur = max(base_reg, min(120.0, max(max_t, max(base_reg, default_duration) if max_t <= base_reg else max_t + 1.0)))
    changes.sort(key=lambda x: (x[0], x[1]))

    # Group simultaneous minute changes so zero-length stints are collapsed cleanly
    grouped: list[tuple[float, list[tuple[str, int | None, str | None, str | None]]]] = []
    for t, _idx, etype, tid, p1, p2 in changes:
        t_clamped = min(total_dur, max(0.0, t))
        if grouped and abs(grouped[-1][0] - t_clamped) < 1e-6:
            grouped[-1][1].append((etype, tid, p1, p2))
        else:
            grouped.append((t_clamped, [(etype, tid, p1, p2)]))

    stints: list[dict[str, Any]] = []
    cur_t = 0.0

    def _emit(t0: float, t1: float) -> None:
        dur = t1 - t0
        if dur <= 0.1:
            return
        yh = 0.0
        ya = 0.0
        if has_xg_coverage:
            for st_t, st_tid, st_xg in shot_pts:
                if (t0 <= st_t < t1) or (abs(t1 - total_dur) < 1e-6 and abs(st_t - t1) < 1e-6):
                    if st_tid == home_team_id:
                        yh += st_xg
                    elif st_tid == away_team_id:
                        ya += st_xg
        stints.append({
            "dur": dur,
            "h_players": list(h_on),
            "a_players": list(a_on),
            "n_h": len(h_on),
            "n_a": len(a_on),
            "yh_xg": yh,
            "ya_xg": ya,
        })

    for t_ev, batch in grouped:
        _emit(cur_t, t_ev)
        for etype, tid, p1, p2 in batch:
            roster = h_on if tid == home_team_id else (a_on if tid == away_team_id else None)
            if roster is None:
                continue
            if etype == "red_card" and p1 is not None and p1 in roster:
                roster.remove(p1)
            elif etype == "substitution":
                # PitchAPI/Opta conventions can store either (out, in) or (in, out): handle both unambiguously.
                if p1 in roster and p2 is not None and p2 not in roster:
                    roster[roster.index(p1)] = p2
                elif p2 in roster and p1 is not None and p1 not in roster:
                    roster[roster.index(p2)] = p1
        cur_t = t_ev

    _emit(cur_t, total_dur)
    if not stints:
        yh = sum(xg for _, tid, xg in shot_pts if tid == home_team_id) if has_xg_coverage else 0.0
        ya = sum(xg for _, tid, xg in shot_pts if tid == away_team_id) if has_xg_coverage else 0.0
        stints.append({
            "dur": total_dur,
            "h_players": list(h_on),
            "a_players": list(a_on),
            "n_h": max(1, len(h_on)),
            "n_a": max(1, len(a_on)),
            "yh_xg": yh,
            "ya_xg": ya,
        })
    if not has_xg_coverage:
        tot_s = sum(st["dur"] for st in stints)
        fhg = float(fallback_home_goals or 0.0)
        fag = float(fallback_away_goals or 0.0)
        if tot_s > 0.0:
            for st in stints:
                share = st["dur"] / tot_s
                st["yh_xg"] = fhg * share
                st["ya_xg"] = fag * share
    return stints


# ---------------------------------------------------------------------------
# 5. Core CT-THSSM v3.1 + NeighborProp Engine
# ---------------------------------------------------------------------------


class CTTHSSMEngine:
    """Chronological day-atomic CT-THSSM v3.1 + NeighborProp filter & predictor."""

    def __init__(
        self,
        config: CTTHSSMConfig | None = None,
        tm_config: TMOffsetConfig | None = None,
        *,
        epoch: date = DEFAULT_EPOCH,
    ) -> None:
        self.cfg = config or CTTHSSMConfig()
        self.tm_cfg = tm_config or TMOffsetConfig()
        self.epoch = epoch
        self.st_cr = SparseBlockOUState(
            mode=self.cfg.mode,
            max_neighbors=self.cfg.max_cov_neighbors,
            max_prop_rest=self.cfg.max_prop_rest,
        )
        self.st_cv = SparseBlockOUState(mode="diag", max_neighbors=0) if self.cfg.use_conversion_channel else None
        self.st_cr.ensure_and_advance("g:mu", 0, kappa=0.0002, q_inf=0.04, init_mean=self.cfg.init_mu)
        self.st_cr.ensure_and_advance("g:ha", 0, kappa=0.0002, q_inf=0.015, init_mean=self.cfg.init_ha)
        if self.st_cv is not None:
            self.st_cv.ensure_and_advance("cv:mu", 0, kappa=0.0002, q_inf=0.01, init_mean=0.0)

        self.comp_dur_sum: dict[str, float] = defaultdict(float)
        self.comp_dur_cnt: dict[str, int] = defaultdict(int)
        self.global_dur_sum = 0.0
        self.global_dur_cnt = 0

        self.comp_logmv_sum: dict[str, float] = defaultdict(float)
        self.comp_logmv_cnt: dict[str, int] = defaultdict(int)
        self.club_logmv_ema: dict[str, float] = {}
        self.club_logmv_cnt: dict[str, int] = defaultdict(int)

        self.frozen_z_mv: dict[str, float] = {}
        self.p_appearances: dict[str, int] = defaultdict(int)
        self.p_last_club: dict[str, str] = {}
        self.p_last_squad_day: dict[str, int] = {}
        self.team_matches_seen: dict[str, int] = defaultdict(int)
        self.team_last_match_day: dict[str, int] = {}
        self.as_of_date: date | None = None
        self.matches_processed: int = 0
        self._tm_idx: dict[str, dict[str, Any]] = {}
        self._high_cov_comps: set[str] | None = None

    def _kappa_cr(self, k: str) -> float:
        if k.startswith(("pa:", "pd:")):
            return self.cfg.kappa_player
        if k.startswith(("ca:", "cd:")):
            return self.cfg.kappa_club
        if k.startswith("cmp:"):
            return self.cfg.kappa_comp
        return 0.0002

    def _qinf_cr(self, k: str) -> float:
        if k.startswith(("pa:", "pd:")):
            return self.cfg.q_inf_player
        if k.startswith(("ca:", "cd:")):
            return self.cfg.q_inf_club
        if k.startswith("cmp:"):
            return self.cfg.q_inf_comp
        if k == "g:ha":
            return 0.015
        return 0.04

    def _init_cr(self, k: str) -> float:
        if k == "g:mu":
            return self.cfg.init_mu
        if k == "g:ha":
            return self.cfg.init_ha
        return 0.0

    def _kappa_cv(self, k: str) -> float:
        return 0.0002 if k == "cv:mu" else self.cfg.kappa_conv

    def _qinf_cv(self, k: str) -> float:
        if k == "cv:mu":
            return 0.01
        if k.startswith(("cvpa:", "cvpd:")):
            return self.cfg.q_inf_conv_player
        return self.cfg.q_inf_conv_club

    def _ensure_frozen_mv(self, pid: str, cur_d: int, club: str, comp: str) -> float:
        if pid in self.frozen_z_mv:
            return self.frozen_z_mv[pid]
        if self.tm_cfg.mv_high_cov_only and self._high_cov_comps is not None and comp not in self._high_cov_comps:
            self.frozen_z_mv[pid] = 0.0
            return 0.0
        irec = self._tm_idx.get(pid)
        if not irec:
            self.frozen_z_mv[pid] = 0.0
            return 0.0
        log_mv = _fast_mv_log1p(irec, cur_d, lag_days=self.tm_cfg.mv_lag_days)
        if log_mv is None:
            self.frozen_z_mv[pid] = 0.0
            return 0.0
        if self.tm_cfg.mv_within_squad and self.club_logmv_cnt[club] >= 15:
            ref = self.club_logmv_ema[club]
        elif self.comp_logmv_cnt[comp] >= 30:
            ref = self.comp_logmv_sum[comp] / self.comp_logmv_cnt[comp]
        else:
            ref = 1.1
        z_val = float(np.clip(log_mv - ref, -2.5, 2.5))
        self.frozen_z_mv[pid] = z_val
        return z_val

    def _player_offsets(self, pid: str, cur_d: int, club: str, comp: str, *, mutate: bool = True) -> tuple[float, float]:
        if not self.tm_cfg.any_active:
            return 0.0, 0.0
        o_att = 0.0
        o_def = 0.0
        in_hc = (not self.tm_cfg.mv_high_cov_only) or (self._high_cov_comps is None) or (comp in self._high_cov_comps)
        irec = self._tm_idx.get(pid)

        if self.tm_cfg.use_frozen_mv_offset:
            if mutate:
                z_mv = self._ensure_frozen_mv(pid, cur_d, club, comp)
            else:
                z_mv = self.frozen_z_mv.get(pid, 0.0)
                if pid not in self.frozen_z_mv and in_hc and irec is not None:
                    log_mv = _fast_mv_log1p(irec, cur_d, lag_days=self.tm_cfg.mv_lag_days)
                    if log_mv is not None:
                        ref = (
                            self.club_logmv_ema[club]
                            if (self.tm_cfg.mv_within_squad and self.club_logmv_cnt[club] >= 15)
                            else (self.comp_logmv_sum[comp] / self.comp_logmv_cnt[comp] if self.comp_logmv_cnt[comp] >= 30 else 1.1)
                        )
                        z_mv = float(np.clip(log_mv - ref, -2.5, 2.5))
            o_att += self.tm_cfg.beta_mv_att * z_mv
            o_def += self.tm_cfg.beta_mv_def * z_mv

        if self.tm_cfg.use_age_offset and in_hc and irec is not None and irec["dob_d"] is not None:
            age = (cur_d - irec["dob_d"]) / 365.2425
            if 14.0 <= age <= 48.0:
                za = float(np.clip((age - 26.0) / 5.0, -2.2, 2.8))
                za2 = za * za - 0.65
                o_att += self.tm_cfg.beta_age1_att * za + self.tm_cfg.beta_age2_att * za2
                o_def += self.tm_cfg.beta_age1_def * za + self.tm_cfg.beta_age2_def * za2

        if self.tm_cfg.use_opta_gap_rust:
            prev_d = self.p_last_squad_day.get(pid)
            if prev_d is not None and 28 <= (cur_d - prev_d) <= 240:
                o_att += self.tm_cfg.beta_opta_rust_att
                o_def += self.tm_cfg.beta_opta_rust_def

        if self.tm_cfg.use_tm_rust_offset and in_hc and irec is not None:
            if _fast_t60_rust(irec, cur_d) > 0.5:
                o_att += self.tm_cfg.beta_tm_rust_att
                o_def += self.tm_cfg.beta_tm_rust_def

        return o_att, o_def

    def _expected_duration(self, comp: str) -> float:
        if not self.cfg.normalize_stoppage_clock:
            return 90.0
        if self.comp_dur_cnt[comp] >= 10:
            return self.comp_dur_sum[comp] / self.comp_dur_cnt[comp]
        if self.global_dur_cnt >= 20:
            return self.global_dur_sum / self.global_dur_cnt
        return 96.5

    def fit_chronological(
        self,
        matches: list[dict[str, Any]],
        *,
        tm_players: dict[Any, dict[str, Any]] | None = None,
        high_cov_comps: set[str] | frozenset[str] | None = None,
    ) -> dict[str, Any]:
        """Run strictly day-atomic read-before-write chronological filter over completed matches."""
        if tm_players:
            self._tm_idx = _preindex_tm(tm_players, self.epoch)
        self._high_cov_comps = set(high_cov_comps) if high_cov_comps is not None else None

        ordered = sorted(matches, key=lambda m: (_as_iso_date(m["match_date"]), int(m.get("match_id", 0))))
        n = len(ordered)
        lam_h_xg = np.zeros(n, dtype=np.float64)
        lam_a_xg = np.zeros(n, dtype=np.float64)
        lam_h_g = np.zeros(n, dtype=np.float64)
        lam_a_g = np.zeros(n, dtype=np.float64)
        var_h = np.zeros(n, dtype=np.float64)
        var_a = np.zeros(n, dtype=np.float64)

        by_day: list[tuple[str, int, list[int]]] = []
        for i, m in enumerate(ordered):
            ds = _as_iso_date(m["match_date"])
            if by_day and by_day[-1][0] == ds:
                by_day[-1][2].append(i)
            else:
                by_day.append((ds, (date.fromisoformat(ds) - self.epoch).days, [i]))

        for ds, cur_d, idxs in by_day:
            self.st_cr.ensure_and_advance("g:mu", cur_d, kappa=0.0002, q_inf=0.04, init_mean=self.cfg.init_mu)
            self.st_cr.ensure_and_advance("g:ha", cur_d, kappa=0.0002, q_inf=0.015, init_mean=self.cfg.init_ha)
            if self.st_cv is not None:
                self.st_cv.ensure_and_advance("cv:mu", cur_d, kappa=0.0002, q_inf=0.01, init_mean=0.0)

            day_plans = []
            # ---- READ PHASE (strictly pre-match for every match on date `ds`) ----
            for i in idxs:
                m = ordered[i]
                comp = str(m["competition"])
                ht = str(m["home_team_id"])
                at = str(m["away_team_id"])
                is_neut = bool(m.get("is_neutral", False))
                exp_dur = self._expected_duration(comp)

                k_cmp = f"cmp:{comp}"
                self.st_cr.ensure_and_advance(k_cmp, cur_d, kappa=self.cfg.kappa_comp, q_inf=self.cfg.q_inf_comp)
                for ck in (f"ca:{ht}", f"cd:{ht}", f"ca:{at}", f"cd:{at}"):
                    self.st_cr.ensure_and_advance(ck, cur_d, kappa=self.cfg.kappa_club, q_inf=self.cfg.q_inf_club)

                h_st = [str(p) for p in m.get("h_starters", [])[:11]]
                a_st = [str(p) for p in m.get("a_starters", [])[:11]]
                if not h_st and m.get("stints"):
                    h_st = [str(p) for p in m["stints"][0]["h_players"][:11]]
                if not a_st and m.get("stints"):
                    a_st = [str(p) for p in m["stints"][0]["a_players"][:11]]

                for ep in h_st + a_st:
                    self.st_cr.ensure_and_advance(f"pa:{ep}", cur_d, kappa=self.cfg.kappa_player, q_inf=self.cfg.q_inf_player)
                    self.st_cr.ensure_and_advance(f"pd:{ep}", cur_d, kappa=self.cfg.kappa_player, q_inf=self.cfg.q_inf_player)

                ha_w = 0.0 if is_neut else 0.5
                pw_h = (self.cfg.player_weight / float(len(h_st))) if h_st else 0.0
                pw_a = (self.cfg.player_weight / float(len(a_st))) if a_st else 0.0
                kh = ["g:mu", "g:ha", k_cmp, f"ca:{ht}", f"cd:{at}"] + [f"pa:{p}" for p in h_st] + [f"pd:{p}" for p in a_st]
                vh = np.array([1.0, ha_w, 1.0, 1.0, -1.0] + [pw_h] * len(h_st) + [-pw_a] * len(a_st), dtype=np.float64)
                ka = ["g:mu", "g:ha", k_cmp, f"ca:{at}", f"cd:{ht}"] + [f"pa:{p}" for p in a_st] + [f"pd:{p}" for p in h_st]
                va = np.array([1.0, -ha_w, 1.0, 1.0, -1.0] + [pw_a] * len(a_st) + [-pw_h] * len(h_st), dtype=np.float64)

                mh_b, Ph_b = self.st_cr.extract_block(kh)
                ma_b, Pa_b = self.st_cr.extract_block(ka)

                tm_h_off = 0.0
                tm_a_off = 0.0
                if self.tm_cfg.any_active:
                    h_offs = [self._player_offsets(p, cur_d, ht, comp, mutate=True) for p in h_st]
                    a_offs = [self._player_offsets(p, cur_d, at, comp, mutate=True) for p in a_st]
                    tm_h_off = pw_h * sum(x[0] for x in h_offs) - pw_a * sum(x[1] for x in a_offs)
                    tm_a_off = pw_a * sum(x[0] for x in a_offs) - pw_h * sum(x[1] for x in h_offs)
                    in_hc = (self._high_cov_comps is None) or (comp in self._high_cov_comps)
                    if self.tm_cfg.use_squad_mv_offset and in_hc:
                        c_ref = self.comp_logmv_sum[comp] / self.comp_logmv_cnt[comp] if self.comp_logmv_cnt[comp] >= 30 else 1.1
                        h_smv = (self.club_logmv_ema[ht] - c_ref) if self.club_logmv_cnt[ht] >= 10 else 0.0
                        a_smv = (self.club_logmv_ema[at] - c_ref) if self.club_logmv_cnt[at] >= 10 else 0.0
                        tm_h_off += self.tm_cfg.beta_squad_mv_att * h_smv - self.tm_cfg.beta_squad_mv_def * a_smv
                        tm_a_off += self.tm_cfg.beta_squad_mv_att * a_smv - self.tm_cfg.beta_squad_mv_def * h_smv

                eh_tot = float(np.clip(float(vh @ mh_b) + tm_h_off, -3.5, 2.8))
                ea_tot = float(np.clip(float(va @ ma_b) + tm_a_off, -3.5, 2.8))
                vh_pred = float(max(1e-6, vh @ Ph_b @ vh))
                va_pred = float(max(1e-6, va @ Pa_b @ va))
                dur_mult = 1.0 if self.cfg.normalize_stoppage_clock else (exp_dur / 90.0)
                l_hx = math.exp(eh_tot) * dur_mult
                l_ax = math.exp(ea_tot) * dur_mult

                cv_h = cv_a = 0.0
                if self.st_cv is not None:
                    for ck in (f"cva:{ht}", f"cvd:{ht}", f"cva:{at}", f"cvd:{at}"):
                        self.st_cv.ensure_and_advance(ck, cur_d, kappa=self.cfg.kappa_conv, q_inf=self.cfg.q_inf_conv_club)
                    for ep in h_st + a_st:
                        self.st_cv.ensure_and_advance(f"cvpa:{ep}", cur_d, kappa=self.cfg.kappa_conv, q_inf=self.cfg.q_inf_conv_player)
                        self.st_cv.ensure_and_advance(f"cvpd:{ep}", cur_d, kappa=self.cfg.kappa_conv, q_inf=self.cfg.q_inf_conv_player)
                    p_cv_h = (
                        self.cfg.conv_player_weight
                        * (float(np.mean([self.st_cv.m[f"cvpa:{p}"] for p in h_st])) - float(np.mean([self.st_cv.m[f"cvpd:{p}"] for p in a_st])))
                        if (h_st and a_st)
                        else 0.0
                    )
                    p_cv_a = (
                        self.cfg.conv_player_weight
                        * (float(np.mean([self.st_cv.m[f"cvpa:{p}"] for p in a_st])) - float(np.mean([self.st_cv.m[f"cvpd:{p}"] for p in h_st])))
                        if (h_st and a_st)
                        else 0.0
                    )
                    cv_h = float(np.clip(self.st_cv.m["cv:mu"] + self.st_cv.m[f"cva:{ht}"] - self.st_cv.m[f"cvd:{at}"] + p_cv_h, -0.8, 0.8))
                    cv_a = float(np.clip(self.st_cv.m["cv:mu"] + self.st_cv.m[f"cva:{at}"] - self.st_cv.m[f"cvd:{ht}"] + p_cv_a, -0.8, 0.8))

                lam_h_xg[i] = l_hx
                lam_a_xg[i] = l_ax
                lam_h_g[i] = float(np.clip(l_hx * math.exp(cv_h * self.cfg.conv_rate_scale), 0.06, 7.5))
                lam_a_g[i] = float(np.clip(l_ax * math.exp(cv_a * self.cfg.conv_rate_scale), 0.06, 7.5))
                var_h[i] = vh_pred
                var_a[i] = va_pred
                day_plans.append((i, comp, ht, at, is_neut, exp_dur, h_st, a_st))

            # ---- WRITE PHASE (post-match stint updates) ----
            for i, comp, ht, at, is_neut, exp_dur, h_st, a_st in day_plans:
                m = ordered[i]
                stints = m.get("stints") or []
                if not stints:
                    # Graceful team-only / full-match fallback when stint events are absent
                    yh_all = float(m.get("home_xg") if m.get("home_xg") is not None else m.get("home_goals", 0.0))
                    ya_all = float(m.get("away_xg") if m.get("away_xg") is not None else m.get("away_goals", 0.0))
                    stints = [{
                        "dur": exp_dur,
                        "h_players": h_st,
                        "a_players": a_st,
                        "n_h": max(1, len(h_st) or 11),
                        "n_a": max(1, len(a_st) or 11),
                        "yh_xg": yh_all,
                        "ya_xg": ya_all,
                    }]
                tot_dur = float(sum(float(st["dur"]) for st in stints))
                if tot_dur <= 1.0:
                    continue
                self.comp_dur_sum[comp] += tot_dur
                self.comp_dur_cnt[comp] += 1
                self.global_dur_sum += tot_dur
                self.global_dur_cnt += 1

                k_cmp = f"cmp:{comp}"
                ha_w = 0.0 if is_neut else 0.5
                denom_dur = exp_dur if self.cfg.normalize_stoppage_clock else 90.0
                iter_stints = (
                    stints
                    if self.cfg.use_stints
                    else [{
                        "dur": tot_dur,
                        "h_players": h_st,
                        "a_players": a_st,
                        "n_h": max(1, len(h_st) or 11),
                        "n_a": max(1, len(a_st) or 11),
                        "yh_xg": float(sum(float(st.get("yh_xg", 0.0)) for st in stints)),
                        "ya_xg": float(sum(float(st.get("ya_xg", 0.0)) for st in stints)),
                    }]
                )

                p_off_cache: dict[tuple[str, str], tuple[float, float]] = {}

                def _get_off(p_raw: str, cid: str) -> tuple[float, float]:
                    key = (p_raw, cid)
                    if key not in p_off_cache:
                        p_off_cache[key] = self._player_offsets(p_raw, cur_d, cid, comp, mutate=True)
                    return p_off_cache[key]

                squad_mv_h_off = squad_mv_a_off = 0.0
                in_hc = (self._high_cov_comps is None) or (comp in self._high_cov_comps)
                if self.tm_cfg.use_squad_mv_offset and in_hc:
                    c_ref = self.comp_logmv_sum[comp] / self.comp_logmv_cnt[comp] if self.comp_logmv_cnt[comp] >= 30 else 1.1
                    h_smv = (self.club_logmv_ema[ht] - c_ref) if self.club_logmv_cnt[ht] >= 10 else 0.0
                    a_smv = (self.club_logmv_ema[at] - c_ref) if self.club_logmv_cnt[at] >= 10 else 0.0
                    squad_mv_h_off = self.tm_cfg.beta_squad_mv_att * h_smv - self.tm_cfg.beta_squad_mv_def * a_smv
                    squad_mv_a_off = self.tm_cfg.beta_squad_mv_att * a_smv - self.tm_cfg.beta_squad_mv_def * h_smv

                yh_match_xg = 0.0
                ya_match_xg = 0.0
                for st_obj in iter_stints:
                    dur_s = float(st_obj["dur"])
                    if dur_s <= 0.1:
                        continue
                    frac = dur_s / max(denom_dur, 45.0)
                    hp = [str(p) for p in st_obj.get("h_players", [])]
                    ap = [str(p) for p in st_obj.get("a_players", [])]
                    for p in hp + ap:
                        if self.st_cr.t.get(f"pa:{p}") != cur_d:
                            self.st_cr.ensure_and_advance(f"pa:{p}", cur_d, kappa=self.cfg.kappa_player, q_inf=self.cfg.q_inf_player)
                        if self.st_cr.t.get(f"pd:{p}") != cur_d:
                            self.st_cr.ensure_and_advance(f"pd:{p}", cur_d, kappa=self.cfg.kappa_player, q_inf=self.cfg.q_inf_player)

                    nh_s = max(1, int(st_obj.get("n_h", len(hp) or 11)))
                    na_s = max(1, int(st_obj.get("n_a", len(ap) or 11)))
                    red_diff = float(nh_s - na_s)
                    pw_hs = (self.cfg.player_weight / float(len(hp))) if hp else 0.0
                    pw_as = (self.cfg.player_weight / float(len(ap))) if ap else 0.0

                    off_h = self.cfg.beta_red_att * max(0.0, red_diff) - self.cfg.beta_red_def * max(0.0, -red_diff)
                    off_a = self.cfg.beta_red_att * max(0.0, -red_diff) - self.cfg.beta_red_def * max(0.0, red_diff)
                    if self.tm_cfg.any_active:
                        off_h += pw_hs * sum(_get_off(p, ht)[0] for p in hp) - pw_as * sum(_get_off(p, at)[1] for p in ap) + squad_mv_h_off
                        off_a += pw_as * sum(_get_off(p, at)[0] for p in ap) - pw_hs * sum(_get_off(p, ht)[1] for p in hp) + squad_mv_a_off

                    yh_s = float(st_obj.get("yh_xg", 0.0))
                    ya_s = float(st_obj.get("ya_xg", 0.0))
                    yh_match_xg += yh_s
                    ya_match_xg += ya_s

                    for side_idx, y_obs, off_s, att_t, def_t, att_ps, def_ps, pw_att, pw_def, h_sign in (
                        (0, yh_s, off_h, ht, at, hp, ap, pw_hs, pw_as, ha_w),
                        (1, ya_s, off_a, at, ht, ap, hp, pw_as, pw_hs, -ha_w),
                    ):
                        ks = ["g:mu", "g:ha", k_cmp, f"ca:{att_t}", f"cd:{def_t}"] + [f"pa:{p}" for p in att_ps] + [f"pd:{p}" for p in def_ps]
                        vs = np.array([1.0, h_sign, 1.0, 1.0, -1.0] + [pw_att] * len(att_ps) + [-pw_def] * len(def_ps), dtype=np.float64)
                        grps = [-1, -1, -1, 0, 1] + [0] * len(att_ps) + [1] * len(def_ps)
                        mu_b, P_b = self.st_cr.extract_block(ks)
                        eta_s = float(np.clip(float(vs @ mu_b) + off_s, -3.5, 3.0))
                        lam_s = math.exp(eta_s) * frac
                        Pv = P_b @ vs
                        s_var = float(max(0.0, vs @ Pv))
                        den = lam_s * s_var + self.cfg.disp_create
                        alpha = (y_obs - lam_s) / den
                        beta = lam_s / den
                        mu_new = mu_b + Pv * alpha
                        P_new = P_b - np.outer(Pv, Pv) * beta
                        self.st_cr.write_back_rank1(
                            ks, vs, mu_new, P_new, Pv, alpha, beta, grps,
                            cur_d, self._kappa_cr, self._qinf_cr,
                        )

                if self.st_cv is not None and m.get("has_xg_coverage", True):
                    hg_m = float(m.get("home_goals", 0))
                    ag_m = float(m.get("away_goals", 0))
                    for x_obs, g_obs, att_t, def_t, att_ps, def_ps in (
                        (yh_match_xg, hg_m, ht, at, h_st, a_st),
                        (ya_match_xg, ag_m, at, ht, a_st, h_st),
                    ):
                        if x_obs < 0.05:
                            continue
                        pw_ca = (self.cfg.conv_player_weight / float(len(att_ps))) if att_ps else 0.0
                        pw_cd = (self.cfg.conv_player_weight / float(len(def_ps))) if def_ps else 0.0
                        ks_c = ["cv:mu", f"cva:{att_t}", f"cvd:{def_t}"] + [f"cvpa:{p}" for p in att_ps] + [f"cvpd:{p}" for p in def_ps]
                        vs_c = np.array([1.0, 1.0, -1.0] + [pw_ca] * len(att_ps) + [-pw_cd] * len(def_ps), dtype=np.float64)
                        mc_b, Pc_b = self.st_cv.extract_block(ks_c)
                        et_c = float(np.clip(float(vs_c @ mc_b), -1.2, 1.2))
                        mu_g = x_obs * math.exp(et_c)
                        Pv_c = Pc_b @ vs_c
                        sc_var = float(max(0.0, vs_c @ Pv_c))
                        den_c = mu_g * sc_var + self.cfg.disp_conv
                        mc_new = mc_b + Pv_c * ((g_obs - mu_g) / den_c)
                        Pc_new = Pc_b - np.outer(Pv_c, Pv_c) * (mu_g / den_c)
                        self.st_cv.write_back_diag_block(ks_c, mc_new, Pc_new)

                h_subs = [str(p) for p in m.get("h_subs", [])]
                a_subs = [str(p) for p in m.get("a_subs", [])]
                played_home = set(h_st)
                played_away = set(a_st)
                for st_obj in iter_stints:
                    played_home.update(str(p) for p in st_obj.get("h_players", []))
                    played_away.update(str(p) for p in st_obj.get("a_players", []))
                for p_raw, c_id in [(p, ht) for p in sorted(played_home)] + [(p, at) for p in sorted(played_away)]:
                    self.p_appearances[p_raw] += 1
                    self.p_last_club[p_raw] = c_id
                    self.p_last_squad_day[p_raw] = cur_d
                    if p_raw in h_st or p_raw in a_st:
                        irec = self._tm_idx.get(p_raw)
                        if irec is not None:
                            lmv = _fast_mv_log1p(irec, cur_d, lag_days=self.tm_cfg.mv_lag_days)
                            if lmv is not None:
                                self.comp_logmv_sum[comp] += lmv
                                self.comp_logmv_cnt[comp] += 1
                                if c_id not in self.club_logmv_ema:
                                    self.club_logmv_ema[c_id] = lmv
                                else:
                                    self.club_logmv_ema[c_id] = 0.96 * self.club_logmv_ema[c_id] + 0.04 * lmv
                                self.club_logmv_cnt[c_id] += 1
                for p_raw, c_id in [(p, ht) for p in h_subs] + [(p, at) for p in a_subs]:
                    self.p_last_squad_day[p_raw] = cur_d
                    self.p_last_club.setdefault(p_raw, c_id)
                self.team_matches_seen[ht] += 1
                self.team_matches_seen[at] += 1
                self.team_last_match_day[ht] = cur_d
                self.team_last_match_day[at] = cur_d
                self.matches_processed += 1

            self.as_of_date = date.fromisoformat(ds)

        return {
            "lam_h_xg": lam_h_xg,
            "lam_a_xg": lam_a_xg,
            "lam_h_g": lam_h_g,
            "lam_a_g": lam_a_g,
            "var_h": var_h,
            "var_a": var_a,
            "state_hash": self.state_hash(),
        }

    def state_hash(self) -> str:
        h = hashlib.sha256()
        for k in sorted(self.st_cr.m):
            h.update(f"{k}:{self.st_cr.m[k]:.12g}:{self.st_cr.v[k]:.12g}:{self.st_cr.t[k]}\n".encode("utf-8"))
        if self.st_cv is not None:
            for k in sorted(self.st_cv.m):
                h.update(f"cv:{k}:{self.st_cv.m[k]:.12g}:{self.st_cv.v[k]:.12g}:{self.st_cv.t[k]}\n".encode("utf-8"))
        return h.hexdigest()

    def predict_match(
        self,
        home_team_id: int | str,
        away_team_id: int | str,
        competition_key: int | str,
        match_date: date | str,
        *,
        home_xi: list[int | str] | None = None,
        away_xi: list[int | str] | None = None,
        is_neutral: bool = False,
        xi_source: str = "confirmed",
    ) -> dict[str, Any]:
        """Pure read-only prediction for a match with confirmed, probable, or team-prior XIs (<1 ms)."""
        ds = _as_iso_date(match_date)
        cur_d = (date.fromisoformat(ds) - self.epoch).days
        ht, at, comp = str(home_team_id), str(away_team_id), str(competition_key)
        h_list = [str(p) for p in (home_xi or [])[:11]]
        a_list = [str(p) for p in (away_xi or [])[:11]]
        team_prior = (not h_list) or (not a_list)
        if team_prior:
            h_list, a_list = [], []
            eff_source = "team_prior"
        else:
            eff_source = xi_source

        ha_w = 0.0 if is_neutral else 0.5
        pw_h = (self.cfg.player_weight / float(len(h_list))) if h_list else 0.0
        pw_a = (self.cfg.player_weight / float(len(a_list))) if a_list else 0.0
        k_cmp = f"cmp:{comp}"
        kh = ["g:mu", "g:ha", k_cmp, f"ca:{ht}", f"cd:{at}"] + [f"pa:{p}" for p in h_list] + [f"pd:{p}" for p in a_list]
        vh = np.array([1.0, ha_w, 1.0, 1.0, -1.0] + [pw_h] * len(h_list) + [-pw_a] * len(a_list), dtype=np.float64)
        ka = ["g:mu", "g:ha", k_cmp, f"ca:{at}", f"cd:{ht}"] + [f"pa:{p}" for p in a_list] + [f"pd:{p}" for p in h_list]
        va = np.array([1.0, -ha_w, 1.0, 1.0, -1.0] + [pw_a] * len(a_list) + [-pw_h] * len(h_list), dtype=np.float64)

        mh_b, Ph_b = self.st_cr.peek_decayed(kh, cur_d, kappa_fn=self._kappa_cr, q_inf_fn=self._qinf_cr, init_mean_fn=self._init_cr)
        ma_b, Pa_b = self.st_cr.peek_decayed(ka, cur_d, kappa_fn=self._kappa_cr, q_inf_fn=self._qinf_cr, init_mean_fn=self._init_cr)

        tm_h_off = tm_a_off = 0.0
        if self.tm_cfg.any_active:
            if not team_prior:
                h_offs = [self._player_offsets(p, cur_d, ht, comp, mutate=False) for p in h_list]
                a_offs = [self._player_offsets(p, cur_d, at, comp, mutate=False) for p in a_list]
                tm_h_off = pw_h * sum(x[0] for x in h_offs) - pw_a * sum(x[1] for x in a_offs)
                tm_a_off = pw_a * sum(x[0] for x in a_offs) - pw_h * sum(x[1] for x in h_offs)
            in_hc = (self._high_cov_comps is None) or (comp in self._high_cov_comps)
            if self.tm_cfg.use_squad_mv_offset and in_hc:
                c_ref = self.comp_logmv_sum[comp] / self.comp_logmv_cnt[comp] if self.comp_logmv_cnt[comp] >= 30 else 1.1
                h_smv = (self.club_logmv_ema[ht] - c_ref) if self.club_logmv_cnt[ht] >= 10 else 0.0
                a_smv = (self.club_logmv_ema[at] - c_ref) if self.club_logmv_cnt[at] >= 10 else 0.0
                tm_h_off += self.tm_cfg.beta_squad_mv_att * h_smv - self.tm_cfg.beta_squad_mv_def * a_smv
                tm_a_off += self.tm_cfg.beta_squad_mv_att * a_smv - self.tm_cfg.beta_squad_mv_def * h_smv

        eh_tot = float(np.clip(float(vh @ mh_b) + tm_h_off, -3.5, 2.8))
        ea_tot = float(np.clip(float(va @ ma_b) + tm_a_off, -3.5, 2.8))
        var_h = float(max(1e-6, vh @ Ph_b @ vh))
        var_a = float(max(1e-6, va @ Pa_b @ va))

        exp_dur = self._expected_duration(comp)
        dur_mult = 1.0 if self.cfg.normalize_stoppage_clock else (exp_dur / 90.0)
        lam_h_xg = math.exp(eh_tot) * dur_mult
        lam_a_xg = math.exp(ea_tot) * dur_mult

        cv_h = cv_a = 0.0
        if self.st_cv is not None:
            k_cv_h = ["cv:mu", f"cva:{ht}", f"cvd:{at}"] + [f"cvpa:{p}" for p in h_list] + [f"cvpd:{p}" for p in a_list]
            k_cv_a = ["cv:mu", f"cva:{at}", f"cvd:{ht}"] + [f"cvpa:{p}" for p in a_list] + [f"cvpd:{p}" for p in h_list]
            mch, _ = self.st_cv.peek_decayed(k_cv_h, cur_d, kappa_fn=self._kappa_cv, q_inf_fn=self._qinf_cv, init_mean_fn=lambda _: 0.0)
            mca, _ = self.st_cv.peek_decayed(k_cv_a, cur_d, kappa_fn=self._kappa_cv, q_inf_fn=self._qinf_cv, init_mean_fn=lambda _: 0.0)
            p_cv_h = (self.cfg.conv_player_weight * (float(mch[3 : 3 + len(h_list)].mean()) - float(mch[3 + len(h_list) :].mean()))) if h_list and a_list else 0.0
            p_cv_a = (self.cfg.conv_player_weight * (float(mca[3 : 3 + len(a_list)].mean()) - float(mca[3 + len(a_list) :].mean()))) if h_list and a_list else 0.0
            cv_h = float(np.clip(float(mch[0] + mch[1] - mch[2]) + p_cv_h, -0.8, 0.8))
            cv_a = float(np.clip(float(mca[0] + mca[1] - mca[2]) + p_cv_a, -0.8, 0.8))

        lam_h_g = float(np.clip(lam_h_xg * math.exp(cv_h * self.cfg.conv_rate_scale), 0.06, 7.5))
        lam_a_g = float(np.clip(lam_a_xg * math.exp(cv_a * self.cfg.conv_rate_scale), 0.06, 7.5))
        grid = dixon_coles_grid(lam_h_g, lam_a_g, rho=self.cfg.rho_dc)
        summary = summarize_score_grid(grid)
        return {
            "xi_source": eff_source,
            "home_win": summary["home_win"],
            "draw": summary["draw"],
            "away_win": summary["away_win"],
            "home_goals": lam_h_g,
            "away_goals": lam_a_g,
            "home_xg": lam_h_xg,
            "away_xg": lam_a_xg,
            "epistemic_sd_home": math.sqrt(var_h),
            "epistemic_sd_away": math.sqrt(var_a),
            "rho_dc": self.cfg.rho_dc,
            "likely_home": summary["likely_home"],
            "likely_away": summary["likely_away"],
            "grid": grid,
        }

    def predict_j2_probable_mixture(
        self,
        home_team_id: int | str,
        away_team_id: int | str,
        competition_key: int | str,
        match_date: date | str,
        home_candidates: list[dict[str, Any]],
        away_candidates: list[dict[str, Any]],
        match_seed_key: str,
        *,
        k_samples: int = 16,
        is_neutral: bool = False,
    ) -> dict[str, Any]:
        """J-2 K-sample Gumbel-top-k probable-XI Monte Carlo scoreline mixture."""
        if not home_candidates or not away_candidates:
            return self.predict_match(
                home_team_id, away_team_id, competition_key, match_date,
                is_neutral=is_neutral, xi_source="team_prior",
            )
        h_pids = [str(c["player_id"]) for c in home_candidates]
        h_gks = [bool(c.get("is_gk", False)) for c in home_candidates]
        h_probs = np.array([float(c.get("start_prob", 0.5)) for c in home_candidates], dtype=np.float64)
        a_pids = [str(c["player_id"]) for c in away_candidates]
        a_gks = [bool(c.get("is_gk", False)) for c in away_candidates]
        a_probs = np.array([float(c.get("start_prob", 0.5)) for c in away_candidates], dtype=np.float64)

        h_xis = sample_valid_xis(h_pids, h_gks, h_probs, f"{match_seed_key}:H", k_samples=k_samples)
        a_xis = sample_valid_xis(a_pids, a_gks, a_probs, f"{match_seed_key}:A", k_samples=k_samples)

        mix_grid = np.zeros((MAX_GOALS + 1, MAX_GOALS + 1), dtype=np.float64)
        hg_vals, ag_vals, hxg_vals, axg_vals = [], [], [], []
        sd_h_vals, sd_a_vals = [], []
        for hx, ax in zip(h_xis, a_xis):
            pred = self.predict_match(
                home_team_id, away_team_id, competition_key, match_date,
                home_xi=hx, away_xi=ax, is_neutral=is_neutral, xi_source="probable",
            )
            mix_grid += pred["grid"]
            hg_vals.append(pred["home_goals"])
            ag_vals.append(pred["away_goals"])
            hxg_vals.append(pred["home_xg"])
            axg_vals.append(pred["away_xg"])
            sd_h_vals.append(pred["epistemic_sd_home"])
            sd_a_vals.append(pred["epistemic_sd_away"])

        mix_grid /= float(len(h_xis))
        summary = summarize_score_grid(mix_grid)
        # Total uncertainty combines within-XI epistemic variance and across-XI lineup uncertainty (law of total variance)
        mean_hg, mean_ag = float(np.mean(hg_vals)), float(np.mean(ag_vals))
        ep_var_h = float(np.mean(np.square(sd_h_vals))) + float(np.var(np.log(np.maximum(0.05, hxg_vals))))
        ep_var_a = float(np.mean(np.square(sd_a_vals))) + float(np.var(np.log(np.maximum(0.05, axg_vals))))
        return {
            "xi_source": "probable",
            "home_win": summary["home_win"],
            "draw": summary["draw"],
            "away_win": summary["away_win"],
            "home_goals": mean_hg,
            "away_goals": mean_ag,
            "home_xg": float(np.mean(hxg_vals)),
            "away_xg": float(np.mean(axg_vals)),
            "epistemic_sd_home": math.sqrt(max(1e-6, ep_var_h)),
            "epistemic_sd_away": math.sqrt(max(1e-6, ep_var_a)),
            "rho_dc": self.cfg.rho_dc,
            "likely_home": summary["likely_home"],
            "likely_away": summary["likely_away"],
            "k_samples": len(h_xis),
            "grid": mix_grid,
        }

    def simulate_counterfactual_swap(
        self,
        home_team_id: int | str,
        away_team_id: int | str,
        competition_key: int | str,
        match_date: date | str,
        home_xi: list[int | str],
        away_xi: list[int | str],
        *,
        side: str,
        out_player_id: int | str,
        in_player_id: int | str,
        is_neutral: bool = False,
    ) -> dict[str, Any]:
        """<5 ms 'Et si...' counterfactual simulator swapping one player in a match XI."""
        if side not in ("home", "away"):
            raise ValueError("side must be 'home' or 'away'")
        base = self.predict_match(
            home_team_id, away_team_id, competition_key, match_date,
            home_xi=home_xi, away_xi=away_xi, is_neutral=is_neutral, xi_source="confirmed",
        )
        new_h = [str(p) for p in home_xi]
        new_a = [str(p) for p in away_xi]
        out_s, in_s = str(out_player_id), str(in_player_id)
        target = new_h if side == "home" else new_a
        if out_s not in target:
            raise ValueError(f"Player {out_s} not found in {side}_xi")
        target[target.index(out_s)] = in_s

        cf = self.predict_match(
            home_team_id, away_team_id, competition_key, match_date,
            home_xi=new_h, away_xi=new_a, is_neutral=is_neutral, xi_source="confirmed",
        )
        if side == "home":
            base_xpts = 3.0 * base["home_win"] + base["draw"]
            cf_xpts = 3.0 * cf["home_win"] + cf["draw"]
            delta_win = cf["home_win"] - base["home_win"]
            delta_xg_for = cf["home_xg"] - base["home_xg"]
            delta_xg_against = cf["away_xg"] - base["away_xg"]
        else:
            base_xpts = 3.0 * base["away_win"] + base["draw"]
            cf_xpts = 3.0 * cf["away_win"] + cf["draw"]
            delta_win = cf["away_win"] - base["away_win"]
            delta_xg_for = cf["away_xg"] - base["away_xg"]
            delta_xg_against = cf["home_xg"] - base["home_xg"]

        return {
            "side": side,
            "out_player_id": out_s,
            "in_player_id": in_s,
            "baseline": {k: v for k, v in base.items() if k != "grid"},
            "counterfactual": {k: v for k, v in cf.items() if k != "grid"},
            "delta_xpts": cf_xpts - base_xpts,
            "delta_win_prob": delta_win,
            "delta_xg_for": delta_xg_for,
            "delta_xg_against": delta_xg_against,
        }


# ---------------------------------------------------------------------------
# 6. PostgreSQL Shadow Pipeline (Partition-Pruned Reads + IS DISTINCT FROM Upserts)
# ---------------------------------------------------------------------------


def load_training_matches(conn, seasons: list[int]) -> list[dict[str, Any]]:
    """Load finished club matches with partition-pruned lineups, events, and shots (W3 compliant)."""
    if not seasons:
        return []
    season_list = sorted({int(s) for s in seasons})
    match_rows = conn.execute(
        """SELECT m.id, m.season_id, cs.competition_id, m.match_date,
                  coalesce(th.merged_into, m.home_team_id) AS home_team_id,
                  coalesce(ta.merged_into, m.away_team_id) AS away_team_id,
                  coalesce(m.home_score_90, m.home_score, 0) AS home_goals,
                  coalesce(m.away_score_90, m.away_score, 0) AS away_goals,
                  coalesce(m.is_neutral, false) AS is_neutral,
                  coalesce(mc.shots = 'ok', false) AS shots_ok
           FROM core.matches m
           JOIN core.competition_seasons cs ON cs.id = m.competition_season_id
             AND cs.archive_key IS NULL
           JOIN core.teams th ON th.id = m.home_team_id
           JOIN core.teams ta ON ta.id = m.away_team_id
           LEFT JOIN core.match_coverage mc ON mc.season_id = m.season_id AND mc.match_id = m.id
           WHERE m.season_id = ANY(%s::smallint[])
             AND m.status = 'finished'
             AND m.match_date IS NOT NULL
             AND m.home_team_id IS NOT NULL
             AND m.away_team_id IS NOT NULL
           ORDER BY m.match_date, m.id""",
        (season_list,),
    ).fetchall()
    if not match_rows:
        return []

    by_mid: dict[int, dict[str, Any]] = {}
    match_ids: list[int] = []
    for mid, sid, cid, mdate, ht, at, hg, ag, is_neut, shots_ok in match_rows:
        match_ids.append(mid)
        by_mid[mid] = {
            "match_id": mid,
            "season_id": int(sid),
            "competition": str(cid),
            "match_date": mdate.isoformat(),
            "home_team_id": int(ht),
            "away_team_id": int(at),
            "home_goals": int(hg),
            "away_goals": int(ag),
            "is_neutral": bool(is_neut),
            "_shots_ok": bool(shots_ok),
            "h_starters": [],
            "a_starters": [],
            "h_subs": [],
            "a_subs": [],
            "_events": [],
            "_shots": [],
        }

    # Partition-pruned core.lineup_players scan
    for mid, tid, pid, is_starter in conn.execute(
        """SELECT lp.match_id,
                  coalesce(t.merged_into, lp.team_id) AS team_id,
                  coalesce(p.merged_into, lp.player_id) AS player_id,
                  coalesce(lp.is_starter, false) AS is_starter
           FROM core.lineup_players lp
           JOIN core.players p ON p.id = lp.player_id
           LEFT JOIN core.teams t ON t.id = lp.team_id
           WHERE lp.season_id = ANY(%s::smallint[])
             AND lp.match_id = ANY(%s::integer[])
           ORDER BY lp.match_id, lp.player_id""",
        (season_list, match_ids),
    ).fetchall():
        rec = by_mid.get(mid)
        if rec is None:
            continue
        p_s = str(pid)
        if tid == rec["home_team_id"]:
            (rec["h_starters"] if is_starter else rec["h_subs"]).append(p_s)
        elif tid == rec["away_team_id"]:
            (rec["a_starters"] if is_starter else rec["a_subs"]).append(p_s)

    # Partition-pruned core.match_events scan (substitutions + red cards only)
    for mid, tid, etype, minute, m_add, period, pid, rel_pid in conn.execute(
        """SELECT e.match_id,
                  coalesce(t.merged_into, e.team_id) AS team_id,
                  e.event_type::text, e.minute, e.minute_added, e.period::text,
                  coalesce(p1.merged_into, e.player_id) AS player_id,
                  coalesce(p2.merged_into, e.related_player_id) AS related_player_id
           FROM core.match_events e
           LEFT JOIN core.teams t ON t.id = e.team_id
           LEFT JOIN core.players p1 ON p1.id = e.player_id
           LEFT JOIN core.players p2 ON p2.id = e.related_player_id
           WHERE e.season_id = ANY(%s::smallint[])
             AND e.match_id = ANY(%s::integer[])
             AND e.event_type IN ('substitution', 'red_card')
           ORDER BY e.match_id, e.seq""",
        (season_list, match_ids),
    ).fetchall():
        rec = by_mid.get(mid)
        if rec is not None:
            rec["_events"].append({
                "team_id": tid,
                "event_type": etype,
                "minute": minute,
                "minute_added": m_add,
                "period": period,
                "player_id": pid,
                "related_player_id": rel_pid,
            })

    # Partition-pruned core.shots scan (preserve NULL xG so missing coverage is never fabricated as 0.0)
    for mid, tid, minute, m_add, period, xg_val, is_og in conn.execute(
        """SELECT s.match_id,
                  coalesce(t.merged_into, s.team_id) AS team_id,
                  s.minute, s.minute_added, s.period::text,
                  coalesce(s.xg, v.xg)::float8 AS xg_val,
                  coalesce(s.is_own_goal, false)
           FROM core.shots s
           LEFT JOIN core.teams t ON t.id = s.team_id
           LEFT JOIN agg.shot_xg v ON v.season_id = s.season_id AND v.match_id = s.match_id AND v.shot_no = s.shot_no
           WHERE s.season_id = ANY(%s::smallint[])
             AND s.match_id = ANY(%s::integer[])
           ORDER BY s.match_id, s.shot_no""",
        (season_list, match_ids),
    ).fetchall():
        rec = by_mid.get(mid)
        if rec is not None:
            rec["_shots"].append({
                "team_id": tid,
                "minute": minute,
                "minute_added": m_add,
                "period": period,
                "xg": xg_val,
                "is_own_goal": is_og,
            })

    out: list[dict[str, Any]] = []
    for mid in match_ids:
        rec = by_mid[mid]
        shots_ok = rec.pop("_shots_ok")
        shots_raw = rec.pop("_shots")
        non_og_shots = [sh for sh in shots_raw if not sh["is_own_goal"] and sh["period"] not in ("extra_time", "penalties")]
        has_xg = any(sh["xg"] is not None for sh in non_og_shots) or (shots_ok and not non_og_shots)
        rec["has_xg_coverage"] = bool(has_xg)
        rec["stints"] = build_match_stints(
            rec["home_team_id"], rec["away_team_id"],
            rec["h_starters"], rec["a_starters"],
            rec.pop("_events"), shots_raw,
            has_xg_coverage=bool(has_xg),
            fallback_home_goals=rec["home_goals"],
            fallback_away_goals=rec["away_goals"],
        )
        out.append(rec)
    return out


def load_tm_players(conn, player_ids: list[int]) -> dict[str, dict[str, Any]]:
    """Load strictly dated Transfermarkt valuations, injuries, and DOBs for canonical player IDs."""
    if not player_ids:
        return {}
    pids = sorted({int(p) for p in player_ids})
    out: dict[str, dict[str, Any]] = {str(p): {"dob": None, "valuations": [], "injuries": []} for p in pids}

    for pid, dob in conn.execute(
        "SELECT id, birth_date FROM core.players WHERE id = ANY(%s::integer[]) AND birth_date IS NOT NULL",
        (pids,),
    ).fetchall():
        out[str(pid)]["dob"] = dob.isoformat()

    for pid, vdate, val in conn.execute(
        """SELECT coalesce(p.merged_into, v.player_id) AS pid, v.valued_at, v.value_eur
           FROM core.player_market_values v
           JOIN core.players p ON p.id = v.player_id
           WHERE coalesce(p.merged_into, v.player_id) = ANY(%s::integer[])
             AND v.valued_at IS NOT NULL AND v.value_eur > 0
           ORDER BY 1, 2""",
        (pids,),
    ).fetchall():
        rec = out.get(str(pid))
        if rec is not None:
            rec["valuations"].append((vdate.isoformat(), float(val)))

    for pid, sdate, edate, label in conn.execute(
        """SELECT coalesce(p.merged_into, i.player_id) AS pid, i.start_date, i.end_date, coalesce(i.label, i.kind::text, '')
           FROM core.player_injuries i
           JOIN core.players p ON p.id = i.player_id
           WHERE coalesce(p.merged_into, i.player_id) = ANY(%s::integer[])
             AND i.start_date IS NOT NULL
           ORDER BY 1, 2""",
        (pids,),
    ).fetchall():
        rec = out.get(str(pid))
        if rec is not None:
            rec["injuries"].append((sdate.isoformat(), edate.isoformat() if edate else None, str(label)))
    return out


def _top_neighbors_json(st_cr: SparseBlockOUState, pid: str, limit: int = 8) -> str:
    nbs = st_cr.cov.get(f"pa:{pid}") or {}
    if not nbs:
        return "{}"
    top = sorted(nbs.items(), key=lambda kv: -abs(kv[1]))[:limit]
    return json.dumps({k: round(float(v), 6) for k, v in top}, separators=(",", ":"))


def refresh_shadow(
    conn,
    seasons: list[int],
    *,
    config: CTTHSSMConfig | None = None,
    tm_config: TMOffsetConfig | None = None,
    upcoming_horizon_days: int = 14,
    k_probable_samples: int = 16,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Run full CT-THSSM v3.1 + NeighborProp shadow pass and persist sidecar states + v5 forecasts.

    Strictly shadow: writes ONLY to `agg.ctthssm_*`, `agg.match_forecast_v5`, and `agg.match_forecast_v5_log`.
    Every recurring upsert guards writes with `IS DISTINCT FROM` (W2) to prevent MVCC bloat.
    """
    from psycopg.types.json import Jsonb

    now_utc = now or datetime.now(timezone.utc)
    cfg = config or CTTHSSMConfig()
    tm_cfg = tm_config or TMOffsetConfig()
    engine = CTTHSSMEngine(cfg, tm_cfg)

    matches = load_training_matches(conn, seasons)
    seen_pids: set[int] = set()
    for m in matches:
        for p in (*m["h_starters"], *m["a_starters"], *m["h_subs"], *m["a_subs"]):
            if p.isdigit():
                seen_pids.add(int(p))
    tm_players = load_tm_players(conn, sorted(seen_pids)) if (seen_pids and tm_cfg.any_active) else {}
    fit_res = engine.fit_chronological(matches, tm_players=tm_players)

    season_list = sorted({int(s) for s in seasons})
    horizon_end = now_utc + timedelta(days=int(upcoming_horizon_days))
    upcoming = conn.execute(
        """SELECT m.id, m.season_id, cs.competition_id,
                  coalesce(m.kickoff_at, m.match_date::timestamp AT TIME ZONE 'UTC') AS kickoff_at,
                  coalesce(m.match_date, (m.kickoff_at AT TIME ZONE 'UTC')::date) AS match_date,
                  coalesce(th.merged_into, m.home_team_id) AS home_team_id,
                  coalesce(ta.merged_into, m.away_team_id) AS away_team_id,
                  coalesce(m.is_neutral, false) AS is_neutral
           FROM core.matches m
           JOIN core.competition_seasons cs ON cs.id = m.competition_season_id
             AND cs.archive_key IS NULL
           JOIN core.teams th ON th.id = m.home_team_id
           JOIN core.teams ta ON ta.id = m.away_team_id
           WHERE m.season_id = ANY(%s::smallint[])
             AND m.status = 'not_started'
             AND coalesce(m.kickoff_at, m.match_date::timestamp AT TIME ZONE 'UTC') > %s
             AND coalesce(m.kickoff_at, m.match_date::timestamp AT TIME ZONE 'UTC') <= %s
           ORDER BY 4, 1""",
        (season_list, now_utc, horizon_end),
    ).fetchall()

    up_mids = [r[0] for r in upcoming]
    confirmed_xis: dict[tuple[int, int], list[str]] = defaultdict(list)
    probable_cands: dict[tuple[int, int], list[dict[str, Any]]] = defaultdict(list)
    probable_absent: dict[tuple[int, int], set[str]] = defaultdict(set)
    if up_mids:
        for mid, tid, pid in conn.execute(
            """SELECT lp.match_id,
                      coalesce(t.merged_into, lp.team_id) AS team_id,
                      coalesce(p.merged_into, lp.player_id) AS player_id
               FROM core.lineup_players lp
               JOIN core.players p ON p.id = lp.player_id
               LEFT JOIN core.teams t ON t.id = lp.team_id
               WHERE lp.season_id = ANY(%s::smallint[])
                 AND lp.match_id = ANY(%s::integer[])
                 AND lp.is_starter IS TRUE
               ORDER BY lp.match_id, lp.player_id""",
            (season_list, up_mids),
        ).fetchall():
            confirmed_xis[(mid, tid)].append(str(pid))

        for mid, tid, pid, role_kind, pos_id, share in conn.execute(
            """SELECT mp.match_id,
                      coalesce(t.merged_into, mp.team_id) AS team_id,
                      coalesce(p.merged_into, mp.player_id) AS player_id,
                      mp.role,
                      coalesce(mp.position_id, p.position_id) AS pos_id,
                      coalesce(mp.share, 0.5)::float8
               FROM agg.match_probable_lineup_players mp
               JOIN core.players p ON p.id = mp.player_id
               LEFT JOIN core.teams t ON t.id = mp.team_id
               WHERE mp.match_id = ANY(%s::integer[])
                 AND mp.role IN ('starter', 'absent')
               ORDER BY mp.match_id, mp.team_id, mp.ord""",
            (up_mids,),
        ).fetchall():
            if role_kind == "absent":
                probable_absent[(mid, tid)].add(str(pid))
            else:
                probable_cands[(mid, tid)].append({
                    "player_id": str(pid),
                    "is_gk": pos_id == 1,
                    "start_prob": max(0.05, min(0.95, float(share))),
                })

        # Enrich probable-XI candidate pool with active non-absent squad alternatives so K=16 Gumbel-top-k
        # samples genuine lineup uncertainty rather than repeating the exact same 11 players.
        if probable_cands:
            now_day = (now_utc.date() - engine.epoch).days
            squad_by_team: dict[str, list[str]] = defaultdict(list)
            alt_int_ids: set[int] = set()
            for p_str, club_str in engine.p_last_club.items():
                last_d = engine.p_last_squad_day.get(p_str)
                if last_d is not None and (now_day - last_d) <= 90:
                    squad_by_team[club_str].append(p_str)
                    if p_str.isdigit():
                        alt_int_ids.add(int(p_str))
            gk_ids: set[str] = set()
            if alt_int_ids:
                for (gpid,) in conn.execute(
                    "SELECT id FROM core.players WHERE id = ANY(%s::integer[]) AND position_id = 1",
                    (sorted(alt_int_ids),),
                ).fetchall():
                    gk_ids.add(str(gpid))
            for (mid, tid), cands in probable_cands.items():
                existing_p = {c["player_id"] for c in cands}
                absent_p = probable_absent.get((mid, tid), set())
                for alt_p in sorted(squad_by_team.get(str(tid), ())):
                    if alt_p in existing_p or alt_p in absent_p:
                        continue
                    cands.append({
                        "player_id": alt_p,
                        "is_gk": alt_p in gk_ids,
                        "start_prob": 0.15,
                    })

    config_payload = {"core": asdict(cfg), "tm_offsets": asdict(tm_cfg)}
    team_ids_seen = sorted({int(t) for t in engine.team_matches_seen if t.isdigit()})
    player_ids_seen = sorted(
        {int(p) for p in engine.p_appearances if p.isdigit()}
        | {int(k[3:]) for k in engine.st_cr.m if k.startswith("pa:") and k[3:].isdigit()}
    )

    with conn.transaction():
        # Reuse existing published run if state_hash & config are identical (zero MVCC churn on repeat!)
        existing = conn.execute(
            """SELECT id, state_hash, config_json FROM agg.ctthssm_runs
               WHERE version = %s AND status = 'published'
               ORDER BY id DESC LIMIT 1""",
            (MODEL_VERSION,),
        ).fetchone()
        same_run = (
            existing is not None
            and existing[1] == fit_res["state_hash"]
            and existing[2] == config_payload
        )
        if same_run:
            run_id = int(existing[0])
        else:
            conn.execute(
                "UPDATE agg.ctthssm_runs SET status = 'superseded' WHERE version = %s AND status = 'published'",
                (MODEL_VERSION,),
            )
            run_id = int(
                conn.execute(
                    """INSERT INTO agg.ctthssm_runs
                         (version, arm_name, status, as_of_date, config_json, rho_dc,
                          matches_processed, teams_tracked, players_tracked, state_hash, started_at, finished_at)
                       VALUES (%s, %s, 'published', %s, %s, %s, %s, %s, %s, %s, %s, clock_timestamp())
                       RETURNING id""",
                    (
                        MODEL_VERSION,
                        tm_cfg.arm_name,
                        engine.as_of_date,
                        Jsonb(config_payload),
                        cfg.rho_dc,
                        engine.matches_processed,
                        len(team_ids_seen),
                        len(player_ids_seen),
                        fit_res["state_hash"],
                        now_utc,
                    ),
                ).fetchone()[0]
            )
            if team_ids_seen:
                team_rows = []
                for tid in team_ids_seen:
                    ts = str(tid)
                    lmd = engine.epoch + timedelta(days=engine.team_last_match_day[ts]) if ts in engine.team_last_match_day else None
                    team_rows.append((
                        run_id,
                        tid,
                        float(engine.st_cr.m.get(f"ca:{ts}", 0.0)),
                        float(engine.st_cr.m.get(f"cd:{ts}", 0.0)),
                        math.sqrt(max(1e-10, float(engine.st_cr.v.get(f"ca:{ts}", cfg.q_inf_club)))),
                        math.sqrt(max(1e-10, float(engine.st_cr.v.get(f"cd:{ts}", cfg.q_inf_club)))),
                        float(engine.st_cv.m.get(f"cva:{ts}", 0.0)) if engine.st_cv else 0.0,
                        float(engine.st_cv.m.get(f"cvd:{ts}", 0.0)) if engine.st_cv else 0.0,
                        lmd,
                        int(engine.team_matches_seen[ts]),
                    ))
                with conn.cursor() as cur:
                    cur.executemany(
                        """INSERT INTO agg.ctthssm_team_states AS t
                             (run_id, team_id, mu_off, mu_def, sd_off, sd_def, cv_off, cv_def, last_match_date, matches_seen)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                           ON CONFLICT (run_id, team_id) DO UPDATE SET
                             mu_off = EXCLUDED.mu_off, mu_def = EXCLUDED.mu_def,
                             sd_off = EXCLUDED.sd_off, sd_def = EXCLUDED.sd_def,
                             cv_off = EXCLUDED.cv_off, cv_def = EXCLUDED.cv_def,
                             last_match_date = EXCLUDED.last_match_date, matches_seen = EXCLUDED.matches_seen,
                             updated_at = now()
                           WHERE t.mu_off IS DISTINCT FROM EXCLUDED.mu_off
                              OR t.mu_def IS DISTINCT FROM EXCLUDED.mu_def
                              OR t.sd_off IS DISTINCT FROM EXCLUDED.sd_off
                              OR t.sd_def IS DISTINCT FROM EXCLUDED.sd_def
                              OR t.cv_off IS DISTINCT FROM EXCLUDED.cv_off
                              OR t.cv_def IS DISTINCT FROM EXCLUDED.cv_def
                              OR t.matches_seen IS DISTINCT FROM EXCLUDED.matches_seen""",
                        team_rows,
                    )
            if player_ids_seen:
                player_rows = []
                for pid in player_ids_seen:
                    ps = str(pid)
                    lt_raw = engine.p_last_club.get(ps)
                    lt_id = int(lt_raw) if (lt_raw and lt_raw.isdigit()) else None
                    lsd = engine.epoch + timedelta(days=engine.p_last_squad_day[ps]) if ps in engine.p_last_squad_day else None
                    player_rows.append((
                        run_id,
                        pid,
                        lt_id,
                        float(engine.st_cr.m.get(f"pa:{ps}", 0.0)),
                        float(engine.st_cr.m.get(f"pd:{ps}", 0.0)),
                        math.sqrt(max(1e-10, float(engine.st_cr.v.get(f"pa:{ps}", cfg.q_inf_player)))),
                        math.sqrt(max(1e-10, float(engine.st_cr.v.get(f"pd:{ps}", cfg.q_inf_player)))),
                        float(engine.st_cv.m.get(f"cvpa:{ps}", 0.0)) if engine.st_cv else 0.0,
                        float(engine.st_cv.m.get(f"cvpd:{ps}", 0.0)) if engine.st_cv else 0.0,
                        float(engine.frozen_z_mv.get(ps, 0.0)),
                        int(engine.p_appearances[ps]),
                        lsd,
                        _top_neighbors_json(engine.st_cr, ps),
                    ))
                with conn.cursor() as cur:
                    cur.executemany(
                        """INSERT INTO agg.ctthssm_player_states AS p
                             (run_id, player_id, last_team_id, mu_off, mu_def, sd_off, sd_def,
                              cv_off, cv_def, frozen_z_mv, appearances, last_squad_date, top_neighbors)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
                           ON CONFLICT (run_id, player_id) DO UPDATE SET
                             last_team_id = EXCLUDED.last_team_id,
                             mu_off = EXCLUDED.mu_off, mu_def = EXCLUDED.mu_def,
                             sd_off = EXCLUDED.sd_off, sd_def = EXCLUDED.sd_def,
                             cv_off = EXCLUDED.cv_off, cv_def = EXCLUDED.cv_def,
                             frozen_z_mv = EXCLUDED.frozen_z_mv, appearances = EXCLUDED.appearances,
                             last_squad_date = EXCLUDED.last_squad_date, top_neighbors = EXCLUDED.top_neighbors,
                             updated_at = now()
                           WHERE p.mu_off IS DISTINCT FROM EXCLUDED.mu_off
                              OR p.mu_def IS DISTINCT FROM EXCLUDED.mu_def
                              OR p.sd_off IS DISTINCT FROM EXCLUDED.sd_off
                              OR p.sd_def IS DISTINCT FROM EXCLUDED.sd_def
                              OR p.appearances IS DISTINCT FROM EXCLUDED.appearances
                              OR p.last_team_id IS DISTINCT FROM EXCLUDED.last_team_id""",
                        player_rows,
                    )

        # Predict & persist upcoming shadow forecasts (confirmed XI > probable mixture > team prior)
        forecast_rows = []
        log_rows = []
        for mid, sid, cid, kickoff_at, mdate, ht, at, is_neut in upcoming:
            h_conf = confirmed_xis.get((mid, ht), [])
            a_conf = confirmed_xis.get((mid, at), [])
            if len(h_conf) >= 7 and len(a_conf) >= 7:
                pred = engine.predict_match(
                    ht, at, cid, mdate,
                    home_xi=h_conf, away_xi=a_conf, is_neutral=bool(is_neut), xi_source="confirmed",
                )
            elif probable_cands.get((mid, ht)) and probable_cands.get((mid, at)):
                pred = engine.predict_j2_probable_mixture(
                    ht, at, cid, mdate,
                    probable_cands[(mid, ht)], probable_cands[(mid, at)],
                    match_seed_key=f"ctthssm:{mid}:{mdate}",
                    k_samples=k_probable_samples,
                    is_neutral=bool(is_neut),
                )
            else:
                pred = engine.predict_match(ht, at, cid, mdate, is_neutral=bool(is_neut), xi_source="team_prior")

            forecast_rows.append((
                int(sid),
                int(mid),
                pred["xi_source"],
                round(float(pred["home_win"]), 6),
                round(float(pred["draw"]), 6),
                round(float(pred["away_win"]), 6),
                round(float(pred["home_goals"]), 6),
                round(float(pred["away_goals"]), 6),
                round(float(pred["home_xg"]), 6),
                round(float(pred["away_xg"]), 6),
                round(float(pred["epistemic_sd_home"]), 6),
                round(float(pred["epistemic_sd_away"]), 6),
                round(float(pred["rho_dc"]), 6),
                int(pred["likely_home"]),
                int(pred["likely_away"]),
                MODEL_VERSION,
                tm_cfg.arm_name,
                run_id,
                now_utc,
            ))
            if kickoff_at > now_utc:
                log_rows.append((*forecast_rows[-1][:-1], kickoff_at, now_utc, now_utc))

        if forecast_rows:
            with conn.cursor() as cur:
                cur.executemany(
                    """INSERT INTO agg.match_forecast_v5 AS f
                         (season_id, match_id, xi_source, home_win, draw, away_win,
                          home_goals, away_goals, home_xg, away_xg,
                          epistemic_sd_home, epistemic_sd_away, rho_dc,
                          likely_home, likely_away, model_version, arm_name, run_id, computed_at)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                       ON CONFLICT (season_id, match_id, xi_source) DO UPDATE SET
                         home_win = EXCLUDED.home_win, draw = EXCLUDED.draw, away_win = EXCLUDED.away_win,
                         home_goals = EXCLUDED.home_goals, away_goals = EXCLUDED.away_goals,
                         home_xg = EXCLUDED.home_xg, away_xg = EXCLUDED.away_xg,
                         epistemic_sd_home = EXCLUDED.epistemic_sd_home,
                         epistemic_sd_away = EXCLUDED.epistemic_sd_away,
                         rho_dc = EXCLUDED.rho_dc,
                         likely_home = EXCLUDED.likely_home, likely_away = EXCLUDED.likely_away,
                         model_version = EXCLUDED.model_version, arm_name = EXCLUDED.arm_name,
                         run_id = EXCLUDED.run_id, computed_at = EXCLUDED.computed_at
                       WHERE (f.home_win, f.draw, f.away_win, f.home_goals, f.away_goals,
                              f.home_xg, f.away_xg, f.epistemic_sd_home, f.epistemic_sd_away,
                              f.rho_dc, f.likely_home, f.likely_away, f.model_version, f.arm_name, f.run_id)
                          IS DISTINCT FROM
                             (EXCLUDED.home_win, EXCLUDED.draw, EXCLUDED.away_win, EXCLUDED.home_goals, EXCLUDED.away_goals,
                              EXCLUDED.home_xg, EXCLUDED.away_xg, EXCLUDED.epistemic_sd_home, EXCLUDED.epistemic_sd_away,
                              EXCLUDED.rho_dc, EXCLUDED.likely_home, EXCLUDED.likely_away, EXCLUDED.model_version, EXCLUDED.arm_name, EXCLUDED.run_id)""",
                    forecast_rows,
                )

        if log_rows:
            with conn.cursor() as cur:
                cur.executemany(
                    """INSERT INTO agg.match_forecast_v5_log AS l
                         (season_id, match_id, xi_source, home_win, draw, away_win,
                          home_goals, away_goals, home_xg, away_xg,
                          epistemic_sd_home, epistemic_sd_away, rho_dc,
                          likely_home, likely_away, model_version, arm_name, run_id,
                          kickoff_at, first_computed_at, computed_at)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                       ON CONFLICT (season_id, match_id, xi_source) DO UPDATE SET
                         home_win = EXCLUDED.home_win, draw = EXCLUDED.draw, away_win = EXCLUDED.away_win,
                         home_goals = EXCLUDED.home_goals, away_goals = EXCLUDED.away_goals,
                         home_xg = EXCLUDED.home_xg, away_xg = EXCLUDED.away_xg,
                         epistemic_sd_home = EXCLUDED.epistemic_sd_home,
                         epistemic_sd_away = EXCLUDED.epistemic_sd_away,
                         rho_dc = EXCLUDED.rho_dc,
                         likely_home = EXCLUDED.likely_home, likely_away = EXCLUDED.likely_away,
                         model_version = EXCLUDED.model_version, arm_name = EXCLUDED.arm_name,
                         run_id = EXCLUDED.run_id, kickoff_at = EXCLUDED.kickoff_at,
                         computed_at = EXCLUDED.computed_at
                       WHERE (l.home_win, l.draw, l.away_win, l.home_goals, l.away_goals,
                              l.home_xg, l.away_xg, l.epistemic_sd_home, l.epistemic_sd_away,
                              l.rho_dc, l.likely_home, l.likely_away, l.model_version, l.arm_name, l.run_id, l.kickoff_at)
                          IS DISTINCT FROM
                             (EXCLUDED.home_win, EXCLUDED.draw, EXCLUDED.away_win, EXCLUDED.home_goals, EXCLUDED.away_goals,
                              EXCLUDED.home_xg, EXCLUDED.away_xg, EXCLUDED.epistemic_sd_home, EXCLUDED.epistemic_sd_away,
                              EXCLUDED.rho_dc, EXCLUDED.likely_home, EXCLUDED.likely_away, EXCLUDED.model_version, EXCLUDED.arm_name, EXCLUDED.run_id, EXCLUDED.kickoff_at)""",
                    log_rows,
                )

    return {
        "run_id": run_id,
        "reused_run": same_run,
        "matches_processed": engine.matches_processed,
        "teams_tracked": len(team_ids_seen),
        "players_tracked": len(player_ids_seen),
        "forecasts_written": len(forecast_rows),
        "state_hash": fit_res["state_hash"],
    }


def _outcome_metrics(p_h: float, p_d: float, p_a: float, hg: int, ag: int) -> tuple[float, float, float]:
    """Return `(log_loss, rps, brier)` for a single 1X2 prediction against `(hg, ag)`."""
    eps = 1e-6
    ph, pd, pa = max(eps, p_h), max(eps, p_d), max(eps, p_a)
    s = ph + pd + pa
    ph, pd, pa = ph / s, pd / s, pa / s
    if hg > ag:
        y = (1.0, 0.0, 0.0)
        ll = -math.log(ph)
    elif hg == ag:
        y = (0.0, 1.0, 0.0)
        ll = -math.log(pd)
    else:
        y = (0.0, 0.0, 1.0)
        ll = -math.log(pa)
    rps = 0.5 * ((ph - y[0]) ** 2 + ((ph + pd) - (y[0] + y[1])) ** 2)
    brier = (ph - y[0]) ** 2 + (pd - y[1]) ** 2 + (pa - y[2]) ** 2
    return ll, rps, brier


def compare_shadow_vs_v4(conn, *, xi_source: str | None = None, top_n: int = 20) -> dict[str, Any]:
    """Compare shadow `agg.match_forecast_v5_log` against live `agg.match_forecast_log` (forecast-v4)."""
    params: list[Any] = []
    xi_clause = ""
    if xi_source is not None:
        xi_clause = "AND v5.xi_source = %s"
        params.append(xi_source)
    rows = conn.execute(
        f"""SELECT v5.match_id, v5.season_id, v5.xi_source,
                   v5.home_win, v5.draw, v5.away_win, v5.home_goals, v5.away_goals,
                   v4.home_win, v4.draw, v4.away_win, v4.home_goals, v4.away_goals,
                   coalesce(m.home_score_90, m.home_score) AS home_score_reg,
                   coalesce(m.away_score_90, m.away_score) AS away_score_reg,
                   ht.name, at.name
            FROM agg.match_forecast_v5_log v5
            JOIN agg.match_forecast_log v4 ON v4.match_id = v5.match_id AND v4.season_id = v5.season_id
            JOIN core.matches m ON m.id = v5.match_id AND m.season_id = v5.season_id
            JOIN core.teams ht ON ht.id = m.home_team_id
            JOIN core.teams at ON at.id = m.away_team_id
            WHERE m.status = 'finished'
              AND coalesce(m.home_score_90, m.home_score) IS NOT NULL
              AND coalesce(m.away_score_90, m.away_score) IS NOT NULL
              {xi_clause}
            ORDER BY v5.kickoff_at DESC, v5.match_id DESC""",
        params,
    ).fetchall()
    if not rows:
        return {"matched_finished": 0, "v5": None, "v4": None, "delta_ll": None, "biggest_disagreements": []}

    ll5, rps5, br5 = [], [], []
    ll4, rps4, br4 = [], [], []
    disagreements = []
    for mid, sid, xsrc, h5, d5, a5, hg5, ag5, h4, d4, a4, hg4, ag4, hg, ag, hname, aname in rows:
        m5 = _outcome_metrics(h5, d5, a5, hg, ag)
        m4 = _outcome_metrics(h4, d4, a4, hg, ag)
        ll5.append(m5[0]); rps5.append(m5[1]); br5.append(m5[2])
        ll4.append(m4[0]); rps4.append(m4[1]); br4.append(m4[2])
        max_gap = max(abs(h5 - h4), abs(d5 - d4), abs(a5 - a4))
        disagreements.append({
            "match_id": mid,
            "season_id": sid,
            "xi_source": xsrc,
            "fixture": f"{hname} vs {aname}",
            "score": f"{hg}-{ag}",
            "v5_1x2": [round(float(h5), 4), round(float(d5), 4), round(float(a5), 4)],
            "v4_1x2": [round(float(h4), 4), round(float(d4), 4), round(float(a4), 4)],
            "max_prob_gap": round(float(max_gap), 4),
            "delta_ll": round(float(m5[0] - m4[0]), 5),
        })

    disagreements.sort(key=lambda r: -r["max_prob_gap"])
    mean_ll5, mean_ll4 = float(np.mean(ll5)), float(np.mean(ll4))
    return {
        "matched_finished": len(rows),
        "v5": {"log_loss": round(mean_ll5, 5), "rps": round(float(np.mean(rps5)), 5), "brier": round(float(np.mean(br5)), 5)},
        "v4": {"log_loss": round(mean_ll4, 5), "rps": round(float(np.mean(rps4)), 5), "brier": round(float(np.mean(br4)), 5)},
        "delta_ll": round(mean_ll5 - mean_ll4, 5),
        "biggest_disagreements": disagreements[: int(top_n)],
    }


def _main(argv: list[str] | None = None) -> int:
    from .store import connect

    parser = argparse.ArgumentParser(description="CT-THSSM v3.1 + NeighborProp shadow CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_ref = sub.add_parser("refresh", help="Run shadow CT-THSSM refresh into agg.ctthssm_* & agg.match_forecast_v5")
    p_ref.add_argument("--seasons", required=True, help="Comma-separated season_id list (e.g. 2024,2025,2026)")
    p_ref.add_argument("--config", default=None, help="Optional JSON config path for calibrated TM offsets")
    p_ref.add_argument("--horizon-days", type=int, default=14)
    p_cmp = sub.add_parser("compare", help="Compare shadow v5 vs live forecast-v4 on finished matches")
    p_cmp.add_argument("--xi-source", default=None)
    p_cmp.add_argument("--top", type=int, default=20)
    args = parser.parse_args(argv)

    with connect() as conn:
        if args.cmd == "refresh":
            seasons = [int(s.strip()) for s in args.seasons.split(",") if s.strip()]
            cfg, tm_cfg = load_config_from_json(args.config) if args.config else (None, None)
            out = refresh_shadow(conn, seasons, config=cfg, tm_config=tm_cfg, upcoming_horizon_days=args.horizon_days)
        else:
            out = compare_shadow_vs_v4(conn, xi_source=args.xi_source, top_n=args.top)
    print(json.dumps(out, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
