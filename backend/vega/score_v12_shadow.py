"""Lot D: Score Vega v12 shadow evaluator (zero-cliff, variance-preserving orthogonal innovation).

Locked Arbitrage #3 architecture (strictly zero double-counting & zero Opta/non-Opta cliff):
  1. Two strictly orthogonal, externally validated Model 1 + Model 2 signals:
       - Outfield (`n_spadl_actions >= 150` and `lem_vaep_eb_per_100 IS NOT NULL`):
           0.65 * z(LEM-VAEP SPADL EB) + 0.35 * z(CT-THSSM A0 `mu_off + mu_def`),
           covariance-normalized (`1 / sqrt(w^T R w)`).
           Strictly excludes Choice EB (`p = 0.559`), raw `epv_total`, separate PLR xG, and finishing
           residuals (zero double-counting with live Score Vega v11!).
       - Goalkeepers (`gk_fisher_info_linear >= 1.5` and `gk_theta_eb IS NOT NULL`):
           0.75 * z(PR #487 linear-Fisher PSxG `gk_theta_eb`) + 0.25 * z(CT-THSSM A0 `mu_def`),
           covariance-normalized.
  2. Zero-cliff, variance-preserving orthogonal innovation on top of live `own_v11` per `(universe, role_group)`:
       own_v12 = own_v11 + gamma * sigma_own * (comb_z - E_hat[comb_z | own_v11])
     where `E_hat[comb_z | own_v11]` is linear OLS over the covered group (`n_cov >= 5`).
     Algebraic guarantees:
       - mean(own_v12 - own_v11) == 0 identically on every covered cohort (zero cliff vs non-Opta leagues).
       - Cov(own_v11, innovation) == 0 identically.
       - Var(own_v12) >= Var(own_v11) identically (zero variance compression of covered players).
  3. Exact live `level.py` ranking parity:
       - Orders `rank_v12` and `position_rank_v12` strictly by `(-level_v12, player_id)` within each
         universe (matching `level.py:1123`), guaranteeing `rank_delta == 0` identically on all-fallback runs.
  4. Strictly SHADOW mode:
       - Writes ONLY to `agg.level_v12_shadow_runs` and `agg.player_level_v12_shadow`.
       - Never modifies `agg.player_level`, `agg.award_race`, `agg.league_levels`, or any `api.*` view.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from typing import Any

import numpy as np

from . import ctthssm, lem_sync, level

MODEL_VERSION = "score-vega-v12-shadow"
MIN_SPADL_ACTIONS = 150
MIN_GK_FISHER_INFO = 1.5
MIN_INNOVATION_COHORT = 5
INNOVATION_GAMMA = 0.35

OUTFIELD_WEIGHTS = (0.65, 0.35)  # (LEM-VAEP SPADL EB, CT-THSSM A0 mu_off + mu_def)
GK_WEIGHTS = (0.75, 0.25)        # (Linear-Fisher PSxG gk_theta_eb, CT-THSSM A0 mu_def)


def _score_from_level(lvl: float) -> float:
    """Exact Score Vega logistic transform (`level.score_from_level`)."""
    return float(level.score_from_level(lvl))


def _role_group(position: str) -> str:
    """Map exact v11 position (incl. attacking_midfielder & wide_midfielder) to v11 role family."""
    if position == level.GOALKEEPER:
        return level.GOALKEEPER
    return level.ROLE.get(position, position)


def _zscore_dict(values: dict[int, float], *, clip: float = 3.5) -> dict[int, float]:
    if not values:
        return {}
    arr = np.asarray(list(values.values()), dtype=np.float64)
    mu = float(np.mean(arr))
    sd = float(np.std(arr))
    if sd < 1e-9:
        return {k: 0.0 for k in values}
    return {k: float(np.clip((v - mu) / sd, -clip, clip)) for k, v in values.items()}


def _avg_ranks(vals: np.ndarray) -> np.ndarray:
    """Exact tie-aware average ranks in pure NumPy."""
    n = len(vals)
    order = np.argsort(vals, kind="mergesort")
    sorted_v = vals[order]
    ranks = np.empty(n, dtype=np.float64)
    i = 0
    while i < n:
        j = i + 1
        while j < n and sorted_v[j] == sorted_v[i]:
            j += 1
        avg_r = 0.5 * (i + j - 1)
        ranks[order[i:j]] = avg_r
        i = j
    return ranks


def _spearman_corr(a: list[float], b: list[float]) -> float | None:
    if len(a) < 3:
        return None
    ra = _avg_ranks(np.asarray(a, dtype=np.float64))
    rb = _avg_ranks(np.asarray(b, dtype=np.float64))
    if float(np.std(ra)) < 1e-12 or float(np.std(rb)) < 1e-12:
        return None
    return round(float(np.corrcoef(ra, rb)[0, 1]), 5)


def compute_shadow_v12_scores(
    live_rows: list[dict[str, Any]],
    lem_by_pid: dict[int, dict[str, Any]],
    ct_by_univ_pid: dict[tuple[str, int], dict[str, float]] | None = None,
    *,
    gamma: float = INNOVATION_GAMMA,
    min_spadl_actions: int = MIN_SPADL_ACTIONS,
    min_gk_fisher_info: float = MIN_GK_FISHER_INFO,
    min_innovation_cohort: int = MIN_INNOVATION_COHORT,
) -> tuple[list[dict[str, Any]], dict[str, float | None]]:
    """Pure computation of shadow `Score Vega v12` rows from live v11 + Lot B LEM-VAEP/PSxG + Lot A A0.

    Guaranteed algebraic invariants:
      - `choice_eb_per_100`, `epv_total`, `arrival_eb`, and `epv_def` are NEVER read.
      - On every covered `(universe, role_group)` with `n_cov >= min_innovation_cohort`:
          mean(own_v12 - own_v11) == 0, Cov(own_v11, innovation) == 0, Var(own_v12) >= Var(own_v11).
      - Players without coverage receive exact zero-cliff fallback (`own_v12 = live_own_v11`).
      - Ranking order matches `level.py:1123` (`(-level_v12, player_id)`), so all-fallback runs yield
        `rank_delta == 0` identically for every player.
    """
    if not live_rows:
        return [], {}

    ct_map = ct_by_univ_pid or {}

    # Partition covered players by (universe, role_group) so attacking_midfielder/wide_midfielder align with level.ROLE
    cov_by_grp: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for r in live_rows:
        pid = int(r["player_id"])
        pos = str(r["position"])
        univ = str(r["universe"])
        lem = lem_by_pid.get(pid)
        if lem is None:
            continue
        if pos == level.GOALKEEPER:
            fi = float(lem.get("gk_fisher_info_linear") or 0.0)
            th = lem.get("gk_theta_eb")
            if fi >= float(min_gk_fisher_info) and th is not None and math.isfinite(float(th)):
                cov_by_grp[(univ, level.GOALKEEPER)].append(r)
        else:
            n_sp = int(lem.get("n_spadl_actions") or 0)
            vaep = lem.get("lem_vaep_eb_per_100")
            if n_sp >= int(min_spadl_actions) and vaep is not None and math.isfinite(float(vaep)):
                cov_by_grp[(univ, _role_group(pos))].append(r)

    # Compute standardized signals, covariance-normalized comb_z, and orthogonal OLS innovation per group
    diag_by_pid: dict[int, dict[str, float | None]] = {}
    own_v12_by_pid: dict[int, float] = {}
    covered_pids: set[int] = set()

    for (univ, rgrp), grp_rows in cov_by_grp.items():
        is_gk = rgrp == level.GOALKEEPER
        w1, w2 = GK_WEIGHTS if is_gk else OUTFIELD_WEIGHTS

        raw_p1: dict[int, float] = {}
        raw_ct: dict[int, float] = {}
        for r in grp_rows:
            pid = int(r["player_id"])
            covered_pids.add(pid)
            lem = lem_by_pid[pid]
            raw_p1[pid] = float(lem["gk_theta_eb"]) if is_gk else float(lem["lem_vaep_eb_per_100"])
            ct = ct_map.get((univ, pid))
            if ct is not None:
                val_ct = ct.get("mu_def") if is_gk else ct.get("impact")
                if val_ct is not None and math.isfinite(float(val_ct)):
                    raw_ct[pid] = float(val_ct)

        z_p1 = _zscore_dict(raw_p1)
        z_ct = _zscore_dict(raw_ct)

        # Estimate empirical correlation between primary Model 1 and CT-THSSM A0 on co-observed players
        common_ct = [pid for pid in z_p1 if pid in z_ct]
        rho_12 = 0.0
        if len(common_ct) >= 5:
            x1 = np.asarray([z_p1[p] for p in common_ct], dtype=np.float64)
            x2 = np.asarray([z_ct[p] for p in common_ct], dtype=np.float64)
            s1, s2 = float(np.std(x1)), float(np.std(x2))
            if s1 > 1e-9 and s2 > 1e-9:
                rho_raw = float(np.mean((x1 - np.mean(x1)) * (x2 - np.mean(x2))) / (s1 * s2))
                rho_raw = max(-0.95, min(0.95, rho_raw))
                rho_12 = (len(common_ct) / (len(common_ct) + 15.0)) * rho_raw
        denom_both = math.sqrt(max(1e-8, w1 * w1 + w2 * w2 + 2.0 * w1 * w2 * rho_12))

        raw_comb: dict[int, float] = {}
        for r in grp_rows:
            pid = int(r["player_id"])
            if pid in z_ct:
                raw_comb[pid] = (w1 * z_p1[pid] + w2 * z_ct[pid]) / denom_both
            else:
                raw_comb[pid] = z_p1[pid]

        # Re-standardize comb_z to unit SD over the covered cohort
        pids_g = [int(r["player_id"]) for r in grp_rows]
        comb_arr = np.asarray([raw_comb[p] for p in pids_g], dtype=np.float64)
        c_mu = float(np.mean(comb_arr))
        c_sd = float(np.std(comb_arr))
        comb_std = (comb_arr - c_mu) / c_sd if c_sd > 1e-9 else np.zeros_like(comb_arr)

        own_arr = np.asarray([float(r["own"]) for r in grp_rows], dtype=np.float64)
        own_mu = float(np.mean(own_arr))
        own_sd = float(np.std(own_arr))

        if len(pids_g) >= int(min_innovation_cohort) and own_sd > 1e-9 and c_sd > 1e-9:
            own_var = float(np.var(own_arr))
            cov_oc = float(np.mean((own_arr - own_mu) * comb_std))
            slope = cov_oc / own_var if own_var > 1e-12 else 0.0
            intercept = float(np.mean(comb_std)) - slope * own_mu
            pred_comb = intercept + slope * own_arr
            innov = comb_std - pred_comb
        else:
            innov = np.zeros_like(comb_std)

        for idx, pid in enumerate(pids_g):
            eps_i = float(innov[idx])
            own_v12_by_pid[pid] = float(own_arr[idx]) + float(gamma) * own_sd * eps_i
            diag_by_pid[pid] = {
                "lem_vaep_z": None if is_gk else round(z_p1[pid], 5),
                "ctthssm_a0_z": round(z_ct[pid], 5) if pid in z_ct else None,
                "gk_psxg_fisher_z": round(z_p1[pid], 5) if is_gk else None,
                "comb_z": round(float(comb_std[idx]), 5),
                "innovation_z": round(eps_i, 5),
            }

    computed: list[dict[str, Any]] = []
    for r in live_rows:
        pid = int(r["player_id"])
        pos = str(r["position"])
        univ = str(r["universe"])
        live_own = float(r["own"])
        club_v11 = float(r["club"])
        live_lvl = float(r["level"])
        live_score = float(r["score"])
        live_rank = int(r["rank"])
        live_pos_rank = int(r.get("position_rank", live_rank))

        has_lem = pid in covered_pids
        if has_lem:
            own_v12 = own_v12_by_pid[pid]
            level_v12 = live_lvl + (own_v12 - live_own)
            score_v12 = _score_from_level(level_v12)
            diag = diag_by_pid[pid]
        else:
            own_v12 = live_own
            level_v12 = live_lvl
            score_v12 = live_score
            diag = {
                "lem_vaep_z": None,
                "ctthssm_a0_z": None,
                "gk_psxg_fisher_z": None,
                "comb_z": None,
                "innovation_z": None,
            }

        computed.append({
            "player_id": pid,
            "team_id": r.get("team_id"),
            "position": pos,
            "universe": univ,
            "eligible": bool(r["eligible"]),
            "linked": bool(r["linked"]),
            "minutes": float(r["minutes"]),
            "has_lem_coverage": has_lem,
            "lem_vaep_z": diag["lem_vaep_z"],
            "ctthssm_a0_z": diag["ctthssm_a0_z"],
            "gk_psxg_fisher_z": diag["gk_psxg_fisher_z"],
            "comb_z": diag["comb_z"],
            "innovation_z": diag["innovation_z"],
            "own_v12": round(own_v12, 6),
            "club_v11": round(club_v11, 6),
            "level_v12": round(level_v12, 6),
            "score_v12": round(score_v12, 4),
            "live_score_v11": round(live_score, 4),
            "live_rank_v11": live_rank,
            "live_position_rank_v11": live_pos_rank,
            "score_delta": round(score_v12 - live_score, 4),
            "_sort_level": level_v12,
        })

    # Assign universe & position ranks identically to live `level.py:1123` (`(-level, player_id)`)!
    by_univ: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in computed:
        by_univ[row["universe"]].append(row)

    spearman_by_univ: dict[str, float | None] = {}
    for univ, rows in sorted(by_univ.items()):
        rows.sort(key=lambda x: (-x["_sort_level"], x["player_id"]))
        pos_seen: dict[str, int] = defaultdict(int)
        for idx, row in enumerate(rows, start=1):
            row["rank_v12"] = idx
            row["rank_delta"] = row["live_rank_v11"] - idx  # Positive = climbed in v12!
            pos_seen[row["position"]] += 1
            row["position_rank_v12"] = pos_seen[row["position"]]
            row.pop("_sort_level", None)
        elig_v12 = [r["score_v12"] for r in rows if r["eligible"] and r["linked"]]
        elig_v11 = [r["live_score_v11"] for r in rows if r["eligible"] and r["linked"]]
        spearman_by_univ[univ] = _spearman_corr(elig_v12, elig_v11)

    return computed, spearman_by_univ


def refresh_shadow(
    conn,
    season_id: int,
    *,
    gamma: float = INNOVATION_GAMMA,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Compute and persist shadow `Score Vega v12` against live `agg.player_level` (zero live touch)."""
    from psycopg.types.json import Jsonb

    sid = int(season_id)
    now_utc = now or datetime.now(timezone.utc)
    lem_row = conn.execute(
        "SELECT id FROM agg.lem_runs WHERE version = %s AND status = 'published' ORDER BY id DESC LIMIT 1",
        (lem_sync.MODEL_VERSION,),
    ).fetchone()
    lem_run_id = int(lem_row[0]) if lem_row else None

    # Strictly bind to MV-free CT-THSSM A0 arm (`A0_v3_PureOpta_NP`) per universe
    ct_runs_by_univ: dict[str, int] = {}
    for univ, rid in conn.execute(
        """SELECT universe, id FROM agg.ctthssm_runs
           WHERE version = %s AND arm_name = %s AND status = 'published'
           ORDER BY id DESC""",
        (ctthssm.MODEL_VERSION, ctthssm.A0_ARM_NAME),
    ).fetchall():
        ct_runs_by_univ.setdefault(str(univ), int(rid))
    ct_run_id = ct_runs_by_univ.get("men") or next(iter(ct_runs_by_univ.values()), None)

    live_rows = [
        {
            "player_id": int(r[0]), "team_id": r[1], "position": str(r[2]), "universe": str(r[3]),
            "eligible": bool(r[4]), "linked": bool(r[5]), "minutes": float(r[6]),
            "own": float(r[7]), "club": float(r[8]), "level": float(r[9]),
            "score": float(r[10]), "rank": int(r[11]), "position_rank": int(r[12]),
        }
        for r in conn.execute(
            """SELECT pl.player_id, pl.team_id, pl.position, pl.universe, pl.eligible, pl.linked, pl.minutes::float8,
                      pl.own::float8, pl.club::float8, pl.level::float8, pl.score::float8, pl.rank, pl.position_rank
               FROM agg.player_level pl
               WHERE pl.season_id = %s::smallint""",
            (sid,),
        ).fetchall()
    ]
    if not live_rows:
        return {"run_id": None, "players_scored": 0, "lem_covered_players": 0, "spearman_vs_v11": None}

    # Resolve Lot B player_lem_season through canonical merged_into
    lem_by_pid: dict[int, dict[str, Any]] = {}
    for cpid, n_spadl, vaep_eb, gk_fi, gk_th in conn.execute(
        """SELECT coalesce(p.merged_into, ls.player_id) AS canon_pid,
                  ls.n_spadl_actions,
                  ls.lem_vaep_eb_per_100::float8,
                  ls.gk_fisher_info_linear::float8,
                  ls.gk_theta_eb::float8
           FROM agg.player_lem_season ls
           LEFT JOIN core.players p ON p.id = ls.player_id
           WHERE ls.season_id = %s::smallint AND ls.source = %s
           ORDER BY ls.n_spadl_actions DESC, ls.gk_shots_faced DESC""",
        (sid, lem_sync.SOURCE_LABEL),
    ).fetchall():
        lem_by_pid.setdefault(
            int(cpid),
            {
                "n_spadl_actions": int(n_spadl or 0),
                "lem_vaep_eb_per_100": float(vaep_eb) if vaep_eb is not None else None,
                "gk_fisher_info_linear": float(gk_fi) if gk_fi is not None else 0.0,
                "gk_theta_eb": float(gk_th) if gk_th is not None else None,
            },
        )

    # Resolve Lot A MV-free CT-THSSM A0 OU-decayed player states per universe
    ct_by_univ_pid: dict[tuple[str, int], dict[str, float]] = {}
    for univ, u_ct_run_id in sorted(ct_runs_by_univ.items()):
        for cpid, mu_o, mu_d in conn.execute(
            """SELECT coalesce(p.merged_into, cs.player_id) AS canon_pid,
                      cs.mu_off::float8, cs.mu_def::float8
               FROM agg.ctthssm_player_states cs
               LEFT JOIN core.players p ON p.id = cs.player_id
               WHERE cs.run_id = %s
               ORDER BY cs.last_squad_date DESC NULLS LAST, cs.appearances DESC""",
            (u_ct_run_id,),
        ).fetchall():
            ct_by_univ_pid.setdefault(
                (univ, int(cpid)),
                {"mu_off": float(mu_o), "mu_def": float(mu_d), "impact": float(mu_o + mu_d)},
            )

    rows_v12, spearman_by_univ = compute_shadow_v12_scores(
        live_rows,
        lem_by_pid,
        ct_by_univ_pid,
        gamma=float(gamma),
    )
    spearman = spearman_by_univ.get("men")
    if spearman is None:
        spearman = next((v for v in spearman_by_univ.values() if v is not None), None)
    lem_covered = sum(1 for r in rows_v12 if r["has_lem_coverage"])
    sorted_rows = sorted(rows_v12, key=lambda r: int(r["player_id"]))
    active_pids = [int(r["player_id"]) for r in sorted_rows]

    fp_hasher = hashlib.sha256()
    fp_hasher.update(
        json.dumps(
            {
                "lem_run_id": lem_run_id,
                "ct_runs_by_univ": ct_runs_by_univ,
                "gamma": float(gamma),
                "min_spadl_actions": MIN_SPADL_ACTIONS,
                "min_gk_fisher_info": MIN_GK_FISHER_INFO,
                "spearman_by_universe": spearman_by_univ,
            },
            sort_keys=True,
        ).encode("utf-8")
    )
    for r in sorted_rows:
        fp_hasher.update((json.dumps(r, sort_keys=True) + "\n").encode("utf-8"))
    content_fingerprint = fp_hasher.hexdigest()
    cfg_payload = {
        "gamma": float(gamma),
        "min_spadl_actions": MIN_SPADL_ACTIONS,
        "min_gk_fisher_info": MIN_GK_FISHER_INFO,
        "ct_arm_name": ctthssm.A0_ARM_NAME,
        "ct_runs_by_univ": ct_runs_by_univ,
        "spearman_by_universe": spearman_by_univ,
        "content_fingerprint": content_fingerprint,
    }

    with conn.transaction():
        existing = conn.execute(
            """SELECT id, lem_run_id, ctthssm_run_id, players_scored, lem_covered_players,
                      config_json ->> 'content_fingerprint'
               FROM agg.level_v12_shadow_runs
               WHERE season_id = %s::smallint AND version = %s AND status = 'published'
               ORDER BY id DESC LIMIT 1""",
            (sid, MODEL_VERSION),
        ).fetchone()
        same_run = (
            existing is not None
            and existing[1] == lem_run_id
            and existing[2] == ct_run_id
            and existing[3] == len(rows_v12)
            and existing[4] == lem_covered
            and existing[5] == content_fingerprint
        )
        if same_run:
            run_id = int(existing[0])
        else:
            conn.execute(
                "UPDATE agg.level_v12_shadow_runs SET status = 'superseded' WHERE season_id = %s::smallint AND version = %s AND status = 'published'",
                (sid, MODEL_VERSION),
            )
            run_id = int(
                conn.execute(
                    """INSERT INTO agg.level_v12_shadow_runs
                         (season_id, version, status, lem_run_id, ctthssm_run_id, players_scored,
                          lem_covered_players, spearman_vs_v11, config_json, started_at, finished_at)
                       VALUES (%s, %s, 'published', %s, %s, %s, %s, %s, %s, %s, clock_timestamp())
                       RETURNING id""",
                    (sid, MODEL_VERSION, lem_run_id, ct_run_id, len(rows_v12), lem_covered, spearman, Jsonb(cfg_payload), now_utc),
                ).fetchone()[0]
            )

        with conn.cursor() as cur:
            cur.executemany(
                """INSERT INTO agg.player_level_v12_shadow AS s
                     (season_id, player_id, team_id, position, universe, eligible, linked, minutes,
                      has_lem_coverage, lem_vaep_z, ctthssm_a0_z, gk_psxg_fisher_z, comb_z, innovation_z,
                      own_v12, club_v11, level_v12, score_v12, rank_v12, position_rank_v12,
                      live_score_v11, live_rank_v11, live_position_rank_v11, score_delta, rank_delta, run_id)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                   ON CONFLICT (season_id, player_id) DO UPDATE SET
                     team_id = EXCLUDED.team_id, position = EXCLUDED.position, universe = EXCLUDED.universe,
                     eligible = EXCLUDED.eligible, linked = EXCLUDED.linked, minutes = EXCLUDED.minutes,
                     has_lem_coverage = EXCLUDED.has_lem_coverage,
                     lem_vaep_z = EXCLUDED.lem_vaep_z,
                     ctthssm_a0_z = EXCLUDED.ctthssm_a0_z,
                     gk_psxg_fisher_z = EXCLUDED.gk_psxg_fisher_z,
                     comb_z = EXCLUDED.comb_z,
                     innovation_z = EXCLUDED.innovation_z,
                     own_v12 = EXCLUDED.own_v12, club_v11 = EXCLUDED.club_v11,
                     level_v12 = EXCLUDED.level_v12, score_v12 = EXCLUDED.score_v12,
                     rank_v12 = EXCLUDED.rank_v12, position_rank_v12 = EXCLUDED.position_rank_v12,
                     live_score_v11 = EXCLUDED.live_score_v11, live_rank_v11 = EXCLUDED.live_rank_v11,
                     live_position_rank_v11 = EXCLUDED.live_position_rank_v11,
                     score_delta = EXCLUDED.score_delta, rank_delta = EXCLUDED.rank_delta,
                     run_id = EXCLUDED.run_id, updated_at = now()
                   WHERE (s.team_id, s.position, s.universe, s.eligible, s.linked, s.minutes,
                          s.has_lem_coverage, s.lem_vaep_z, s.ctthssm_a0_z, s.gk_psxg_fisher_z,
                          s.comb_z, s.innovation_z, s.own_v12, s.club_v11, s.level_v12, s.score_v12,
                          s.rank_v12, s.position_rank_v12, s.live_score_v11, s.live_rank_v11,
                          s.live_position_rank_v11, s.score_delta, s.rank_delta)
                      IS DISTINCT FROM
                         (EXCLUDED.team_id, EXCLUDED.position, EXCLUDED.universe, EXCLUDED.eligible, EXCLUDED.linked, EXCLUDED.minutes,
                          EXCLUDED.has_lem_coverage, EXCLUDED.lem_vaep_z, EXCLUDED.ctthssm_a0_z, EXCLUDED.gk_psxg_fisher_z,
                          EXCLUDED.comb_z, EXCLUDED.innovation_z, EXCLUDED.own_v12, EXCLUDED.club_v11, EXCLUDED.level_v12, EXCLUDED.score_v12,
                          EXCLUDED.rank_v12, EXCLUDED.position_rank_v12, EXCLUDED.live_score_v11, EXCLUDED.live_rank_v11,
                          EXCLUDED.live_position_rank_v11, EXCLUDED.score_delta, EXCLUDED.rank_delta)""",
                [
                    (
                        sid, r["player_id"], r["team_id"], r["position"], r["universe"], r["eligible"], r["linked"],
                        r["minutes"], r["has_lem_coverage"], r["lem_vaep_z"], r["ctthssm_a0_z"], r["gk_psxg_fisher_z"],
                        r["comb_z"], r["innovation_z"], r["own_v12"], r["club_v11"], r["level_v12"], r["score_v12"],
                        r["rank_v12"], r["position_rank_v12"], r["live_score_v11"], r["live_rank_v11"],
                        r["live_position_rank_v11"], r["score_delta"], r["rank_delta"], run_id,
                    )
                    for r in rows_v12
                ],
            )
            # Prune stale/removed players for this season so obsolete IDs never linger (M-12)
            cur.execute(
                "DELETE FROM agg.player_level_v12_shadow WHERE season_id = %s::smallint AND player_id <> ALL(%s::integer[])",
                (sid, active_pids),
            )

    return {
        "run_id": run_id,
        "reused_run": same_run,
        "content_fingerprint": content_fingerprint,
        "players_scored": len(rows_v12),
        "lem_covered_players": lem_covered,
        "spearman_vs_v11": spearman,
        "spearman_by_universe": spearman_by_univ,
        "ctthssm_run_id": ct_run_id,
        "lem_run_id": lem_run_id,
    }


