"""Score Vega v11, the single player ranking.

The level estimates the Elo points a club gains with the player relative to an ordinary
player at his position. The match grades use the same observations independently.

  position   eight outfield positions and the goalkeeper: a v8 winger's slot is an attacking
             midfielder, a wide midfielder or a winger (judge);
  match      the five blocks of the v8 against the position's reference group (the attack is
             one group), the defence read in its context on a variance-stabilised scale
             (expectations, deviation);
  talent     per block and position, the rate over two seasons (the season before for half)
             drawn towards the position's mean by the minutes: ẑ = μ + C (C + D)⁻¹ (y − μ)
             over the positions the player has acquired (shrunk); the defence talent is kept
             within ± DEFENCE_BOUND;
  level      V_r = Σ_b price(r, b) · ẑ(b, r), centred on the position, weighted by the
             minutes at each position, plus E_STARTS · (start share − the position's mean)
             and PSI · the club's Elo above the mean, in units of 400 (levels);
  score      100 / (1 + 10^(−(level − median) / SCALE)).

The user's choices (23 and 24 November 2026): the club weighs PSI = 10; retention stays a
block; no support-striker position (one price list for the attack); the defence talent is
bounded at 2.0. λ and σ, ρ and δ, and the attack's price list are measured on a finished
year (measure) and kept with its run.

v9.1 (the user's choice of 24 November 2026 after a measure on the production base,
FAILURE_MODES §54): the keeper's λ is a setting, the same for every year (KEEPER_LAMBDA); a
keeper without goals prevented on half his minutes in goal is flagged, not measured
(KEEPER_MEASURED_SHARE); the men's full-backs are centred above their mean (POSITION_OFFSETS).
"""

from collections import defaultdict
from math import exp, log, sqrt
from statistics import NormalDist

from . import power, unified_engine

LEVEL_VERSION = power.METHOD_VERSION  # a run of another version is not read, and its year is computed again (stale)
CENTRE_FORWARD, ATTACKING_MIDFIELDER, WINGER, WIDE_MIDFIELDER = "centre_forward", "attacking_midfielder", "winger", "wide_midfielder"
CENTRAL_MIDFIELDER, DEFENSIVE_MIDFIELDER, FULL_BACK, CENTRE_BACK = "central_midfielder", "defensive_midfielder", "full_back", "centre_back"
GOALKEEPER = "goalkeeper"
ATTACK = (CENTRE_FORWARD, ATTACKING_MIDFIELDER, WINGER, WIDE_MIDFIELDER)
OUTFIELD = ATTACK + (CENTRAL_MIDFIELDER, DEFENSIVE_MIDFIELDER, FULL_BACK, CENTRE_BACK)
POSITIONS = OUTFIELD + (GOALKEEPER,)
ATTACK_GROUP = "attack"  # the reference group of the four attacking positions
PRICED = (CENTRE_FORWARD, ATTACKING_MIDFIELDER, WINGER)  # the positions the attack's price list is fitted on
# The v8 role whose block weights a position announces.
ROLE = {CENTRE_FORWARD: "centre_forward", ATTACKING_MIDFIELDER: "winger", WINGER: "winger", WIDE_MIDFIELDER: "winger",
        CENTRAL_MIDFIELDER: "central_midfielder", DEFENSIVE_MIDFIELDER: "defensive_midfielder", FULL_BACK: "full_back", CENTRE_BACK: "centre_back"}
# Two positions a player moves between without changing trade: their talents are more alike.
ADJACENT = frozenset(frozenset(pair) for pair in (
    (CENTRE_FORWARD, ATTACKING_MIDFIELDER), (CENTRE_FORWARD, WINGER), (ATTACKING_MIDFIELDER, WINGER), (ATTACKING_MIDFIELDER, CENTRAL_MIDFIELDER),
    (WINGER, WIDE_MIDFIELDER), (WIDE_MIDFIELDER, CENTRAL_MIDFIELDER), (WIDE_MIDFIELDER, FULL_BACK), (WIDE_MIDFIELDER, ATTACKING_MIDFIELDER),
    (CENTRAL_MIDFIELDER, DEFENSIVE_MIDFIELDER), (DEFENSIVE_MIDFIELDER, CENTRE_BACK), (CENTRE_BACK, FULL_BACK), (FULL_BACK, WINGER)))
BLOCKS = ("finishing", "creation", "progression", "defence", "retention")
NB = len(BLOCKS)
DEFENCE = BLOCKS.index("defence")

# Settings, stored with every run (agg.level_runs.settings).
R_REF = 1500.0  # fixed inter-season Elo reference (no moving seasonal mean)
SCORE_ANCHOR = 0.0  # fixed inter-season /100 score anchor (no moving seasonal median)
E = 9.1  # Elo points for one standard deviation of a position's composition (study: 13.8 ± 1.7 per composition sd)
E_STARTS = 13.4  # legacy v9.1 reference constant kept for diagnostics
START_SHARE_SIGMA = 2.0  # Elo points per probit SD Φ⁻¹(start_share) centered on position's minute-weighted mean
START_SHARE_CAP = 2.5  # v11: maximum ±2.5 Elo contribution from start share (01 §4.3)
START_SHARE_CLIP = (0.05, 0.95)
GOAL = 163.0  # Elo points for one goal prevented per 90 minutes (before spread matching)
KEEPER_LAMBDA = 13291.0
KEEPER_V0 = unified_engine.GK_DEFAULT_V0  # v11 Fisher/Bernoulli shot-variance prior (01 §3.A)
KEEPER_V90_REF = unified_engine.GK_DEFAULT_V90_REF
KEEPER_MEASURED_SHARE = 0.5
KEEPER_BIAS_PRIOR_SHOTS = 75.0  # empirical-Bayes prior shots (sigma^2/tau^2) for per-competition-season xGOT bias centering
KEEPER_DEFAULT_Q0 = 3.5  # default average on-target shots faced per 90 when saves/goals_conceded absent
KEEPER_SCALE_BOUNDS = (0.35, 1.5)  # bounds on reference spread-matching multiplier σ_out / σ_gk
MIN_CORR_PLAYERS = 15  # minimum reference players per role to estimate inter-block correlation R_r
CORR_SHRINK_N = 15.0  # Ledoit-Wolf shrinkage weight toward identity I_5: alpha = shrink_n / (shrink_n + n)
CORR_SCALE_BOUNDS = (0.75, 1.50)  # conservative clamp on sqrt((p^T R_r p) / (p^T p))
POSITION_OFFSETS = {"men": {FULL_BACK: -1.05}}
PSI = 5.0  # v11: light uniform club context prior across all 9 positions (01 §4.2)
DOM_CLUB_WEIGHT = 0.85  # upper weight of domestic dominance (club_elo - league_elo) at league_elo >= 1700
PSI_BY_POSITION = {pos: PSI for pos in POSITIONS}
PREVIOUS_WEIGHT = 0.5  # legacy cell-mix weight; v11 rolling temporal decay uses unified_engine.time_weight (H=240 d)
ACQUIRED_MINUTES = 450  # weighted minutes for a secondary position to be judged (01 §1)
SOFTCAP_THRESHOLD = unified_engine.SOFTCAP_THRESHOLD  # 2.5 SD linear core
SOFTCAP_LIMIT = unified_engine.SOFTCAP_LIMIT  # 4.0 SD C1-smooth asymptotic limit
DEFENCE_BOUND = SOFTCAP_LIMIT  # v11: symmetric softcap(2.5, 4.0) removes the ±2.0 CB/DM glass ceiling
BLOCK_BOUND = SOFTCAP_LIMIT
SCALE = 36.0  # Elo points of level for ten to one on the score's curve
COMPETITION_EVENTS = 50.0  # events for which a competition's own effect counts half
FULL_MATCH = 60  # minutes of a match that measures the noise and the spread
MIN_FULL_MATCHES = 8  # of a player, for him to count in that measure
MIN_PLAYERS = 30  # for a position and a block to have a measure of their own
MAX_LAMBDA = 60000.0
DEFAULT_LAMBDA, DEFAULT_SD = 3000.0, 1.0  # a position and block without a measure
BORROW_LAMBDA, BORROW_SD = 30000.0, 0.5  # the wide midfielder takes the winger's measure above this noise or under this share of its spread
MIN_PAIRS, MIN_PAIRS_OWN = 20, 40  # players of two positions for a correlation; for the adjacent and the others to have their own
DEFAULT_RHO, MAX_RHO = 0.5, 0.98
EXECUTION_ALPHA_XG = 12.0  # prior npxG volume for finishing execution shrinkage (np_goals - npxg)

# Score Vega v10 outfield block specification: (name, kind, direction, denom_or_attempts, weight).
# Finishing drops -big_chances_missed and separates chance generation (npxg 0.70, shots_on_target 0.10)
# from finishing execution (np_goals - npxg 0.20, shrunk by npxg exposure).
V10_OUTFIELD_BLOCKS = {
    "finishing": [
        ("npxg", "volume", 1, None, 0.65),
        ("shots_on_target", "volume", 1, None, 0.10),
        ("finishing_execution", "execution", 1, "npxg", 0.25),
    ],
    "creation": [
        ("assists", "volume", 1, None, 0.20),
        ("xa", "volume", 1, None, 0.35),
        ("chances_created", "volume", 1, None, 0.25),
        ("big_chances_created", "volume", 1, None, 0.20),
    ],
    "progression": [
        ("passes_into_final_third", "volume", 1, None, 0.25),
        ("progressive_passes", "volume", 1, None, 0.30),
        ("progressive_carries", "volume", 1, None, 0.25),
        ("dribbles_succeeded", "conditional", 1, "dribbles_total", 0.20),
    ],
    "defence": [
        (spec[0], spec[1], spec[2], spec[3] if len(spec) > 3 else None, 1.0 / len(power.OUTFIELD_BLOCKS["defence"]))
        for spec in power.OUTFIELD_BLOCKS["defence"]
    ],
    "retention": [
        ("accurate_passes", "conditional", 1, "accurate_passes_total", 0.50),
        ("dispossessed", "volume", -1, None, 0.25),
        ("touches", "volume", 1, None, 0.25),
    ],
}

# Prior horizons (minutes equivalent) per component for conjugate shrinkage.
COMPONENT_PRIOR_MINUTES = {
    "npxg": 600.0,
    "shots_on_target": 600.0,
    "finishing_execution": 3500.0,
    "assists": 1800.0,
    "xa": 700.0,
    "chances_created": 700.0,
    "big_chances_created": 1200.0,
    "passes_into_final_third": 700.0,
    "progressive_passes": 700.0,
    "progressive_carries": 900.0,
    "dribbles_succeeded": 900.0,
    "accurate_passes": 600.0,
    "dispossessed": 900.0,
    "touches": 500.0,
}
_NORMAL = NormalDist()

# A player's sums at a position and a club (agg.player_level_cells): the minutes judged, each
# block's minutes and sum of match values, and for a keeper the minutes with goals prevented
# known and their sum.
MINUTES, BLOCK_MINUTES, BLOCK_SUMS, KEEPER_MINUTES, KEEPER_GOALS = 0, 1, 1 + NB, 1 + 2 * NB, 2 + 2 * NB
CELL = 3 + 2 * NB


def empty_cell():
    return [0.0] * CELL


def announced(position):
    """The share of each block in an outfield position's level, as the method announces it."""
    return [power.WEIGHTS[ROLE[position]][b] for b in BLOCKS]


def adjacent(a, b):
    return frozenset((a, b)) in ADJACENT


# Mathematics -----------------------------------------------------------------


def component_value(row, name):
    """Read a v10 component value from a player-match row (derived `finishing_execution` = np_goals - npxg)."""
    if name == "finishing_execution":
        goals, npxg = row.get("np_goals"), row.get("npxg")
        if goals is None or npxg is None:
            return None
        return float(goals) - float(npxg)
    val = row.get(name)
    return None if val is None else float(val)


def conjugate_volume_score(obs, exp_, var_exp, alpha):
    """Gamma-Poisson empirical Bayes log-rate multiplier with second-order Jensen bias correction:
    log((X + α) / (H + α)) + H_var / (2 (H + α)^2). Exposure-dependent shrinkage; None if H <= 0."""
    if exp_ is None or exp_ <= 0.0 or alpha <= 0.0:
        return None
    denom = exp_ + alpha
    raw = log(max(obs + alpha, 1e-9) / denom)
    jensen = max(var_exp, 0.0) / (2.0 * denom * denom)
    return raw + jensen


def conjugate_conditional_score(made, expected_made, tried, alpha):
    """Context-centered Beta-Binomial shrunk excess rate: (M - H_m) / (T + α). None if T <= 0."""
    if tried is None or tried <= 0.0 or alpha <= 0.0:
        return None
    return (made - expected_made) / (tried + alpha)


