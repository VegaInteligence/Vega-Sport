"""Lot D (Part 1): Score Vega v12 shadow evaluator (strictly orthogonal 3-pillar decomposition).

Anti-double-counting & editorial invariants:
  1. Outfield players with Vega-LEM v3.1 coverage (`n_actions >= 100`):
       - Pillar 1 (Arrival):   `PLR xG` per-90 (from `agg.shot_lem_scores`) + strictly NON-SHOT
         `epv_non_shot_arrival_eb_per_100` (`is_shot == 0`, NEVER full `epv_total`!).
       - Pillar 2 (Execution): heavy-prior finishing residual `(goals - PLR_xG) / (shots + N_Y)`
         (`N_Y = 35` — zero overlap with Pillar 1).
       - Pillar 3 (Defence):   `epv_def_eb_per_100` blended 50/50 with existing defensive block
         signal (preserves off-ball/aerial defence under-observed in Opta F24).
       - STRICTLY EXCLUDES `choice_eb_per_100` (externally null on transfers, `p = 0.559`).
  2. Goalkeepers with Vega-LEM v3.1 PSxG coverage (`gk_fisher_info_linear >= 1.5`):
       - Integrates PR #487 linear-Fisher `gk_theta_eb` cleanly onto the exact `Score Vega` scale.
  3. Zero-cliff fallback:
       - Players without Vega-LEM coverage keep their exact live `Score Vega v11` `own` & `score`.
  4. Strictly SHADOW mode:
       - Writes ONLY to `agg.level_v12_shadow_runs` and `agg.player_level_v12_shadow`.
       - Never modifies `agg.player_level`, `agg.award_race`, or any `api.*` view.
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

from . import lem_sync, level

MODEL_VERSION = "score-vega-v12-shadow"
MIN_LEM_ACTIONS = 100
MIN_GK_FISHER_INFO = 1.5
FINISHING_RESIDUAL_PRIOR_SHOTS = 35.0
LEM_BLEND_ALPHA = 0.65  # Conservative orthogonal blend with live v11 own to guarantee zero cliff across feeds

# Position-specific orthogonal pillar weights: (arrival, execution, defence)
PILLAR_WEIGHTS: dict[str, tuple[float, float, float]] = {
    "centre_forward": (0.58, 0.27, 0.15),
    "winger": (0.60, 0.22, 0.18),
    "central_midfielder": (0.52, 0.13, 0.35),
    "defensive_midfielder": (0.40, 0.08, 0.52),
    "full_back": (0.44, 0.08, 0.48),
    "centre_back": (0.28, 0.07, 0.65),
}


def _score_from_level(lvl: float) -> float:
    """Exact Score Vega logistic transform (`level.score_from_level`)."""
    return float(level.score_from_level(lvl))


def _zscore_by_group(
    values: dict[int, float],
    groups: dict[int, tuple[str, str]],
) -> dict[int, float]:
    by_g: dict[tuple[str, str], list[tuple[int, float]]] = defaultdict(list)
    for pid, val in values.items():
        by_g[groups[pid]].append((pid, val))
    out: dict[int, float] = {}
    for items in by_g.values():
        arr = np.asarray([v for _, v in items], dtype=np.float64)
        mu = float(np.mean(arr))
        sd = float(np.std(arr))
        for pid, v in items:
            out[pid] = float(np.clip((v - mu) / sd, -3.5, 3.5)) if sd > 1e-9 else 0.0
    return out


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
    shot_by_pid: dict[int, dict[str, float]],
    *,
    lem_blend_alpha: float = LEM_BLEND_ALPHA,
) -> tuple[list[dict[str, Any]], float | None]:
    """Pure computation of shadow `Score Vega v12` rows from live v11 + Lot B LEM/shot data.

    Guaranteed properties:
      - `choice_eb_per_100` and `epv_total` are NEVER read.
      - Players without LEM coverage receive exact zero-cliff fallback (`own_v12 = live_own_v11`).
    """
    if not live_rows:
        return [], None

    groups = {int(r["player_id"]): (str(r["universe"]), str(r["position"])) for r in live_rows}
    live_own_by_grp: dict[tuple[str, str], list[float]] = defaultdict(list)
    for r in live_rows:
        live_own_by_grp[(str(r["universe"]), str(r["position"]))].append(float(r["own"]))
    grp_own_mu = {g: float(np.mean(vs)) for g, vs in live_own_by_grp.items()}
    grp_own_sd = {g: max(1.0, float(np.std(vs))) for g, vs in live_own_by_grp.items()}

    # Raw orthogonal pillar values for LEM-covered players (STRICTLY NO choice_eb, NO epv_total!)
    ns_arr_raw: dict[int, float] = {}
    plr_xg90_raw: dict[int, float] = {}
    exec_res_raw: dict[int, float] = {}
    def_epv_raw: dict[int, float] = {}
    gk_theta_raw: dict[int, float] = {}

    for r in live_rows:
        pid = int(r["player_id"])
        pos = str(r["position"])
        mins = max(1.0, float(r.get("minutes") or 0.0))
        lem = lem_by_pid.get(pid)
        if lem is None:
            continue
        if pos == "goalkeeper":
            fi = float(lem.get("gk_fisher_info_linear") or 0.0)
            th = lem.get("gk_theta_eb")
            if fi >= MIN_GK_FISHER_INFO and th is not None:
                gk_theta_raw[pid] = float(th)
        else:
            if int(lem.get("n_actions") or 0) < MIN_LEM_ACTIONS:
                continue
            ns_arr_raw[pid] = float(lem["epv_non_shot_arrival_eb_per_100"])
            def_epv_raw[pid] = float(lem["epv_def_eb_per_100"])
            sh = shot_by_pid.get(pid)
            if sh is not None and sh["n_shots"] > 0:
                plr_xg90_raw[pid] = float(sh["plr_xg_sum"]) * 90.0 / mins
                # Heavy-prior finishing residual (N_Y = 35 shots) — strictly orthogonal to PLR xG!
                exec_res_raw[pid] = float(sh["goals_sum"] - sh["plr_xg_sum"]) / (float(sh["n_shots"]) + FINISHING_RESIDUAL_PRIOR_SHOTS)
            else:
                plr_xg90_raw[pid] = 0.0
                exec_res_raw[pid] = 0.0

    z_ns_arr = _zscore_by_group(ns_arr_raw, groups)
    z_plr_xg = _zscore_by_group(plr_xg90_raw, groups)
    z_exec = _zscore_by_group(exec_res_raw, groups)
    z_def = _zscore_by_group(def_epv_raw, groups)
    z_gk = _zscore_by_group(gk_theta_raw, groups)

    computed: list[dict[str, Any]] = []
    for r in live_rows:
        pid = int(r["player_id"])
        pos = str(r["position"])
        univ = str(r["universe"])
        grp = (univ, pos)
        live_own = float(r["own"])
        club_v11 = float(r["club"])
        live_lvl = float(r["level"])
        live_score = float(r["score"])
        live_rank = int(r["rank"])

        p_arr_z = p_exec_z = p_def_z = gk_z = None
        has_lem = False
        if pos == "goalkeeper" and pid in z_gk:
            has_lem = True
            gk_z = z_gk[pid]
            lem_own_equiv = grp_own_mu[grp] + gk_z * grp_own_sd[grp]
            own_v12 = (1.0 - lem_blend_alpha) * live_own + lem_blend_alpha * lem_own_equiv
        elif pos != "goalkeeper" and pid in z_ns_arr:
            has_lem = True
            # Pillar 1 blends non-shot Arrival EB (0.65) + PLR xG per 90 (0.35) — zero shot double-counting!
            p_arr_z = 0.65 * z_ns_arr[pid] + 0.35 * z_plr_xg.get(pid, 0.0)
            p_exec_z = z_exec.get(pid, 0.0)
            live_def_z = r.get("live_def_z")
            if live_def_z is not None and math.isfinite(float(live_def_z)):
                p_def_z = 0.50 * z_def.get(pid, 0.0) + 0.50 * float(np.clip(float(live_def_z), -3.5, 3.5))
            else:
                p_def_z = z_def.get(pid, 0.0)
            w_a, w_e, w_d = PILLAR_WEIGHTS.get(pos, (0.50, 0.15, 0.35))
            comb_z = w_a * p_arr_z + w_e * p_exec_z + w_d * p_def_z
            lem_own_equiv = grp_own_mu[grp] + comb_z * grp_own_sd[grp]
            own_v12 = (1.0 - lem_blend_alpha) * live_own + lem_blend_alpha * lem_own_equiv
        else:
            # Zero-cliff fallback to exact live Score Vega v11
            own_v12 = live_own

        level_v12 = (live_lvl + (own_v12 - live_own)) if has_lem else live_lvl
        score_v12 = _score_from_level(level_v12) if has_lem else live_score
        computed.append({
            "player_id": pid,
            "team_id": r.get("team_id"),
            "position": pos,
            "universe": univ,
            "eligible": bool(r["eligible"]),
            "linked": bool(r["linked"]),
            "minutes": float(r["minutes"]),
            "has_lem_coverage": has_lem,
            "pillar_arrival_z": round(p_arr_z, 5) if p_arr_z is not None else None,
            "pillar_execution_z": round(p_exec_z, 5) if p_exec_z is not None else None,
            "pillar_defence_z": round(p_def_z, 5) if p_def_z is not None else None,
            "gk_psxg_fisher_z": round(gk_z, 5) if gk_z is not None else None,
            "own_v12": round(own_v12, 6),
            "club_v11": round(club_v11, 6),
            "level_v12": round(level_v12, 6),
            "score_v12": round(score_v12, 4),
            "live_score_v11": round(live_score, 4),
            "live_rank_v11": live_rank,
            "score_delta": round(score_v12 - live_score, 4),
        })

    # Assign universe & position ranks (eligible & linked players first, matching live Score Vega ordering)
    by_univ: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_upos: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in computed:
        by_univ[row["universe"]].append(row)
        by_upos[(row["universe"], row["position"])].append(row)

    for rows in by_univ.values():
        rows.sort(key=lambda x: (not (x["eligible"] and x["linked"]), -x["score_v12"], x["player_id"]))
        for idx, row in enumerate(rows, start=1):
            row["rank_v12"] = idx
            row["rank_delta"] = row["live_rank_v11"] - idx  # Positive = climbed in v12!
    for rows in by_upos.values():
        rows.sort(key=lambda x: (not (x["eligible"] and x["linked"]), -x["score_v12"], x["player_id"]))
        for idx, row in enumerate(rows, start=1):
            row["position_rank_v12"] = idx

    elig_v12 = [r["score_v12"] for r in computed if r["eligible"] and r["linked"]]
    elig_v11 = [r["live_score_v11"] for r in computed if r["eligible"] and r["linked"]]
    spearman = _spearman_corr(elig_v12, elig_v11)
    return computed, spearman


def refresh_shadow(conn, season_id: int, *, now: datetime | None = None) -> dict[str, Any]:
    """Compute and persist shadow `Score Vega v12` against live `agg.player_level` (zero live touch)."""
    from psycopg.types.json import Jsonb

    sid = int(season_id)
    now_utc = now or datetime.now(timezone.utc)
    lem_row = conn.execute(
        "SELECT id FROM agg.lem_runs WHERE version = %s AND status = 'published' ORDER BY id DESC LIMIT 1",
        (lem_sync.MODEL_VERSION,),
    ).fetchone()
    lem_run_id = int(lem_row[0]) if lem_row else None

    live_rows = [
        {
            "player_id": int(r[0]), "team_id": r[1], "position": str(r[2]), "universe": str(r[3]),
            "eligible": bool(r[4]), "linked": bool(r[5]), "minutes": float(r[6]),
            "own": float(r[7]), "club": float(r[8]), "level": float(r[9]),
            "score": float(r[10]), "rank": int(r[11]),
            "live_def_z": float(r[12]) if r[12] is not None else None,
        }
        for r in conn.execute(
            """SELECT pl.player_id, pl.team_id, pl.position, pl.universe, pl.eligible, pl.linked, pl.minutes::float8,
                      pl.own::float8, pl.club::float8, pl.level::float8, pl.score::float8, pl.rank,
                      plp.defence::float8
               FROM agg.player_level pl
               LEFT JOIN agg.player_level_positions plp
                 ON plp.season_id = pl.season_id AND plp.player_id = pl.player_id AND plp.position = pl.position
               WHERE pl.season_id = %s::smallint""",
            (sid,),
        ).fetchall()
    ]
    if not live_rows:
        return {"run_id": None, "players_scored": 0, "lem_covered_players": 0, "spearman_vs_v11": None}

    lem_by_pid = {
        int(r[0]): {
            "n_actions": int(r[1]),
            "epv_non_shot_arrival_eb_per_100": float(r[2]),
            "epv_def_eb_per_100": float(r[3]),
            "gk_fisher_info_linear": float(r[4]) if r[4] is not None else 0.0,
            "gk_theta_eb": float(r[5]) if r[5] is not None else None,
        }
        for r in conn.execute(
            """SELECT player_id, n_actions, epv_non_shot_arrival_eb_per_100::float8,
                      epv_def_eb_per_100::float8, gk_fisher_info_linear::float8, gk_theta_eb::float8
               FROM agg.player_lem_season
               WHERE season_id = %s::smallint AND source = %s""",
            (sid, lem_sync.SOURCE_LABEL),
        ).fetchall()
    }

    shot_by_pid = {
        int(r[0]): {"n_shots": int(r[1]), "plr_xg_sum": float(r[2]), "goals_sum": float(r[3])}
        for r in conn.execute(
            """SELECT player_id, count(*)::int,
                      coalesce(sum(coalesce(xg_stack, xg_lem)), 0.0)::float8,
                      coalesce(sum(CASE WHEN is_goal THEN 1.0 ELSE 0.0 END), 0.0)::float8
               FROM agg.shot_lem_scores
               WHERE season_id = %s::smallint
                 AND player_id IS NOT NULL
                 AND is_penalty IS FALSE
                 AND has_valid_xy IS TRUE
               GROUP BY player_id""",
            (sid,),
        ).fetchall()
    }

    rows_v12, spearman = compute_shadow_v12_scores(live_rows, lem_by_pid, shot_by_pid)
    lem_covered = sum(1 for r in rows_v12 if r["has_lem_coverage"])
    sorted_rows = sorted(rows_v12, key=lambda r: int(r["player_id"]))
    fp_hasher = hashlib.sha256()
    fp_hasher.update(
        json.dumps(
            {
                "lem_run_id": lem_run_id,
                "lem_blend_alpha": LEM_BLEND_ALPHA,
                "min_lem_actions": MIN_LEM_ACTIONS,
                "finishing_prior_shots": FINISHING_RESIDUAL_PRIOR_SHOTS,
                "spearman": spearman,
            },
            sort_keys=True,
        ).encode("utf-8")
    )
    for r in sorted_rows:
        fp_hasher.update((json.dumps(r, sort_keys=True) + "\n").encode("utf-8"))
    content_fingerprint = fp_hasher.hexdigest()
    cfg_payload = {
        "lem_blend_alpha": LEM_BLEND_ALPHA,
        "min_lem_actions": MIN_LEM_ACTIONS,
        "finishing_prior_shots": FINISHING_RESIDUAL_PRIOR_SHOTS,
        "content_fingerprint": content_fingerprint,
    }

    with conn.transaction():
        existing = conn.execute(
            """SELECT id, lem_run_id, players_scored, lem_covered_players,
                      config_json ->> 'content_fingerprint'
               FROM agg.level_v12_shadow_runs
               WHERE season_id = %s::smallint AND version = %s AND status = 'published'
               ORDER BY id DESC LIMIT 1""",
            (sid, MODEL_VERSION),
        ).fetchone()
        same_run = (
            existing is not None
            and existing[1] == lem_run_id
            and existing[2] == len(rows_v12)
            and existing[3] == lem_covered
            and existing[4] == content_fingerprint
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
                         (season_id, version, status, lem_run_id, players_scored, lem_covered_players,
                          spearman_vs_v11, config_json, started_at, finished_at)
                       VALUES (%s, %s, 'published', %s, %s, %s, %s, %s, %s, clock_timestamp())
                       RETURNING id""",
                    (sid, MODEL_VERSION, lem_run_id, len(rows_v12), lem_covered, spearman, Jsonb(cfg_payload), now_utc),
                ).fetchone()[0]
            )

        with conn.cursor() as cur:
            cur.executemany(
                """INSERT INTO agg.player_level_v12_shadow AS s
                     (season_id, player_id, team_id, position, universe, eligible, linked, minutes,
                      has_lem_coverage, pillar_arrival_z, pillar_execution_z, pillar_defence_z, gk_psxg_fisher_z,
                      own_v12, club_v11, level_v12, score_v12, rank_v12, position_rank_v12,
                      live_score_v11, live_rank_v11, score_delta, rank_delta, run_id)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                   ON CONFLICT (season_id, player_id) DO UPDATE SET
                     team_id = EXCLUDED.team_id, position = EXCLUDED.position, universe = EXCLUDED.universe,
                     eligible = EXCLUDED.eligible, linked = EXCLUDED.linked, minutes = EXCLUDED.minutes,
                     has_lem_coverage = EXCLUDED.has_lem_coverage,
                     pillar_arrival_z = EXCLUDED.pillar_arrival_z,
                     pillar_execution_z = EXCLUDED.pillar_execution_z,
                     pillar_defence_z = EXCLUDED.pillar_defence_z,
                     gk_psxg_fisher_z = EXCLUDED.gk_psxg_fisher_z,
                     own_v12 = EXCLUDED.own_v12, club_v11 = EXCLUDED.club_v11,
                     level_v12 = EXCLUDED.level_v12, score_v12 = EXCLUDED.score_v12,
                     rank_v12 = EXCLUDED.rank_v12, position_rank_v12 = EXCLUDED.position_rank_v12,
                     live_score_v11 = EXCLUDED.live_score_v11, live_rank_v11 = EXCLUDED.live_rank_v11,
                     score_delta = EXCLUDED.score_delta, rank_delta = EXCLUDED.rank_delta,
                     run_id = EXCLUDED.run_id, updated_at = now()
                   WHERE (s.team_id, s.position, s.universe, s.eligible, s.linked, s.minutes,
                          s.has_lem_coverage, s.pillar_arrival_z, s.pillar_execution_z, s.pillar_defence_z,
                          s.gk_psxg_fisher_z, s.own_v12, s.club_v11, s.level_v12, s.score_v12,
                          s.rank_v12, s.position_rank_v12, s.live_score_v11, s.live_rank_v11,
                          s.score_delta, s.rank_delta)
                      IS DISTINCT FROM
                         (EXCLUDED.team_id, EXCLUDED.position, EXCLUDED.universe, EXCLUDED.eligible, EXCLUDED.linked, EXCLUDED.minutes,
                          EXCLUDED.has_lem_coverage, EXCLUDED.pillar_arrival_z, EXCLUDED.pillar_execution_z, EXCLUDED.pillar_defence_z,
                          EXCLUDED.gk_psxg_fisher_z, EXCLUDED.own_v12, EXCLUDED.club_v11, EXCLUDED.level_v12, EXCLUDED.score_v12,
                          EXCLUDED.rank_v12, EXCLUDED.position_rank_v12, EXCLUDED.live_score_v11, EXCLUDED.live_rank_v11,
                          EXCLUDED.score_delta, EXCLUDED.rank_delta)""",
                [
                    (
                        sid, r["player_id"], r["team_id"], r["position"], r["universe"], r["eligible"], r["linked"],
                        r["minutes"], r["has_lem_coverage"], r["pillar_arrival_z"], r["pillar_execution_z"],
                        r["pillar_defence_z"], r["gk_psxg_fisher_z"], r["own_v12"], r["club_v11"], r["level_v12"],
                        r["score_v12"], r["rank_v12"], r["position_rank_v12"], r["live_score_v11"], r["live_rank_v11"],
                        r["score_delta"], r["rank_delta"], run_id,
                    )
                    for r in rows_v12
                ],
            )

    return {
        "run_id": run_id,
        "reused_run": same_run,
        "content_fingerprint": content_fingerprint,
        "players_scored": len(rows_v12),
        "lem_covered_players": lem_covered,
        "spearman_vs_v11": spearman,
    }