def compare_v12_vs_v11(conn, season_id: int, *, universe: str = "men", top_n: int = 50) -> dict[str, Any]:
    """Generate side-by-side Top-50, Top-20 GK (like-for-like position rank!), and biggest movers for Hugo."""
    sid = int(season_id)
    run_row = conn.execute(
        """SELECT players_scored, lem_covered_players, spearman_vs_v11, config_json -> 'spearman_by_universe'
           FROM agg.level_v12_shadow_runs
           WHERE season_id = %s::smallint AND version = %s AND status = 'published'
           ORDER BY id DESC LIMIT 1""",
        (sid, MODEL_VERSION),
    ).fetchone()

    def _fmt(rows):
        return [
            {
                "player_id": r[0], "name": r[1], "position": r[2], "has_lem": bool(r[3]),
                "score_v12": round(float(r[4]), 2), "rank_v12": int(r[5]),
                "score_v11": round(float(r[6]), 2), "rank_v11": int(r[7]),
                "score_delta": round(float(r[8]), 2), "rank_delta": int(r[9]),
            }
            for r in rows
        ]

    top_all = _fmt(conn.execute(
        """SELECT s.player_id, p.name, s.position, s.has_lem_coverage,
                  s.score_v12, s.rank_v12, s.live_score_v11, s.live_rank_v11, s.score_delta, s.rank_delta
           FROM agg.player_level_v12_shadow s
           JOIN core.players p ON p.id = s.player_id
           WHERE s.season_id = %s::smallint AND s.universe = %s AND s.eligible IS TRUE AND s.linked IS TRUE
           ORDER BY s.rank_v12 LIMIT %s""",
        (sid, universe, int(top_n)),
    ).fetchall())

    top_gks = _fmt(conn.execute(
        """SELECT s.player_id, p.name, s.position, s.has_lem_coverage,
                  s.score_v12, s.position_rank_v12, s.live_score_v11, s.live_position_rank_v11,
                  s.score_delta, (s.live_position_rank_v11 - s.position_rank_v12) AS pos_rank_delta
           FROM agg.player_level_v12_shadow s
           JOIN core.players p ON p.id = s.player_id
           WHERE s.season_id = %s::smallint AND s.universe = %s
             AND s.position = 'goalkeeper' AND s.eligible IS TRUE AND s.linked IS TRUE
           ORDER BY s.position_rank_v12 LIMIT 20""",
        (sid, universe),
    ).fetchall())

    movers = _fmt(conn.execute(
        """SELECT s.player_id, p.name, s.position, s.has_lem_coverage,
                  s.score_v12, s.rank_v12, s.live_score_v11, s.live_rank_v11, s.score_delta, s.rank_delta
           FROM agg.player_level_v12_shadow s
           JOIN core.players p ON p.id = s.player_id
           WHERE s.season_id = %s::smallint AND s.universe = %s
             AND s.eligible IS TRUE AND s.linked IS TRUE AND s.has_lem_coverage IS TRUE
           ORDER BY abs(s.score_delta) DESC LIMIT 25""",
        (sid, universe),
    ).fetchall())

    sp_map = run_row[3] if (run_row and isinstance(run_row[3], dict)) else {}
    univ_spearman = sp_map.get(universe, float(run_row[2]) if (run_row and run_row[2] is not None) else None)
    return {
        "season_id": sid,
        "universe": universe,
        "players_scored": int(run_row[0]) if run_row else 0,
        "lem_covered_players": int(run_row[1]) if run_row else 0,
        "spearman_vs_v11": univ_spearman,
        "top_players": top_all,
        "top_goalkeepers": top_gks,
        "biggest_movers": movers,
    }


