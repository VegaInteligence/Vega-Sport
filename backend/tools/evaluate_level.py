"""Walk-forward evaluation harness for Score Vega v9.1 vs v10 (GH #125 / VI-66).

Commands:
  evaluate_level.py synthetic --seed N --write-input FILE
      Generates a deterministic synthetic multi-season transfer panel (NOT real performance).
  evaluate_level.py from-db --write-input FILE [--min-minutes 450]
      Extracts consecutive-season player cells & transfer stints from VEGA_EVALUATE_DSN.
  evaluate_level.py report --input FILE --output FILE
      Runs three falsifiable diagnostics and writes canonical JSON + SHA-256:
      1. Addition diagnostic: regresses team-XI mean `own` on club Elo `c` (verifying ψ* = 36.4 - β_B).
      2. 2-index transfer split: regresses Δown on Δleague_elo vs Δ(club_elo - league_elo) on movers.
      3. Walk-forward out-of-sample prediction of next-season level across v9.1, v10 additive, and
         v10 scale-interaction challenger b(league).
"""

import argparse
import hashlib
import json
import os
import random
import sys
from math import isfinite, sqrt
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from vega import level  # noqa: E402

SCHEMA = "vega-level-evaluation-input/1"
REPORT = "vega-level-evaluation-report/1"


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _ols_simple(xs, ys):
    """Simple OLS y = a + b * x -> (a, b, r2)."""
    n = len(xs)
    if n < 3:
        return 0.0, 0.0, 0.0
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx <= 1e-12:
        return my, 0.0, 0.0
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    b = sxy / sxx
    a = my - b * mx
    syy = sum((y - my) ** 2 for y in ys)
    r2 = (sxy * sxy) / (sxx * syy) if syy > 1e-12 else 0.0
    return a, b, r2


def _ols_two(x1s, x2s, ys):
    """2-regressor OLS y = b0 + b1*x1 + b2*x2 -> (b0, b1, b2)."""
    n = len(ys)
    if n < 5:
        return 0.0, 0.0, 0.0
    m1, m2, my = sum(x1s) / n, sum(x2s) / n, sum(ys) / n
    s11 = sum((a - m1) ** 2 for a in x1s)
    s22 = sum((b - m2) ** 2 for b in x2s)
    s12 = sum((a - m1) * (b - m2) for a, b in zip(x1s, x2s))
    s1y = sum((a - m1) * (y - my) for a, y in zip(x1s, ys))
    s2y = sum((b - m2) * (y - my) for b, y in zip(x2s, ys))
    det = s11 * s22 - s12 * s12
    if abs(det) <= 1e-12:
        return my, 0.0, 0.0
    b1 = (s22 * s1y - s12 * s2y) / det
    b2 = (s11 * s2y - s12 * s1y) / det
    b0 = my - b1 * m1 - b2 * m2
    return b0, b1, b2


def _pearson(xs, ys):
    n = len(xs)
    if n < 3:
        return 0.0
    mx, my = sum(xs) / n, sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    den = sqrt(sum((x - mx) ** 2 for x in xs) * sum((y - my) ** 2 for y in ys))
    return num / den if den > 1e-12 else 0.0


def _rmse(preds, actuals):
    if not preds:
        return 0.0
    return sqrt(sum((p - a) ** 2 for p, a in zip(preds, actuals)) / len(preds))


