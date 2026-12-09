"""The leagues' matchweeks (15 November 2026): when a round is over, its Team of the Round
and the league's Player of the Season race, and the league-wide predictions that wait for it.

A round is a league edition's `core.rounds` row. A league whose played matches carry no
round (MLS) is cut into weeks, from Tuesday 12:00 UTC to the next Tuesday: the American
weekend and the European Monday end before the cut, the European Tuesday starts after it.
Unlabelled matches (`round_id IS NULL`) belonging to an active round's matchweek window
(within `ON_TIME` and with teams not yet present in the round) hold closure open until the
source attaches their round (subject to `STALE` and `HARD_CAP`); distant future matches
without a round block nothing.

A round closes (ROUND RULES, docs/calculs/06-accueil-et-matchs/05-journees.md):
- a match is on time when it kicks off no later than the round's median kick-off + 4 days;
  a match moved later never blocks its round;
- every on-time match (including unlabelled matchweek peers awaiting round attachment) is
  over (finished, awarded, canceled), excused (postponed, suspended), or still not started
  / in play / unattached 72 hours after its kick-off (a status or round the source never
  updated);
- 6 hours have passed since the end of its last on-time match (kick-off + 2 hours), for the
  statistics' late corrections, and the year's player ranking ran after that end, so the
  grades include the round;
- in any case, 7 days after the median kick-off: nothing waits forever.

At its closure a round gets its Team of the Round and a snapshot of the league's Player of
the Season race, both frozen afterwards. A postponed match played later stays in its round
for the data (the round is marked amended); the projections refresh immediately, while the
cumulative race takes it in at the next closure. The Team of the Round is never rewritten.
"""

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from math import sqrt

ON_TIME = timedelta(days=4)
MATCH_LENGTH = timedelta(hours=2)
GRACE = timedelta(hours=6)
STALE = timedelta(hours=72)
HARD_CAP = timedelta(days=7)
OVER = {"finished", "awarded", "canceled"}
EXCUSED = {"postponed", "suspended"}
# A synthetic week starts on Tuesday 12:00 UTC.
WEEK_START = (1, 12)  # weekday (Monday 0), hour
# The Team of the Round: players with this many minutes in the round (else RETRY_MINUTES).
TEAM_MINUTES = 60
RETRY_MINUTES = 45
# A round's team is published when this share of its played matches is graded.
GRADED_SHARE = 0.8
# Player of the Season: shrunk mean z, Σ m·z / (Σ m + PRIOR_MINUTES), over matches of
# SEASON_MATCH_MINUTES or more; eligible with RACE_SHARE of his club's possible league
# minutes and RACE_MATCHES matches. The whole race is kept (VI-44): the card shows its
# first ten, the competition's « Joueurs » view all of it.
PRIOR_MINUTES = 450
SEASON_MATCH_MINUTES = 20
RACE_SHARE = 0.5
RACE_MATCHES = 3
# Before VI-44 a closed round kept its race's first ten only (RACE_KEPT). A round still holding
# exactly this many rows gets the rest of its race once (complete_races, FAILURE_MODES § 83).
LEGACY_RACE = 10

# Formations, by their roles (slot, accepted roles). The order breaks ties.
# Covers all 9 unified positions (03-joueur-de-la-saison.md §3, L3-4).
SLOT_ROLES = {
    "GK": ("goalkeeper",),
    "CB": ("centre_back",),
    "FB": ("full_back",),
    "WB": ("full_back", "wide_midfielder"),
    "DM": ("defensive_midfielder",),
    "CM": ("central_midfielder", "defensive_midfielder"),
    "AM": ("attacking_midfielder", "central_midfielder", "winger"),
    "W": ("winger", "wide_midfielder"),
    "CF": ("centre_forward",),
}
# Each formation's slots, back to front and left to right within a line ("/" between lines).
FORMATIONS = {
    "4-3-3": "GK / FB CB CB FB / CM DM CM / W CF W",
    "4-2-3-1": "GK / FB CB CB FB / DM DM / W AM W / CF",
    "4-4-2": "GK / FB CB CB FB / W CM CM W / CF CF",
    "3-4-3": "GK / CB CB CB / WB CM CM WB / W CF W",
    "3-5-2": "GK / CB CB CB / WB CM DM CM WB / CF CF",
}


def formation_slots(formation):
    """[(slot index, line, slot)] of a formation, lines numbered from the goal (0)."""
    out = []
    for line, part in enumerate(FORMATIONS[formation].split("/")):
        for slot in part.split():
            out.append((len(out), line, slot))
    return out


def week_key(kickoff):
    """The synthetic week of a kick-off: its start, a Tuesday 12:00 UTC."""
    weekday, hour = WEEK_START
    start = kickoff.astimezone(timezone.utc).replace(hour=hour, minute=0, second=0, microsecond=0)
    start -= timedelta(days=(start.weekday() - weekday) % 7)
    if start > kickoff:
        start -= timedelta(days=7)
    return start


