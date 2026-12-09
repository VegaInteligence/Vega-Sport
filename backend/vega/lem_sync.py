"""Lot B (Model 1): Vega-LEM v3.1 (Leak-#6-free + PLR xG + linear Fisher PSxG) RDS sidecar sync.

Ingests zstd Parquet exports emitted by Vega-Prediction (`programs/p01_vega_lem/v3_1/critic_scouting_v31.py`):
  - `phase2_shots_<split>.parquet`         -> `agg.shot_lem_scores`
  - `player_match_v31_<split>.parquet`     -> `agg.player_match_lem`
  - `gk_match_v31_<split>.parquet`         -> `agg.gk_match_lem`
  - `team_match_momentum_v31_<split>.parquet` -> `agg.team_match_lem`
  - `player_eb_v31_<split>.parquet` (+ GK EB) -> `agg.player_lem_season`

Strictly shadow mode:
  - Resolves Opta provider keys through `core.provider_ids (provider='opta')` following
    `core.players.merged_into` and `core.teams.merged_into`.
  - Uses exact PR #487 linear Fisher sensitivity (`gk_fisher_info_linear` denominator,
    `gk_score_var_quad / gk_fisher_info_linear^2` variance) for DerSimonian-Laird GK EB.
  - Guards every recurring upsert with `IS DISTINCT FROM` (`W2`) for zero MVCC bloat.
  - Never touches `core.match_actions`, `agg.shot_xg`, `agg.player_level`, or `api.*`.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
from typing import Any

import numpy as np

MODEL_VERSION = "vega-lem-v3.1"
SOURCE_LABEL = "vega_lem_v3_1"


# ---------------------------------------------------------------------------
# 1. Exact PR #487 Linear Fisher GK Empirical Bayes (DerSimonian-Laird)
# ---------------------------------------------------------------------------


def compute_gk_sufficient_stats(
    psxg: np.ndarray,
    goals: np.ndarray,
    weights: np.ndarray | None = None,
) -> dict[str, float]:
    """Compute exact linear-Fisher GK triplet `(gk_psxg_net, gk_fisher_info_linear, gk_score_var_quad)`.

    Under E[PSxG_s - G_s | theta] = theta * p_s * (1 - p_s):
      - Weighted numerator:            sum_s w_s * (p_s - g_s)
      - Linear Fisher sensitivity I_W: sum_s w_s * p_s * (1 - p_s)   (unbiased denominator!)
      - Quadratic score variance V_W:  sum_s w_s^2 * p_s * (1 - p_s) (sampling uncertainty only!)
    """
    p = np.clip(np.asarray(psxg, dtype=np.float64), 1e-4, 1.0 - 1e-4)
    g = np.asarray(goals, dtype=np.float64)
    w = np.ones_like(p) if weights is None else np.asarray(weights, dtype=np.float64)
    pq = p * (1.0 - p)
    return {
        "gk_psxg_net": float(np.sum(w * (p - g))),
        "gk_fisher_info_linear": float(np.sum(w * pq)),
        "gk_score_var_quad": float(np.sum((w * w) * pq)),
    }


def fit_gk_psxg_eb_prior(
    gk_stats: dict[Any, dict[str, float]],
    *,
    min_fisher_info: float = 2.0,
) -> dict[str, float]:
    """DerSimonian-Laird random-effects EB prior on GK rate `theta = gk_psxg_net / gk_fisher_info_linear`."""
    thetas: list[float] = []
    vars_i: list[float] = []
    for st in gk_stats.values():
        fi = float(st["gk_fisher_info_linear"])
        vq = float(st["gk_score_var_quad"])
        if fi < min_fisher_info or vq <= 1e-9:
            continue
        thetas.append(float(st["gk_psxg_net"]) / fi)
        vars_i.append(vq / (fi * fi))
    if len(thetas) < 5:
        return {"mu": 0.0, "tau2": 0.01, "n_fit_gks": len(thetas)}
    th = np.asarray(thetas, dtype=np.float64)
    vi = np.asarray(vars_i, dtype=np.float64)
    wi = 1.0 / np.clip(vi, 1e-6, None)
    mu = float(np.sum(wi * th) / np.sum(wi))
    q_stat = float(np.sum(wi * (th - mu) ** 2))
    df = len(th) - 1
    denom = float(np.sum(wi) - np.sum(wi * wi) / np.sum(wi))
    tau2 = max(1e-4, (q_stat - df) / max(1e-12, denom))
    return {"mu": round(mu, 6), "tau2": round(tau2, 6), "n_fit_gks": int(len(th))}


def apply_gk_psxg_eb(
    gk_stats: dict[Any, dict[str, float]],
    prior: dict[str, float],
) -> dict[Any, dict[str, float]]:
    """Conjugate linear-Fisher EB posterior per GK (`theta_eb`, `gsax_eb`, `shrinkage_weight`)."""
    mu = float(prior["mu"])
    tau2 = float(prior["tau2"])
    out: dict[Any, dict[str, float]] = {}
    for gid, st in gk_stats.items():
        fi = float(st["gk_fisher_info_linear"])
        net = float(st["gk_psxg_net"])
        vq = float(st["gk_score_var_quad"])
        n_sh = int(st.get("n_shots_faced", 0))
        if fi > 1e-6 and vq > 1e-9:
            rate_raw = net / fi
            se2 = vq / (fi * fi)
            shrink = tau2 / (tau2 + se2)
            rate_eb = mu + shrink * (rate_raw - mu)
            gsax_eb = rate_eb * fi
        else:
            rate_raw = 0.0
            shrink = 0.0
            rate_eb = mu
            gsax_eb = 0.0
        out[gid] = {
            **st,
            "n_shots_faced": n_sh,
            "theta_raw": rate_raw,
            "theta_eb": rate_eb,
            "gsax_eb": gsax_eb,
            "shrinkage_weight": shrink,
        }
    return out


# ---------------------------------------------------------------------------
# 2. Parquet Bundle Loading (pyarrow) & Canonical Opta Entity Resolution
# ---------------------------------------------------------------------------


def _read_parquet_rows(path: Path) -> list[dict[str, Any]]:
    import pyarrow.parquet as pq

    if not path.exists():
        return []
    return pq.read_table(path).to_pylist()


def load_parquet_bundle(directory: str | Path, split: str) -> dict[str, list[dict[str, Any]]]:
    """Load the 5 locked Vega-LEM v3.1 zstd Parquet tables for `split` from `directory`."""
    base = Path(directory)
    return {
        "shots": _read_parquet_rows(base / f"phase2_shots_{split}.parquet"),
        "player_match": _read_parquet_rows(base / f"player_match_v31_{split}.parquet"),
        "gk_match": _read_parquet_rows(base / f"gk_match_v31_{split}.parquet"),
        "team_match": _read_parquet_rows(base / f"team_match_momentum_v31_{split}.parquet"),
        "player_eb": _read_parquet_rows(base / f"player_eb_v31_{split}.parquet"),
    }


def _resolve_opta_maps(
    conn,
    match_keys: set[str],
    player_keys: set[str],
    team_keys: set[str],
) -> tuple[dict[str, tuple[int, int]], dict[str, int], dict[str, int]]:
    """Resolve Opta provider keys -> canonical `(match_id, season_id)`, `player_id`, `team_id`."""
    match_map: dict[str, tuple[int, int]] = {}
    if match_keys:
        for pk, mid, sid in conn.execute(
            """SELECT pi.provider_key, m.id, m.season_id
               FROM core.provider_ids pi
               JOIN core.matches m ON m.id = pi.entity_id
               WHERE pi.entity_type = 'match'
                 AND pi.provider = 'opta'
                 AND pi.provider_key = ANY(%s::text[])
               ORDER BY pi.is_current DESC""",
            (sorted(match_keys),),
        ).fetchall():
            match_map.setdefault(str(pk), (int(mid), int(sid)))

    player_map: dict[str, int] = {}
    if player_keys:
        for pk, cid in conn.execute(
            """SELECT pi.provider_key, coalesce(p.merged_into, p.id) AS canonical_id
               FROM core.provider_ids pi
               JOIN core.players p ON p.id = pi.entity_id
               WHERE pi.entity_type = 'player'
                 AND pi.provider = 'opta'
                 AND pi.provider_key = ANY(%s::text[])
               ORDER BY pi.is_current DESC""",
            (sorted(player_keys),),
        ).fetchall():
            player_map.setdefault(str(pk), int(cid))

    team_map: dict[str, int] = {}
    if team_keys:
        for pk, cid in conn.execute(
            """SELECT pi.provider_key, coalesce(t.merged_into, t.id) AS canonical_id
               FROM core.provider_ids pi
               JOIN core.teams t ON t.id = pi.entity_id
               WHERE pi.entity_type = 'team'
                 AND pi.provider = 'opta'
                 AND pi.provider_key = ANY(%s::text[])
               ORDER BY pi.is_current DESC""",
            (sorted(team_keys),),
        ).fetchall():
            team_map.setdefault(str(pk), int(cid))

    return match_map, player_map, team_map


def _opt_float(val: Any) -> float | None:
    if val is None:
        return None
    f = float(val)
    return f if math.isfinite(f) else None


def _fval(val: Any, default: float = 0.0) -> float:
    out = _opt_float(val)
    return default if out is None else out


# ---------------------------------------------------------------------------
# 3. Sidecar RDS Ingestion with IS DISTINCT FROM Upserts (W2 / W3 Compliant)
# ---------------------------------------------------------------------------


def ingest_lem_bundle(
    conn,
    bundle: dict[str, list[dict[str, Any]]],
    *,
    split: str,
    version: str = MODEL_VERSION,
    source_uri: str | None = None,
    season_override: int | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Ingest a Vega-LEM v3.1 bundle into `agg.lem_runs` and all 5 sidecar tables.

    All recurring upserts guard updates with `IS DISTINCT FROM` (`W2`) so re-ingesting
    an identical bundle leaves row `xmin` and `updated_at` completely untouched.
    """
    from psycopg.types.json import Jsonb

    now_utc = now or datetime.now(timezone.utc)
    shots_in = bundle.get("shots") or []
    pm_in = bundle.get("player_match") or []
    gm_in = bundle.get("gk_match") or []
    tm_in = bundle.get("team_match") or []
    peb_in = bundle.get("player_eb") or []

    m_keys: set[str] = set()
    p_keys: set[str] = set()
    t_keys: set[str] = set()
    for r in shots_in:
        if r.get("match_id"):
            m_keys.add(str(r["match_id"]))
        if r.get("player_id"):
            p_keys.add(str(r["player_id"]))
        if r.get("gk_player_id"):
            p_keys.add(str(r["gk_player_id"]))
        if r.get("team_id"):
            t_keys.add(str(r["team_id"]))
    for r in pm_in:
        if r.get("match_id"):
            m_keys.add(str(r["match_id"]))
        if r.get("player_id"):
            p_keys.add(str(r["player_id"]))
    for r in gm_in:
        if r.get("match_id"):
            m_keys.add(str(r["match_id"]))
        if r.get("gk_player_id"):
            p_keys.add(str(r["gk_player_id"]))
    for r in tm_in:
        if r.get("match_id"):
            m_keys.add(str(r["match_id"]))
        if r.get("team_id"):
            t_keys.add(str(r["team_id"]))
        if r.get("opponent_team_id"):
            t_keys.add(str(r["opponent_team_id"]))
    for r in peb_in:
        pid = r.get("player_id")
        if pid:
            p_keys.add(str(pid))

    match_map, player_map, team_map = _resolve_opta_maps(conn, m_keys, p_keys, t_keys)

    # Partition-pruned shot_no lookup on resolved matches for shot-level comparison against agg.shot_xg
    shot_no_map: dict[tuple[int, int, str], int] = {}
    if shots_in and match_map:
        res_seasons = sorted({sid for _, sid in match_map.values()})
        res_mids = sorted({mid for mid, _ in match_map.values()})
        for sid, mid, pkey, sno in conn.execute(
            """SELECT s.season_id, s.match_id, s.provider_shot_key, s.shot_no
               FROM core.shots s
               WHERE s.season_id = ANY(%s::smallint[])
                 AND s.match_id = ANY(%s::integer[])
                 AND s.provider_shot_key IS NOT NULL""",
            (res_seasons, res_mids),
        ).fetchall():
            shot_no_map[(int(sid), int(mid), str(pkey))] = int(sno)

    # Aggregate resolved GK match stats per (season_id, gk_player_id) for DerSimonian-Laird EB
    gk_season_agg: dict[tuple[int, int], dict[str, float]] = {}
    player_seasons_seen: dict[int, set[int]] = defaultdict(set)
    resolved_gm: list[tuple[Any, ...]] = []
    for r in gm_in:
        mm = match_map.get(str(r.get("match_id", "")))
        gpid = player_map.get(str(r.get("gk_player_id", "")))
        if mm is None or gpid is None:
            continue
        mid, sid = mm
        n_sh = int(r.get("n_shots_faced", 0))
        n_gc = int(r.get("n_goals_conceded", 0))
        ps_sum = _fval(r.get("psxg_sum"))
        net = _fval(r.get("gk_psxg_net"))
        fi = max(0.0, _fval(r.get("gk_fisher_info_linear")))
        vq = max(0.0, _fval(r.get("gk_score_var_quad")))
        resolved_gm.append((sid, mid, gpid, n_sh, n_gc, ps_sum, net, fi, vq))
        player_seasons_seen[gpid].add(sid)
        slot = gk_season_agg.setdefault(
            (sid, gpid),
            {"n_shots_faced": 0, "gk_psxg_net": 0.0, "gk_fisher_info_linear": 0.0, "gk_score_var_quad": 0.0},
        )
        slot["n_shots_faced"] += n_sh
        slot["gk_psxg_net"] += net
        slot["gk_fisher_info_linear"] += fi
        slot["gk_score_var_quad"] += vq

    gk_prior = fit_gk_psxg_eb_prior(gk_season_agg)
    gk_eb = apply_gk_psxg_eb(gk_season_agg, gk_prior)

    resolved_shots: list[tuple[Any, ...]] = []
    for r in shots_in:
        mm = match_map.get(str(r.get("match_id", "")))
        if mm is None:
            continue
        mid, sid = mm
        ev_key = str(r.get("event_id") or r.get("provider_event_key") or "")
        if not ev_key:
            continue
        pid = player_map.get(str(r.get("player_id", "")))
        tid = team_map.get(str(r.get("team_id", "")))
        gpid = player_map.get(str(r.get("gk_player_id", "")))
        sno = shot_no_map.get((sid, mid, ev_key))
        resolved_shots.append((
            sid, mid, ev_key, sno, pid, tid, gpid,
            bool(r.get("is_goal", False)),
            bool(r.get("is_on_target", False)),
            bool(r.get("is_blocked", False)),
            bool(r.get("is_penalty", False)),
            bool(r.get("has_valid_xy", True)),
            bool(r.get("has_gm_yz", False)),
            bool(r.get("gk_ambiguous", False)),
            _opt_float(r.get("xg_lem_v31", r.get("xg_lem"))),
            _opt_float(r.get("xg_lgbm_v31", r.get("xg_lgbm"))),
            _opt_float(r.get("xg_stack_v31", r.get("xg_stack"))),
            _opt_float(r.get("psxg_lem_v31", r.get("psxg_lem"))),
            _opt_float(r.get("psxg_place_v31", r.get("psxg_place"))),
            _opt_float(r.get("psxg_lgbm_v31", r.get("psxg_lgbm"))),
            _opt_float(r.get("psxg_stack_v31", r.get("psxg_stack"))),
        ))

    resolved_pm: list[tuple[Any, ...]] = []
    for r in pm_in:
        mm = match_map.get(str(r.get("match_id", "")))
        pid = player_map.get(str(r.get("player_id", "")))
        if mm is None or pid is None:
            continue
        mid, sid = mm
        player_seasons_seen[pid].add(sid)
        resolved_pm.append((
            sid, mid, pid,
            int(r.get("n_actions", 0)),
            _fval(r.get("epv_total")),
            _fval(r.get("epv_arrival")),
            _fval(r.get("epv_choice")),
            _fval(r.get("epv_residual")),
            _fval(r.get("epv_non_shot_arrival")),
            _fval(r.get("epv_def")),
        ))

    resolved_tm: list[tuple[Any, ...]] = []
    for r in tm_in:
        mm = match_map.get(str(r.get("match_id", "")))
        tid = team_map.get(str(r.get("team_id", "")))
        if mm is None or tid is None:
            continue
        mid, sid = mm
        opp_tid = team_map.get(str(r.get("opponent_team_id", "")))
        resolved_tm.append((
            sid, mid, tid, opp_tid,
            bool(r.get("is_home", False)),
            _fval(r.get("v10_mean")),
            _fval(r.get("delta_k")),
            _fval(r.get("epv_sum")),
            _fval(r.get("epv_diff")),
            int(r.get("goals_for", 0)),
            int(r.get("goals_against", 0)),
            _fval(r.get("xg_for")),
            _fval(r.get("xg_against")),
            _fval(r.get("psxg_conceded")),
        ))

    all_bundle_seasons = sorted({sid for _, sid in match_map.values()})
    if season_override is not None:
        default_sid: int | None = int(season_override)
    elif len(all_bundle_seasons) == 1:
        default_sid = all_bundle_seasons[0]
    else:
        default_sid = None

    resolved_peb: list[tuple[Any, ...]] = []
    seen_season_keys: set[tuple[int, int]] = set()
    for r in peb_in:
        pid = player_map.get(str(r.get("player_id", "")))
        if pid is None:
            continue
        if r.get("season_id") is not None:
            sid = int(r["season_id"])
        elif season_override is not None:
            sid = int(season_override)
        else:
            seen_sids = player_seasons_seen.get(pid) or set()
            if len(seen_sids) == 1:
                sid = next(iter(seen_sids))
            elif len(seen_sids) > 1:
                raise ValueError(
                    f"Ambiguous multi-season player_eb row for player_id={pid} spanning seasons {sorted(seen_sids)}; "
                    "supply explicit season_id on each player_eb row or pass season_override."
                )
            elif default_sid is not None:
                sid = default_sid
            else:
                raise ValueError(
                    f"Cannot infer season_id for player_eb row player_id={pid} in multi-season bundle {all_bundle_seasons}; "
                    "supply explicit season_id or season_override."
                )
        seen_season_keys.add((sid, pid))
        arr_raw = _fval(r.get("arrival_raw_per_100", r.get("epv_raw_per_100")))
        arr_eb = _fval(r.get("arrival_eb_per_100", r.get("epv_eb_per_100")))
        cho_raw = _fval(r.get("choice_raw_per_100"))
        cho_eb = _fval(r.get("choice_eb_per_100"))
        res_raw = _fval(r.get("residual_raw_per_100"))
        res_eb = _fval(r.get("residual_eb_per_100"))
        tot_eb = _fval(r.get("total_eb_per_100", arr_eb + cho_eb + res_eb))
        ns_raw = _fval(r.get("epv_non_shot_arrival_raw_per_100", r.get("ns_arrival_raw_per_100")))
        ns_eb = _fval(r.get("epv_non_shot_arrival_eb_per_100", r.get("ns_arrival_eb_per_100")))
        def_raw = _fval(r.get("epv_def_raw_per_100"))
        def_eb = _fval(r.get("epv_def_eb_per_100"))
        se_arr = _opt_float(r.get("arrival_se_per_100", r.get("se_arrival")))
        grec = gk_eb.get((sid, pid))
        resolved_peb.append((
            sid, pid, SOURCE_LABEL,
            int(r.get("n_matches", 0)),
            int(r.get("n_actions", 0)),
            arr_raw, arr_eb, cho_raw, cho_eb, res_raw, res_eb, tot_eb,
            ns_raw, ns_eb, def_raw, def_eb, se_arr,
            int(grec["n_shots_faced"]) if grec else 0,
            _opt_float(grec["gk_psxg_net"]) if grec else None,
            _opt_float(grec["gk_fisher_info_linear"]) if grec else None,
            _opt_float(grec["gk_score_var_quad"]) if grec else None,
            _opt_float(grec["theta_eb"]) if grec else None,
            _opt_float(grec["gsax_eb"]) if grec else None,
        ))

    # Also ensure GKs who only appeared in `gk_match` still get their linear-Fisher season row
    for (sid, gpid), grec in gk_eb.items():
        if (sid, gpid) in seen_season_keys:
            continue
        resolved_peb.append((
            sid, gpid, SOURCE_LABEL,
            0, 0,
            0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
            0.0, 0.0, 0.0, 0.0, None,
            int(grec["n_shots_faced"]),
            _opt_float(grec["gk_psxg_net"]),
            _opt_float(grec["gk_fisher_info_linear"]),
            _opt_float(grec["gk_score_var_quad"]),
            _opt_float(grec["theta_eb"]),
            _opt_float(grec["gsax_eb"]),
        ))

    fp_hasher = hashlib.sha256()
    fp_hasher.update(json.dumps(gk_prior, sort_keys=True).encode("utf-8"))
    for tag, rows_seq in (
        ("shots", sorted(resolved_shots, key=lambda x: (x[0], x[1], x[2]))),
        ("pm", sorted(resolved_pm, key=lambda x: (x[0], x[1], x[2]))),
        ("gm", sorted(resolved_gm, key=lambda x: (x[0], x[1], x[2]))),
        ("tm", sorted(resolved_tm, key=lambda x: (x[0], x[1], x[2]))),
        ("peb", sorted(resolved_peb, key=lambda x: (x[0], x[1], x[2]))),
    ):
        fp_hasher.update(f"\n[{tag}:{len(rows_seq)}]\n".encode("utf-8"))
        for row in rows_seq:
            fp_hasher.update((repr(row) + "\n").encode("utf-8"))
    bundle_fingerprint = fp_hasher.hexdigest()

    meta_cfg = {"source_label": SOURCE_LABEL, "gk_prior": gk_prior, "bundle_fingerprint": bundle_fingerprint}
    with conn.transaction():
        existing = conn.execute(
            """SELECT id, source_uri, config_json ->> 'bundle_fingerprint'
               FROM agg.lem_runs
               WHERE version = %s AND split = %s AND status = 'published'
               ORDER BY id DESC LIMIT 1""",
            (version, split),
        ).fetchone()
        same_run = (
            existing is not None
            and existing[1] == source_uri
            and existing[2] == bundle_fingerprint
        )
        if same_run:
            run_id = int(existing[0])
        else:
            conn.execute(
                "UPDATE agg.lem_runs SET status = 'superseded' WHERE version = %s AND split = %s AND status = 'published'",
                (version, split),
            )
            run_id = int(
                conn.execute(
                    """INSERT INTO agg.lem_runs
                         (version, split, status, source_uri, config_json, gk_prior_mu, gk_prior_tau2,
                          shots_loaded, player_matches_loaded, gk_matches_loaded, team_matches_loaded,
                          players_season_loaded, started_at, finished_at)
                       VALUES (%s, %s, 'published', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, clock_timestamp())
                       RETURNING id""",
                    (
                        version, split, source_uri, Jsonb(meta_cfg),
                        gk_prior["mu"], gk_prior["tau2"],
                        len(resolved_shots), len(resolved_pm), len(resolved_gm), len(resolved_tm), len(resolved_peb),
                        now_utc,
                    ),
                ).fetchone()[0]
            )

        with conn.cursor() as cur:
            if resolved_shots:
                cur.executemany(
                    """INSERT INTO agg.shot_lem_scores AS s
                         (season_id, match_id, provider_event_key, shot_no, player_id, team_id, gk_player_id,
                          is_goal, is_on_target, is_blocked, is_penalty, has_valid_xy, has_gm_yz, gk_ambiguous,
                          xg_lem, xg_lgbm, xg_stack, psxg_lem, psxg_place, psxg_lgbm, psxg_stack, run_id)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                       ON CONFLICT (season_id, match_id, provider_event_key) DO UPDATE SET
                         shot_no = EXCLUDED.shot_no, player_id = EXCLUDED.player_id,
                         team_id = EXCLUDED.team_id, gk_player_id = EXCLUDED.gk_player_id,
                         is_goal = EXCLUDED.is_goal, is_on_target = EXCLUDED.is_on_target,
                         is_blocked = EXCLUDED.is_blocked, is_penalty = EXCLUDED.is_penalty,
                         has_valid_xy = EXCLUDED.has_valid_xy, has_gm_yz = EXCLUDED.has_gm_yz,
                         gk_ambiguous = EXCLUDED.gk_ambiguous,
                         xg_lem = EXCLUDED.xg_lem, xg_lgbm = EXCLUDED.xg_lgbm, xg_stack = EXCLUDED.xg_stack,
                         psxg_lem = EXCLUDED.psxg_lem, psxg_place = EXCLUDED.psxg_place,
                         psxg_lgbm = EXCLUDED.psxg_lgbm, psxg_stack = EXCLUDED.psxg_stack,
                         run_id = EXCLUDED.run_id, updated_at = now()
                       WHERE (s.shot_no, s.player_id, s.team_id, s.gk_player_id,
                              s.is_goal, s.is_on_target, s.is_blocked, s.is_penalty,
                              s.has_valid_xy, s.has_gm_yz, s.gk_ambiguous,
                              s.xg_lem, s.xg_lgbm, s.xg_stack, s.psxg_lem, s.psxg_place, s.psxg_lgbm, s.psxg_stack)
                          IS DISTINCT FROM
                             (EXCLUDED.shot_no, EXCLUDED.player_id, EXCLUDED.team_id, EXCLUDED.gk_player_id,
                              EXCLUDED.is_goal, EXCLUDED.is_on_target, EXCLUDED.is_blocked, EXCLUDED.is_penalty,
                              EXCLUDED.has_valid_xy, EXCLUDED.has_gm_yz, EXCLUDED.gk_ambiguous,
                              EXCLUDED.xg_lem, EXCLUDED.xg_lgbm, EXCLUDED.xg_stack, EXCLUDED.psxg_lem, EXCLUDED.psxg_place, EXCLUDED.psxg_lgbm, EXCLUDED.psxg_stack)""",
                    [(*row, run_id) for row in resolved_shots],
                )
            if resolved_pm:
                cur.executemany(
                    """INSERT INTO agg.player_match_lem AS p
                         (season_id, match_id, player_id, n_actions, epv_total, epv_arrival,
                          epv_choice, epv_residual, epv_non_shot_arrival, epv_def, run_id)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                       ON CONFLICT (season_id, match_id, player_id) DO UPDATE SET
                         n_actions = EXCLUDED.n_actions, epv_total = EXCLUDED.epv_total,
                         epv_arrival = EXCLUDED.epv_arrival, epv_choice = EXCLUDED.epv_choice,
                         epv_residual = EXCLUDED.epv_residual,
                         epv_non_shot_arrival = EXCLUDED.epv_non_shot_arrival,
                         epv_def = EXCLUDED.epv_def, run_id = EXCLUDED.run_id, updated_at = now()
                       WHERE (p.n_actions, p.epv_total, p.epv_arrival, p.epv_choice, p.epv_residual,
                              p.epv_non_shot_arrival, p.epv_def)
                          IS DISTINCT FROM
                             (EXCLUDED.n_actions, EXCLUDED.epv_total, EXCLUDED.epv_arrival, EXCLUDED.epv_choice, EXCLUDED.epv_residual,
                              EXCLUDED.epv_non_shot_arrival, EXCLUDED.epv_def)""",
                    [(*row, run_id) for row in resolved_pm],
                )
            if resolved_gm:
                cur.executemany(
                    """INSERT INTO agg.gk_match_lem AS g
                         (season_id, match_id, gk_player_id, n_shots_faced, n_goals_conceded,
                          psxg_sum, gk_psxg_net, gk_fisher_info_linear, gk_score_var_quad, run_id)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                       ON CONFLICT (season_id, match_id, gk_player_id) DO UPDATE SET
                         n_shots_faced = EXCLUDED.n_shots_faced, n_goals_conceded = EXCLUDED.n_goals_conceded,
                         psxg_sum = EXCLUDED.psxg_sum, gk_psxg_net = EXCLUDED.gk_psxg_net,
                         gk_fisher_info_linear = EXCLUDED.gk_fisher_info_linear,
                         gk_score_var_quad = EXCLUDED.gk_score_var_quad,
                         run_id = EXCLUDED.run_id, updated_at = now()
                       WHERE (g.n_shots_faced, g.n_goals_conceded, g.psxg_sum, g.gk_psxg_net,
                              g.gk_fisher_info_linear, g.gk_score_var_quad)
                          IS DISTINCT FROM
                             (EXCLUDED.n_shots_faced, EXCLUDED.n_goals_conceded, EXCLUDED.psxg_sum, EXCLUDED.gk_psxg_net,
                              EXCLUDED.gk_fisher_info_linear, EXCLUDED.gk_score_var_quad)""",
                    [(*row, run_id) for row in resolved_gm],
                )
            if resolved_tm:
                cur.executemany(
                    """INSERT INTO agg.team_match_lem AS t
                         (season_id, match_id, team_id, opponent_team_id, is_home, v10_mean, delta_k,
                          epv_sum, epv_diff, goals_for, goals_against, xg_for, xg_against, psxg_conceded, run_id)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                       ON CONFLICT (season_id, match_id, team_id) DO UPDATE SET
                         opponent_team_id = EXCLUDED.opponent_team_id, is_home = EXCLUDED.is_home,
                         v10_mean = EXCLUDED.v10_mean, delta_k = EXCLUDED.delta_k,
                         epv_sum = EXCLUDED.epv_sum, epv_diff = EXCLUDED.epv_diff,
                         goals_for = EXCLUDED.goals_for, goals_against = EXCLUDED.goals_against,
                         xg_for = EXCLUDED.xg_for, xg_against = EXCLUDED.xg_against,
                         psxg_conceded = EXCLUDED.psxg_conceded,
                         run_id = EXCLUDED.run_id, updated_at = now()
                       WHERE (t.opponent_team_id, t.is_home, t.v10_mean, t.delta_k, t.epv_sum, t.epv_diff,
                              t.goals_for, t.goals_against, t.xg_for, t.xg_against, t.psxg_conceded)
                          IS DISTINCT FROM
                             (EXCLUDED.opponent_team_id, EXCLUDED.is_home, EXCLUDED.v10_mean, EXCLUDED.delta_k, EXCLUDED.epv_sum, EXCLUDED.epv_diff,
                              EXCLUDED.goals_for, EXCLUDED.goals_against, EXCLUDED.xg_for, EXCLUDED.xg_against, EXCLUDED.psxg_conceded)""",
                    [(*row, run_id) for row in resolved_tm],
                )
            if resolved_peb:
                cur.executemany(
                    """INSERT INTO agg.player_lem_season AS ps
                         (season_id, player_id, source, n_matches, n_actions,
                          arrival_raw_per_100, arrival_eb_per_100, choice_raw_per_100, choice_eb_per_100,
                          residual_raw_per_100, residual_eb_per_100, total_epv_eb_per_100,
                          epv_non_shot_arrival_raw_per_100, epv_non_shot_arrival_eb_per_100,
                          epv_def_raw_per_100, epv_def_eb_per_100, se_arrival,
                          gk_shots_faced, gk_psxg_net, gk_fisher_info_linear, gk_score_var_quad,
                          gk_theta_eb, gk_gsax_eb, run_id)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                       ON CONFLICT (season_id, player_id, source) DO UPDATE SET
                         n_matches = EXCLUDED.n_matches, n_actions = EXCLUDED.n_actions,
                         arrival_raw_per_100 = EXCLUDED.arrival_raw_per_100,
                         arrival_eb_per_100 = EXCLUDED.arrival_eb_per_100,
                         choice_raw_per_100 = EXCLUDED.choice_raw_per_100,
                         choice_eb_per_100 = EXCLUDED.choice_eb_per_100,
                         residual_raw_per_100 = EXCLUDED.residual_raw_per_100,
                         residual_eb_per_100 = EXCLUDED.residual_eb_per_100,
                         total_epv_eb_per_100 = EXCLUDED.total_epv_eb_per_100,
                         epv_non_shot_arrival_raw_per_100 = EXCLUDED.epv_non_shot_arrival_raw_per_100,
                         epv_non_shot_arrival_eb_per_100 = EXCLUDED.epv_non_shot_arrival_eb_per_100,
                         epv_def_raw_per_100 = EXCLUDED.epv_def_raw_per_100,
                         epv_def_eb_per_100 = EXCLUDED.epv_def_eb_per_100,
                         se_arrival = EXCLUDED.se_arrival,
                         gk_shots_faced = EXCLUDED.gk_shots_faced,
                         gk_psxg_net = EXCLUDED.gk_psxg_net,
                         gk_fisher_info_linear = EXCLUDED.gk_fisher_info_linear,
                         gk_score_var_quad = EXCLUDED.gk_score_var_quad,
                         gk_theta_eb = EXCLUDED.gk_theta_eb,
                         gk_gsax_eb = EXCLUDED.gk_gsax_eb,
                         run_id = EXCLUDED.run_id, updated_at = now()
                       WHERE (ps.n_matches, ps.n_actions, ps.arrival_raw_per_100, ps.arrival_eb_per_100,
                              ps.choice_raw_per_100, ps.choice_eb_per_100, ps.residual_raw_per_100, ps.residual_eb_per_100,
                              ps.total_epv_eb_per_100, ps.epv_non_shot_arrival_raw_per_100, ps.epv_non_shot_arrival_eb_per_100,
                              ps.epv_def_raw_per_100, ps.epv_def_eb_per_100, ps.se_arrival,
                              ps.gk_shots_faced, ps.gk_psxg_net, ps.gk_fisher_info_linear, ps.gk_score_var_quad,
                              ps.gk_theta_eb, ps.gk_gsax_eb)
                          IS DISTINCT FROM
                             (EXCLUDED.n_matches, EXCLUDED.n_actions, EXCLUDED.arrival_raw_per_100, EXCLUDED.arrival_eb_per_100,
                              EXCLUDED.choice_raw_per_100, EXCLUDED.choice_eb_per_100, EXCLUDED.residual_raw_per_100, EXCLUDED.residual_eb_per_100,
                              EXCLUDED.total_epv_eb_per_100, EXCLUDED.epv_non_shot_arrival_raw_per_100, EXCLUDED.epv_non_shot_arrival_eb_per_100,
                              EXCLUDED.epv_def_raw_per_100, EXCLUDED.epv_def_eb_per_100, EXCLUDED.se_arrival,
                              EXCLUDED.gk_shots_faced, EXCLUDED.gk_psxg_net, EXCLUDED.gk_fisher_info_linear, EXCLUDED.gk_score_var_quad,
                              EXCLUDED.gk_theta_eb, EXCLUDED.gk_gsax_eb)""",
                    [(*row, run_id) for row in resolved_peb],
                )

    return {
        "run_id": run_id,
        "reused_run": same_run,
        "bundle_fingerprint": bundle_fingerprint,
        "shots_loaded": len(resolved_shots),
        "player_matches_loaded": len(resolved_pm),
        "gk_matches_loaded": len(resolved_gm),
        "team_matches_loaded": len(resolved_tm),
        "players_season_loaded": len(resolved_peb),
        "gk_prior": gk_prior,
    }