def conjugate_execution_score(diff_sum, npxg_sum, alpha_exec=EXECUTION_ALPHA_XG):
    """Finishing execution (np_goals - npxg) shrunk by shot-volume exposure (npxg + α_exec)."""
    if npxg_sum is None or npxg_sum <= 0.0 or alpha_exec <= 0.0:
        return None
    return diff_sum / (npxg_sum + alpha_exec)


def club_prior(position, league_c, dom_c=0.0, *, league_elo=None, club_minute_share=1.0):
    """Score Vega v11 light club context prior (01 §4.2): PSI=5.0 with league-gated positive
    dominance (0.25 at league_elo <= 1400 linearly to 0.85 at >= 1700; negative always 0.85)."""
    psi = PSI_BY_POSITION.get(position, PSI)
    eff_elo = (R_REF + 400.0 * float(league_c)) if league_elo is None else float(league_elo)
    return unified_engine.club_prior_v11(league_c, dom_c, eff_elo, club_minute_share, psi=psi)


def _start_z(share):
    clipped = max(START_SHARE_CLIP[0], min(START_SHARE_CLIP[1], float(share)))
    return _NORMAL.inv_cdf(clipped)


def start_share_prior(share, league_c=0.0, *, pos_mean_z=None):
    """Per-position centered revealed-preference start-share prior:
    clamp(σ_s · (Φ⁻¹(clip(share)) − m_pos), ±START_SHARE_CAP).
    Centered on each position's minute-weighted reference mean so 95%-starting CBs/GKs never
    receive a structural bonus over 72%-starting rotated attackers. Neutral 0.0 when unknown."""
    if share is None:
        return 0.0
    z = _start_z(share)
    ref_z = 0.0 if pos_mean_z is None else float(pos_mean_z)
    raw = START_SHARE_SIGMA * (z - ref_z)
    return max(-START_SHARE_CAP, min(START_SHARE_CAP, raw))


def score_from_level(level_val, anchor=SCORE_ANCHOR):
    """Fixed inter-season /100 score curve anchored at `anchor` (SCORE_ANCHOR = 0.0)."""
    return 100.0 / (1.0 + 10.0 ** (-(level_val - anchor) / SCALE))


def shrunk(obs, positions, rho, mu):
    """The talents of one block at a player's positions (§ 4.2). obs: {position: (rate in
    talent standard deviations, noise variance = λ / minutes)}; the prior has mean
    mu[position], variance 1 and correlation rho(a, b) between two positions. A position
    without a match learns from the others through rho."""
    seen = [r for r in positions if r in obs]
    if not seen:
        return {r: mu[r] for r in positions}
    a = [[(1.0 + obs[x][1]) if x == y else rho(x, y) for y in seen] for x in seen]
    weights = power._solve(a, [obs[r][0] - mu[r] for r in seen])
    return {r: mu[r] + sum((1.0 if r == x else rho(r, x)) * w for x, w in zip(seen, weights)) for r in positions}


def poisson(cells, nf, iterations=40):
    """counts ~ Poisson(exposure · exp(θ₀ + θ · f)) by maximum likelihood, on cells
    {features (nf numbers): [sum of counts, sum of exposures]}: (θ, standard errors), or
    None when nothing was counted."""
    items = [((1.0,) + tuple(f), c[0], c[1]) for f, c in cells.items() if c[1] > 0]
    counted, exposed = sum(i[1] for i in items), sum(i[2] for i in items)
    if counted <= 0 or exposed <= 0:
        return None
    k = nf + 1
    theta = [log(counted / exposed)] + [0.0] * nf
    hessian = None
    for _ in range(iterations):
        gradient = [0.0] * k
        hessian = [[1e-9 if i == j else 0.0 for j in range(k)] for i in range(k)]
        for f, x, w in items:
            mean = w * exp(sum(a * b for a, b in zip(theta, f)))
            for i in range(k):
                gradient[i] += (x - mean) * f[i]
                mf = mean * f[i]
                for j in range(i, k):
                    hessian[i][j] += mf * f[j]
        for i in range(k):
            for j in range(i):
                hessian[i][j] = hessian[j][i]
        try:
            step = power._solve(hessian, gradient)
        except ZeroDivisionError:
            break
        step = [max(-2.0, min(2.0, x)) for x in step]
        theta = [a + b for a, b in zip(theta, step)]
        if max(abs(x) for x in step) < 1e-9:
            break
    try:
        inverse = power._inverse(hessian)
        errors = [sqrt(max(inverse[i][i], 0.0)) for i in range(k)]
    except ZeroDivisionError:
        errors = [float("nan")] * k
    return theta, errors


# c(e) = E[2 √(X + 3/8)] for X ~ Poisson(e): the centre of the variance-stabilised scale, tabulated.
_STEP, _TOP = 0.02, 60.0


def _centre_exact(e):
    if e <= 0:
        return 2 * sqrt(0.375)
    p, total, k = exp(-e), 0.0, 0
    last = int(e + 12 * sqrt(e) + 20)
    while k <= last:
        total += p * 2 * sqrt(k + 0.375)
        k += 1
        p *= e / k
    return total


_CENTRES = [_centre_exact(i * _STEP) for i in range(int(_TOP / _STEP) + 2)]


def stabilised_centre(e):
    if e >= _TOP:
        return 2 * sqrt(e + 0.375) - 0.25 / sqrt(e)
    x = e / _STEP
    i = int(x)
    return _CENTRES[i] + (x - i) * (_CENTRES[i + 1] - _CENTRES[i])


def deviation(x, expected, minutes, direction, s, s_stabilised):
    """One indicator's deviation in a match: (x − x̂) / s, or, with a stabilised spread, on
    the scale where a count's noise no longer grows with the count: a single great match
    weighs less than the same total spread over several (§ 12.3)."""
    if s_stabilised is None:
        return direction * (x - expected) / s
    return direction * sqrt(minutes / 90) * (2 * sqrt(max(x, 0.0) + 0.375) - stabilised_centre(expected)) / s_stabilised


def noise_and_spread(groups):
    """(λ, σ) from each player's per-90 values in his full matches, by a one-way analysis of
    variance: λ the minutes for which the noise of a mean equals the spread between
    players' talents, σ that spread per 90 minutes. None below MIN_PLAYERS players of
    MIN_FULL_MATCHES matches."""
    g = [v for v in groups if len(v) >= MIN_FULL_MATCHES]
    if len(g) < MIN_PLAYERS:
        return None
    n = sum(len(v) for v in g)
    means = [sum(v) / len(v) for v in g]
    grand = sum(sum(v) for v in g) / n
    within = sum(sum((x - m) ** 2 for x in v) for v, m in zip(g, means)) / (n - len(g))
    size = (n - sum(len(v) ** 2 for v in g) / n) / (len(g) - 1)
    between = sum(len(v) * (m - grand) ** 2 for v, m in zip(g, means)) / (len(g) - 1)
    talent = max((between - within) / size, 1e-9)
    return min(90 * within / talent, MAX_LAMBDA), sqrt(talent)


def price_list(sigma, shares, matches):
    """One price per block for the attack (§ 11.4): the Elo points of one unit of a block's
    value, the same at every attacking position. sigma: {position: [σ per block]}, shares:
    {position: [announced share per block]}, matches: {position: weight}. The shares the
    list achieves, price_b · σ_rb / Σ, come closest in logs to the announced ones, and a
    standard deviation of every block is worth E on average over the positions."""
    positions = [r for r in sigma if matches.get(r, 0) > 0]

    def loss(u):
        prices = [exp(x) for x in u]
        total = 0.0
        for r in positions:
            worth = [prices[b] * sigma[r][b] for b in range(NB)]
            whole = sum(worth)
            total += matches[r] * sum((log(worth[b] / whole) - log(shares[r][b])) ** 2 for b in range(NB))
        return total

    u, step = [0.0] * NB, 1.0
    best = loss(u)
    while step > 1e-6:
        moved = False
        for b in range(NB - 1):  # the last block's price is the unit
            for sign in (1, -1):
                v = u[:]
                v[b] += sign * step
                tried = loss(v)
                if tried < best - 1e-13:
                    u, best, moved = v, tried, True
        if not moved:
            step /= 2
    prices = [exp(x) for x in u]
    scale = E * sum(matches[r] for r in positions) / sum(matches[r] * sum(prices[b] * sigma[r][b] for b in range(NB)) for r in positions)
    return [scale * p for p in prices]


# Positions -------------------------------------------------------------------


def _winger_slot(pos):
    """The position of a v8 winger's slot: a slot is a row (its tens) and a place across."""
    if pos // 10 in (8, 9) and pos % 10 in (4, 5, 6):
        return ATTACKING_MIDFIELDER
    if pos // 10 in (6, 7) and pos % 10 in (1, 2, 8, 9):
        return WIDE_MIDFIELDER
    return WINGER


def centre_back_slot(pos):
    return bool(pos) and pos > 3 and pos // 10 == 3 and pos % 10 not in (1, 2, 8, 9)


def judge(rows, main, faced):
    """The player-matches the level judges, each given its `position`, its reference `group`
    and whether it had a `slot` in the line-up. rows carry the v8 role (power.assign_roles);
    main: {player: his main v8 role}; faced: {(match, player)} the keeper of a shot.
    Left out: an outfield player's match in goal, and the match of an outfield player who
    kept goal for a shot; a substitute the v8 files in goal for want of a line is read at
    his main role."""
    played = {}
    for r in rows:
        pos = r["position_id"]
        if r["role"] == "winger" and pos and pos > 3:
            by = played.setdefault(r["player_id"], {})
            slot = _winger_slot(pos)
            by[slot] = by.get(slot, 0.0) + r["minutes_played"]
    kept = []
    for r in rows:
        player, role, pos = r["player_id"], r["role"], r["position_id"]
        slot = bool(pos and pos > 3)
        if role == GOALKEEPER and main.get(player) not in (None, GOALKEEPER):
            if pos == 11 or power.has_keeper_evidence(r):
                continue
            role, slot = main[player], False
        if role == "winger":
            by = played.get(player)
            role = _winger_slot(pos) if slot else max((WINGER, ATTACKING_MIDFIELDER, WIDE_MIDFIELDER), key=lambda x: by.get(x, 0.0)) if by else WINGER
        if role not in POSITIONS:
            continue
        if role != GOALKEEPER and (r["match_id"], player) in faced:
            continue
        r["position"], r["group"], r["slot"] = role, ATTACK_GROUP if role in ATTACK else role, slot
        kept.append(r)
    return kept


# Levels ----------------------------------------------------------------------


def _mixed(now, before, players=None):
    """{player: {position: [minutes of the season, minutes of the two seasons, the two
    seasons' sums with the season before at PREVIOUS_WEIGHT]}}, clubs added, for the players
    of the season."""
    out = {}
    for (player, position, _), c in now.items():
        if players is not None and player not in players:
            continue
        e = out.setdefault(player, {}).setdefault(position, [0.0, 0.0, empty_cell()])
        e[0] += c[MINUTES]
        e[1] += c[MINUTES]
        for i in range(CELL):
            e[2][i] += c[i]
    for (player, position, _), c in before.items():
        if player not in out:
            continue
        e = out[player].setdefault(position, [0.0, 0.0, empty_cell()])
        e[1] += c[MINUTES]
        for i in range(CELL):
            e[2][i] += PREVIOUS_WEIGHT * c[i]
    return out


def mix_continuous_matches(match_rows, as_of_date):
    """Continuous 24-month rolling match aggregation (Score Vega v11, 01 §1 & §2.D).

    Eliminates the August-1st discrete season cliff via `unified_engine.time_weight(age_days)`
    (H = 240 d, cosine taper on [545, 730] d) and applies per-match asymmetric league translation
    with the explicit national-cup guard `rho_m = min(L, Elo_opp + 150)`.
    """
    from . import elo_v2

    acc = {}
    for m in match_rows:
        md = m.get("match_date")
        if md is None:
            continue
        age = float((as_of_date - md).days)
        if age < 0.0:
            continue
        w = unified_engine.time_weight(age)
        if w <= 0.0:
            continue
        pid = m["player_id"]
        mins = float(m.get("minutes") or 0.0)
        if mins <= 0.0:
            continue
        stakes = float(m.get("stakes", 1.0))
        eff_w = w * stakes * (mins / 90.0)
        rho_m = elo_v2.match_translation_rho(
            float(m.get("opp_elo") or R_REF),
            plateau_elo=m.get("plateau_elo"),
            league_elo=m.get("league_elo"),
            is_national_cup=bool(m.get("is_national_cup")),
        )
        tau_m = elo_v2.league_translation(rho_m)
        raw_v = float(m.get("raw_value") or 0.0)
        trans_v = tau_m * max(raw_v, 0.0) + min(raw_v, 0.0)
        slot = acc.setdefault(pid, {"weight": 0.0, "minutes": 0.0, "raw_value": 0.0, "translated_value": 0.0})
        slot["weight"] += eff_w
        slot["minutes"] += mins
        slot["raw_value"] += eff_w * raw_v
        slot["translated_value"] += eff_w * trans_v
    return acc


