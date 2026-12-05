"""Shot-by-shot Poisson-Binomial expected points (xPts v3, GH #411 / VI-215).

Replaces team-total Poisson approximation (which floored 0 xG at 0.01 -> 1.01 xPts on 0 shots
and allowed P(>=2 goals) > 0 from a single shot) with exact shot-by-shot Poisson-Binomial
convolution after collapsing mutually-exclusive rebound sequences within REBOUND_WINDOW_SEC.
"""

from math import isfinite

MODEL_VERSION = "xpts-v3"
REBOUND_WINDOW_SEC = 6.0  # consecutive shots by the same team within <= 6 s collapse into one chance


def _clamp_p(p):
    if p is None or isinstance(p, bool) or not isfinite(float(p)):
        return None
    v = float(p)
    if v < 0.0 or v > 1.0:
        return max(0.0, min(1.0, v))
    return v


def collapse_rebounds(shots, window_sec=REBOUND_WINDOW_SEC):
    """Collapse consecutive same-team shots within `window_sec` seconds into a single
    mutually-exclusive possession chance: p_seq = 1 - prod(1 - p_k).

    `shots`: iterable of `(time_seconds, xg)` tuples (or floats `xg` when timestamps absent).
    Returns a list of collapsed independent shot probabilities in [0, 1].
    """
    timed = []
    untimed = []
    for item in shots:
        if isinstance(item, (tuple, list)) and len(item) >= 2:
            t, raw_p = item[0], item[1]
            p = _clamp_p(raw_p)
            if p is None:
                continue
            if t is None or not isfinite(float(t)):
                untimed.append(p)
            else:
                timed.append((float(t), p))
        else:
            p = _clamp_p(item)
            if p is not None:
                untimed.append(p)
    timed.sort(key=lambda x: x[0])
    out = []
    cluster_miss = 1.0
    last_t = None
    for t, p in timed:
        if last_t is not None and (t - last_t) <= window_sec:
            cluster_miss *= (1.0 - p)
            last_t = t
        else:
            if last_t is not None:
                out.append(max(0.0, min(1.0, 1.0 - cluster_miss)))
            cluster_miss = 1.0 - p
            last_t = t
    if last_t is not None:
        out.append(max(0.0, min(1.0, 1.0 - cluster_miss)))
    out.extend(untimed)
    return out


def goal_distribution(shots, window_sec=REBOUND_WINDOW_SEC):
    """Exact Poisson-Binomial goal PMF [P(0), P(1), ..., P(K)] after rebound collapse.
    0 shots returns [1.0] (exact P(0 goals) = 1.0, never a 0.01 floor)."""
    probs = collapse_rebounds(shots, window_sec=window_sec)
    dp = [1.0]
    for p in probs:
        q = 1.0 - p
        nxt = [0.0] * (len(dp) + 1)
        for g, mass in enumerate(dp):
            nxt[g] += mass * q
            nxt[g + 1] += mass * p
        dp = nxt
    return dp


def match_xpts_from_shots(shots_for, shots_against, window_sec=REBOUND_WINDOW_SEC):
    """Exact (xW, xD, xL, xPts) from the two sides' shot lists.
    Guarantees:
    - 0 shots vs 0 shots => (0.0, 1.0, 0.0, 1.0)
    - xW + xD + xL == 1.0
    - xPts == 3 * xW + xD
    """
    pf = goal_distribution(shots_for, window_sec=window_sec)
    pa = goal_distribution(shots_against, window_sec=window_sec)
    xw = xd = xl = 0.0
    for gf, mf in enumerate(pf):
        if mf == 0.0:
            continue
        for ga, ma in enumerate(pa):
            if ma == 0.0:
                continue
            w = mf * ma
            if gf > ga:
                xw += w
            elif gf == ga:
                xd += w
            else:
                xl += w
    total = xw + xd + xl
    if total <= 0.0:
        return 0.0, 1.0, 0.0, 1.0
    xw /= total
    xd /= total
    xl /= total
    return xw, xd, xl, 3.0 * xw + xd