# ---------------------------------------------------------------------------
# 4. Shadow Comparison Report (PLR xG vs xg-v3, PSxG GK vs Live GK, Arrival EB vs Score v11)
# ---------------------------------------------------------------------------


def _binary_ll_brier(probs: list[float], labels: list[int]) -> dict[str, float]:
    p = np.clip(np.asarray(probs, dtype=np.float64), 1e-6, 1.0 - 1e-6)
    y = np.asarray(labels, dtype=np.float64)
    ll = float(-np.mean(y * np.log(p) + (1.0 - y) * np.log(1.0 - p)))
    brier = float(np.mean((p - y) ** 2))
    return {"log_loss": round(ll, 6), "brier": round(brier, 6)}


def compare_lem_shadow(conn, season_id: int, *, top_n: int = 25) -> dict[str, Any]:
    """Generate side-by-side shadow report comparing Vega-LEM v3.1 vs live xg-v3 & Score Vega v11."""
    sid = int(season_id)
    shot_rows = conn.execute(
        """SELECT coalesce(s.xg_stack, s.xg_lem)::float8, v.xg::float8, s.is_goal
           FROM agg.shot_lem_scores s
           JOIN agg.shot_xg v
             ON v.season_id = s.season_id AND v.match_id = s.match_id AND v.shot_no = s.shot_no
           WHERE s.season_id = %s::smallint
             AND s.has_valid_xy IS TRUE
             AND coalesce(s.xg_stack, s.xg_lem) IS NOT NULL
             AND v.xg IS NOT NULL""",
        (sid,),
    ).fetchall()
    shot_cmp = None
    if shot_rows:
        lem_p = [r[0] for r in shot_rows]
        v3_p = [r[1] for r in shot_rows]
        y = [1 if r[2] else 0 for r in shot_rows]
        m_lem = _binary_ll_brier(lem_p, y)
        m_v3 = _binary_ll_brier(v3_p, y)
        shot_cmp = {
            "matched_shots": len(shot_rows),
            "lem_v31": m_lem,
            "xg_v3_live": m_v3,
            "delta_ll": round(m_lem["log_loss"] - m_v3["log_loss"], 6),
        }

    player_rows = conn.execute(
        """SELECT pl.player_id, p.name, pl.position, pl.score::float8, pl.rank,
                  ls.arrival_eb_per_100::float8, ls.epv_non_shot_arrival_eb_per_100::float8,
                  ls.epv_def_eb_per_100::float8, ls.n_actions
           FROM agg.player_lem_season ls
           JOIN agg.player_level pl ON pl.season_id = ls.season_id AND pl.player_id = ls.player_id
           JOIN core.players p ON p.id = ls.player_id
           WHERE ls.season_id = %s::smallint
             AND ls.source = %s
             AND pl.eligible IS TRUE
             AND ls.n_actions >= 50
           ORDER BY ls.arrival_eb_per_100 DESC""",
        (sid, SOURCE_LABEL),
    ).fetchall()
    top_arrival = [
        {
            "player_id": r[0],
            "name": r[1],
            "position": r[2],
            "live_score_v11": round(r[3], 2),
            "live_rank": int(r[4]),
            "arrival_eb_per_100": round(r[5], 4),
            "non_shot_arrival_eb": round(r[6], 4),
            "def_epv_eb": round(r[7], 4),
            "n_actions": int(r[8]),
        }
        for r in player_rows[: int(top_n)]
    ]

    gk_rows = conn.execute(
        """SELECT ls.player_id, p.name, ls.gk_shots_faced, ls.gk_psxg_net::float8,
                  ls.gk_fisher_info_linear::float8, ls.gk_theta_eb::float8, ls.gk_gsax_eb::float8,
                  pl.score::float8
           FROM agg.player_lem_season ls
           JOIN core.players p ON p.id = ls.player_id
           LEFT JOIN agg.player_level pl ON pl.season_id = ls.season_id AND pl.player_id = ls.player_id
           WHERE ls.season_id = %s::smallint
             AND ls.source = %s
             AND ls.gk_shots_faced > 0
           ORDER BY ls.gk_theta_eb DESC NULLS LAST""",
        (sid, SOURCE_LABEL),
    ).fetchall()
    top_gks = [
        {
            "player_id": r[0],
            "name": r[1],
            "shots_faced": int(r[2]),
            "psxg_net": round(r[3], 3) if r[3] is not None else None,
            "fisher_info_linear": round(r[4], 3) if r[4] is not None else None,
            "gk_theta_eb": round(r[5], 4) if r[5] is not None else None,
            "gk_gsax_eb": round(r[6], 3) if r[6] is not None else None,
            "live_score_v11": round(r[7], 2) if r[7] is not None else None,
        }
        for r in gk_rows[: int(top_n)]
    ]

    return {
        "season_id": sid,
        "shot_xg_comparison": shot_cmp,
        "matched_outfield_players": len(player_rows),
        "top_arrival_eb": top_arrival,
        "top_gks_psxg_fisher": top_gks,
    }


def _main(argv: list[str] | None = None) -> int:
    from .store import connect

    parser = argparse.ArgumentParser(description="Vega-LEM v3.1 RDS sidecar sync CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_ing = sub.add_parser("ingest", help="Ingest zstd Parquet bundle into agg.lem_* sidecar tables")
    p_ing.add_argument("--dir", required=True, help="Directory holding Vega-LEM v3.1 Parquet files")
    p_ing.add_argument("--split", required=True, help="Split name (e.g. dev, dev2, locked_test_v3, prod)")
    p_ing.add_argument("--season", type=int, default=None)
    p_cmp = sub.add_parser("compare", help="Generate shadow comparison vs live xg-v3 & Score Vega v11")
    p_cmp.add_argument("--season", type=int, required=True)
    p_cmp.add_argument("--top", type=int, default=25)
    args = parser.parse_args(argv)

    with connect() as conn:
        if args.cmd == "ingest":
            bundle = load_parquet_bundle(args.dir, args.split)
            out = ingest_lem_bundle(conn, bundle, split=args.split, source_uri=str(Path(args.dir).resolve()), season_override=args.season)
        else:
            out = compare_lem_shadow(conn, args.season, top_n=args.top)
    print(json.dumps(out, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