def compare_v12_vs_v11(conn, season_id: int, *, universe: str = "men", top_n: int = 50) -> dict[str, Any]:
    """Generate side-by-side Top-50, Top-20 GK, and biggest risers/fallers report for Hugo."""
    sid = int(season_id)
    run_row = conn.execute(
        """SELECT players_scored, lem_covered_players, spearman_vs_v11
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
                  s.score_v12, s.position_rank_v12, s.live_score_v11, s.live_rank_v11, s.score_delta, s.rank_delta
           FROM agg.player_level_v12_shadow s
           JOIN core.players p ON p.id = s.player_id
           WHERE s.season_id = %s::smallint AND s.universe = %s AND s.position = 'goalkeeper' AND s.eligible IS TRUE
           ORDER BY s.position_rank_v12 LIMIT 20""",
        (sid, universe),
    ).fetchall())

    movers = _fmt(conn.execute(
        """SELECT s.player_id, p.name, s.position, s.has_lem_coverage,
                  s.score_v12, s.rank_v12, s.live_score_v11, s.live_rank_v11, s.score_delta, s.rank_delta
           FROM agg.player_level_v12_shadow s
           JOIN core.players p ON p.id = s.player_id
           WHERE s.season_id = %s::smallint AND s.universe = %s AND s.eligible IS TRUE AND s.has_lem_coverage IS TRUE
           ORDER BY abs(s.score_delta) DESC LIMIT 25""",
        (sid, universe),
    ).fetchall())

    return {
        "season_id": sid,
        "universe": universe,
        "players_scored": int(run_row[0]) if run_row else 0,
        "lem_covered_players": int(run_row[1]) if run_row else 0,
        "spearman_vs_v11": float(run_row[2]) if (run_row and run_row[2] is not None) else None,
        "top_players": top_all,
        "top_goalkeepers": top_gks,
        "biggest_movers": movers,
    }


def _main(argv: list[str] | None = None) -> int:
    from .store import connect

    parser = argparse.ArgumentParser(description="Lot D Score Vega v12 shadow CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_ref = sub.add_parser("refresh")
    p_ref.add_argument("--season", type=int, required=True)
    p_cmp = sub.add_parser("compare")
    p_cmp.add_argument("--season", type=int, required=True)
    p_cmp.add_argument("--top", type=int, default=50)
    args = parser.parse_args(argv)
    with connect() as conn:
        out = refresh_shadow(conn, args.season) if args.cmd == "refresh" else compare_v12_vs_v11(conn, args.season, top_n=args.top)
    print(json.dumps(out, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
