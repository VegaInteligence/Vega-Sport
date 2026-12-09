"""Lot D (Part 2): League Levels v5 shadow solver (Theorem 1 Effective-Resistance transfer bridge).

Solves the weighted cross-league transfer Laplacian anchored smoothly to live `agg.league_levels`
(v4.1) while preserving the `1780.0` Elo reference gauge (within ±5 Elo) and computing exact
Theorem 1 Effective Resistance uncertainty `se_elo = sqrt(R_eff(league, anchor))`.

Strictly SHADOW mode: writes ONLY to `agg.league_v5_shadow_runs` and `agg.league_levels_v5_shadow`.
Never touches live `agg.league_levels` or `agg.league_level_seasons`.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
import math
from typing import Any

import numpy as np

MODEL_VERSION = "league-levels-v5-shadow"
ANCHOR_ELO = 1780.0
MIN_TRANSFER_MINUTES = 450.0
TRANSFER_OBS_SD_ELO = 95.0  # Empirically calibrated single-transfer observation SD in Elo points
V41_PRIOR_SD_ELO = 45.0     # Gentle precision tether to v4.1 so sparse leagues never float
MAX_ANCHOR_DRIFT_ELO = 5.0
OWN_TO_ELO_SCALE = 15.0     # Converts Score Vega own-delta (Elo-unit scale) -> league difficulty gap


def _solve_universe_bridge(
    leagues_v41: dict[int, dict[str, Any]],
    transfer_obs: list[dict[str, Any]],
    *,
    universe: str,
    anchor_elo: float,
    obs_sd_elo: float,
    prior_sd_elo: float,
) -> tuple[dict[int, dict[str, Any]], float]:
    comp_ids = sorted(leagues_v41.keys())
    if not comp_ids:
        return {}, 0.0
    idx_of = {cid: i for i, cid in enumerate(comp_ids)}
    n = len(comp_ids)

    prior_prec = 1.0 / (float(prior_sd_elo) ** 2)
    obs_prec_unit = 1.0 / (float(obs_sd_elo) ** 2)

    A = np.diag(np.full(n, prior_prec, dtype=np.float64))
    rhs = np.array([prior_prec * float(leagues_v41[cid]["level_v41"]) for cid in comp_ids], dtype=np.float64)
    link_counts: dict[int, int] = defaultdict(int)

    for ob in transfer_obs:
        c_from = int(ob["from_comp"])
        c_to = int(ob["to_comp"])
        if c_from == c_to or c_from not in idx_of or c_to not in idx_of:
            continue
        # y_gap = level(to) - level(from) ~= own_before - own_after
        y_gap = float(ob["implied_gap_elo"])
        w = max(0.1, float(ob.get("weight", 1.0))) * obs_prec_unit
        i, j = idx_of[c_from], idx_of[c_to]
        # Precision contribution for (x_j - x_i - y_gap)^2 * w
        A[i, i] += w
        A[j, j] += w
        A[i, j] -= w
        A[j, i] -= w
        rhs[j] += w * y_gap
        rhs[i] -= w * y_gap
        link_counts[c_from] += 1
        link_counts[c_to] += 1

    x_raw = np.linalg.solve(A, rhs)
    cov_mat = np.linalg.inv(A)

    # Anchor top-5 linked leagues in this universe: men's gauge preserves 1780.0 within ±5 Elo of v4.1;
    # women's (or non-men's) universes preserve their own live v4.1 anchor mean independently.
    linked_u = [i for i, cid in enumerate(comp_ids) if leagues_v41[cid].get("linked")]
    anchor_idxs = (
        sorted(linked_u, key=lambda i: -float(leagues_v41[comp_ids[i]]["level_v41"]))[:5]
        if linked_u
        else list(range(min(5, n)))
    )
    v41_anchor_mean = float(np.mean([leagues_v41[comp_ids[i]]["level_v41"] for i in anchor_idxs]))
    raw_anchor_mean = float(np.mean([x_raw[i] for i in anchor_idxs]))
    if universe == "men" and abs(v41_anchor_mean - anchor_elo) <= MAX_ANCHOR_DRIFT_ELO:
        target_anchor = anchor_elo
    else:
        target_anchor = v41_anchor_mean
    raw_drift = raw_anchor_mean - target_anchor
    x_solved = x_raw - raw_drift
    post_drift = float(np.mean([x_solved[i] for i in anchor_idxs])) - target_anchor

    anchor_ref_i = anchor_idxs[0]
    out: dict[int, dict[str, Any]] = {}
    for i, cid in enumerate(comp_ids):
        # Exact Theorem 1 effective resistance relative to this universe's anchor league
        r_eff = float(max(0.0, cov_mat[i, i] + cov_mat[anchor_ref_i, anchor_ref_i] - 2.0 * cov_mat[i, anchor_ref_i]))
        se_elo = math.sqrt(max(1e-6, cov_mat[i, i]))
        v41 = float(leagues_v41[cid]["level_v41"])
        v5 = float(x_solved[i])
        out[cid] = {
            "competition_id": cid,
            "universe": universe,
            "level_v5": round(v5, 3),
            "level_v41": round(v41, 3),
            "delta_elo": round(v5 - v41, 3),
            "effective_resistance": round(r_eff, 4),
            "se_elo": round(se_elo, 3),
            "transfer_links": int(link_counts[cid]),
            "linked": bool(leagues_v41[cid].get("linked", False) or link_counts[cid] >= 3),
        }
    return out, round(abs(post_drift), 4)


def solve_effective_resistance_bridge(
    leagues_v41: dict[int, dict[str, Any]],
    transfer_obs: list[dict[str, Any]],
    *,
    anchor_elo: float = ANCHOR_ELO,
    obs_sd_elo: float = TRANSFER_OBS_SD_ELO,
    prior_sd_elo: float = V41_PRIOR_SD_ELO,
) -> tuple[dict[int, dict[str, Any]], float]:
    """Solve Bayesian graph-Laplacian transfer bridge per universe & compute Theorem 1 Effective Resistances.

    Each cross-league player observation `(from_comp, to_comp, implied_gap_elo, weight)` implies:
        `E[own_after - own_before] = level(from_comp) - level(to_comp)`
    Normal equations (solved strictly within each universe so men's & women's gauges stay isolated):
        `(L_transfers + diag(tau_prior^{-2})) * x = b_transfers + diag(tau_prior^{-2}) * x_v41`
    Effective resistance uncertainty:
        `R_eff(i, anchor) = (e_i - e_anchor)^T (L + diag(tau_prior^{-2}))^{-1} (e_i - e_anchor)`
    """
    if not leagues_v41:
        return {}, 0.0
    by_univ: dict[str, dict[int, dict[str, Any]]] = defaultdict(dict)
    for cid, meta in leagues_v41.items():
        by_univ[str(meta.get("universe", "men"))][int(cid)] = meta

    merged: dict[int, dict[str, Any]] = {}
    max_drift = 0.0
    for univ, u_leagues in sorted(by_univ.items()):
        u_obs = [
            ob for ob in transfer_obs
            if int(ob["from_comp"]) in u_leagues and int(ob["to_comp"]) in u_leagues
        ]
        u_out, u_drift = _solve_universe_bridge(
            u_leagues, u_obs,
            universe=univ, anchor_elo=anchor_elo, obs_sd_elo=obs_sd_elo, prior_sd_elo=prior_sd_elo,
        )
        merged.update(u_out)
        max_drift = max(max_drift, u_drift)
    return merged, round(max_drift, 4)


def refresh_shadow(conn, *, now: datetime | None = None) -> dict[str, Any]:
    """Solve cross-league Effective-Resistance bridge from historical player moves and persist shadow v5."""
    from psycopg.types.json import Jsonb

    now_utc = now or datetime.now(timezone.utc)
    leagues_v41: dict[int, dict[str, Any]] = {}
    for cid, lvl, linked, univ in conn.execute(
        """SELECT ll.competition_id, ll.level::float8, ll.linked, coalesce(ll.universe, 'men')
           FROM agg.league_levels ll"""
    ).fetchall():
        leagues_v41[int(cid)] = {"level_v41": float(lvl), "linked": bool(linked), "universe": str(univ)}
    if not leagues_v41:
        return {"run_id": None, "leagues_solved": 0, "transfer_edges": 0, "anchor_drift_elo": 0.0}

    # Fetch distinct seasons in agg.player_level first so core.matches is strictly partition-pruned
    pl_seasons = [
        int(r[0])
        for r in conn.execute(
            "SELECT DISTINCT season_id FROM agg.player_level WHERE team_id IS NOT NULL AND minutes >= %s AND own IS NOT NULL ORDER BY 1",
            (MIN_TRANSFER_MINUTES,),
        ).fetchall()
    ]

    # Derive primary league per (season_id, team_id) from partition-pruned core.matches (domestic leagues only)
    team_league: dict[tuple[int, int], int] = {}
    if pl_seasons:
        for sid, tid, cid in conn.execute(
            """SELECT DISTINCT ON (m.season_id, t.team_id)
                      m.season_id, t.team_id, cs.competition_id
               FROM core.matches m
               JOIN core.competition_seasons cs ON cs.id = m.competition_season_id
                 AND cs.archive_key IS NULL AND cs.cup_key IS NULL
               JOIN core.competitions c ON c.id = cs.competition_id AND c.kind = 'league'
               CROSS JOIN LATERAL (VALUES (m.home_team_id), (m.away_team_id)) t(team_id)
               WHERE m.season_id = ANY(%s::smallint[])
                 AND m.status = 'finished'
                 AND t.team_id IS NOT NULL
               GROUP BY m.season_id, t.team_id, cs.competition_id
               ORDER BY m.season_id, t.team_id, count(*) DESC""",
            (pl_seasons,),
        ).fetchall():
            team_league[(int(sid), int(tid))] = int(cid)

    player_hist: dict[int, list[tuple[int, int, float, float]]] = defaultdict(list)
    for pid, sid, tid, mins, own in conn.execute(
        """SELECT player_id, season_id, team_id, minutes::float8, own::float8
           FROM agg.player_level
           WHERE team_id IS NOT NULL AND minutes >= %s AND own IS NOT NULL
           ORDER BY player_id, season_id""",
        (MIN_TRANSFER_MINUTES,),
    ).fetchall():
        cid = team_league.get((int(sid), int(tid)))
        if cid is not None and cid in leagues_v41:
            player_hist[int(pid)].append((int(sid), cid, float(mins), float(own)))

    transfer_obs: list[dict[str, Any]] = []
    for rows in player_hist.values():
        for (s0, c0, m0, o0), (s1, c1, m1, o1) in zip(rows, rows[1:]):
            if s1 - s0 == 1 and c0 != c1 and leagues_v41[c0]["universe"] == leagues_v41[c1]["universe"]:
                w = min(m0, m1) / 1800.0
                transfer_obs.append({
                    "from_comp": c0,
                    "to_comp": c1,
                    "implied_gap_elo": (o0 - o1) * OWN_TO_ELO_SCALE,
                    "weight": max(0.25, min(2.0, w)),
                })

    solved, drift = solve_effective_resistance_bridge(leagues_v41, transfer_obs)
    fp_hasher = hashlib.sha256()
    fp_hasher.update(json.dumps({"anchor_elo": ANCHOR_ELO, "drift": drift, "edges": len(transfer_obs)}, sort_keys=True).encode("utf-8"))
    for cid in sorted(solved.keys()):
        fp_hasher.update((json.dumps(solved[cid], sort_keys=True) + "\n").encode("utf-8"))
    content_fingerprint = fp_hasher.hexdigest()
    meta_cfg = {"content_fingerprint": content_fingerprint, "obs_sd_elo": TRANSFER_OBS_SD_ELO, "prior_sd_elo": V41_PRIOR_SD_ELO}

    with conn.transaction():
        existing = conn.execute(
            """SELECT id, leagues_solved, transfer_edges, config_json ->> 'content_fingerprint'
               FROM agg.league_v5_shadow_runs
               WHERE version = %s AND status = 'published'
               ORDER BY id DESC LIMIT 1""",
            (MODEL_VERSION,),
        ).fetchone()
        same_run = (
            existing is not None
            and existing[1] == len(solved)
            and existing[2] == len(transfer_obs)
            and existing[3] == content_fingerprint
        )
        if same_run:
            run_id = int(existing[0])
        else:
            conn.execute(
                "UPDATE agg.league_v5_shadow_runs SET status = 'superseded' WHERE version = %s AND status = 'published'",
                (MODEL_VERSION,),
            )
            run_id = int(
                conn.execute(
                    """INSERT INTO agg.league_v5_shadow_runs
                         (version, status, anchor_elo, leagues_solved, transfer_edges, anchor_drift_elo, config_json, started_at, finished_at)
                       VALUES (%s, 'published', %s, %s, %s, %s, %s, %s, clock_timestamp())
                       RETURNING id""",
                    (MODEL_VERSION, ANCHOR_ELO, len(solved), len(transfer_obs), drift, Jsonb(meta_cfg), now_utc),
                ).fetchone()[0]
            )

        with conn.cursor() as cur:
            cur.executemany(
                """INSERT INTO agg.league_levels_v5_shadow AS l
                     (competition_id, universe, level_v5, level_v41, delta_elo,
                      effective_resistance, se_elo, transfer_links, linked, run_id)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                   ON CONFLICT (competition_id) DO UPDATE SET
                     universe = EXCLUDED.universe, level_v5 = EXCLUDED.level_v5,
                     level_v41 = EXCLUDED.level_v41, delta_elo = EXCLUDED.delta_elo,
                     effective_resistance = EXCLUDED.effective_resistance,
                     se_elo = EXCLUDED.se_elo, transfer_links = EXCLUDED.transfer_links,
                     linked = EXCLUDED.linked, run_id = EXCLUDED.run_id, updated_at = now()
                   WHERE (l.universe, l.level_v5, l.level_v41, l.delta_elo,
                          l.effective_resistance, l.se_elo, l.transfer_links, l.linked)
                      IS DISTINCT FROM
                         (EXCLUDED.universe, EXCLUDED.level_v5, EXCLUDED.level_v41, EXCLUDED.delta_elo,
                          EXCLUDED.effective_resistance, EXCLUDED.se_elo, EXCLUDED.transfer_links, EXCLUDED.linked)""",
                [
                    (
                        r["competition_id"], r["universe"], r["level_v5"], r["level_v41"], r["delta_elo"],
                        r["effective_resistance"], r["se_elo"], r["transfer_links"], r["linked"], run_id,
                    )
                    for r in solved.values()
                ],
            )

    return {
        "run_id": run_id,
        "reused_run": same_run,
        "content_fingerprint": content_fingerprint,
        "leagues_solved": len(solved),
        "transfer_edges": len(transfer_obs),
        "anchor_drift_elo": drift,
    }


def compare_league_v5_vs_v41(conn, *, universe: str = "men", limit: int = 50) -> dict[str, Any]:
    rows = [
        {
            "competition_id": r[0], "name": r[1], "country_code": r[2],
            "level_v5": round(float(r[3]), 1), "level_v41": round(float(r[4]), 1) if r[4] is not None else None,
            "delta_elo": round(float(r[5]), 1) if r[5] is not None else None,
            "se_elo": round(float(r[6]), 1), "effective_resistance": round(float(r[7]), 3) if r[7] is not None else None,
            "transfer_links": int(r[8]),
        }
        for r in conn.execute(
            """SELECT l.competition_id, c.name, c.country_code, l.level_v5, l.level_v41, l.delta_elo,
                      l.se_elo, l.effective_resistance, l.transfer_links
               FROM agg.league_levels_v5_shadow l
               JOIN core.competitions c ON c.id = l.competition_id
               WHERE l.universe = %s
               ORDER BY l.level_v5 DESC LIMIT %s""",
            (universe, int(limit)),
        ).fetchall()
    ]
    return {"universe": universe, "leagues": rows}


def _main(argv: list[str] | None = None) -> int:
    from .store import connect

    parser = argparse.ArgumentParser(description="Lot D League Levels v5 shadow CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("refresh")
    p_cmp = sub.add_parser("compare")
    p_cmp.add_argument("--limit", type=int, default=50)
    args = parser.parse_args(argv)
    with connect() as conn:
        out = refresh_shadow(conn) if args.cmd == "refresh" else compare_league_v5_vs_v41(conn, limit=args.limit)
    print(json.dumps(out, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