def _acquired(mine):
    """A player's main position (most weighted minutes) and the positions he is judged at:
    the main one, then those of ACQUIRED_MINUTES over the two seasons. A keeper is a keeper."""
    base = max(sorted(mine), key=lambda r: mine[r][2][MINUTES])
    if base == GOALKEEPER:
        return base, [base]
    return base, [base] + [r for r in sorted(mine, key=lambda r: (-mine[r][2][MINUTES], r))
                           if r != base and r != GOALKEEPER and mine[r][1] >= ACQUIRED_MINUTES]


def _rate(cell, position, b, refs):
    """A block's rate at a position in talent standard deviations, and its noise λ / minutes."""
    minutes = cell[BLOCK_MINUTES + b]
    if minutes <= 0:
        return None
    return (90 * cell[BLOCK_SUMS + b] / minutes / refs["sd"].get((position, b), DEFAULT_SD),
            refs["lam"].get((position, b), DEFAULT_LAMBDA) / minutes)


def _mixed_components(now_components, before_components, players=None, active_players=None):
    """Pool two-season per-component sufficient statistics [s0, s1, s2, minutes] with
    the previous season weighted at PREVIOUS_WEIGHT."""
    if not now_components and not before_components:
        return {}
    out = {}
    for (player, position, _), comp_map in (now_components or {}).items():
        if players is not None and player not in players:
            continue
        if not comp_map:
            continue
        by_pos = out.setdefault(player, {}).setdefault(position, {})
        for name, vals in comp_map.items():
            if isinstance(vals, dict):
                dslot = by_pos.setdefault(name, {})
                for dk, dv in vals.items():
                    if isinstance(dv, (list, tuple)):
                        arr = dslot.setdefault(dk, [0.0] * len(dv))
                        if len(arr) < len(dv):
                            arr.extend([0.0] * (len(dv) - len(arr)))
                        for i, v in enumerate(dv):
                            arr[i] += float(v)
                    elif dv is not None:
                        dslot[dk] = float(dslot.get(dk, 0.0)) + float(dv)
                continue
            if not vals or len(vals) < 4:
                continue
            n_len = len(vals)
            slot = by_pos.setdefault(name, [0.0] * n_len)
            if len(slot) < n_len:
                slot.extend([0.0] * (n_len - len(slot)))
            for i in range(n_len):
                slot[i] += float(vals[i])
    allowed = active_players if active_players is not None else out
    for (player, position, _), comp_map in (before_components or {}).items():
        if player not in allowed or not comp_map:
            continue
        if players is not None and player not in players:
            continue
        by_pos = out.setdefault(player, {}).setdefault(position, {})
        for name, vals in comp_map.items():
            if isinstance(vals, dict):
                dslot = by_pos.setdefault(name, {})
                for dk, dv in vals.items():
                    if isinstance(dv, (list, tuple)):
                        arr = dslot.setdefault(dk, [0.0] * len(dv))
                        if len(arr) < len(dv):
                            arr.extend([0.0] * (len(dv) - len(arr)))
                        for i, v in enumerate(dv):
                            arr[i] += PREVIOUS_WEIGHT * float(v)
                    elif dv is not None:
                        dslot[dk] = float(dslot.get(dk, 0.0)) + PREVIOUS_WEIGHT * float(dv)
                continue
            if not vals or len(vals) < 4:
                continue
            n_len = len(vals)
            slot = by_pos.setdefault(name, [0.0] * n_len)
            if len(slot) < n_len:
                slot.extend([0.0] * (n_len - len(slot)))
            for i in range(n_len):
                slot[i] += PREVIOUS_WEIGHT * float(vals[i])
    return out


_CONJUGATE_DEFAULT_SD = {"volume": 0.35, "conditional": 0.05, "execution": 0.15}


def _conjugate_component_raw(spec, slot):
    """Compute one component's exposure-shrunk conjugate score and its prior horizon in minutes."""
    name, kind, direction, _, _ = spec
    s0, s1, s2, mins = slot
    if mins <= 0.0:
        return None, None
    prior_m = COMPONENT_PRIOR_MINUTES.get(name, 900.0)
    if kind == "execution":
        raw = conjugate_execution_score(s0, s1, EXECUTION_ALPHA_XG)
        return (None if raw is None else direction * raw), prior_m
    if kind == "conditional":
        if s2 <= 0.0:
            return None, None
        alpha = max((s2 / mins) * prior_m, 1.0)
        raw = conjugate_conditional_score(s0, s1, s2, alpha)
        return (None if raw is None else direction * raw), prior_m
    if s1 <= 0.0:
        return None, None
    alpha = max((s1 / mins) * prior_m, 0.25)
    raw = conjugate_volume_score(s0, s1, s2, alpha)
    return (None if raw is None else direction * raw), prior_m


def _component_scales(mixed_comp):
    """Per-position (mean, sd) for each (position, block_idx, component_name) over regular players
    (>= 450 weighted minutes, broadening to >= 90 min / ATTACK_GROUP only when sparse < 15), so
    attacking positions (CF vs W vs AM vs WM) are centered against their own role peers BEFORE
    shrinkage and ±DEFENCE_BOUND / ±BLOCK_BOUND clipping."""
    reg_by_pos = defaultdict(list)
    all_by_pos = defaultdict(list)
    reg_by_grp = defaultdict(list)
    all_by_grp = defaultdict(list)
    for by_pos in mixed_comp.values():
        for pos, comp_map in by_pos.items():
            if pos == GOALKEEPER:
                continue
            gkey = ATTACK_GROUP if pos in ATTACK else pos
            for b, block in enumerate(BLOCKS):
                for spec in V10_OUTFIELD_BLOCKS[block]:
                    slot = comp_map.get(spec[0])
                    if not slot or slot[3] < 90.0:
                        continue
                    raw, _ = _conjugate_component_raw(spec, slot)
                    if raw is None:
                        continue
                    pk = (pos, b, spec[0])
                    gk = (gkey, b, spec[0])
                    all_by_pos[pk].append(raw)
                    all_by_grp[gk].append(raw)
                    if slot[3] >= ACQUIRED_MINUTES:
                        reg_by_pos[pk].append(raw)
                        reg_by_grp[gk].append(raw)

    def _mean(vals):
        return sum(vals) / len(vals)

    def _sd(vals):
        if len(vals) < 2:
            return None
        m = _mean(vals)
        var = sum((v - m) ** 2 for v in vals) / (len(vals) - 1)
        sd = sqrt(var)
        return sd if sd > 1e-6 else None

    stats = {}
    for pos in OUTFIELD:
        gkey = ATTACK_GROUP if pos in ATTACK else pos
        for b, block in enumerate(BLOCKS):
            for spec in V10_OUTFIELD_BLOCKS[block]:
                pk = (pos, b, spec[0])
                gk = (gkey, b, spec[0])
                # Preserve exact-role mean whenever >= 3 role peers exist; only borrow dispersion
                # (SD) from the broader group when the exact role's SD is degenerate (<= 1e-6).
                mean_c = None
                for candidate, min_n in ((reg_by_pos.get(pk), 15), (all_by_pos.get(pk), 3), (reg_by_grp.get(gk), 15), (all_by_grp.get(gk), 3)):
                    if candidate and len(candidate) >= min_n:
                        mean_c = _mean(candidate)
                        break
                if mean_c is None:
                    continue
                sd_c = None
                for candidate, min_n in ((reg_by_pos.get(pk), 15), (all_by_pos.get(pk), 15), (reg_by_grp.get(gk), 15), (all_by_grp.get(gk), 15), (all_by_pos.get(pk), 3), (all_by_grp.get(gk), 3)):
                    if candidate and len(candidate) >= min_n:
                        sd_c = _sd(candidate)
                        if sd_c is not None:
                            break
                if sd_c is None:
                    sd_c = _CONJUGATE_DEFAULT_SD.get(spec[1], 0.35)
                stats[pk] = (mean_c, sd_c)
    return stats


def _conjugate_block_obs(comp_map, position, b, scales):
    """Return equivalent (y, d) for `shrunk()` from per-position centered conjugate component scores
    so a single position preserves exact per-component shrinkage (no double-shrinkage) while
    multi-position players borrow cross-position strength through rho."""
    if not comp_map:
        return None
    block = BLOCKS[b]
    w_sum = w_tot = prior_num = mins_num = 0.0
    for spec in V10_OUTFIELD_BLOCKS[block]:
        name, kind, _, _, weight = spec
        slot = comp_map.get(name)
        if not slot or slot[3] <= 0.0:
            continue
        raw, prior_m = _conjugate_component_raw(spec, slot)
        if raw is None:
            continue
        stat = scales.get((position, b, name))
        if stat is not None:
            mean_c, sd_c = stat
            z_c = (raw - mean_c) / sd_c
        else:
            sd_c = _CONJUGATE_DEFAULT_SD.get(kind, 0.35)
            z_c = raw / sd_c
        w_sum += weight * z_c
        w_tot += weight
        prior_num += weight * prior_m
        mins_num += weight * slot[3]
    if w_tot <= 0.0 or mins_num <= 0.0:
        return None
    m_r = w_sum / w_tot
    eff_prior = prior_num / w_tot
    eff_mins = mins_num / w_tot
    w_r = eff_mins / (eff_mins + eff_prior)
    return m_r / w_r, eff_prior / eff_mins


def _talents(mine, base, acquired, refs, comp_mine=None, comp_scales=None):
    """{block index: {position: talent}} of an outfield player, bounded at DEFENCE_BOUND / BLOCK_BOUND."""
    out = []
    for b in range(NB):
        obs = {}
        for r in acquired:
            rate = None
            if comp_mine is not None and r in comp_mine:
                rate = _conjugate_block_obs(comp_mine[r], r, b, comp_scales or {})
            if rate is None:
                rate = _rate(mine[r][2], r, b, refs)
            if rate:
                obs[r] = rate
        mu = {r: 0.0 if r == base else refs["delta"].get((adjacent(base, r), b), 0.0) for r in acquired}
        z = shrunk(obs, acquired, lambda x, y, b=b: refs["rho"].get((adjacent(x, y), b), DEFAULT_RHO), mu)
        z = {r: unified_engine.softcap(v, t=SOFTCAP_THRESHOLD, limit=SOFTCAP_LIMIT) for r, v in z.items()}
        out.append(z)
    return out


def _value(mine, refs, comp_mine=None, comp_scales=None):
    """(main position, {position: [value, share, minutes, minutes of two seasons, talents]},
    {position not judged: minutes of two seasons})."""
    base, acquired = _acquired(mine)
    left = {r: x[1] for r, x in mine.items() if r not in acquired}
    if base == GOALKEEPER:
        c = mine[base][2]
        kexp = comp_mine.get(base, {}).get("keeper_exposure") if comp_mine else None
        if kexp and len(kexp) >= 5 and kexp[4] > 0.0:
            # Score Vega v11 Fisher/Bernoulli shot-variance shrinkage (01 §3.A)
            r_gp_sum, _, _, _, v_gk_sum = kexp[:5]
            theta = KEEPER_V90_REF * (r_gp_sum / (v_gk_sum + KEEPER_V0))
            ledger_val = GOAL * theta
        elif kexp and len(kexp) >= 4 and kexp[3] > 0.0:
            r_gp_sum, q_sum, q_ref_sum, k_mins = kexp[:4]
            q0 = (q_ref_sum / (k_mins / 90.0)) if q_ref_sum > 0.0 else KEEPER_DEFAULT_Q0
            prior_q = q0 * (KEEPER_LAMBDA / 90.0)
            theta = q0 * r_gp_sum / (q_sum + prior_q) if (q_sum + prior_q) > 0.0 else 0.0
            ledger_val = GOAL * theta
        else:
            ledger_val = GOAL * 90 * c[KEEPER_GOALS] / (c[KEEPER_MINUTES] + KEEPER_LAMBDA)
        # Full 4-block GK integration (60% Fisher ledger + 20% distribution + 10% aerial + 10% depth):
        # missing secondary blocks are imputed neutrally at 0.0 without re-scaling (01 §3.C).
        gk_sec = comp_mine.get(base, {}).get("gk_secondary") if comp_mine else None
        sec_talents = [None] * NB
        if isinstance(gk_sec, dict) and gk_sec:
            gk_w = unified_engine.ROLE_BLOCK_WEIGHTS[GOALKEEPER]
            sec_z = (
                gk_w["distribution"] * unified_engine.softcap(float(gk_sec.get("distribution") or 0.0), t=SOFTCAP_THRESHOLD, limit=SOFTCAP_LIMIT)
                + gk_w["aerial"] * unified_engine.softcap(float(gk_sec.get("aerial") or 0.0), t=SOFTCAP_THRESHOLD, limit=SOFTCAP_LIMIT)
                + gk_w["depth"] * unified_engine.softcap(float(gk_sec.get("depth") or 0.0), t=SOFTCAP_THRESHOLD, limit=SOFTCAP_LIMIT)
            )
            value = ledger_val + E * sec_z
            sec_talents = [
                ledger_val / max(1e-6, E),
                float(gk_sec.get("distribution") or 0.0),
                float(gk_sec.get("aerial") or 0.0),
                float(gk_sec.get("depth") or 0.0),
            ][:NB]
        else:
            value = ledger_val
        return base, {base: [value, 1.0, mine[base][0], mine[base][1], sec_talents]}, left
    z = _talents(mine, base, acquired, refs, comp_mine=comp_mine, comp_scales=comp_scales)
    i = 0 if sum(mine[r][0] for r in acquired) > 0 else 1  # no minute of the season at a judged position: the two seasons'
    total = sum(mine[r][i] for r in acquired)
    return base, {r: [sum(refs["prices"][r][b] * z[b][r] for b in range(NB)), mine[r][i] / total, mine[r][0], mine[r][1], [z[b][r] for b in range(NB)]]
                  for r in acquired}, left