def synthetic(seed=42, n_players=360):
    """Deterministic synthetic two-season panel with explicit movers across weak and strong leagues."""
    rng = random.Random(seed)
    positions = list(level.POSITIONS)
    leagues = [
        ("ELITE", 1780.0),
        ("MID", 1560.0),
        ("WEAK", 1260.0),
    ]
    rows = []
    for pid in range(1, n_players + 1):
        pos = positions[pid % len(positions)]
        psi = level.PSI_BY_POSITION[pos]
        # True latent talent + off-ball talent
        true_talent = rng.gauss(0.0, 11.0)
        lg1_name, lg1_elo = rng.choice(leagues)
        dom1 = rng.gauss(0.0, 140.0)
        club1_elo = lg1_elo + dom1
        lg1_c = (lg1_elo - level.R_REF) / 400.0
        dom1_c = dom1 / 400.0
        # Measured own production responds negatively to league strength and positively to domestic dominance
        own1 = true_talent - 8.5 * lg1_c + 4.5 * dom1_c + rng.gauss(0.0, 4.0)
        share1 = max(0.1, min(1.0, 0.55 + 0.015 * true_talent + rng.gauss(0.0, 0.15)))
        # 35% transfer between seasons
        moved = rng.random() < 0.35
        if moved:
            lg2_name, lg2_elo = rng.choice(leagues)
            dom2 = rng.gauss(0.0, 140.0)
        else:
            lg2_name, lg2_elo, dom2 = lg1_name, lg1_elo, dom1 + rng.gauss(0.0, 25.0)
        club2_elo = lg2_elo + dom2
        lg2_c = (lg2_elo - level.R_REF) / 400.0
        dom2_c = dom2 / 400.0
        own2 = true_talent - 8.5 * lg2_c + 4.5 * dom2_c + rng.gauss(0.0, 4.0)
        share2 = max(0.1, min(1.0, 0.55 + 0.015 * true_talent + rng.gauss(0.0, 0.15)))
        # Target realized global level in season 2 (with mild league scale interaction)
        target2 = true_talent + 0.15 * lg2_c * true_talent + rng.gauss(0.0, 3.0)
        rows.append({
            "season_id": 2022 + (pid % 3),
            "player_id": pid,
            "position": pos,
            "team_id": f"{lg1_name}_{pid % 12}",
            "moved": moved,
            "s1": {
                "own": round(own1, 4),
                "league_elo": round(lg1_elo, 2),
                "club_elo": round(club1_elo, 2),
                "start_share": round(share1, 4),
                "minutes": 1800,
            },
            "s2": {
                "own": round(own2, 4),
                "league_elo": round(lg2_elo, 2),
                "club_elo": round(club2_elo, 2),
                "start_share": round(share2, 4),
                "minutes": 1800,
                "target_level": round(target2, 4),
            },
        })
    rows.sort(key=lambda item: (item["season_id"], item["player_id"]))
    return {
        "schema": SCHEMA,
        "provenance": {
            "kind": "synthetic",
            "seed": seed,
            "description": "Synthetic 2-season player transfer panel for walk-forward Score Vega v9.1 vs v10 diagnostics.",
        },
        "players": rows,
    }


DB_PANEL_SQL = """
WITH base AS (
  SELECT l.season_id, l.player_id, l.position, l.team_id, l.minutes, l.blocks AS own,
         l.start_share,
         coalesce(l.league_level, l.club_level) * 400.0 + 1500.0 AS league_elo,
         l.club_level * 400.0 + 1500.0 AS club_elo,
         l.level AS target_level
  FROM agg.player_level l
  JOIN agg.level_runs r ON r.id = l.run_id AND r.status = 'published'
  WHERE l.universe = 'men' AND l.eligible AND l.linked AND l.minutes >= %(min_minutes)s
)
SELECT a.season_id, a.player_id, a.position, a.team_id, (a.team_id <> b.team_id) AS moved,
       a.own, a.league_elo, a.club_elo, a.start_share, a.minutes,
       b.own, b.league_elo, b.club_elo, b.start_share, b.minutes, b.target_level
FROM base a
JOIN base b ON b.player_id = a.player_id AND b.season_id = a.season_id + 1
ORDER BY a.season_id, a.player_id
"""


def from_db(conn, min_minutes=450):
    rows = []
    for r in conn.execute(DB_PANEL_SQL, {"min_minutes": min_minutes}).fetchall():
        rows.append({
            "season_id": int(r[0]),
            "player_id": int(r[1]),
            "position": r[2],
            "team_id": str(r[3]),
            "moved": bool(r[4]),
            "s1": {"own": float(r[5]), "league_elo": float(r[6]), "club_elo": float(r[7]), "start_share": float(r[8]), "minutes": float(r[9])},
            "s2": {"own": float(r[10]), "league_elo": float(r[11]), "club_elo": float(r[12]), "start_share": float(r[13]), "minutes": float(r[14]), "target_level": float(r[15])},
        })
    return {
        "schema": SCHEMA,
        "provenance": {"kind": "db", "min_minutes": min_minutes, "description": "Consecutive-season men player panel from agg.player_level."},
        "players": rows,
    }


