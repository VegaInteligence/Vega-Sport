"""Win, draw and loss during a match: the forecast carried through its minutes.

Before kick-off a match has two expected goals, λ_home and λ_away (forecast.py, from the
two strengths). At a given minute, with a given score and the red cards shown so far:

  goals still to come, each side ~ Poisson(λ × R(minute) × a red-card factor)

R(minute) is the share of a match's goals scored after that minute, read from the base's
goals by quarter-hour (and after the 90th minute); a side one player short scores DOWN
times its rate and its opponent UP times, both measured on the base's matches after a
red card. After STATE_FROM minutes a side ahead scores AHEAD = 1 − t times its rate and a
side behind BEHIND = 1 + t times (version 2): without them a side ahead after the hour
won less often than announced, and applied from the kick-off they made the first
half-hour worse. The tilt t is the one that makes the results of the base's
matches the most likely, read at STATE_MINUTES (one number: the results do not tell two
free factors apart). The final score is the present score plus those goals; the low final
scores keep the forecast's correction (Dixon and Coles), and a level score changes no
rate, so that at kick-off the three probabilities are the forecast's own.

A match that went to extra time (the caller says so) runs on to the 120th minute: its first
90 are the same; at a minute m after the 90th the goals still to come, each side, are
Poisson(λ × EXTRA_SHARE × (120 − m) / 30 × the red-card factor × the score factor, all of
it after STATE_FROM), without the low-score correction, and the three probabilities are a
win in extra time, level at the 120th (a shoot-out, outside the model) and a loss in extra
time. EXTRA_SHARE is an assumption, not a fit: extra time scored at the match's mean rate
per minute.

The model knows the score, the clock and the dismissals. It knows nothing of the play
itself (pressure, chances), of substitutions or of injuries
(docs/calculs/06-accueil-et-matchs/03-pronostics-et-projections.md).
"""

from collections import defaultdict
from math import log

from .forecast import poisson, rates, tau

MODEL_VERSION = "inplay-v3"
QUARTERS = 6  # quarter-hours of the regular time
ADDED = 8.0  # minutes of added time over which the goals scored after the 90th are spread
STOPPAGE_MIX = ((2, 0.15), (4, 0.35), (6, 0.35), (8, 0.15))  # random stoppage-time distribution
EXPECTED_STOPPAGE = sum(m * w for m, w in STOPPAGE_MIX)  # 5.0 min: preserves total stoppage goal mass profile[6]
CTMC_MAX_DIFF = 8  # score-difference state truncation [-8, +8]
CTMC_SUBSTEPS = 2  # substeps per 1-minute integration step (guarantees exact positivity & unit sum)
MIN_FIT = 500  # matches with a full goal timeline, below which no model is fitted
MAX_RED = 2  # dismissals a side's factor counts
STATE_FROM = 60  # the minute from which the score changes the rates
STATE_MINUTES = (60, 75, 85)  # where a match's result is read to fit AHEAD and BEHIND
STATE_SAMPLE = 5000  # matches read for that fit
STATE_MIN_CASES = 500  # match-minutes with a side ahead, below which the two factors stay at 1
STATE_TILTS = [step / 40 for step in range(17)]  # 0 to 0.4 by 0.025: the tilts tried
STATE_REFIT = 1.1  # the base holds this many times the matches of the factors' last fit: fit them again
EXTRA_SHARE = 1 / 3  # extra time's share of a match's goals: its 30 minutes at the mean rate (an assumption, not fitted)


def normalize_clock(minute, added=0, period=None):
    """Normalize provider event clock to (regulation minute, added minutes).
    Opta stores first-half stoppage as (period='first_half', minute=47, added=0)
    and second-half stoppage as (period='second_half', minute=94, added=0)."""
    m = int(minute)
    a = int(added or 0)
    if period == "first_half" and m > 45:
        return 45, a + (m - 45)
    if period == "second_half" and m > 90:
        return 90, a + (m - 90)
    return m, a