def keeper_measured(minutes, covered):
    """Whether a keeper's year is judged on his goals prevented: they are known for
    KEEPER_MEASURED_SHARE of his minutes in goal at least, and for some."""
    return covered > 0 and covered >= KEEPER_MEASURED_SHARE * minutes


def _role_block_correlations(valued, group, *, min_players=MIN_CORR_PLAYERS, shrink_n=CORR_SHRINK_N):
    """Estimate shrunk 5x5 inter-block correlation matrices R_r per outfield role from `group`.

    Shrinks toward identity I_5 (`alpha = shrink_n / (shrink_n + n)`) so sparse roles stay strictly
    well-conditioned and roles with < min_players fall back cleanly to identity (no perturbation).
    """
    by_role = defaultdict(list)
    for p in group:
        base, positions, _ = valued[p]
        if base == GOALKEEPER:
            continue
        entry = positions.get(base)
        if entry is None:
            continue
        talents = entry[4]
        if talents and len(talents) == NB and all(v is not None for v in talents):
            by_role[base].append([float(v) for v in talents])
    out = {}
    for role, rows in by_role.items():
        n = len(rows)
        if n < int(min_players):
            continue
        means = [sum(row[b] for row in rows) / n for b in range(NB)]
        sds = [sqrt(sum((row[b] - means[b]) ** 2 for row in rows) / (n - 1)) for b in range(NB)]
        alpha = float(shrink_n) / (float(shrink_n) + n)
        mat = []
        for i in range(NB):
            r_row = []
            for j in range(NB):
                if i == j:
                    r_row.append(1.0)
                elif sds[i] <= 1e-6 or sds[j] <= 1e-6:
                    r_row.append(0.0)
                else:
                    cov_ij = sum((row[i] - means[i]) * (row[j] - means[j]) for row in rows) / (n - 1)
                    corr_ij = max(-0.99, min(0.99, cov_ij / (sds[i] * sds[j])))
                    r_row.append((1.0 - alpha) * corr_ij)
            mat.append(r_row)
        out[role] = mat
    return out


def _apply_block_covariance(talents, prices, corr_matrix, *, bounds=CORR_SCALE_BOUNDS):
    """Apply exact inter-block covariance normalization preserving the Euclidean Elo price norm ||p||_2:
      value = ||p||_2 * covariance_normalized_blend(z, p, R_r) = (p^T z) / sqrt((p^T R_r p) / (p^T p)).
    """
    euclid = sqrt(sum(float(w) * float(w) for w in prices))
    if corr_matrix is None or euclid <= 1e-12:
        return sum(float(p) * float(z) for p, z in zip(prices, talents))
    quad = 0.0
    for i, pi in enumerate(prices):
        row = corr_matrix[i]
        for j, pj in enumerate(prices):
            quad += float(pi) * float(row[j]) * float(pj)
    if quad <= 1e-12:
        return sum(float(p) * float(z) for p, z in zip(prices, talents))
    ratio = sqrt(quad / (euclid * euclid))
    lo, hi = bounds
    clamped = max(float(lo), min(float(hi), ratio))
    if abs(clamped - ratio) <= 1e-9:
        return unified_engine.covariance_normalized_blend(talents, prices, corr_matrix) * euclid
    return sum(float(p) * float(z) for p, z in zip(prices, talents)) / clamped


def measure_block_correlations(
    now,
    before,
    refs,
    people,
    *,
    now_components=None,
    before_components=None,
    min_players=MIN_CORR_PLAYERS,
    shrink_n=CORR_SHRINK_N,
):
    """Estimate per-universe shrunk 5x5 inter-block correlation matrices R_r for outfield roles
    from a reference season's players (stored in `refs['block_corr']` by `measure()` so `levels()`
    stays pure and invariant to adding non-reference / weak-league players)."""
    mixed = _mixed(now, before, people)
    mixed_comp = _mixed_components(now_components, before_components, people, active_players=mixed)
    if mixed_comp and before:
        before_comp_keys = {(p, pos) for (p, pos, _) in (before_components or {})}
        for (p, pos, _), c in before.items():
            if pos == GOALKEEPER:
                continue
            if c[MINUTES] > 0 and (p, pos) not in before_comp_keys and p in mixed_comp:
                mixed_comp[p].pop(pos, None)
    by_universe = {}
    for universe in sorted({people[p].get("universe", "men") for p in mixed}):
        members = [p for p in mixed if people[p].get("universe", "men") == universe]
        univ_comp = {p: mixed_comp[p] for p in members if p in mixed_comp} if mixed_comp else {}
        comp_scales = _component_scales(univ_comp) if univ_comp else {}
        valued = {p: _value(mixed[p], refs, comp_mine=univ_comp.get(p), comp_scales=comp_scales) for p in members}
        reference = ([p for p in members if people[p].get("reference")] or [p for p in members if people[p].get("eligible")] or members)
        corr = _role_block_correlations(valued, reference, min_players=min_players, shrink_n=shrink_n)
        if corr:
            by_universe[universe] = corr
    return by_universe