def _resolve_dsn(explicit_dsn: str | None) -> str:
    dsn = explicit_dsn or os.environ.get("V2_DATABASE_URL") or os.environ.get("DATABASE_URL")
    if not dsn:
        raise SystemExit("V2_DATABASE_URL (or --dsn) is required")
    return dsn


def _main(argv: list[str] | None = None) -> int:
    from .worker import connect

    parser = argparse.ArgumentParser(description="Lot D Score Vega v12 shadow CLI")
    parser.add_argument("--dsn", default=None, help="PostgreSQL DSN (defaults to V2_DATABASE_URL)")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_ref = sub.add_parser("refresh")
    p_ref.add_argument("--season", type=int, required=True)
    p_ref.add_argument("--gamma", type=float, default=INNOVATION_GAMMA)
    p_cmp = sub.add_parser("compare")
    p_cmp.add_argument("--season", type=int, required=True)
    p_cmp.add_argument("--universe", choices=("men", "women"), default="men")
    p_cmp.add_argument("--top", type=int, default=50)
    args = parser.parse_args(argv)
    with connect(_resolve_dsn(args.dsn)) as conn:
        if args.cmd == "refresh":
            out = refresh_shadow(conn, args.season, gamma=args.gamma)
        else:
            out = compare_v12_vs_v11(conn, args.season, universe=args.universe, top_n=args.top)
    print(json.dumps(out, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