def band(minute, added=0):
    """The band of a goal: 0..5 for the quarter-hours (the first half's added time in the
    third), 6 after the 90th minute."""
    if minute >= 90 and (added or minute > 90):
        return QUARTERS
    return max(0, min(QUARTERS - 1, (int(minute) - 1) // 15))


def remaining(profile, minute, added=0):
    """The share of a match's goals still to come after `minute` (+ `added` minutes).

    `profile`: seven shares adding up to 1, the six quarter-hours then the time after
    the 90th minute. Within a quarter-hour the goals are spread evenly."""
    tail = profile[QUARTERS]
    if minute >= 90:
        over = float(added or 0) + max(0.0, float(minute) - 90.0)
        return tail * max(0.0, 1.0 - min(over, ADDED) / ADDED)
    clock = max(0.0, float(minute))
    index = min(QUARTERS - 1, int(clock // 15))
    inside = profile[index] * (1.0 - (clock - 15 * index) / 15)
    return inside + sum(profile[index + 1:QUARTERS]) + tail


def extra_remaining(minute):
    """In extra time, the share of a match's goals still to come after `minute` (90..120)."""
    return EXTRA_SHARE * (120 - min(120, max(90, minute))) / 30


def factors(reds_home, reds_away, down, up):
    """Each side's rate multiplier for the dismissals shown: (home, away)."""
    home, away = min(int(reds_home or 0), MAX_RED), min(int(reds_away or 0), MAX_RED)
    return down ** home * up ** away, down ** away * up ** home


def state_factors(score_home, score_away, ahead=1.0, behind=1.0):
    """Each side's rate multiplier for the present score: (home, away). A level score
    changes neither."""
    if score_home == score_away:
        return 1.0, 1.0
    return (ahead, behind) if score_home > score_away else (behind, ahead)


def late_share(profile, minute, added=0):
    """The share of a match's goals still to come after STATE_FROM (the present minute once
    past it): the part of `remaining` the score changes the rates of."""
    return remaining(profile, minute, added) if minute >= STATE_FROM else remaining(profile, STATE_FROM, 0)


def outcome(rate_home, rate_away, share, score_home, score_away, reds_home, reds_away, model, rho=0.0, late=None):
    """(home win, draw, away win) from the present state. `share`: remaining(...);
    `model`: {"down", "up"} and, when it has them, {"ahead", "behind"}; `rho`: the
    forecast's low-score correction; `late`: late_share(...), the part of `share` the
    score changes the rates of (all of it when not given)."""
    fh, fa = factors(reds_home, reds_away, model["down"], model["up"])
    sh, sa = state_factors(score_home, score_away, model.get("ahead", 1.0), model.get("behind", 1.0))
    late = share if late is None else min(late, share)
    lh, la = rate_home * fh * (share - late + late * sh), rate_away * fa * (share - late + late * sa)
    if lh <= 0 and la <= 0:
        return (1.0, 0.0, 0.0) if score_home > score_away else (0.0, 1.0, 0.0) if score_home == score_away else (0.0, 0.0, 1.0)
    ph, pa = poisson(lh), poisson(la)
    home = draw = away = 0.0
    for i, a in enumerate(ph):
        for j, b in enumerate(pa):
            weight = a * b * max(0.0, tau(score_home + i, score_away + j, rate_home, rate_away, rho))
            final = score_home + i - score_away - j
            if final > 0:
                home += weight
            elif final == 0:
                draw += weight
            else:
                away += weight
    total = home + draw + away
    return (home / total, draw / total, away / total) if total > 0 else (1 / 3, 1 / 3, 1 / 3)


def _minute_share(profile, minute):
    """Share of match goals scored during 1-minute interval [minute, minute + 1).
    Dividing stoppage share by EXPECTED_STOPPAGE preserves exact expected stoppage goal mass."""
    if minute < 90:
        band_idx = min(QUARTERS - 1, max(0, minute // 15))
        return profile[band_idx] / 15.0
    return profile[QUARTERS] / EXPECTED_STOPPAGE


def _ctmc_propagate(rate_home, rate_away, start_min, end_min, score_diff, reds_home, reds_away, model):
    """Propagate exact score-difference distribution p[d + D] over d in [-D, +D] from start_min to end_min
    with state-dependent scoring intensities (ahead/behind apply dynamically whenever d != 0 and m >= STATE_FROM)."""
    d_max = CTMC_MAX_DIFF
    size = 2 * d_max + 1
    p = [0.0] * size
    clamped = max(-d_max, min(d_max, int(score_diff)))
    p[clamped + d_max] = 1.0
    fh, fa = factors(reds_home, reds_away, model["down"], model["up"])
    ahead = float(model.get("ahead", 1.0))
    behind = float(model.get("behind", 1.0))
    profile = model["profile"]
    for m in range(int(start_min), int(end_min)):
        ds = _minute_share(profile, m)
        if ds <= 0.0:
            continue
        dt_share = ds / CTMC_SUBSTEPS
        late = m >= STATE_FROM
        for _ in range(CTMC_SUBSTEPS):
            nxt = [0.0] * size
            for idx, mass in enumerate(p):
                if mass == 0.0:
                    continue
                d = idx - d_max
                if not late or d == 0:
                    sh, sa = 1.0, 1.0
                elif d > 0:
                    sh, sa = ahead, behind
                else:
                    sh, sa = behind, ahead
                ph = min(0.45, max(0.0, rate_home * fh * sh * dt_share))
                pa = min(0.45, max(0.0, rate_away * fa * sa * dt_share))
                stay = max(0.0, 1.0 - ph - pa)
                nxt[idx] += mass * stay
                nxt[min(size - 1, idx + 1)] += mass * ph
                nxt[max(0, idx - 1)] += mass * pa
            p = nxt
    win = sum(p[idx] for idx in range(d_max + 1, size))
    draw = p[d_max]
    loss = sum(p[idx] for idx in range(0, d_max))
    total = win + draw + loss
    return (win / total, draw / total, loss / total) if total > 0.0 else (1 / 3, 1 / 3, 1 / 3)


def ctmc_outcome(rate_home, rate_away, minute, score_home, score_away, reds_home, reds_away, model, added=0):
    """1-minute CTMC win/draw/loss probabilities over (score_diff, red_diff) with state-dependent
    rates and stochastic stoppage-time mixture STOPPAGE_MIX."""
    diff = int(score_home) - int(score_away)
    m_now = max(0, int(minute))
    add_now = max(0, int(added or 0))
    if m_now >= 90:
        # Remaining stoppage time conditioned on match still live at 90 + add_now
        remaining_mix = [(stop, w) for stop, w in STOPPAGE_MIX if stop > add_now]
        if not remaining_mix:
            return (1.0, 0.0, 0.0) if diff > 0 else (0.0, 1.0, 0.0) if diff == 0 else (0.0, 0.0, 1.0)
        w_tot = sum(w for _, w in remaining_mix)
        hw = dw = aw = 0.0
        for stop, w in remaining_mix:
            h, d, a = _ctmc_propagate(rate_home, rate_away, 90 + add_now, 90 + stop, diff, reds_home, reds_away, model)
            hw += (w / w_tot) * h
            dw += (w / w_tot) * d
            aw += (w / w_tot) * a
        return hw, dw, aw
    hw = dw = aw = 0.0
    for stop, w in STOPPAGE_MIX:
        h, d, a = _ctmc_propagate(rate_home, rate_away, m_now, 90 + stop, diff, reds_home, reds_away, model)
        hw += w * h
        dw += w * d
        aw += w * a
    return hw, dw, aw


def ctmc_timeline(rate_home, rate_away, events, model, last=90):
    """Minute-by-minute CTMC win/draw/loss timeline from minute 0 to `last`."""
    points, state, index = [], [0, 0, 0, 0], 0
    ordered = sorted(events, key=lambda e: (min(int(e[0]), last), e[1] or 0))
    for minute in range(0, last + 1):
        while index < len(ordered) and min(int(ordered[index][0]), last) <= minute:
            _, _, kind, side = ordered[index]
            state[(0 if kind == "goal" else 2) + (0 if side == "home" else 1)] += 1
            index += 1
        h, d, a = ctmc_outcome(rate_home, rate_away, minute, state[0], state[1], state[2], state[3], model, added=0 if minute < 90 else int(ADDED))
        points.append((minute, h, d, a, state[0], state[1]))
    return points


def timeline(rate_home, rate_away, events, model, rho=0.0, last=90, extra=False):
    """The three probabilities at each minute from 0 to `last`. `events`: goals and reds in
    order, each (minute, added, kind, side) with kind "goal" or "red" and side "home" or
    "away". Routes regulation time through CTMC (`ctmc_outcome`) when `model["version"] == MODEL_VERSION`,
    preserving legacy Poisson `outcome()` for v2 and extra-time segments."""
    points, state, index = [], [0, 0, 0, 0], 0  # score home, score away, reds home, reds away
    ordered = sorted(events, key=lambda e: (min(int(e[0]), last), e[1] or 0))
    use_ctmc = isinstance(model, dict) and model.get("version") == MODEL_VERSION
    for minute in range(0, last + 1):
        while index < len(ordered) and min(int(ordered[index][0]), last) <= minute:
            _, _, kind, side = ordered[index]
            state[(0 if kind == "goal" else 2) + (0 if side == "home" else 1)] += 1
            index += 1
        if extra and minute > 90:
            share = late = extra_remaining(minute)
            probs = outcome(rate_home, rate_away, share, state[0], state[1], state[2], state[3], model, 0.0, late)
        elif use_ctmc:
            probs = ctmc_outcome(rate_home, rate_away, minute, state[0], state[1], state[2], state[3], model, added=0 if minute < 90 else int(ADDED))
        else:
            share, late = remaining(model["profile"], minute, 0), late_share(model["profile"], minute, 0)
            probs = outcome(rate_home, rate_away, share, state[0], state[1], state[2], state[3], model, rho, late)
        points.append((minute, *probs, state[0], state[1]))
    return points


def fit_state(matches, model, rho=0.0):
    """(AHEAD, BEHIND) = (1 − t, 1 + t) for the tilt t of STATE_TILTS that makes the results
    of `matches` the most likely, read at STATE_MINUTES with the score and the dismissals
    of that minute; (1, 1) when fewer than STATE_MIN_CASES match-minutes have a side ahead.
    Uses `ctmc_outcome` when `model["version"] == MODEL_VERSION` (with state memoization)."""
    use_ctmc = isinstance(model, dict) and model.get("version") == MODEL_VERSION
    cases = []
    for rate_home, rate_away, events in matches[::max(1, len(matches) // STATE_SAMPLE)]:
        final = [sum(1 for _, _, kind, side in events if kind == "goal" and side == name) for name in ("home", "away")]
        result = 0 if final[0] > final[1] else 1 if final[0] == final[1] else 2
        for minute in STATE_MINUTES:
            state = [0, 0, 0, 0]
            for at, _, kind, side in events:
                if min(int(at), 90) <= minute:
                    state[(0 if kind == "goal" else 2) + (0 if side == "home" else 1)] += 1
            if state[0] != state[1]:
                cases.append((rate_home, rate_away, minute, remaining(model["profile"], minute, 0), *state, result))
    if len(cases) < STATE_MIN_CASES:
        return 1.0, 1.0

    def loss(ahead, behind):
        trial = {"profile": model["profile"], "down": model["down"], "up": model["up"], "ahead": ahead, "behind": behind}
        if use_ctmc:
            cache = {}
            total = 0.0
            for rh, ra, minute, _, a, b, c, d, result in cases:
                key = (round(rh, 2), round(ra, 2), minute, a - b, c, d)
                probs = cache.get(key)
                if probs is None:
                    probs = ctmc_outcome(key[0], key[1], minute, a, b, c, d, trial)
                    cache[key] = probs
                total -= log(max(probs[result], 1e-9))
            return total
        return -sum(log(max(outcome(rh, ra, share, a, b, c, d, trial, rho)[result], 1e-9)) for rh, ra, _, share, a, b, c, d, result in cases)

    tilt = min(STATE_TILTS, key=lambda t: (loss(1 - t, 1 + t), t))
    return round(1 - tilt, 4), round(1 + tilt, 4)


def fit(matches, rho=0.0, state=None):
    """The goal-time profile, the red-card factors and the two factors of the score, from
    finished matches.

    `matches`: [(rate_home, rate_away, events)] with events as in `timeline`; `rho`: the
    forecast's low-score correction; `state`: (AHEAD, BEHIND, the matches they were fitted
    on) to keep them as they are, the search for them being the long part of a fit.
    Returns {"profile", "down", "up", "ahead", "behind", "state_matches", "matches",
    "goals", "red_matches"} or None below MIN_FIT."""
    if len(matches) < MIN_FIT:
        return None
    counts = [0] * (QUARTERS + 1)
    for _, _, events in matches:
        for minute, added, kind, _ in events:
            if kind == "goal":
                counts[band(minute, added)] += 1
    goals = sum(counts)
    if not goals:
        return None
    profile = [count / goals for count in counts]
    # Goals scored and expected while one side is exactly one player short, and at full strength.
    seen = {"down": [0.0, 0.0], "up": [0.0, 0.0], "level": [0.0, 0.0]}
    red_matches = 0
    for rate_home, rate_away, events in matches:
        ordered = sorted(events, key=lambda e: (e[0], e[1] or 0))
        red_matches += any(kind == "red" for _, _, kind, _ in ordered)
        reds = [0, 0]
        clock = (0, 0)
        for minute, added, kind, side in ordered + [(90, ADDED, "end", "home")]:
            spent = max(0.0, remaining(profile, *clock) - remaining(profile, minute, added))
            gap = reds[0] - reds[1]
            if abs(gap) <= 1 and max(reds) <= 1:
                keys = ("level", "level") if gap == 0 else ("down", "up") if gap == 1 else ("up", "down")
                seen[keys[0]][1] += rate_home * spent
                seen[keys[1]][1] += rate_away * spent
                if kind == "goal":
                    seen[keys[0] if side == "home" else keys[1]][0] += 1
            if kind == "red":
                reds[0 if side == "home" else 1] += 1
            clock = (minute, added)
    base = seen["level"][0] / seen["level"][1] if seen["level"][1] else 1.0

    def ratio(key):
        scored, expected = seen[key]
        # Too few goals after a red card to measure anything: no effect assumed.
        return (scored / expected) / base if expected > 0 and scored >= 30 and base > 0 else 1.0

    model = {"version": MODEL_VERSION, "profile": profile, "down": ratio("down"), "up": ratio("up"), "matches": len(matches), "goals": goals, "red_matches": red_matches}
    if state is None:
        model["ahead"], model["behind"] = fit_state(matches, model, rho)
        model["state_matches"] = len(matches)
    else:
        model["ahead"], model["behind"], model["state_matches"] = state
    return model


# The finished club matches the forecast is fitted on (forecast.FITTED), with the home club.
# Uses 90-minute regulation score when available and deterministic ORDER BY m.id for fit_state sampling.
MATCHES = """
SELECT m.id, eh.elo_before, ea.elo_before, coalesce(m.is_neutral, false),
  coalesce(m.home_score_90, m.home_score), coalesce(m.away_score_90, m.away_score), m.home_team_id
FROM core.matches m
JOIN agg.team_elo eh ON eh.match_id = m.id AND eh.team_id = m.home_team_id
JOIN agg.team_elo ea ON ea.match_id = m.id AND ea.team_id = m.away_team_id
JOIN core.competition_seasons cs ON cs.id = m.competition_season_id AND cs.archive_key IS NULL AND cs.cup_key IS NULL
JOIN core.teams th ON th.id = m.home_team_id AND th.is_national IS NOT TRUE
WHERE m.status = 'finished' AND coalesce(m.home_score_90, m.home_score) IS NOT NULL AND coalesce(m.away_score_90, m.away_score) IS NOT NULL
ORDER BY m.id"""
EVENTS = """
SELECT e.match_id, e.minute, coalesce(e.minute_added, 0), e.event_type::text, e.team_id, e.player_id, e.period::text
FROM core.match_events e
WHERE e.event_type IN ('goal', 'red_card', 'second_yellow') AND e.minute IS NOT NULL
  AND e.period IS DISTINCT FROM 'penalties' AND e.period IS DISTINCT FROM 'extra_time'
ORDER BY e.match_id, e.seq"""


def match_events(rows, home, home_score, away_score):
    """A match's goals and reds as `timeline` reads them, or None when the goal events do
    not give its score. `rows`: [(minute, added, type, team)] or [(minute, added, type, team, player_id, period)];
    a goal counts for the team its event is credited to; companion second_yellow + red_card dismissals for
    the same player (or same team+clock when player is NULL) are deduplicated to one dismissal."""
    out = []
    dismissed_players = set()
    dismissed_slots = set()
    for row in rows:
        if len(row) >= 6:
            minute, added, kind, team, player_id, period = row[:6]
        else:
            minute, added, kind, team = row[:4]
            player_id, period = None, None
        m, a = normalize_clock(minute, added, period)
        side = "home" if team == home else "away"
        if kind == "goal":
            out.append((m, a, "goal", side))
        elif kind in ("red_card", "second_yellow", "red"):
            if player_id is not None:
                key = (team, player_id)
                if key in dismissed_players:
                    continue
                dismissed_players.add(key)
            else:
                slot = (team, m, a)
                if slot in dismissed_slots:
                    continue
                dismissed_slots.add(slot)
            out.append((m, a, "red", side))
    scored = sum(1 for _, _, kind, side in out if kind == "goal" and side == "home")
    conceded = sum(1 for _, _, kind, side in out if kind == "goal" and side == "away")
    return out if (scored, conceded) == (home_score, away_score) else None


def refresh(conn):
    """Fit the in-play model on every finished club match whose goal events give its score,
    with the forecast's present coefficients; one model is kept. Returns the number of
    matches fitted on (0 when there is no forecast model or too few matches).

    The fit runs outside any transaction: the base ends a session that stays idle inside
    one (60 s)."""
    coefficients = conn.execute(
        "SELECT home_base, home_slope, away_base, away_slope, rho FROM agg.forecast_models ORDER BY fitted_at DESC, id DESC LIMIT 1"
    ).fetchone()
    if coefficients is None:
        return 0
    forecast_model = {"home": (coefficients[0], coefficients[1]), "away": (coefficients[2], coefficients[3])}
    by_match = defaultdict(list)
    for match, minute, added, kind, team, player_id, period in conn.execute(EVENTS).fetchall():
        by_match[match].append((minute, added, kind, team, player_id, period))
    matches = []
    for match, elo_home, elo_away, neutral, home_score, away_score, home in conn.execute(MATCHES).fetchall():
        events = match_events(by_match.get(match, []), home, home_score, away_score)
        if events is not None:
            matches.append((*rates(forecast_model, elo_home, elo_away, neutral), events))
    # The two factors of the score are kept until the base has grown enough since their fit.
    kept = conn.execute(
        "SELECT ahead, behind, state_matches FROM agg.inplay_models WHERE version = %s AND state_matches IS NOT NULL ORDER BY fitted_at DESC, id DESC LIMIT 1",
        (MODEL_VERSION,),
    ).fetchone()
    if kept is not None and len(matches) > kept[2] * STATE_REFIT:
        kept = None
    model = fit(matches, coefficients[4], kept)
    if model is None:
        return 0
    with conn.transaction():
        conn.execute("DELETE FROM agg.inplay_models")
        conn.execute(
            """INSERT INTO agg.inplay_models(version, matches, goals, red_matches, q1, q2, q3, q4, q5, q6, after_90, down, up, ahead, behind, state_matches)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            (MODEL_VERSION, model["matches"], model["goals"], model["red_matches"], *model["profile"], model["down"], model["up"],
             model["ahead"], model["behind"], model["state_matches"]),
        )
    return model["matches"]