def levels(now, before, refs, people, *, now_components=None, before_components=None):
    """The level of every player of `people` who has a cell this season.

    now, before: {(player, position, team): cell} of the season and of the season before;
    refs: the measured references (measure); people: {player: {"share": his start share,
    "club": his club's Elo above the mean in units of 400, "universe", "reference",
    "eligible"}}. When `now_components` / `before_components` are provided, outfield block
    talents use two-season per-component conjugate shrinkage (`conjugate_*` helpers and
    `COMPONENT_PRIOR_MINUTES` / `EXECUTION_ALPHA_XG`). Each universe is centred and ranked apart."""
    mixed = _mixed(now, before, people)
    mixed_comp = _mixed_components(now_components, before_components, people, active_players=mixed)
    # If an outfield player has previous-season cell minutes at a position without stored component stats
    # (e.g., transitioning from a legacy pre-v10 cell), fall back to two-season cell-level shrinkage
    # for that position so previous-season minutes are never silently dropped. Never drop GOALKEEPER
    # exposure components when the prior season lacked keeper_exposure (e.g. unmeasured prior year).
    if mixed_comp and before:
        before_comp_keys = {(p, pos) for (p, pos, _) in (before_components or {})}
        for (p, pos, _), c in before.items():
            if pos == GOALKEEPER:
                continue
            if c[MINUTES] > 0 and (p, pos) not in before_comp_keys and p in mixed_comp:
                mixed_comp[p].pop(pos, None)
    teams = defaultdict(lambda: defaultdict(float))
    in_goal = defaultdict(lambda: [0.0, 0.0])  # the season's minutes in goal, and those with goals prevented
    for (player, position, team), c in now.items():
        if player in mixed:
            teams[player][team] += c[MINUTES]
            if position == GOALKEEPER:
                in_goal[player][0] += c[MINUTES]
                in_goal[player][1] += c[KEEPER_MINUTES]
    out = {}
    for universe in sorted({people[p].get("universe", "men") for p in mixed}):
        members = [p for p in mixed if people[p].get("universe", "men") == universe]
        univ_comp = {p: mixed_comp[p] for p in members if p in mixed_comp} if mixed_comp else {}
        comp_scales = _component_scales(univ_comp) if univ_comp else {}
        valued = {p: _value(mixed[p], refs, comp_mine=univ_comp.get(p), comp_scales=comp_scales) for p in members}
        reference = ([p for p in members if people[p].get("reference")] or [p for p in members if people[p].get("eligible")] or members)

        # Lot 6: Live inter-block covariance normalization sqrt(w_r^T R_r w_r) per outfield role (01 §2.C),
        # using frozen reference-season correlations from refs["block_corr"] so levels() stays pure and
        # strictly invariant to adding weak-league players (applied BEFORE centering and GK spread matching).
        stored_bc = refs.get("block_corr") if isinstance(refs, dict) else None
        block_corr = None
        if isinstance(stored_bc, dict):
            if isinstance(stored_bc.get(universe), dict):
                block_corr = stored_bc[universe]
            elif any(r in stored_bc for r in OUTFIELD):
                block_corr = stored_bc
        if block_corr:
            for p in members:
                base, positions, _ = valued[p]
                if base == GOALKEEPER:
                    continue
                for r, x in positions.items():
                    corr_r = block_corr.get(r)
                    if corr_r is not None:
                        x[0] = _apply_block_covariance(x[4], refs["prices"][r], corr_r)

        def centres(group):
            value, share_z = defaultdict(lambda: [0.0, 0.0]), defaultdict(lambda: [0.0, 0.0])
            for p in group:
                base, positions, _ = valued[p]
                if base != GOALKEEPER or keeper_measured(*in_goal[p]):
                    for r, x in positions.items():
                        value[r][0] += x[1] * x[0]
                        value[r][1] += x[1]
                person = people[p]
                if person.get("share_known", True) and person.get("share") is not None:
                    w_m = max(sum(x[2] for x in positions.values()), 1.0)
                    share_z[base][0] += w_m * _start_z(person["share"])
                    share_z[base][1] += w_m
            return (
                {r: a / b for r, (a, b) in value.items() if b > 0},
                {r: a / b for r, (a, b) in share_z.items() if b > 0},
            )

        mean, start_z = centres(reference)
        if any(r not in mean for p in members for r in valued[p][1]) or any(valued[p][0] not in start_z for p in members):
            # A position no reference player holds: its players are centred among all.
            wide_mean, wide_start_z = centres(members)
            mean, start_z = {**wide_mean, **mean}, {**wide_start_z, **start_z}
        # Fallback if ALL keepers in universe are unmeasured: center GK at 0.0.
        mean.setdefault(GOALKEEPER, 0.0)
        frozen = (refs.get("centres") or {}).get(universe) if isinstance(refs, dict) else None
        if frozen:
            mean = {**mean, **{r: float(v) for r, v in frozen.items()}}
        offsets = POSITION_OFFSETS.get(universe, {})

        # Explicit per-universe spread matching: align measured reference goalkeeper blocks SD to the
        # median reference outfield position blocks SD within this universe.
        keeper_scale = None
        stored_ks = refs.get("keeper_scale") if isinstance(refs, dict) else None
        if isinstance(stored_ks, dict) and stored_ks.get(universe) is not None:
            keeper_scale = float(stored_ks[universe])
        elif isinstance(stored_ks, (int, float)) and universe == "men":
            keeper_scale = float(stored_ks)
        else:
            out_by_pos = defaultdict(list)
            gk_vals = []
            for p in reference:
                base, positions, _ = valued[p]
                blk = sum(x[1] * (x[0] - mean[r] + offsets.get(r, 0.0)) for r, x in positions.items())
                if base == GOALKEEPER:
                    if keeper_measured(*in_goal[p]):
                        gk_vals.append(blk)
                else:
                    out_by_pos[base].append(blk)
            out_sds = []
            for vals in out_by_pos.values():
                if len(vals) >= 10:
                    m_v = sum(vals) / len(vals)
                    sd_v = sqrt(sum((v - m_v) ** 2 for v in vals) / (len(vals) - 1))
                    if sd_v > 1e-6:
                        out_sds.append(sd_v)
            if len(gk_vals) >= 5 and out_sds:
                m_g = sum(gk_vals) / len(gk_vals)
                sd_g = sqrt(sum((v - m_g) ** 2 for v in gk_vals) / (len(gk_vals) - 1))
                out_sds.sort()
                target_sd = out_sds[len(out_sds) // 2]
                if sd_g > 1e-6 and target_sd > 1e-6:
                    lo, hi = KEEPER_SCALE_BOUNDS
                    keeper_scale = max(lo, min(hi, target_sd / sd_g))
        if keeper_scale is None:
            keeper_scale = 1.0
        if isinstance(refs, dict):
            if not isinstance(refs.get("keeper_scale"), dict):
                prev = refs.get("keeper_scale")
                refs["keeper_scale"] = {"men": float(prev)} if isinstance(prev, (int, float)) else {}
            refs["keeper_scale"].setdefault(universe, keeper_scale)

        women_ref_elo = None
        if universe == "women":
            stored_wre = refs.get("women_ref_elo") if isinstance(refs, dict) else None
            if isinstance(stored_wre, (int, float)):
                women_ref_elo = float(stored_wre)
            else:
                women_ref_elo = max(
                    (
                        float(e)
                        for p in reference
                        for e in (
                            people[p].get("league_elo_buckets", {}).keys()
                            if people[p].get("league_elo_buckets")
                            else ([people[p]["league_elo"]] if people[p].get("league_elo") is not None else [])
                        )
                    ),
                    default=None,
                )
                if women_ref_elo is None:
                    women_ref_elo = max(
                        (
                            float(e)
                            for p in members
                            for e in (
                                people[p].get("league_elo_buckets", {}).keys()
                                if people[p].get("league_elo_buckets")
                                else ([people[p]["league_elo"]] if people[p].get("league_elo") is not None else [])
                            )
                        ),
                        default=None,
                    )
                if women_ref_elo is not None and isinstance(refs, dict):
                    refs.setdefault("women_ref_elo", women_ref_elo)

        def _curve_elo(raw_e):
            if women_ref_elo is not None:
                # 06-elo-championnats.md §4.A: anchor women's translation curve at 1780.
                return 1780.0 + (float(raw_e) - women_ref_elo)
            return float(raw_e)

        for p in members:
            base, positions, left = valued[p]
            person = people[p]
            is_measured = base != GOALKEEPER or keeper_measured(*in_goal[p])
            raw_league_elo = person.get("league_elo")
            buckets = person.get("league_elo_buckets")
            prev_le = person.get("before_league_elo")
            # Exact minute-weighted tau across current-season leagues (avoids Jensen bias on mid-season
            # transfers) AND prior-season league context weighted at PREVIOUS_WEIGHT (avoids retroactive
            # repricing of last season's production when moving between leagues).
            tau_num = 0.0
            tau_den = 0.0
            if buckets:
                for b_elo, b_mins in buckets.items():
                    bm = float(b_mins)
                    if bm > 0.0:
                        tau_num += bm * unified_engine.league_translation(_curve_elo(b_elo))
                        tau_den += bm
            elif raw_league_elo is not None:
                now_mins = sum(x[2] for x in positions.values()) or 1.0
                tau_num += now_mins * unified_engine.league_translation(_curve_elo(raw_league_elo))
                tau_den += now_mins
            if prev_le is not None:
                p_elo, _ = prev_le
                prev_mins = sum(max(0.0, x[3] - x[2]) for x in positions.values())
                if prev_mins > 0.0 and p_elo is not None:
                    tau_num += PREVIOUS_WEIGHT * prev_mins * unified_engine.league_translation(_curve_elo(p_elo))
                    tau_den += PREVIOUS_WEIGHT * prev_mins
            tau = (tau_num / tau_den) if tau_den > 0.0 else 1.0

            def _pos_blk(r, val):
                if r == GOALKEEPER and not is_measured:
                    return 0.0
                v = (val - mean[r]) * (keeper_scale if r == GOALKEEPER else 1.0)
                # Score Vega v11 asymmetric translation (01 §2.D) on centered excess, followed by the
                # fixed positional offset so men's full-back offset (-1.05) is never shrunk at low tau.
                return tau * max(v, 0.0) + min(v, 0.0) + offsets.get(r, 0.0)

            # Headline blocks equals the exact share-weighted average of displayed position blocks,
            # guaranteeing headline level === sum(share_r * position_level_r) identically.
            if base == GOALKEEPER and not is_measured:
                blocks = 0.0
            else:
                blocks = sum(x[1] * _pos_blk(r, x[0]) for r, x in positions.items())
            league_c = float(person.get("league_level", person.get("club", 0.0)))
            dom_c = float(person.get("dominance", 0.0))
            share_val = person.get("share") if person.get("share_known", True) else None
            starts = start_share_prior(share_val, league_c, pos_mean_z=start_z.get(base))
            # Pass native (unshifted) league_elo to club_prior so women's curve shift never alters dom gating.
            club = club_prior(base, league_c, dom_c, league_elo=float(raw_league_elo) if raw_league_elo is not None else None)
            by_team = teams[p]
            out[p] = {"position": base, "universe": universe, "team": max(sorted(by_team, key=str), key=lambda t: by_team[t]) if by_team else None,
                      "minutes": sum(x[2] for x in positions.values()) + sum(mixed[p][r][0] for r in left),
                      "positions": {r: {"value": x[0], "share": x[1], "minutes": x[2], "minutes_two_seasons": x[3], "talents": x[4],
                                        "level": _pos_blk(r, x[0]) + starts + club}
                                    for r, x in positions.items()},
                      "unjudged": left, "unjudged_minutes": {r: mixed[p][r][0] for r in left}, "blocks": blocks, "starts": starts, "own": blocks + starts,
                      "club": club, "league_level": league_c, "dominance": dom_c, "level": blocks + starts + club,
                      "measured": is_measured}
        seen = defaultdict(int)
        for rank, p in enumerate(sorted(members, key=lambda p: (-out[p]["level"], p)), 1):
            r = out[p]
            r["score"] = score_from_level(r["level"], SCORE_ANCHOR)
            r["rank"] = rank
            seen[r["position"]] += 1
            r["position_rank"] = seen[r["position"]]
    return out


# A season's player-matches ------------------------------------------------------


def main_roles(rows):
    """Each player's main v8 role: the one he played most minutes at."""
    minutes = defaultdict(lambda: defaultdict(float))
    for r in rows:
        minutes[r["player_id"]][r["role"]] += r["minutes_played"]
    return {p: max(sorted(by), key=lambda x: by[x]) for p, by in minutes.items()}


def situations(rows, judged, team_passes=None):
    """Give each judged outfield row its `situation`, what the defence block's expectations
    are read against: the Elo gap, the log of the opponent's passes over their mean and
    whether the team plays a back three (for a centre-back also whether he is its axial
    one), in steps of 0.05. The opponent's passes are its players' when eight of them or
    more have a count, else the team statistics' (team_passes: {(match, team): passes});
    under 50 passes the term is nil. `rows`: every row of the year, for the teams' sums."""
    passes, counted, sides, backs = defaultdict(float), defaultdict(int), defaultdict(set), defaultdict(int)
    for r in rows:
        key = (r["match_id"], r["team_id"])
        sides[r["match_id"]].add(r["team_id"])
        if r.get("accurate_passes_total") is not None:
            passes[key] += r["accurate_passes_total"]
            counted[key] += 1
        if centre_back_slot(r["position_id"]):
            backs[key] += 1
    opponent = {}
    for match, teams in sides.items():
        if len(teams) == 2:
            a, b = teams
            opponent[(match, a)], opponent[(match, b)] = b, a
    known = [v for k, v in passes.items() if v >= 50 and counted[k] >= 8]
    mean = sum(known) / len(known) if known else 400.0
    shared = {}
    for r in judged:
        if r["position"] == GOALKEEPER:
            continue
        key = (r["match_id"], r["team_id"])
        other = opponent.get(key)
        seen = 0.0
        if other is not None:
            theirs = (r["match_id"], other)
            if counted.get(theirs, 0) >= 8:
                seen = passes.get(theirs, 0.0)
            if seen < 50:
                listed = team_passes.get(theirs) if team_passes else None
                if listed and listed >= 50:
                    seen = listed
        ratio = log(seen / mean) if seen >= 50 else 0.0
        three, pos = backs.get(key, 0), r["position_id"]
        situation = (round(max(-3.0, min(3.0, r["delta"])) * 20) / 20, round(max(-1.5, min(1.5, ratio)) * 20) / 20, 1 if three >= 3 else 0)
        if r["group"] == CENTRE_BACK:
            situation += (1 if three == 3 and centre_back_slot(pos) and pos % 10 == 5 else 0,)
        r["situation"] = shared.setdefault(situation, situation)
        if "prematch_ctx" not in r:
            r["prematch_ctx"] = (situation[0], 0.0)


def _volume(obs, nf, ctx_key="situation"):
    """A volume indicator's expectation in its situation: obs [(x, minutes / 90, context,
    competition-season)] -> (expect(row), s, stabilised s), or None. Two rounds: the
    regression on the contexts, then each competition-season's own effect, drawn towards
    1 while it has counted few events."""
    if len(obs) < power.MIN_REFERENCE:
        return None
    own, rate, theta = {}, {}, None
    for _ in range(2):
        cells = {}
        for x, w, f, cs in obs:
            c = cells.get(f)
            if c is None:
                c = cells[f] = [0.0, 0.0]
            c[0] += x
            c[1] += w * own.get(cs, 1.0)
        fit = poisson(cells, nf)
        if fit is None:
            return None
        theta = fit[0]
        rate = {f: exp(theta[0] + sum(a * b for a, b in zip(theta[1:], f))) for f in cells}
        seen = {}
        for x, w, f, cs in obs:
            o = seen.get(cs)
            if o is None:
                o = seen[cs] = [0.0, 0.0]
            o[0] += x
            o[1] += w * rate[f]
        own = {cs: (o + COMPETITION_EVENTS) / (e + COMPETITION_EVENTS) for cs, (o, e) in seen.items()}
    linear = stabilised = 0.0
    for x, w, f, cs in obs:
        e = w * rate[f] * own[cs]
        linear += (x - e) ** 2
        stabilised += w * (2 * sqrt(max(x, 0.0) + 0.375) - stabilised_centre(e)) ** 2
    s, s_stabilised = sqrt(linear / len(obs)), sqrt(stabilised / len(obs))
    if s <= 1e-9 or s_stabilised <= 1e-9:
        return None
    def _predict(r, rate=rate, own=own, theta=theta, ck=ctx_key):
        f = r[ck]
        base = rate.get(f)
        if base is None:
            base = exp(theta[0] + sum(a * b for a, b in zip(theta[1:], f)))
        return r["minutes_played"] / 90 * base * own.get(r.get("competition_season_id"), 1.0)
    return _predict, s, s_stabilised


def _gap(situation):
    """The Elo gap in nine classes of 100 points."""
    return max(-4, min(4, round(situation[0] / 0.25)))


def _conditional(obs, attempts, ctx_key="prematch_ctx"):
    """A success rate's expectation: obs [(made, tried, gap class, competition-season)] ->
    (expect(row), s, None), or None. The rate with the opponent's effect, then the
    competition-season's, both drawn towards 1; never more than the attempts."""
    made, tried = sum(o[0] for o in obs), sum(o[1] for o in obs)
    if len(obs) < power.MIN_REFERENCE or tried <= 0 or made <= 0:
        return None
    p = made / tried
    seen = defaultdict(lambda: [0.0, 0.0])
    for m, t, g, _ in obs:
        o = seen[g]
        o[0] += m
        o[1] += t * p
    gap = {g: (o + COMPETITION_EVENTS) / (e + COMPETITION_EVENTS) for g, (o, e) in seen.items()}
    seen = defaultdict(lambda: [0.0, 0.0])
    for m, t, g, cs in obs:
        o = seen[cs]
        o[0] += m
        o[1] += t * p * gap[g]
    own = {cs: (o + COMPETITION_EVENTS) / (e + COMPETITION_EVENTS) for cs, (o, e) in seen.items()}
    s = sqrt(sum((m - min(t, t * p * gap[g] * own[cs])) ** 2 for m, t, g, cs in obs) / len(obs))
    if s <= 1e-9:
        return None
    return (
        lambda r, p=p, gap=gap, own=own, ck=ctx_key: min(
            r[attempts],
            r[attempts] * p * gap.get(_gap(r[ck]), 1.0) * own.get(r.get("competition_season_id"), 1.0),
        )
    ), s, None


_DEFENCE = power.OUTFIELD_BLOCKS["defence"]


def expectations(judged):
    """Pre-match context expectations across all 5 v10 blocks, per reference group:
    {(group, block, indicator_name): (expect(row), s, stabilised_s_or_None)}.
    Strictly pre-match features only (no realized possession)."""
    groups = defaultdict(list)
    for r in judged:
        if r["position"] != GOALKEEPER:
            groups[r["group"]].append(r)
    out = {}
    for group, items in groups.items():
        nf_def = 4 if group == CENTRE_BACK else 3
        for block in BLOCKS:
            for spec in V10_OUTFIELD_BLOCKS[block]:
                name, kind, _, attempts = spec[:4]
                if kind == "execution":
                    continue
                if kind == "volume":
                    ctx_key = "situation" if block == "defence" else "prematch_ctx"
                    nf = nf_def if block == "defence" else 2
                    fit = _volume(
                        [(component_value(r, name), r["minutes_played"] / 90, r[ctx_key], r.get("competition_season_id"))
                         for r in items if component_value(r, name) is not None and component_value(r, name) >= 0.0],
                        nf,
                        ctx_key=ctx_key,
                    )
                    if fit:
                        out[(group, block, name)] = fit
                elif kind == "conditional":
                    fit = _conditional(
                        [(component_value(r, name), float(r[attempts]), _gap(r["prematch_ctx"]), r.get("competition_season_id"))
                         for r in items if component_value(r, name) is not None and r.get(attempts) is not None and float(r[attempts]) > 0],
                        attempts,
                        ctx_key="prematch_ctx",
                    )
                    if fit:
                        out[(group, block, name)] = fit
    return out


def match_blocks(r, refs, fits, comp_acc=None):
    """The five v10 block values of an outfield player-match against its reference group (None:
    not measured in this match). Uses V10_OUTFIELD_BLOCKS (no -big_chances_missed; finishing
    separates chance generation from execution) and pre-match context expectations across all
    5 blocks. When `comp_acc` is provided, accumulates per-component sufficient statistics
    [obs, exp, var_exp, minutes] for 2-season conjugate pooling."""
    group, out = r["group"], []
    minutes = r["minutes_played"]
    for block in BLOCKS:
        weighted_sum, weight_total = 0.0, 0.0
        for spec in V10_OUTFIELD_BLOCKS[block]:
            name, kind, direction, denom_col, weight = spec
            x = component_value(r, name)
            if x is None:
                continue
            if kind == "execution":
                npxg = r.get(denom_col)
                if npxg is None or float(npxg) <= 0.0:
                    continue
                npxg_f = float(npxg)
                # Normalize execution residual by Bernoulli-like SD sqrt(0.85 * npxg + 0.25)
                score = direction * x / sqrt(0.85 * npxg_f + 0.25)
                if comp_acc is not None:
                    slot = comp_acc.setdefault(name, [0.0, 0.0, 0.0, 0.0])
                    slot[0] += x
                    slot[1] += npxg_f
                    slot[2] += 0.85 * npxg_f
                    slot[3] += minutes
                weighted_sum += weight * score
                weight_total += weight
                continue
            if kind == "conditional":
                tried = r.get(denom_col)
                if tried is None or float(tried) <= 0.0:
                    continue
                fit = fits.get((group, block, name))
                ref = refs.get((group, name))
                if fit is not None:
                    expected = fit[0](r)
                    score = deviation(x, expected, minutes, direction, fit[1], None)
                elif ref is not None:
                    expected = ref[0](r)
                    score = direction * (x - expected) / ref[1]
                else:
                    continue
                if comp_acc is not None:
                    slot = comp_acc.setdefault(name, [0.0, 0.0, 0.0, 0.0])
                    slot[0] += x
                    slot[1] += expected
                    slot[2] += float(tried)
                    slot[3] += minutes
                weighted_sum += weight * score
                weight_total += weight
                continue
            # Volume component
            fit = fits.get((group, block, name))
            ref = refs.get((group, name))
            if fit is not None:
                expected = fit[0](r)
                score = deviation(x, expected, minutes, direction, fit[1], fit[2] if block == "defence" else None)
            elif ref is not None:
                expected = max(0.0, ref[0](r))
                score = direction * (x - expected) / ref[1]
            else:
                continue
            if comp_acc is not None:
                slot = comp_acc.setdefault(name, [0.0, 0.0, 0.0, 0.0])
                slot[0] += x
                slot[1] += expected
                slot[2] += expected
                slot[3] += minutes
            weighted_sum += weight * score
            weight_total += weight
        out.append(weighted_sum / weight_total if weight_total > 0.0 else None)
    return out


def start_shares(rows):
    """{player: minutes-weighted start share across his clubs}: over club matches whose
    line-up lists eleven starters, for a club with five such matches or more. Uses
    minutes-weighted average across clubs (never max())."""
    lineups = defaultdict(set)
    player_club_mins = defaultdict(lambda: defaultdict(float))
    for r in rows:
        if not r.get("national"):
            player_club_mins[r["player_id"]][r["team_id"]] += r.get("minutes_played", 0.0)
            if r.get("is_starter"):
                lineups[(r["match_id"], r["team_id"])].add(r["player_id"])
    listed, started = defaultdict(int), defaultdict(lambda: defaultdict(int))
    for (_, team), players in lineups.items():
        if len(players) == 11:
            listed[team] += 1
            for p in players:
                started[team][p] += 1
    weighted = defaultdict(lambda: [0.0, 0.0])
    seen_pairs = set()
    for p, by_team in player_club_mins.items():
        for team, mins in by_team.items():
            if listed[team] >= 5 and mins > 0.0:
                n = started[team].get(p, 0)
                weighted[p][0] += mins * (n / listed[team])
                weighted[p][1] += mins
                seen_pairs.add((p, team))
    for team, by in started.items():
        if listed[team] >= 5:
            for p, n in by.items():
                if (p, team) not in seen_pairs:
                    w = max(player_club_mins[p].get(team, 0.0), 1.0)
                    weighted[p][0] += w * (n / listed[team])
                    weighted[p][1] += w
    return {p: num / den for p, (num, den) in weighted.items() if den > 0.0}


def recentre(cells, means=None):
    """Take an attacking position's mean per 90 out of its cells' block sums: the four
    positions share one reference group, so each is put back on its own zero. `means`:
    {(position, block): mean per minute} to take out instead of the cells' own (the award's
    cells take out the level's, FAILURE_MODES §60). -> the means taken out."""
    taken = {}
    for position in ATTACK:
        mine = [c for (_, at, _), c in cells.items() if at == position]
        for b in range(NB):
            if means is None:
                minutes = sum(c[BLOCK_MINUTES + b] for c in mine)
                if minutes <= 0:
                    continue
                per_minute = sum(c[BLOCK_SUMS + b] for c in mine) / minutes
            elif (position, b) in means:
                per_minute = means[(position, b)]
            else:
                continue
            taken[(position, b)] = per_minute
            for c in mine:
                c[BLOCK_SUMS + b] -= per_minute * c[BLOCK_MINUTES + b]
    return taken


def read(rows, *, centre=R_REF, faced=frozenset(), team_passes=None, samples=True, stakes=None, league_elos=None):
    """A season's player-matches as Score Vega v10 reads them.
    Separates pre-match `league_level` = (league_elo - R_REF) / 400 and
    `dominance` = (own_elo - league_elo) / 400, fits pre-match context expectations across
    all 5 blocks, records per-component sufficient statistics in `components`, and (when
    `stakes` is passed) records unshrunk match-level inputs for Award v2 cumulative VOR."""
    rows = sorted(rows, key=lambda r: (r.get("match_id") or 0, r.get("team_id") or 0, r.get("player_id") or 0))
    judged = judge(rows, main_roles(rows), faced)
    situations(rows, judged, team_passes)
    # Build strictly pre-match 2-feature context (elo_gap, league_c) on every judged row
    # (no dom_c double-conditioning on non-defence volume expectations).
    # For club cup matches (whose competition_id is absent from league_elos), inherit the club's domestic
    # league Elo so cup appearances preserve true domestic dominance instead of collapsing dominance to 0.
    league_elos = league_elos or {}
    team_dom_acc = defaultdict(lambda: [0.0, 0.0])
    for r in rows:
        if not r.get("national"):
            ce = league_elos.get(r.get("competition_id"))
            if ce is not None:
                m = float(r.get("minutes_played") or 0.0)
                if m > 0.0:
                    acc = team_dom_acc[r["team_id"]]
                    acc[0] += m * float(ce)
                    acc[1] += m
    team_dom_league = {t: num / den for t, (num, den) in team_dom_acc.items() if den > 0.0}
    for r in judged:
        own = r.get("own_elo")
        comp_elo = league_elos.get(r.get("competition_id"))
        if comp_elo is None and not r.get("national"):
            comp_elo = team_dom_league.get(r.get("team_id"))
        if comp_elo is None:
            comp_elo = own if own is not None else R_REF
        lg_c = (float(comp_elo) - R_REF) / 400.0
        dom_c = ((float(own) - float(comp_elo)) / 400.0) if own is not None else 0.0
        r["league_c"] = lg_c
        r["dom_c"] = dom_c
        r["env_elo"] = float(comp_elo) if not r.get("national") else (
            0.5 * (float(own) + float(r["opponent_elo"])) if own is not None and r.get("opponent_elo") is not None else R_REF
        )
        r["prematch_ctx"] = (
            round(max(-3.0, min(3.0, r["delta"])) * 20) / 20,
            round(max(-2.0, min(2.0, lg_c)) * 20) / 20,
        )
    # Goalkeeper shot exposure & shared empirical-Bayes domestic-league xGOT bias centering
    # (restricted to domestic leagues so genuinely elite UCL/international keeper pools are never
    # stripped of skill; requires >= 8 exposed keepers & >= 200 shots to prevent small-pool self-cancellation).
    club_q_sum = club_q_mins = 0.0
    gk_raw_q = {}
    for idx, r in enumerate(judged):
        if r["position"] != GOALKEEPER or r.get("goals_prevented") is None or r["minutes_played"] <= 0:
            continue
        saves, gc = r.get("saves"), r.get("goals_conceded")
        if saves is not None and gc is not None:
            q_obs = max(0.0, float(saves) + float(gc))
            # Contradictory 0-shot row with non-zero goals_prevented falls back to expected workload q0*t
            # consistently across both Level and Award; genuine q=0, GP=0 stays 0.0.
            if q_obs > 0.0 or abs(float(r["goals_prevented"])) <= 1e-6:
                gk_raw_q[idx] = q_obs
                if not r.get("national"):
                    club_q_sum += q_obs
                    club_q_mins += float(r["minutes_played"])
    q0 = max(1.5, min(6.0, club_q_sum / (club_q_mins / 90.0))) if club_q_mins > 0.0 else KEEPER_DEFAULT_Q0
    cs_gp, cs_q, cs_keepers = defaultdict(float), defaultdict(float), defaultdict(set)
    gk_q = {}
    for idx, r in enumerate(judged):
        if r["position"] != GOALKEEPER or r.get("goals_prevented") is None or r["minutes_played"] <= 0:
            continue
        q = gk_raw_q[idx] if idx in gk_raw_q else (float(r["minutes_played"]) / 90.0) * q0
        gk_q[idx] = q
        is_domestic_league = (not r.get("national")) and (not league_elos or r.get("competition_id") in league_elos)
        if is_domestic_league and q > 0.0:
            cs = r.get("competition_season_id")
            cs_gp[cs] += float(r["goals_prevented"])
            cs_q[cs] += q
            cs_keepers[cs].add(r["player_id"])
    cs_bias = {
        cs: (cs_gp[cs] / (cs_q[cs] + KEEPER_BIAS_PRIOR_SHOTS) if len(keepers) >= 8 and cs_q[cs] >= 200.0 else 0.0)
        for cs, keepers in cs_keepers.items()
    }
    outfield = [r for r in judged if r["position"] != GOALKEEPER]
    refs = power.group_references(outfield, "group")
    fits = expectations(outfield)
    cells, components = {}, {}
    club = defaultdict(lambda: [0.0, 0.0])
    league_acc = defaultdict(lambda: [0.0, 0.0])
    league_elo_acc = defaultdict(lambda: [0.0, 0.0])
    league_elo_buckets = defaultdict(lambda: defaultdict(float))
    dom_acc = defaultdict(lambda: [0.0, 0.0])
    values = defaultdict(lambda: defaultdict(list))
    for r in rows:
        if r.get("national"):
            continue
        m = float(r["minutes_played"] or 0.0)
        if m <= 0.0:
            continue
        comp_elo = league_elos.get(r.get("competition_id"))
        if comp_elo is None:
            comp_elo = team_dom_league.get(r.get("team_id"))
        # Record genuine measured league Elo strictly when comp_elo is known (never inject club own_elo
        # fallback into league_elo_acc / women_ref_elo, and never drop known comp_elo when own_elo is None).
        if comp_elo is not None:
            ce_f = float(comp_elo)
            lea = league_elo_acc[r["player_id"]]
            lea[0] += m * ce_f
            lea[1] += m
            league_elo_buckets[r["player_id"]][round(ce_f, 2)] += m
        if r["own_elo"] is not None:
            own = float(r["own_elo"])
            lg_val = float(comp_elo) if comp_elo is not None else own
            entry = club[r["player_id"]]
            entry[0] += m * (own - R_REF) / 400.0
            entry[1] += m
            le = league_acc[r["player_id"]]
            le[0] += m * (lg_val - R_REF) / 400.0
            le[1] += m
            de = dom_acc[r["player_id"]]
            de[0] += m * (own - lg_val) / 400.0
            de[1] += m
    award_cells = {} if stakes is not None else None
    award_matches = [] if stakes is not None else None
    for idx, r in enumerate(judged):
        national = bool(r.get("national"))
        if national and award_cells is None:
            continue
        player, position, minutes = r["player_id"], r["position"], r["minutes_played"]
        key = (player, position, r["team_id"])
        weight = stakes.get(r["match_id"], 1.0) if award_cells is not None else 1.0
        if position == GOALKEEPER:
            prevented = r.get("goals_prevented")
            r_gp = None
            q = gk_q.get(idx)
            if prevented is not None:
                cs = r.get("competition_season_id")
                b_cs = cs_bias.get(cs, 0.0)
                q_val = q if q is not None else (float(minutes) / 90.0) * q0
                r_gp = float(prevented) - b_cs * q_val
                if not national:
                    kslot = components.setdefault(key, {}).setdefault("keeper_exposure", [0.0, 0.0, 0.0, 0.0])
                    kslot[0] += r_gp
                    kslot[1] += q_val
                    kslot[2] += q0 * (float(minutes) / 90.0)
                    kslot[3] += float(minutes)
            for target, w in (((cells, 1.0),) if not national else ()) + (((award_cells, weight),) if award_cells is not None else ()):
                c = target.get(key)
                if c is None:
                    c = target[key] = empty_cell()
                c[MINUTES] += minutes
                if r_gp is not None:
                    c[KEEPER_MINUTES] += minutes
                    c[KEEPER_GOALS] += r_gp if w == 1.0 else w * r_gp
            if award_matches is not None:
                award_matches.append({
                    "player_id": player,
                    "position": GOALKEEPER,
                    "team_id": r["team_id"],
                    "minutes": minutes,
                    "scores": None,
                    "goals_prevented": r_gp,
                    "shots_faced": q,
                    "q0": q0,
                    "env_elo": r["env_elo"],
                    "stakes": weight,
                })
            continue
        comp_acc = components.setdefault(key, {}) if not national else None
        scores = match_blocks(r, refs, fits, comp_acc=comp_acc)
        if all(x is None for x in scores):
            continue
        if not national:
            c = cells.get(key)
            if c is None:
                c = cells[key] = empty_cell()
            c[MINUTES] += minutes
            for b, x in enumerate(scores):
                if x is not None:
                    c[BLOCK_MINUTES + b] += minutes
                    c[BLOCK_SUMS + b] += x
                    if samples and minutes >= FULL_MATCH:
                        values[(position, b)][player].append(x * 90 / minutes)
        if award_cells is not None:
            c = award_cells.get(key)
            if c is None:
                c = award_cells[key] = empty_cell()
            c[MINUTES] += minutes
            for b, x in enumerate(scores):
                if x is not None:
                    c[BLOCK_MINUTES + b] += minutes
                    c[BLOCK_SUMS + b] += x if weight == 1.0 else weight * x
            award_matches.append({
                "player_id": player,
                "position": position,
                "team_id": r["team_id"],
                "minutes": minutes,
                "scores": scores,
                "goals_prevented": None,
                "env_elo": r["env_elo"],
                "stakes": weight,
            })
    means = recentre(cells)
    reading = {
        "cells": cells,
        "components": components,
        "club": {p: total / mins for p, (total, mins) in club.items() if mins > 0},
        "league_level": {p: total / mins for p, (total, mins) in league_acc.items() if mins > 0},
        "league_elo": {p: total / mins for p, (total, mins) in league_elo_acc.items() if mins > 0},
        "league_elo_buckets": {p: dict(b) for p, b in league_elo_buckets.items() if b},
        "dominance": {p: total / mins for p, (total, mins) in dom_acc.items() if mins > 0},
        "shares": start_shares(rows),
        "samples": values,
        "attack_means": means,
    }
    if award_cells is not None:
        # Center each attacking match's block score BEFORE applying stakes (eliminating (w - 1) * mu_r bias)
        for m_row in award_matches:
            if m_row["scores"] is not None and m_row["position"] in ATTACK:
                pos = m_row["position"]
                mins = m_row["minutes"]
                m_row["scores"] = [
                    None if x is None else (x - means.get((pos, b), 0.0) * mins)
                    for b, x in enumerate(m_row["scores"])
                ]
        recentre(award_cells, means)
        reading["award_cells"] = award_cells
        reading["award_matches"] = award_matches
    return reading


# References measured on a finished year -------------------------------------------


def correlations(now, before, refs, people):
    """ρ and δ between two positions of one player, per block, for adjacent positions and
    for the others: among the reference players judged at two positions or more, the
    covariance of the rates at the main position and at another (in talent standard
    deviations, weighted by how well both are known) and the mean rate at the other. Below
    MIN_PAIRS_OWN pairs, the adjacent and the others share one measure; below MIN_PAIRS,
    DEFAULT_RHO and 0."""
    pairs = defaultdict(list)
    for player, mine in _mixed(now, before, people).items():
        if not people[player].get("reference"):
            continue
        base, acquired = _acquired(mine)
        if base == GOALKEEPER or len(acquired) < 2:
            continue
        for b in range(NB):
            first = _rate(mine[base][2], base, b, refs)
            if not first:
                continue
            for r in acquired[1:]:
                other = _rate(mine[r][2], r, b, refs)
                if other:
                    pairs[(adjacent(base, r), b)].append((1 / ((1 + first[1]) * (1 + other[1])), first[0], other[0]))
    measured = {}
    for b in range(NB):
        pairs[(None, b)] = pairs[(True, b)] + pairs[(False, b)]
    for key, items in pairs.items():
        if len(items) < MIN_PAIRS:
            continue
        weight = sum(i[0] for i in items)
        m0, m1 = (sum(i[0] * i[k] for i in items) / weight for k in (1, 2))
        covariance = sum(i[0] * (i[1] - m0) * (i[2] - m1) for i in items) / weight
        measured[key] = (max(0.0, min(MAX_RHO, covariance)), m1, len(items))
    rho, delta = {}, {}
    for b in range(NB):
        for near in (True, False):
            own = measured.get((near, b))
            if own is None or own[2] < MIN_PAIRS_OWN:
                own = measured.get((None, b), (DEFAULT_RHO, 0.0, 0))
            rho[(near, b)], delta[(near, b)] = own[0], own[1]
    return rho, delta


def measure(reading, before, people, *, before_components=None):
    """The references of a year, from its own player-matches (read, with samples): λ and σ
    per position and block, the prices, ρ and δ, and shrunk inter-block correlations R_r.
    `full_matches`: the full matches of each position, the weights of the attack's price list."""
    lam, sd = {}, {}
    for key, by_player in reading["samples"].items():
        fit = noise_and_spread(list(by_player.values()))
        if fit:
            lam[key], sd[key] = fit
    for b in range(NB):
        wide, winger = (WIDE_MIDFIELDER, b), (WINGER, b)
        if wide not in lam or lam[wide] >= BORROW_LAMBDA or sd[wide] < BORROW_SD * sd.get(winger, DEFAULT_SD):
            lam[wide], sd[wide] = lam.get(winger, DEFAULT_LAMBDA), sd.get(winger, DEFAULT_SD)
    for position in OUTFIELD:
        for b in range(NB):
            lam.setdefault((position, b), DEFAULT_LAMBDA)
            sd.setdefault((position, b), DEFAULT_SD)
    full = {position: max((sum(len(v) for v in reading["samples"].get((position, b), {}).values()) for b in range(NB)), default=0) for position in OUTFIELD}
    prices = {position: [E * w for w in announced(position)] for position in OUTFIELD}
    if any(full[position] for position in PRICED):
        sigma = {position: [sd[(position, b)] for b in range(NB)] for position in ATTACK}
        listed = price_list({position: sigma[position] for position in PRICED}, {position: announced(position) for position in PRICED}, full)
        for position in ATTACK:
            prices[position] = [listed[b] * sigma[position][b] for b in range(NB)]
    refs = {"lam": lam, "sd": sd, "prices": prices, "full_matches": full}
    refs["rho"], refs["delta"] = correlations(reading["cells"], before, refs, people)
    block_corr = measure_block_correlations(
        reading["cells"],
        before,
        refs,
        people,
        now_components=reading.get("components"),
        before_components=before_components,
    )
    if block_corr:
        refs["block_corr"] = block_corr
    return refs


def pack(refs):
    """The references as they are kept (agg.level_runs.measured)."""
    out = {"lam": {p: [refs["lam"][(p, b)] for b in range(NB)] for p in OUTFIELD}, "sd": {p: [refs["sd"][(p, b)] for b in range(NB)] for p in OUTFIELD},
           "prices": {p: list(refs["prices"][p]) for p in OUTFIELD},
           "rho": {name: [refs["rho"][(near, b)] for b in range(NB)] for name, near in (("adjacent", True), ("other", False))},
           "delta": {name: [refs["delta"][(near, b)] for b in range(NB)] for name, near in (("adjacent", True), ("other", False))},
           "full_matches": refs.get("full_matches", {}), "blocks": list(BLOCKS)}
    if refs.get("keeper_scale") is not None:
        ks = refs["keeper_scale"]
        out["keeper_scale"] = (
            {str(u): float(v) for u, v in ks.items()}
            if isinstance(ks, dict)
            else {"men": float(ks)}
        )
    if refs.get("women_ref_elo") is not None:
        out["women_ref_elo"] = float(refs["women_ref_elo"])
    if refs.get("block_corr"):
        out["block_corr"] = {
            str(u): {
                str(r): [[round(float(v), 6) for v in row] for row in mat]
                for r, mat in by_role.items()
            }
            for u, by_role in refs["block_corr"].items()
            if isinstance(by_role, dict) and by_role
        }
    return out


def unpack(kept):
    """The kept references as levels() reads them; None when they are another method's."""
    if not kept or kept.get("blocks") != list(BLOCKS) or set(kept.get("lam", ())) != set(OUTFIELD):
        return None
    out = {"lam": {(p, b): float(v) for p, values in kept["lam"].items() for b, v in enumerate(values)},
           "sd": {(p, b): float(v) for p, values in kept["sd"].items() for b, v in enumerate(values)},
           "prices": {p: [float(v) for v in values] for p, values in kept["prices"].items()},
           "rho": {(near, b): float(v) for name, near in (("adjacent", True), ("other", False)) for b, v in enumerate(kept["rho"][name])},
           "delta": {(near, b): float(v) for name, near in (("adjacent", True), ("other", False)) for b, v in enumerate(kept["delta"][name])},
           "full_matches": kept.get("full_matches", {})}
    if kept.get("keeper_scale") is not None:
        ks = kept["keeper_scale"]
        out["keeper_scale"] = (
            {str(u): float(v) for u, v in ks.items()}
            if isinstance(ks, dict)
            else {"men": float(ks)}
        )
    if isinstance(kept.get("women_ref_elo"), (int, float)):
        out["women_ref_elo"] = float(kept["women_ref_elo"])
    if isinstance(kept.get("block_corr"), dict) and kept["block_corr"]:
        out["block_corr"] = {
            str(u): {
                str(r): [[float(v) for v in row] for row in mat]
                for r, mat in by_role.items()
            }
            for u, by_role in kept["block_corr"].items()
            if isinstance(by_role, dict) and by_role
        }
    return out


def season_players(matches, *, linked, top, women, clubs, eligibility=power.ELIGIBILITY):
    """Aggregate the same appearances used for grades, before restricting Score Vega to clubs.

    The minutes threshold includes national-only players. A missing contribution does not
    count as a zero. The lineup models use the weighted sum, the grades the original value.
    """
    players = {}
    for match in matches:
        # power.refresh_players constructs the COPY rows before appending the grade.
        player, team, role, minutes = match[1:5]
        contribution, stakes = match[-3], match[-1]
        if contribution is None:
            continue
        if player not in players:
            players[player] = {"minutes": 0, "amounts": [], "teams": defaultdict(int), "roles": {}}
        row = players[player]
        amount = contribution * stakes
        row["minutes"] += minutes
        row["amounts"].append(amount)
        row["teams"][team] += minutes
        role_row = row["roles"].setdefault(role, [0, 0, 0.])
        role_row[0] += 1
        role_row[1] += minutes
        role_row[2] += amount
    threshold = power.eligibility_minutes((r["minutes"] for r in players.values()), eligibility=eligibility)
    for row in players.values():
        teams = row.pop("teams")
        amounts = row.pop("amounts")
        team = max(sorted(teams, key=str), key=teams.get)
        men = team not in women
        row.update(team=team, own=sum(amounts), matches=len(amounts),
                   role=max(sorted(row["roles"]), key=lambda role: row["roles"][role][1]),
                   universe="men" if men else "women", eligible=row["minutes"] >= threshold and row["minutes"] > 0,
                   linked=men and team in linked, top_division=men and team in top, club=team in clubs)
    return players, threshold


def people_of(reading, scored, *, before_league_elo=None):
    """levels()'s players of a reading: those with a club cell, each with his start share,
    his 2-index club context (league_level + dominance), effective league_elo & per-league minute
    buckets (plus prior-season league_elo when available) for asymmetric competition translation
    tau(league_elo), universe and eligibility flags."""
    players = {p for p, _, _ in reading["cells"]}
    league_levels = reading.get("league_level") or {}
    league_elos = reading.get("league_elo") or {}
    league_elo_buckets = reading.get("league_elo_buckets") or {}
    before_le = before_league_elo or {}
    dominances = reading.get("dominance") or {}
    shares = reading["shares"]
    out = {}
    for p, r in scored.items():
        if p not in players:
            continue
        entry = {
            "share": shares.get(p, 0.5),
            "share_known": p in shares,
            "club": reading["club"].get(p, 0.0),
            "league_level": league_levels.get(p, reading["club"].get(p, 0.0)),
            "dominance": dominances.get(p, 0.0),
            "universe": r["universe"],
            "reference": bool(r["eligible"] and r["linked"]),
            "eligible": bool(r["eligible"]),
            "linked": bool(r["linked"]),
        }
        if p in league_elos:
            entry["league_elo"] = league_elos[p]
        if p in league_elo_buckets:
            entry["league_elo_buckets"] = league_elo_buckets[p]
        if p in before_le:
            entry["before_league_elo"] = before_le[p]
        out[p] = entry
    return out


def season(reading, before, kept, scored, *, before_components=None, before_league_elo=None):
    """A season's levels from its reading, the season before's cells (and per-component
    sufficient statistics / prior league context when available), the references kept by a
    finished year (None: measure them on this one) and the year's appearance totals. -> ({player: level}, references)."""
    people = people_of(reading, scored, before_league_elo=before_league_elo)
    before = {key: c for key, c in before.items() if key[0] in people}
    before_comp = {key: c for key, c in (before_components or {}).items() if key[0] in people}
    refs = kept or measure(reading, before, people, before_components=before_comp or None)
    out = levels(
        reading["cells"],
        before,
        refs,
        people,
        now_components=reading.get("components"),
        before_components=before_comp or None,
    )
    for p, r in out.items():
        r["eligible"], r["linked"] = people[p]["eligible"], people[p]["linked"]
        r["start_share"], r["club_level"] = people[p]["share"], people[p]["club"]
        r["league_level"], r["dominance"] = people[p]["league_level"], people[p]["dominance"]
    return out, refs


# Database -------------------------------------------------------------------

SETTINGS = {
    "r_ref": R_REF,
    "score_anchor": SCORE_ANCHOR,
    "psi": PSI,
    "psi_by_position": dict(PSI_BY_POSITION),
    "dom_club_weight": DOM_CLUB_WEIGHT,
    "e": E,
    "start_share_sigma": START_SHARE_SIGMA,
    "start_share_cap": START_SHARE_CAP,
    "goal": GOAL,
    "keeper_lambda": KEEPER_LAMBDA,
    "keeper_v0": KEEPER_V0,
    "keeper_v90_ref": KEEPER_V90_REF,
    "keeper_measured_share": KEEPER_MEASURED_SHARE,
    "keeper_bias_prior_shots": KEEPER_BIAS_PRIOR_SHOTS,
    "keeper_default_q0": KEEPER_DEFAULT_Q0,
    "keeper_scale_bounds": list(KEEPER_SCALE_BOUNDS),
    "position_offsets": {universe: dict(offsets) for universe, offsets in POSITION_OFFSETS.items()},
    "softcap_threshold": SOFTCAP_THRESHOLD,
    "defence_bound": DEFENCE_BOUND,
    "block_bound": BLOCK_BOUND,
    "execution_alpha_xg": EXECUTION_ALPHA_XG,
    "scale": SCALE,
    "previous_weight": PREVIOUS_WEIGHT,
    "acquired_minutes": ACQUIRED_MINUTES,
    "competition_events": COMPETITION_EVENTS,
    "full_match": FULL_MATCH,
    "min_full_matches": MIN_FULL_MATCHES,
    "min_players": MIN_PLAYERS,
    "default_lambda": DEFAULT_LAMBDA,
    "default_sd": DEFAULT_SD,
    "covariance_normalization": True,
    "league_translation_live": True,
}
_CELL_COLUMNS = ("minutes", *(b + "_minutes" for b in BLOCKS), *(b + "_sum" for b in BLOCKS), "keeper_minutes", "goals_prevented")
assert len(_CELL_COLUMNS) == CELL


def read_inputs(conn, season_id, reference_season):
    """What the level reads beside the ranking's player-matches, inside the ranking's read:
    the keeper of each shot, the teams' passes, measured league Elos, the season before's
    cells and, when another finished year is the reference, the references it kept."""
    seasons = [season_id, season_id + 1]
    faced = {(match, keeper) for match, keeper in conn.execute(
        "SELECT DISTINCT match_id, keeper_id FROM core.shots WHERE season_id = ANY(%s) AND keeper_id IS NOT NULL", (seasons,)).fetchall()}
    team_passes = {(match, team): float(passes) for match, team, passes in conn.execute(
        "SELECT match_id, team_id, passes FROM core.team_match_stats WHERE season_id = ANY(%s) AND period = 'all' AND passes IS NOT NULL", (seasons,)).fetchall()}
    league_elos = {comp: float(elo) for comp, elo in conn.execute(
        """SELECT l.competition_id, coalesce(ls.level, l.level)
           FROM agg.league_levels l
           LEFT JOIN agg.league_level_seasons ls
             ON ls.competition_id = l.competition_id AND ls.season_id = %s
           WHERE coalesce(ls.level, l.level) IS NOT NULL""",
        (season_id,),
    ).fetchall()}
    before_league_elo = {
        player: (R_REF + 400.0 * float(lg_lvl), float(mins))
        for player, lg_lvl, mins in conn.execute(
            """SELECT p.player_id, p.league_level, p.minutes
               FROM agg.player_level p
               JOIN agg.level_runs r ON r.id = p.run_id AND r.status = 'published' AND r.version = %s
               WHERE p.season_id = %s AND (p.linked OR p.universe = 'women') AND p.league_level IS NOT NULL AND p.minutes > 0""",
            (LEVEL_VERSION, season_id - 1),
        ).fetchall()
    }
    before, before_components = {}, {}
    for player, position, team, *rest in conn.execute(
            f"""SELECT c.player_id, c.position, c.team_id, {', '.join('c.' + name for name in _CELL_COLUMNS)}, c.components FROM agg.player_level_cells c
                JOIN agg.level_runs r ON r.id = c.run_id AND r.status = 'published' AND r.version = %s WHERE c.season_id = %s""",
            (LEVEL_VERSION, season_id - 1)).fetchall():
        cell, comp = rest[:-1], rest[-1]
        before[(player, position, team)] = [float(v) for v in cell]
        if isinstance(comp, dict) and comp:
            before_components[(player, position, team)] = comp
    kept = None
    if reference_season is not None and reference_season != season_id:
        row = conn.execute(
            """SELECT measured FROM agg.level_runs WHERE season_id = %s AND status = 'published' AND version = %s
                 AND reference_season = season_id AND players > 0""", (reference_season, LEVEL_VERSION)).fetchone()
        kept = unpack(row[0]) if row else None
    return {
        "faced": faced,
        "team_passes": team_passes,
        "league_elos": league_elos,
        "before_league_elo": before_league_elo,
        "before": before,
        "before_components": before_components,
        "kept": kept,
    }


def write(conn, season_id, started, out, cells, refs, reference_season, components=None):
    """Replace the season's levels, inside the ranking's write transaction."""
    import json
    from psycopg.types.json import Jsonb

    components = components or {}
    prev_digest = conn.execute(
        "SELECT agg.level_cells_digest(%s::smallint, %s)", (season_id - 1, LEVEL_VERSION)
    ).fetchone()[0]
    run = conn.execute(
        """INSERT INTO agg.level_runs(season_id, version, started_at, players, reference_season, settings, measured, prev_digest)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
        (season_id, LEVEL_VERSION, started, len(out), reference_season if out else None, Jsonb(SETTINGS), Jsonb(pack(refs)) if out and refs else None, prev_digest),
    ).fetchone()[0]
    for table in ("agg.player_level_positions", "agg.player_level", "agg.player_level_cells"):
        conn.execute(f"DELETE FROM {table} WHERE season_id = %s", (season_id,))
    with conn.cursor().copy(f"COPY agg.player_level_cells(season_id, player_id, position, team_id, {', '.join(_CELL_COLUMNS)}, run_id, components) FROM STDIN") as copy:
        for (player, position, team), c in cells.items():
            comp = components.get((player, position, team))
            comp_clean = {k: [round(float(v), 9) for v in vals] for k, vals in sorted(comp.items())} if comp else None
            copy.write_row((season_id, player, position, team, *c, run, json.dumps(comp_clean) if comp_clean else None))
    with conn.cursor().copy(
        """COPY agg.player_level(season_id, player_id, position, team_id, universe, eligible, linked, minutes, level, own, blocks, starts, club,
             start_share, club_level, score, rank, position_rank, run_id, measured, league_level, dominance) FROM STDIN"""
    ) as copy:
        for player, r in out.items():
            copy.write_row((season_id, player, r["position"], r["team"], r["universe"], r["eligible"], r["linked"], r["minutes"], r["level"], r["own"],
                            r["blocks"], r["starts"], r["club"], r["start_share"], r["club_level"], r["score"], r["rank"], r["position_rank"], run,
                            r["measured"], r.get("league_level", r["club_level"]), r.get("dominance", 0.0)))
    with conn.cursor().copy(
        f"""COPY agg.player_level_positions(season_id, player_id, position, acquired, minutes, minutes_two_seasons, share, value, level,
              {', '.join(BLOCKS)}, run_id) FROM STDIN"""
    ) as copy:
        for player, r in out.items():
            for position, x in r["positions"].items():
                copy.write_row((season_id, player, position, True, x["minutes"], x["minutes_two_seasons"], x["share"], x["value"], x["level"], *x["talents"], run))
            for position, both in r["unjudged"].items():
                copy.write_row((season_id, player, position, False, r["unjudged_minutes"][position], both, None, None, None, *[None] * NB, run))
    conn.execute("UPDATE agg.level_runs SET status = 'superseded' WHERE season_id = %s AND status = 'published'", (season_id,))
    conn.execute("UPDATE agg.level_runs SET status = 'published', finished_at = clock_timestamp() WHERE id = %s", (run,))
    return run


def stale(conn):
    """The award years whose published ranking has players and whose level is missing, of
    another version, computed with other settings than SETTINGS, or older than the level of
    the year before (it reads half of that year's sums, and its references while it is in
    progress), oldest first: a year's level is computed after the year before's."""
    from psycopg.types.json import Jsonb

    return [s for (s,) in conn.execute(
        """SELECT p.season_id FROM agg.power_runs p
           LEFT JOIN agg.level_runs own ON own.season_id = p.season_id AND own.status = 'published' AND own.version = %(version)s
           LEFT JOIN agg.level_runs prev ON prev.season_id = p.season_id - 1 AND prev.status = 'published' AND prev.players > 0
           WHERE p.kind = 'players' AND p.status = 'published' AND p.players > 0
             AND (
               own.id IS NULL
               OR own.settings IS DISTINCT FROM %(settings)s
               OR (
                 own.started_at < prev.started_at
                 AND (own.prev_digest IS NULL OR own.prev_digest IS DISTINCT FROM agg.level_cells_digest((p.season_id - 1)::smallint, %(version)s))
               )
             )
           ORDER BY 1""", {"version": LEVEL_VERSION, "settings": Jsonb(SETTINGS)}).fetchall()]