_V10_PSI_BY_POSITION = {
    level.CENTRE_FORWARD: 8.0,
    level.WINGER: 8.5,
    level.ATTACKING_MIDFIELDER: 9.0,
    level.WIDE_MIDFIELDER: 9.0,
    level.CENTRAL_MIDFIELDER: 11.0,
    level.FULL_BACK: 11.5,
    level.DEFENSIVE_MIDFIELDER: 13.0,
    level.GOALKEEPER: 13.0,
    level.CENTRE_BACK: 13.5,
}


def _v10_predict(pos, own, lg_c, dom_c, start_share):
    psi = _V10_PSI_BY_POSITION.get(pos, 10.0)
    club = psi * (lg_c + 0.35 * dom_c)
    clipped = max(0.05, min(0.95, float(start_share)))
    z = level._NORMAL.inv_cdf(clipped)
    gate = max(0.0, min(1.0, (lg_c + 0.75) / 1.5))
    starts = 4.2 * z * (gate if z > 0.0 else 1.0)
    return own + club + starts


def _v11_predict(pos, own, lg_c, dom_c, start_share):
    tau = level.league_translation(lg_c)
    blocks = own * tau if own > 0.0 else own
    return blocks + level.club_prior(pos, lg_c, dom_c) + level.start_share_prior(start_share, lg_c)


def _score_models(players):
    """Evaluate v9.1, legacy v10, v11, and v10 scale-interaction challenger strictly walk-forward by season_id.
    When only one season is present in the panel, beta_scale is kept at 0.0 (no same-season leakage)."""
    v9_preds, v10_preds, v11_preds, v10_scale_preds, targets = [], [], [], [], []
    by_season = {}
    for p in players:
        sid = int(p.get("season_id", 0))
        by_season.setdefault(sid, []).append(p)
    seasons = sorted(by_season)
    fitted_betas = []

    if len(seasons) < 2:
        folds = [(seasons[0], [], players)] if seasons else []
    else:
        folds = []
        prior = []
        for sid in seasons:
            if prior:
                folds.append((sid, list(prior), by_season[sid]))
            prior.extend(by_season[sid])

    for _, train, test in folds:
        if train:
            base_res, inter_x = [], []
            for p in train:
                s1 = p["s1"]
                lg_c = (s1["league_elo"] - level.R_REF) / 400.0
                dom_c = (s1["club_elo"] - s1["league_elo"]) / 400.0
                pred10 = _v10_predict(p["position"], s1["own"], lg_c, dom_c, s1["start_share"])
                base_res.append(p["s2"]["target_level"] - pred10)
                inter_x.append(lg_c * s1["own"])
            _, beta_scale, _ = _ols_simple(inter_x, base_res)
            beta_scale = max(-0.5, min(0.5, beta_scale))
        else:
            beta_scale = 0.0
        fitted_betas.append(beta_scale)

        for p in test:
            s1 = p["s1"]
            lg_c = (s1["league_elo"] - level.R_REF) / 400.0
            club_c = (s1["club_elo"] - level.R_REF) / 400.0
            dom_c = (s1["club_elo"] - s1["league_elo"]) / 400.0
            p9 = s1["own"] + level.PSI * club_c + level.E_STARTS * (s1["start_share"] - 0.5)
            p10 = _v10_predict(p["position"], s1["own"], lg_c, dom_c, s1["start_share"])
            p11 = _v11_predict(p["position"], s1["own"], lg_c, dom_c, s1["start_share"])
            p10_scale = p10 + beta_scale * lg_c * s1["own"]
            v9_preds.append(p9)
            v10_preds.append(p10)
            v11_preds.append(p11)
            v10_scale_preds.append(p10_scale)
            targets.append(p["s2"]["target_level"])

    reported_beta = sum(fitted_betas) / len(fitted_betas) if fitted_betas else 0.0

    def metrics(preds):
        return {
            "n": len(preds),
            "pearson_r": round(_pearson(preds, targets), 6),
            "rmse": round(_rmse(preds, targets), 6),
        }

    return {
        "v9_1": metrics(v9_preds),
        "v10": metrics(v10_preds),
        "v11": metrics(v11_preds),
        "v10_scale_challenger": {**metrics(v10_scale_preds), "beta_scale": round(reported_beta, 6)},
    }