def round_state(matches, now, ranked_at=None, pending=()):
    """A round's state from its matches [(status, kick-off)]: (status, played, excused,
    last end) with status 'closed' or 'open', or None for a round nothing was played in.
    `ranked_at`: when the year's player ranking last started (None: unknown, never ready).
    `pending`: unlabelled matches [(status, kick-off)] of the same matchweek not yet
    attached to a round by the source; they hold closure open (subject to STALE and
    HARD_CAP) without altering `played`, `excused`, or `end`.
    Closure readiness is judged on on-time matches, while `played` counts every finished
    match of the round so a postponed match played later triggers `amended`."""
    all_kicks = sorted(k for _, k in (*matches, *pending) if k is not None)
    if not all_kicks:
        return None
    median = all_kicks[(len(all_kicks) - 1) // 2]
    on_time = [(s, k) for s, k in matches if k is None or k <= median + ON_TIME]
    pending_on_time = [(s, k) for s, k in pending if k is None or k <= median + ON_TIME]
    played_on_time = [k for s, k in on_time if s == "finished" and k is not None]
    all_played = [k for s, k in matches if s == "finished" and k is not None]
    if not all_played:
        return None
    excused = sum(1 for s, _ in on_time if s in EXCUSED)
    done = all(
        s in OVER or s in EXCUSED or (s in ("not_started", "in_play") and k is not None and k < now - STALE)
        for s, k in on_time
    ) and all(k is not None and k < now - STALE for _, k in pending_on_time)
    end = (max(played_on_time) if played_on_time else max(all_played)) + MATCH_LENGTH
    ready = done and now >= end + GRACE and ranked_at is not None and ranked_at >= end
    return ("closed" if ready or now >= median + HARD_CAP else "open", len(all_played), excused, end)


def assign(costs):
    """The exact assignment of the rows to distinct columns minimising the total cost
    (Hungarian method; rows ≤ columns). costs: [[float]]. [column of each row]."""
    n, m = len(costs), len(costs[0])
    inf = float("inf")
    u, v, p, way = [0.0] * (n + 1), [0.0] * (m + 1), [0] * (m + 1), [0] * (m + 1)
    for i in range(1, n + 1):
        p[0], j0 = i, 0
        minv, used = [inf] * (m + 1), [False] * (m + 1)
        while True:
            used[j0] = True
            i0, delta, j1 = p[j0], inf, 0
            for j in range(1, m + 1):
                if not used[j]:
                    cur = costs[i0 - 1][j - 1] - u[i0] - v[j]
                    if cur < minv[j]:
                        minv[j], way[j] = cur, j0
                    if minv[j] < delta:
                        delta, j1 = minv[j], j
            for j in range(m + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while j0:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
    out = [0] * n
    for j in range(1, m + 1):
        if p[j]:
            out[p[j] - 1] = j - 1
    return out


def round_candidates(grades):
    """Aggregate round match grades [(match, player, team, role, minutes, z)] into one candidate per player:
    (player, role, total_minutes, weighted_z, team, best_match, max_single_match_minutes).
    Tracks max_single_match_minutes separately so two 30-min double-gameweek cameos never pass >= 60 min."""
    per_player = {}
    best_match = {}
    for match, player, team, role, minutes, z in grades:
        entry = per_player.setdefault(player, [player, role, 0, 0.0, team, match, 0])
        entry[3] = (entry[3] * entry[2] + z * minutes) / (entry[2] + minutes) if entry[2] + minutes else 0.0
        entry[2] += minutes
        if minutes > entry[6]:
            entry[6] = minutes
        rank_key = (minutes, z, -match)
        if player not in best_match or rank_key > best_match[player]:
            best_match[player] = rank_key
            entry[1], entry[4], entry[5] = role, team, match
    return [tuple(e) for e in per_player.values()]


def team_of_round(candidates, minutes=TEAM_MINUTES):
    """The best eleven of a round: candidates [(player, role, minutes, z, …)] (one per
    player; optional 7th element `max_single_match_minutes`). For each formation, the exact assignment
    maximising Σ z over its slots, a slot taking only the roles it accepts; the formation with the
    best total (the order of FORMATIONS breaks ties). (formation, total, [(slot index, line, slot, candidate)]),
    or None when no formation can be filled."""
    pool = [c for c in candidates if (c[6] if len(c) > 6 else c[2]) >= minutes]
    # Only a role's best eleven can be picked: the search stays small.
    by_role = defaultdict(list)
    for c in pool:
        by_role[c[1]].append(c)
    pool = [c for role in by_role.values() for c in sorted(role, key=lambda c: (-c[3], c[0]))[:11]]
    best = None
    for formation in FORMATIONS:
        slots = formation_slots(formation)
        if len(pool) < len(slots):
            continue
        big = 1e6
        costs = [[-c[3] if c[1] in SLOT_ROLES[slot] else big for c in pool] for _, _, slot in slots]
        picked = assign(costs)
        if any(costs[i][j] >= big for i, j in enumerate(picked)):
            continue
        total = sum(pool[j][3] for j in picked)
        if best is None or total > best[1] + 1e-9:
            best = (formation, total, [(i, line, slot, pool[picked[i]]) for i, line, slot in slots])
    if best is None and minutes > RETRY_MINUTES:
        return team_of_round(candidates, RETRY_MINUTES)
    return best


def season_race(rows, club_matches):
    """The league's Player of the Season race: rows [(player, team, minutes, z)] of its
    matches in closed rounds; club_matches {team: league matches played}. Each player's
    shrunk mean z over his matches of SEASON_MATCH_MINUTES or more, Σ m·z / (Σ m + 450),
    eligible with RACE_SHARE of his club's possible minutes and RACE_MATCHES matches; best
    first. [(player, team, z*, matches, minutes)]."""
    acc = defaultdict(lambda: [0.0, 0, 0, defaultdict(int)])
    for player, team, minutes, z in rows:
        a = acc[player]
        a[3][team] += minutes
        if minutes >= SEASON_MATCH_MINUTES and z is not None:
            a[0] += minutes * z
            a[1] += minutes
            a[2] += 1
    out = []
    for player, (zm, minutes, matches, teams) in acc.items():
        team = max(sorted(teams, key=str), key=lambda t: teams[t])
        possible = club_matches.get(team, 0) * 90
        if matches < RACE_MATCHES or not possible or minutes < RACE_SHARE * possible:
            continue
        out.append((player, team, zm / (minutes + PRIOR_MINUTES), matches, minutes))
    out.sort(key=lambda r: (-r[2], -r[4], r[0]))
    return out


# Player of the Season v11 (isolated competition engine, 03-joueur-de-la-saison.md) --------

EDITION_PRIOR_ANCHOR = 34.0
SEASON_RACE_LEGACY_ENGINE_VERSION = "season-race-v8"
SEASON_RACE_ENGINE_VERSION = "season-race-v11"
DEFAULT_RACE_SCALE = 36.0
EARLY_RAMP_K = 4.0


def edition_prior_scale(planned_matches):
    """Continuous edition prior scale c_E = min(1.0, M_plan / 34.0) (03-joueur-de-la-saison.md §2.B)."""
    m = max(0.0, float(planned_matches or 0.0))
    return min(1.0, m / EDITION_PRIOR_ANCHOR)


def ko_missed_padding(closed_ko_rounds, *, eliminated_before=None):
    """Continuous KO missed-round padding pad_T(t) = sum_{R >= eliminated_before} legs_R * a_R^SV.

    Returns 0.0 for leagues and for teams still alive (including top-8 teams exempted from a bye
    playoff round — they are never penalized for playing fewer matches than playoff entrants).
    """
    if eliminated_before is None:
        return 0.0
    pad = 0.0
    counting = False
    for rnd in closed_ko_rounds:
        name = rnd.get("round")
        if name == eliminated_before:
            counting = True
        if not counting:
            continue
        legs = max(0, int(rnd.get("legs") or 0))
        stake = float(rnd.get("stake") if rnd.get("stake") is not None else 1.0)
        pad += legs * stake
    return pad


def split_role_prior(n_pr, n_p, *, base_prior, c_e=1.0, pad=0.0):
    """Proportional prior budget per role for versatile players (03-joueur-de-la-saison.md §2.B):
      N_{k,pr}^{(E)} = (n_pr / n_p) * (c_E * base_prior + pad)."""
    n_pr_f = float(n_pr or 0.0)
    n_p_f = float(n_p or 0.0)
    if n_pr_f <= 0.0 or n_p_f <= 0.0:
        return 0.0
    return (n_pr_f / n_p_f) * (float(c_e) * float(base_prior) + float(pad))


def analytic_sd_scale_single(s_sv, n_star, n_ref, n_k, c_e=1.0):
    """Analytic single-prior SD adaptation from frozen Score Vega v11 reference (03 §2.C):
      s_k^E(t) = s_k^SV * sqrt((n*(n* + N_k) / (n* + c_E N_k)^2) / (n_ref / (n_ref + N_k)))."""
    s_sv_f = float(s_sv)
    n_s = float(n_star)
    n_r = float(n_ref)
    nk = max(0.0, float(n_k))
    ce = max(0.0, float(c_e))
    if n_s <= 0.0 or n_r <= 0.0:
        return s_sv_f
    num = n_s * (n_s + nk) / ((n_s + ce * nk) ** 2)
    den = n_r / (n_r + nk)
    if num <= 0.0 or den <= 0.0:
        return s_sv_f
    return s_sv_f * sqrt(num / den)


def analytic_sd_scale_two_speed(
    h_sv,
    n_star,
    n_ref,
    *,
    var_x,
    var_y,
    cov_xy=0.0,
    c_e=1.0,
    n_x=6.0,
    n_y=35.0,
):
    """Analytic two-speed Ledger SD adaptation h_r^E(t) from frozen (var_x, var_y, cov_xy) (03 §2.C)."""
    h_sv_f = float(h_sv)
    n_s = float(n_star)
    n_r = float(n_ref)
    if n_s <= 0.0 or n_r <= 0.0:
        return h_sv_f
    vx = float(var_x)
    vy = float(var_y)
    cxy = float(cov_xy)
    nx = float(n_x)
    ny = float(n_y)

    def _v_l(n, c):
        dx = n + c * nx
        dy = n + c * ny
        return (
            vx * (n * (n + nx) / (dx * dx))
            + vy * (n * (n + ny) / (dy * dy))
            + 2.0 * cxy * ((n * n) / (dx * dy))
        )

    v_cur = _v_l(n_s, float(c_e))
    v_ref = _v_l(n_r, 1.0)
    if v_cur <= 0.0 or v_ref <= 0.0:
        return h_sv_f
    return h_sv_f * sqrt(v_cur / v_ref)


def early_season_ramp(n_star, *, k=EARLY_RAMP_K):
    """Common early-season temporal credibility ramp psi(n*) = sqrt(n* / (n* + k)) (03 §2.C)."""
    n_s = max(0.0, float(n_star or 0.0))
    k_f = max(0.0, float(k))
    if n_s == 0.0 and k_f == 0.0:
        return 1.0
    return sqrt(n_s / (n_s + k_f)) if (n_s + k_f) > 0.0 else 0.0


def z_compat_from_level(level_val, scale=DEFAULT_RACE_SCALE):
    """Scale-compatible z_compat = level / (SCALE / 4) so 100 / (1 + 10^(-z_compat/4)) == score (03 §3)."""
    return float(level_val) / (float(scale) / 4.0)


def season_race_enriched(rows, club_matches, *, scale=DEFAULT_RACE_SCALE, edition_meta=None):
    """Player of the Season race from match-grade weighted averages with scale-compatible metadata
    (level, score, role, engine_version='season-race-v8').

    Accepts 4-tuples (player, team, minutes, z) or 5-tuples (player, team, minutes, z, role).
    When `edition_meta` is supplied (`planned_matches`, `closed_ko_rounds`, `eliminated_before`),
    scales the prior continuously by `c_E = edition_prior_scale(planned_matches)` and adds
    knockout missed-round padding `ko_missed_padding(...) * 90` for eliminated clubs (03 §2.B).
    Preserves exact ranking order and scale compatibility: grade(z) == score(level).
    Reserves `season-race-v11` strictly for the isolated v11 engine (`season_race_v11`).
    """
    acc = defaultdict(lambda: [0.0, 0, 0, defaultdict(int), defaultdict(int)])
    for row in rows:
        player, team, minutes, z = row[:4]
        role = row[4] if len(row) > 4 else None
        a = acc[player]
        a[3][team] += minutes
        if role:
            a[4][role] += minutes
        if minutes >= SEASON_MATCH_MINUTES and z is not None:
            a[0] += minutes * z
            a[1] += minutes
            a[2] += 1
    c_e = 1.0
    closed_ko = ()
    elim_map = {}
    if isinstance(edition_meta, dict):
        if edition_meta.get("planned_matches") is not None:
            c_e = edition_prior_scale(edition_meta["planned_matches"])
        closed_ko = edition_meta.get("closed_ko_rounds") or ()
        elim_map = edition_meta.get("eliminated_before") or {}
    scale_f = float(scale)
    out = []
    for player, (zm, minutes, matches, teams, roles) in acc.items():
        team = max(sorted(teams, key=str), key=lambda t: teams[t])
        possible = club_matches.get(team, 0) * 90
        if matches < RACE_MATCHES or not possible or minutes < RACE_SHARE * possible:
            continue
        pad_matches = ko_missed_padding(closed_ko, eliminated_before=elim_map.get(team))
        eff_prior = PRIOR_MINUTES * c_e + 90.0 * pad_matches
        z_star = zm / (minutes + eff_prior)
        lvl = z_star * (scale_f / 4.0)
        sc = 100.0 / (1.0 + 10.0 ** (-lvl / scale_f))
        main_role = max(sorted(roles), key=lambda r: roles[r]) if roles else None
        out.append({
            "player_id": player,
            "team_id": team,
            "z": z_star,
            "level": lvl,
            "score": sc,
            "role": main_role,
            "matches": matches,
            "minutes": minutes,
            "engine_version": SEASON_RACE_LEGACY_ENGINE_VERSION,
        })
    out.sort(key=lambda r: (-r["z"], -r["minutes"], r["player_id"]))
    return out


def season_race_v11(
    edition_players,
    *,
    ko_phase_closed=False,
    scale=DEFAULT_RACE_SCALE,
    apply_ramp=False,
    n_star=None,
):
    """Isolated v11 Player of the Season ranking for one competition edition (03-joueur-de-la-saison.md).

    Enforces all 5 eligibility gates:
      1. matches_20 >= RACE_MATCHES (3 appearances >= 20 min)
      2. minutes >= RACE_SHARE (50%) of possible_minutes
      3. GK goals_prevented coverage >= 50% (when provided for goalkeepers)
      4. Knockout guard: >= 1 KO appearance (>= 20 min) once ko_phase_closed=True
      5. Deterministic ranking by unrounded level DESC, minutes DESC, player_id ASC.
    """
    ramp = early_season_ramp(n_star) if (apply_ramp and n_star is not None) else 1.0
    scale_f = float(scale)
    eligible = []
    for p in edition_players:
        matches_20 = int(p.get("matches_20") if p.get("matches_20") is not None else p.get("matches", 0))
        minutes = float(p.get("minutes") or 0.0)
        possible = float(p.get("possible_minutes") or 0.0)
        if matches_20 < RACE_MATCHES or possible <= 0.0 or minutes < RACE_SHARE * possible:
            continue
        role = p.get("role")
        if role == "goalkeeper":
            if "gk_coverage" in p and p["gk_coverage"] is not None:
                if float(p["gk_coverage"]) < RACE_SHARE:
                    continue
            elif "gk_covered_minutes" in p and "gk_minutes" in p:
                gk_m = float(p.get("gk_minutes") or 0.0)
                if gk_m <= 0.0 or float(p.get("gk_covered_minutes") or 0.0) < RACE_SHARE * gk_m:
                    continue
        if ko_phase_closed and int(p.get("ko_apps_20") or 0) < 1:
            continue
        lvl = float(p.get("level") or 0.0) * ramp
        sc = 100.0 / (1.0 + 10.0 ** (-lvl / scale_f))
        eligible.append({
            "player_id": p["player_id"],
            "team_id": p.get("team_id"),
            "role": role,
            "level": lvl,
            "score": sc,
            "z_compat": z_compat_from_level(lvl, scale=scale_f),
            "matches": matches_20,
            "minutes": minutes,
            "engine_version": SEASON_RACE_ENGINE_VERSION,
        })
    eligible.sort(key=lambda r: (-r["level"], -r["minutes"], r["player_id"]))
    for rank, row in enumerate(eligible, 1):
        row["rank"] = rank
    return eligible


# The league editions of a season and their matches: (edition, match, round id, round name,
# status, kick-off, home team id, away team id). Leagues are the rows of agg.league_levels;
# the regular rounds only.
MATCHES = """
SELECT m.competition_season_id, m.id, m.round_id, r.name, m.status::text,
  coalesce(m.kickoff_at, m.match_date::timestamp AT TIME ZONE 'UTC'),
  m.home_team_id, m.away_team_id
FROM core.matches m
JOIN core.competition_seasons cs ON cs.id = m.competition_season_id AND cs.archive_key IS NULL AND cs.cup_key IS NULL
JOIN agg.league_levels l ON l.competition_id = cs.competition_id
LEFT JOIN core.rounds r ON r.id = m.round_id
WHERE m.season_id = %s AND coalesce(r.stage::text, 'regular') = 'regular'"""


def season_rounds(rows):
    """{edition: {round key: (round id, label, [(match, status, kick-off)])}} from MATCHES'
    rows (6-tuples or 8-tuples with team ids). An edition whose played matches carry no
    round is cut into weeks; in another, a match without a round (not scheduled in one yet)
    is left out of the round's match list and evaluated separately by pending_round_matches."""
    by_edition = defaultdict(list)
    for row in rows:
        edition, match, round_id, name, status, kickoff = row[:6]
        by_edition[edition].append((match, round_id, name, status, kickoff))
    out = {}
    for edition, matches in by_edition.items():
        weekly = not any(r for _, r, _, s, _ in matches if s == "finished")
        rounds = {}
        for match, round_id, name, status, kickoff in matches:
            if weekly:
                if kickoff is None:
                    continue
                start = week_key(kickoff)
                key, label, rid = "w" + start.date().isoformat(), "Semaine du " + start.date().isoformat(), None
            elif round_id is None:
                continue
            else:
                key, label, rid = "r%d" % round_id, name, round_id
            rounds.setdefault(key, (rid, label, []))[2].append((match, status, kickoff))
        out[edition] = rounds
    return out


def pending_round_matches(rows, by_edition, *, closed_keys=frozenset()):
    """Unlabelled (round_id IS NULL) regular-season matches of each named-round edition
    that belong to an active round's matchweek window (within ±ON_TIME, disjoint teams).

    PitchAPI fixtures carry no round_id until played/collected: without counting these
    unlabelled peers, a round would close prematurely after Friday's or Saturday's matches.
    Rounds in `closed_keys` (`{(edition, round_key)}`) are already closed/amended and never
    claim unlabelled fixtures away from open rounds.
    Returns {(edition, round_key): [(status, kick-off), ...]}."""
    by_ed = defaultdict(list)
    for row in rows:
        if len(row) < 8:
            continue
        edition, match, round_id, _name, status, kickoff, home_team, away_team = row[:8]
        by_ed[edition].append((match, round_id, status, kickoff, home_team, away_team))
    pending = {}
    for edition, rounds in by_edition.items():
        ed_rows = by_ed.get(edition)
        if not ed_rows or not rounds or all(not key.startswith("r") for key in rounds):
            continue
        round_teams = defaultdict(set)
        finished_kicks = defaultdict(list)
        unlabelled = []
        for match, round_id, status, kickoff, home_team, away_team in ed_rows:
            if round_id is None:
                if (
                    status != "canceled"
                    and kickoff is not None
                    and home_team is not None
                    and away_team is not None
                    and home_team != away_team
                ):
                    unlabelled.append((match, status, kickoff, home_team, away_team))
                continue
            key = "r%d" % round_id
            if key not in rounds or (edition, key) in closed_keys:
                continue
            if home_team is not None:
                round_teams[key].add(home_team)
            if away_team is not None:
                round_teams[key].add(away_team)
            if status == "finished" and kickoff is not None:
                finished_kicks[key].append(kickoff)
        if not unlabelled or not finished_kicks:
            continue
        anchors = {
            key: sorted(kicks)[(len(kicks) - 1) // 2]
            for key, kicks in finished_kicks.items()
        }
        candidates = []
        for match, status, kickoff, home_team, away_team in unlabelled:
            for key, anchor in anchors.items():
                teams = round_teams[key]
                if home_team in teams or away_team in teams:
                    continue
                gap = abs(kickoff - anchor)
                if gap <= ON_TIME:
                    candidates.append((gap, status in EXCUSED, kickoff, match, key, status, home_team, away_team))
        candidates.sort(key=lambda item: (item[0], item[1], item[2], item[3], item[4]))
        used_matches = set()
        seen_teams = {key: set(round_teams[key]) for key in anchors}
        for _gap, _excused, kickoff, match, key, status, home_team, away_team in candidates:
            if match in used_matches:
                continue
            if home_team in seen_teams[key] or away_team in seen_teams[key]:
                continue
            used_matches.add(match)
            seen_teams[key].add(home_team)
            seen_teams[key].add(away_team)
            if status not in EXCUSED:
                pending.setdefault((edition, key), []).append((status, kickoff))
    return pending


def ranked_at(conn, season):
    """When the year's player ranking last started, by award year (includes season + 1 for
    calendar-year leagues whose autumn rounds fall in the next award year)."""
    return {s: t for s, t in conn.execute(
        "SELECT season_id, max(started_at) FROM agg.power_runs WHERE kind = 'players' AND status = 'published' AND season_id IN (%s, %s, %s) GROUP BY 1",
        (season - 1, season, season + 1)).fetchall()}


def award_season_of(when):
    return when.year if when.month >= 8 else when.year - 1


GRADES = """
SELECT g.match_id, g.player_id, g.team_id, g.role, g.minutes, g.z
FROM agg.player_match_grades g WHERE g.season_id = %s AND g.match_id = ANY(%s)
ORDER BY g.match_id, g.player_id"""


def refresh(conn, season, now=None, *, editions=None):
    """Close the league rounds of an edition season that are over, publishing their Team of
    the Round and Player of the Season race; mark amended a closed round whose late match
    was played. When `editions` is given, only those competition_season_ids are touched.
    Returns the editions with a round newly closed or amended."""
    edition_set = None if editions is None else frozenset(editions)
    if edition_set is not None and not edition_set:
        return set()
    now = now or datetime.now(timezone.utc)
    raw_rows = conn.execute(MATCHES, (season,)).fetchall()
    rounds = season_rounds(raw_rows)
    if edition_set is not None:
        rounds = {e: by_key for e, by_key in rounds.items() if e in edition_set}
        if not rounds:
            return set()
    runs = ranked_at(conn, season)
    known = {
        (e, k): (s, p, m, ex, lm, lb, ws, we)
        for e, k, s, p, m, ex, lm, lb, ws, we in conn.execute(
            """SELECT competition_season_id, round_key, status, played, matches, excused,
                      last_match_at, label, window_start, window_end
                 FROM agg.league_rounds WHERE season_id = %s""",
            (season,),
        ).fetchall()
    }
    closed_keys = {ek for ek, row in known.items() if row[0] != "open"}
    pending_by_round = pending_round_matches(raw_rows, rounds, closed_keys=closed_keys)
    known_matches = {
        (e, k): tuple(ids or ())
        for e, k, ids in conn.execute(
            """SELECT m.competition_season_id, m.round_key, array_agg(m.match_id ORDER BY m.match_id)
                 FROM agg.league_round_matches m
                 JOIN agg.league_rounds r
                   ON r.competition_season_id = m.competition_season_id AND r.round_key = m.round_key
                WHERE r.season_id = %s AND r.status = 'open'
                GROUP BY 1, 2""",
            (season,),
        ).fetchall()
    }
    closed_now = set()
    for edition, by_key in rounds.items():
        # In time order: a round's race snapshot reads the rounds closed before it.
        ordered = sorted(by_key.items(), key=lambda item: (min((k for _, _, k in item[1][2] if k), default=now), item[0]))
        for key, (round_id, label, matches) in ordered:
            last_end = max((k for _, s, k in matches if s == "finished" and k), default=None)
            ran = runs.get(award_season_of(last_end)) if last_end else None
            state = round_state(
                [(s, k) for _, s, k in matches],
                now,
                ran,
                pending=pending_by_round.get((edition, key), ()),
            )
            if state is None:
                continue
            status, played, excused, end = state
            kicks = [k for _, _, k in matches if k]
            w_start, w_end = min(kicks), max(kicks)
            last_match_at = end - MATCH_LENGTH
            match_ids = sorted(m for m, _, _ in matches)
            before = known.get((edition, key))
            if before is not None and before[0] == "open" and status == "open":
                if (
                    before == ("open", played, len(matches), excused, last_match_at, label, w_start, w_end)
                    and known_matches.get((edition, key), ()) == tuple(match_ids)
                ):
                    continue
            if before is not None and before[0] != "open" and played <= before[1]:
                continue
            with conn.transaction():
                if before is None or before[0] == "open":
                    conn.execute(
                        """INSERT INTO agg.league_rounds AS r (competition_season_id, round_key, season_id, round_id, label, window_start, window_end,
                             matches, played, excused, last_match_at, status, closed_at, revision)
                           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s, CASE WHEN %s = 'closed' THEN now() END, 1)
                           ON CONFLICT (competition_season_id, round_key) DO UPDATE SET matches = EXCLUDED.matches, played = EXCLUDED.played,
                             excused = EXCLUDED.excused, last_match_at = EXCLUDED.last_match_at, status = EXCLUDED.status, closed_at = EXCLUDED.closed_at,
                             label = EXCLUDED.label, window_start = EXCLUDED.window_start, window_end = EXCLUDED.window_end, updated_at = now()
                           WHERE (r.matches, r.played, r.excused, r.last_match_at, r.status, r.closed_at, r.label, r.window_start, r.window_end)
                              IS DISTINCT FROM
                                 (EXCLUDED.matches, EXCLUDED.played, EXCLUDED.excused, EXCLUDED.last_match_at, EXCLUDED.status, EXCLUDED.closed_at, EXCLUDED.label, EXCLUDED.window_start, EXCLUDED.window_end)""",
                        (edition, key, season, round_id, label, w_start, w_end, len(matches), played, excused, last_match_at, status, status),
                    )
                    # The round's matches, before its team and race read them.
                    if before is None or known_matches.get((edition, key), ()) != tuple(match_ids):
                        conn.execute(
                            """INSERT INTO agg.league_round_matches(competition_season_id, round_key, match_id)
                               SELECT %s, %s, unnest(%s::int[]) ON CONFLICT DO NOTHING""",
                            (edition, key, match_ids),
                        )
                    if status == "closed":
                        publish(conn, season, edition, key, [m for m, s, _ in matches if s == "finished"])
                        closed_now.add(edition)
                elif played > before[1]:
                    conn.execute(
                        """INSERT INTO agg.league_round_matches(competition_season_id, round_key, match_id)
                           SELECT %s, %s, unnest(%s::int[]) ON CONFLICT DO NOTHING""",
                        (edition, key, match_ids),
                    )

                    # A late match of a closed round was played: the data takes it, the team stays,
                    # and the edition's season projections refresh immediately.
                    amended_last = max((k for _, s, k in matches if s == "finished" and k is not None), default=last_match_at)
                    conn.execute(
                        """UPDATE agg.league_rounds
                              SET matches = greatest(matches, %s), played = %s, status = 'amended',
                                  revision = revision + 1, last_match_at = greatest(last_match_at, %s),
                                  updated_at = now()
                            WHERE competition_season_id = %s AND round_key = %s""",
                        (len(matches), played, amended_last, edition, key),
                    )
                    closed_now.add(edition)
    complete_races(conn, season, editions=edition_set)
    return closed_now


def complete_races(conn, season, *, editions=None):
    """The races a round closed before VI-44 kept to its first ten (LEGACY_RACE rows): the rest
    of the race after that round is appended once, ranked from 11 on, the ten published players
    and their order untouched (FAILURE_MODES § 83). A round whose whole race holds ten players
    or fewer is read again and left as it is. Returns {(edition, round_key): rows added}."""
    edition_set = None if editions is None else frozenset(editions)
    if edition_set is not None and not edition_set:
        return {}
    added = {}
    for edition, key in conn.execute(
        """SELECT r.competition_season_id, r.round_key FROM agg.league_rounds r
           JOIN agg.round_season_race s ON s.competition_season_id = r.competition_season_id AND s.round_key = r.round_key
           WHERE r.season_id = %s AND r.status <> 'open'
           GROUP BY 1, 2 HAVING count(*) = %s AND max(s.rank) = %s ORDER BY 1, 2""",
        (season, LEGACY_RACE, LEGACY_RACE),
    ).fetchall():
        if edition_set is not None and edition not in edition_set:
            continue
        kept = {p for (p,) in conn.execute(
            "SELECT player_id FROM agg.round_season_race WHERE competition_season_id = %s AND round_key = %s", (edition, key)).fetchall()}
        rest = [r for r in _race_after_enriched(conn, edition, key, season) if r["player_id"] not in kept]
        if not rest:
            continue
        cutoff = datetime.now(timezone.utc)
        with conn.transaction():
            with conn.cursor().copy(
                "COPY agg.round_season_race(competition_season_id, round_key, rank, player_id, team_id, z, matches, minutes, level, score, role, engine_version, cutoff_at) FROM STDIN"
            ) as copy:
                for rank, row in enumerate(rest, LEGACY_RACE + 1):
                    copy.write_row((
                        edition, key, rank, row["player_id"], row["team_id"], row["z"], row["matches"], row["minutes"],
                        row["level"], row["score"], row["role"], row["engine_version"], cutoff,
                    ))
        added[(edition, key)] = len(rest)
    return added


def publish(conn, season, edition, key, played):
    """A newly closed round's Team of the Round (when GRADED_SHARE of its played matches are
    graded) and the league's Player of the Season race over its closed rounds."""
    grades = conn.execute(GRADES, (season, played)).fetchall()
    graded = {g[0] for g in grades}
    if played and len(graded) >= GRADED_SHARE * len(played):
        best = team_of_round(round_candidates(grades))
        if best:
            formation, _, slots = best
            with conn.cursor().copy(
                "COPY agg.round_teams(competition_season_id, round_key, slot, line, slot_role, formation, player_id, team_id, match_id, season_id, role, minutes, z) FROM STDIN"
            ) as copy:
                for index, line, slot, (player, role, minutes, z, team, match, *_) in slots:
                    copy.write_row((edition, key, index, line, slot, formation, player, team, match, season, role, minutes, z))
    race = _race_after_enriched(conn, edition, key, season)
    cutoff = datetime.now(timezone.utc)
    with conn.cursor().copy(
        "COPY agg.round_season_race(competition_season_id, round_key, rank, player_id, team_id, z, matches, minutes, level, score, role, engine_version, cutoff_at) FROM STDIN"
    ) as copy:
        for rank, row in enumerate(race, 1):
            copy.write_row((
                edition, key, rank, row["player_id"], row["team_id"], row["z"], row["matches"], row["minutes"],
                row["level"], row["score"], row["role"], row["engine_version"], cutoff,
            ))


def _race_after_enriched(conn, edition, key, season):
    """The edition's whole Player of the Season race after round `key` with v11 columns."""
    rows = conn.execute(
        """SELECT g.player_id, g.team_id, g.minutes, g.z, g.role FROM agg.player_match_grades g
           JOIN agg.league_round_matches rm ON rm.match_id = g.match_id
           JOIN agg.league_rounds r ON r.competition_season_id = rm.competition_season_id AND r.round_key = rm.round_key
           WHERE g.season_id = %s AND rm.competition_season_id = %s AND (r.status <> 'open' OR r.round_key = %s)
             AND r.window_start <= (SELECT window_start FROM agg.league_rounds WHERE competition_season_id = %s AND round_key = %s)""",
        (season, edition, key, edition, key),
    ).fetchall()
    club_matches = defaultdict(int)
    for (team, n) in conn.execute(
        """SELECT t, count(*) FROM (
             SELECT m.home_team_id t FROM core.matches m WHERE m.season_id = %(s)s AND m.status = 'finished' AND m.id = ANY(%(ids)s)
             UNION ALL SELECT m.away_team_id FROM core.matches m WHERE m.season_id = %(s)s AND m.status = 'finished' AND m.id = ANY(%(ids)s)) x GROUP BY 1""",
        {"s": season, "ids": list(closed_matches(conn, edition, key))},
    ).fetchall():
        club_matches[team] = n
    return season_race_enriched(rows, club_matches)


def race_after(conn, edition, key, season):
    """The edition's whole Player of the Season race after round `key`: every eligible
    player, best first (season_race legacy 5-tuple view)."""
    return [
        (r["player_id"], r["team_id"], r["z"], r["matches"], r["minutes"])
        for r in _race_after_enriched(conn, edition, key, season)
    ]


def closed_matches(conn, edition, key):
    """The matches of an edition's closed (or amended) rounds up to round `key`, and of it."""
    return {m for (m,) in conn.execute(
        """SELECT rm.match_id FROM agg.league_round_matches rm JOIN agg.league_rounds r
             ON r.competition_season_id = rm.competition_season_id AND r.round_key = rm.round_key
           WHERE rm.competition_season_id = %s AND (r.status <> 'open' OR r.round_key = %s)
             AND r.window_start <= (SELECT window_start FROM agg.league_rounds WHERE competition_season_id = %s AND round_key = %s)""",
        (edition, key, edition, key)).fetchall()}


def open_league_matches(conn, season, now=None):
    """The finished league matches of an edition season whose round is still open: the
    league-wide predictions leave them out until it closes.

    In addition to matches already listed in agg.league_round_matches for an open round,
    holds back finished regular-season matches of editions that already track named rounds
    when their round is open, newly started (unregistered in agg.league_rounds within
    2 * HARD_CAP), or recently finished without a round_id yet (within STALE)."""
    ref = "%(now)s::timestamptz" if now is not None else "now()"
    params = {"season": season} if now is None else {"season": season, "now": now}
    return {m for (m,) in conn.execute(
        f"""SELECT rm.match_id
              FROM agg.league_round_matches rm
              JOIN agg.league_rounds r
                ON r.competition_season_id = rm.competition_season_id AND r.round_key = rm.round_key
             WHERE r.season_id = %(season)s AND r.status = 'open'
            UNION
            SELECT m.id
              FROM core.matches m
              JOIN core.competition_seasons cs
                ON cs.id = m.competition_season_id AND cs.archive_key IS NULL AND cs.cup_key IS NULL
              LEFT JOIN core.rounds cr ON cr.id = m.round_id
             WHERE m.season_id = %(season)s
               AND m.status IN ('finished', 'awarded')
               AND coalesce(cr.stage::text, 'regular') = 'regular'
               AND (
                 (m.round_id IS NOT NULL AND EXISTS (
                   SELECT 1 FROM agg.league_rounds r
                    WHERE r.competition_season_id = m.competition_season_id
                      AND r.round_key = 'r' || m.round_id
                      AND r.status = 'open'))
                 OR (m.round_id IS NOT NULL
                     AND coalesce(m.kickoff_at, m.match_date::timestamp AT TIME ZONE 'UTC') >= {ref} - interval '14 days'
                     AND EXISTS (
                       SELECT 1 FROM agg.league_rounds er
                        WHERE er.competition_season_id = m.competition_season_id
                          AND er.round_id IS NOT NULL)
                     AND NOT EXISTS (
                       SELECT 1 FROM agg.league_rounds r
                        WHERE r.competition_season_id = m.competition_season_id
                          AND r.round_key = 'r' || m.round_id))
                 OR (m.round_id IS NULL
                     AND coalesce(m.kickoff_at, m.match_date::timestamp AT TIME ZONE 'UTC') >= {ref} - interval '72 hours'
                     AND EXISTS (
                       SELECT 1 FROM agg.league_rounds er
                        WHERE er.competition_season_id = m.competition_season_id
                          AND er.round_id IS NOT NULL))
               )""",
        params,
    ).fetchall()}