def report(data):
    if not isinstance(data, dict) or data.get("schema") != SCHEMA or not isinstance(data.get("players"), list):
        raise ValueError(f"input must conform to {SCHEMA}")
    players = data["players"]
    # 1. Addition diagnostic: team-level mean own regressed on club Elo c
    by_team = {}
    for p in players:
        s1 = p["s1"]
        slot = by_team.setdefault(p["team_id"], [[], []])
        slot[0].append((s1["club_elo"] - level.R_REF) / 400.0)
        slot[1].append(s1["own"])
    team_c = [sum(v[0]) / len(v[0]) for v in by_team.values() if v[0]]
    team_own = [sum(v[1]) / len(v[1]) for v in by_team.values() if v[1]]
    _, beta_b, r2_b = _ols_simple(team_c, team_own)
    psi_implied = (400.0 / 11.0) - beta_b

    # 2. 2-index transfer split: Δown ~ Δleague_c + Δdom_c on movers
    movers = [p for p in players if p.get("moved")]
    d_lg = [((p["s2"]["league_elo"] - p["s1"]["league_elo"]) / 400.0) for p in movers]
    d_dom = [(((p["s2"]["club_elo"] - p["s2"]["league_elo"]) - (p["s1"]["club_elo"] - p["s1"]["league_elo"])) / 400.0) for p in movers]
    d_own = [(p["s2"]["own"] - p["s1"]["own"]) for p in movers]
    b0, b_league, b_dom = _ols_two(d_lg, d_dom, d_own)

    out = {
        "schema": REPORT,
        "provenance": data["provenance"],
        "real_performance": data["provenance"].get("kind") != "synthetic",
        "players": len(players),
        "movers": len(movers),
        "addition_test": {
            "teams": len(team_c),
            "beta_between": round(beta_b, 6),
            "psi_star_implied": round(psi_implied, 6),
            "r2": round(r2_b, 6),
        },
        "two_index_transfers": {
            "movers": len(movers),
            "intercept": round(b0, 6),
            "slope_delta_league": round(b_league, 6),
            "slope_delta_dominance": round(b_dom, 6),
        },
        "walk_forward": _score_models(players),
    }
    out["sha256"] = hashlib.sha256(canonical(out)).hexdigest()
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_syn = sub.add_parser("synthetic")
    p_syn.add_argument("--seed", type=int, default=42)
    p_syn.add_argument("--write-input", type=Path, required=True)
    p_db = sub.add_parser("from-db")
    p_db.add_argument("--min-minutes", type=int, default=450)
    p_db.add_argument("--write-input", type=Path, required=True)
    p_rep = sub.add_parser("report")
    p_rep.add_argument("--input", type=Path, required=True)
    p_rep.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.cmd == "synthetic":
        args.write_input.write_text(json.dumps(synthetic(args.seed), sort_keys=True, indent=1) + "\n")
        return 0
    if args.cmd == "from-db":
        import psycopg
        dsn = os.environ.get("VEGA_EVALUATE_DSN")
        if not dsn:
            print("VEGA_EVALUATE_DSN is required for from-db", file=sys.stderr)
            return 4
        with psycopg.connect(dsn) as conn:
            payload = from_db(conn, min_minutes=args.min_minutes)
        args.write_input.write_text(json.dumps(payload, sort_keys=True, indent=1) + "\n")
        return 0
    data = json.loads(args.input.read_bytes())
    res = report(data)
    args.output.write_text(json.dumps(res, sort_keys=True, indent=1) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
