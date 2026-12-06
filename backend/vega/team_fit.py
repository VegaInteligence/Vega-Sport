"""What a player brings to his team, for « Remplaçant » (team-fit-v2, GH #410 / VI-214):
his share of his club's play, his defensive work, his effort and his discipline, each placed
among his role within his universe (men vs women).

Upgrades over v1:
- Separates men's and women's universes in `cohort_centiles` and stored `universe` column.
- Uses separate minute denominators for `distance`, `running`, and `sprints` so missing
  `running_m` / `sprints` are never silently imputed as 0.0 when `distance_m` is known.
- Unifies card points with FIFA `bool_or` deduplication (`yellow=1, second_yellow=3, red=4,
  yellow+red=5`) restricted to event-covered matches (`events = 'ok'`).
"""

from bisect import bisect_left, bisect_right
from math import isfinite

MODEL_VERSION = "team-fit-v2"
MIN_MINUTES = 450
DISCIPLINE_MINUTES = 900
CARD_PRIOR_MINUTES = 900
MIN_PEERS = 30
TEAM_COVERAGE = 0.8
SHARES = ("touches", "accurate_passes_total", "passes_into_final_third", "chances_created", "total_shots", "defensive_actions")
LINE = {"goalkeeper": "G", "centre_back": "D", "full_back": "D", "defensive_midfielder": "M", "central_midfielder": "M",
        "winger": "A", "centre_forward": "A"}


def known(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value)


def centile(peers, value):
    """The share of `peers` strictly below `value` plus half of those equal to it, out of 100."""
    if not peers or not known(value):
        return None
    below = sum(1 for p in peers if p < value)
    ties = sum(1 for p in peers if p == value)
    return round(100 * (below + ties / 2) / len(peers))


def _centile_sorted(sorted_peers, value):
    if not sorted_peers or not known(value):
        return None
    below = bisect_left(sorted_peers, value)
    ties = bisect_right(sorted_peers, value) - below
    return round(100 * (below + ties / 2) / len(sorted_peers))


def cohort_centiles(rows):
    """Centiles of `(role, value)` or `(universe, role, value)` rows: placed within the same
    universe and role when MIN_PEERS rows have a value, else within the same universe and line
    when it has MIN_PEERS, else None."""
    norm = [(r[0], r[1], r[2]) if len(r) == 3 else ("men", r[0], r[1]) for r in rows]
    by_role, by_line = {}, {}
    for universe, role, value in norm:
        if role in LINE and known(value):
            by_role.setdefault((universe, role), []).append(value)
            by_line.setdefault((universe, LINE[role]), []).append(value)
    for bucket in by_role.values():
        bucket.sort()
    for bucket in by_line.values():
        bucket.sort()
    out = []
    for universe, role, value in norm:
        if role not in LINE or not known(value):
            out.append(None)
            continue
        role_peers = by_role.get((universe, role), ())
        line_peers = by_line.get((universe, LINE[role]), ())
        peers = role_peers if len(role_peers) >= MIN_PEERS else line_peers
        out.append(_centile_sorted(peers, value) if len(peers) >= MIN_PEERS else None)
    return out


def share(own_total, team_expected):
    """His total over the team's totals spread over his minutes (Σ team_k × minutes / 90)."""
    if not known(own_total) or not known(team_expected) or team_expected <= 0:
        return None
    return own_total / team_expected


def defensive_rate(matches):
    """(actions, his team's possession %, minutes) per match → actions per 90 weighted by
    50 / the opponents' possession; matches without possession or at 100 % are left out."""
    kept = [(a, p, m) for a, p, m in matches if known(a) and known(p) and p < 100 and known(m) and m > 0]
    minutes = sum(m for _, _, m in kept)
    if minutes < MIN_MINUTES:
        return None
    return 90 * sum(a * 50 / (100 - p) for a, p, _ in kept) / minutes


def shrunk_rate(points, minutes, role_rate, prior_minutes=CARD_PRIOR_MINUTES):
    """Card points per 90 pulled to the role's mean by `prior_minutes` of it."""
    return (points + role_rate * prior_minutes / 90) / ((minutes + prior_minutes) / 90)


def ratio(own_rate, team_rate):
    if not known(own_rate) or not known(team_rate) or team_rate <= 0:
        return None
    return own_rate / team_rate


def discipline_index(fouls_ratio, cards_ratio):
    """The mean of the known ratios (1 = as his team; higher = less disciplined)."""
    values = [v for v in (fouls_ratio, cards_ratio) if known(v)]
    return sum(values) / len(values) if values else None


def effort(distance_centile, running_centile, sprints_centile):
    """The mean of the known centiles; the distance is required."""
    if distance_centile is None:
        return None
    values = [v for v in (distance_centile, running_centile, sprints_centile) if v is not None]
    return round(sum(values) / len(values))


ZEROS = ("passes_into_final_third", "chances_created", "total_shots")
_STATS = f"""
SELECT s.player_id, s.team_id, s.match_id, s.minutes_played,
  {", ".join(f"coalesce(s.{k}, CASE WHEN z.{k} AND s.touches IS NOT NULL THEN 0 END)" if k in ZEROS else f"s.{k}" for k in SHARES)},
  s.tackles, s.interceptions, s.recoveries, s.fouls, s.distance_m, s.running_m, s.sprints
FROM core.player_match_stats s
JOIN core.matches m ON m.id = s.match_id AND m.season_id = s.season_id AND m.status = 'finished'
JOIN core.teams t ON t.id = s.team_id AND t.is_national IS NOT TRUE
LEFT JOIN agg.match_zeros z ON z.season_id = s.season_id AND z.match_id = s.match_id
WHERE s.season_id = %(season)s AND s.minutes_played > 0
"""
_POSSESSION = "SELECT team_id, match_id, possession_pct FROM core.team_match_stats WHERE season_id = %(season)s AND period = 'all'"
# Unified FIFA card scale with bool_or deduplication (second_yellow + red_card = 3, never 5),
# restricted to event-covered matches (coverage.events = 'ok' or events present).
_POINTS = """
SELECT e.match_id, e.player_id,
  CASE
    WHEN bool_or(e.event_type::text = 'second_yellow') THEN 3
    WHEN bool_or(e.event_type::text = 'red_card') AND bool_or(e.event_type::text = 'yellow_card') THEN 5
    WHEN bool_or(e.event_type::text = 'red_card') THEN 4
    WHEN bool_or(e.event_type::text = 'yellow_card') THEN 1
    ELSE 0
  END AS card_points
FROM core.match_events e
LEFT JOIN core.match_coverage c ON c.season_id = e.season_id AND c.match_id = e.match_id
WHERE e.season_id = %(season)s AND e.player_id IS NOT NULL
  AND e.event_type::text IN ('yellow_card', 'second_yellow', 'red_card')
  AND (c.match_id IS NULL OR c.events = 'ok')
GROUP BY e.match_id, e.player_id
"""
_COVERED_MATCHES = """
SELECT m.id
FROM core.matches m
LEFT JOIN core.match_coverage c ON c.season_id = m.season_id AND c.match_id = m.id
WHERE m.season_id = %(season)s AND m.status = 'finished'
  AND (c.match_id IS NULL OR c.events = 'ok')
"""
_ROLES = "SELECT player_id, role, coalesce(universe, 'men') FROM agg.player_power WHERE season_id = %(season)s"


def players_of(stats, possession, points, roles, *, covered_matches=None):
    """Each player's sums at his main club from the plain reads.
    Tracks separate minute denominators for distance, running, sprints, and event-covered
    card matches so missing coverage is never silently imputed as 0.0."""
    possession = {(t, m): p for t, m, p in possession}
    points = {(m, p): n for m, p, n in points}
    role_map, universe_map = {}, {}
    for entry in roles:
        if len(entry) == 3:
            role_map[entry[0]] = entry[1]
            universe_map[entry[0]] = entry[2] or "men"
        else:
            role_map[entry[0]] = entry[1]
            universe_map[entry[0]] = "men"
    n = len(SHARES)
    teams = {}
    for row in stats:
        player, team, match, minutes = row[:4]
        values = row[4:4 + n]
        fouls = row[4 + n + 3]
        ev_covered = covered_matches is None or match in covered_matches
        t = teams.setdefault((team, match), {"minutes": 0, "card_minutes": 0, "rows": 0, "known": [0] * n, "known_minutes": [0] * n, "sums": [0.0] * n, "fouls": 0, "fouls_known": 0, "points": 0})
        t["minutes"] += minutes
        if ev_covered:
            t["card_minutes"] += minutes
        t["rows"] += 1
        for i, v in enumerate(values):
            if known(v):
                t["known"][i] += 1
                t["known_minutes"][i] += minutes
                t["sums"][i] += v
        if known(fouls):
            t["fouls_known"] += 1
            t["fouls"] += fouls
        if ev_covered:
            t["points"] += points.get((match, player), 0)
    minutes_at = {}
    for row in stats:
        minutes_at[(row[0], row[1])] = minutes_at.get((row[0], row[1]), 0) + row[3]
    main = {}
    for (player, team), minutes in sorted(minutes_at.items()):
        if player not in main or minutes > main[player][1]:
            main[player] = (team, minutes)
    team_season = {}
    for (team, _), t in teams.items():
        r = team_season.setdefault(team, {"minutes": 0, "card_minutes": 0, "fouls": 0, "foul_minutes": 0, "points": 0})
        r["minutes"] += t["minutes"]
        r["card_minutes"] += t["card_minutes"]
        r["points"] += t["points"]
        if t["fouls_known"] == t["rows"]:
            r["fouls"] += t["fouls"]
            r["foul_minutes"] += t["minutes"]
    acc = {}
    for row in sorted(stats, key=lambda r: (r[0], r[2])):
        player, team, match, minutes = row[:4]
        if main.get(player, (None,))[0] != team or main[player][1] < MIN_MINUTES:
            continue
        values = row[4:4 + n]
        tackles, interceptions, recoveries, fouls, distance, running, sprints = row[4 + n:]
        t = teams[(team, match)]
        ev_covered = covered_matches is None or match in covered_matches
        a = acc.setdefault(player, {
            "own": [0.0] * n, "expected": [0.0] * n, "measured": [0] * n,
            "actions": [], "possession": [], "mins": [],
            "distance": 0.0, "dist_mins": 0,
            "running": 0.0, "run_mins": 0,
            "sprints": 0.0, "sprint_mins": 0,
            "fouls": 0.0, "foul_minutes": 0, "points": 0, "card_minutes": 0,
        })
        for i, v in enumerate(values):
            if known(v) and t["known_minutes"][i] >= TEAM_COVERAGE * t["minutes"]:
                a["own"][i] += v
                a["expected"][i] += t["sums"][i] * minutes / 90
                a["measured"][i] += minutes
        a["actions"].append(tackles + interceptions + recoveries if all(known(v) for v in (tackles, interceptions, recoveries)) else None)
        a["possession"].append(possession.get((team, match)))
        a["mins"].append(minutes)
        if known(distance):
            a["distance"] += distance
            a["dist_mins"] += minutes
        if known(running):
            a["running"] += running
            a["run_mins"] += minutes
        if known(sprints):
            a["sprints"] += sprints
            a["sprint_mins"] += minutes
        if known(fouls):
            a["fouls"] += fouls
            a["foul_minutes"] += minutes
        if ev_covered:
            a["points"] += points.get((match, player), 0)
            a["card_minutes"] += minutes
    out = []
    for player in sorted(acc):
        team, minutes = main[player]
        a, r = acc[player], team_season[team]
        shares = [x for i in range(n) for x in (a["own"][i], a["expected"][i], a["measured"][i])]
        team_fouls = 90 * r["fouls"] / r["foul_minutes"] if r["foul_minutes"] else None
        team_points = 90 * r["points"] / r["card_minutes"] if r["card_minutes"] else None
        out.append((
            player, team, minutes, role_map.get(player), *shares, a["actions"], a["possession"], a["mins"],
            a["distance"] if a["dist_mins"] else None,
            a["running"] if a["run_mins"] else None,
            a["sprints"] if a["sprint_mins"] else None,
            a["dist_mins"] or None,
            a["fouls"] if a["foul_minutes"] else None,
            a["foul_minutes"] or None,
            a["points"], team_fouls, team_points,
            universe_map.get(player, "men"),
            a["run_mins"] or None,
            a["sprint_mins"] or None,
            a["card_minutes"],
        ))
    return out


COLUMNS = ("season_id", "player_id", "team_id", "role", "minutes",
           "share_touches", "share_passes", "share_final_third", "share_chances", "share_shots", "share_defensive",
           "role_touches", "role_passes", "role_final_third", "role_chances", "role_shots", "role_defensive",
           "defensive_p90", "defensive", "distance_p90", "running_p90", "sprints_p90", "physical_minutes", "effort",
           "fouls_p90", "card_points_p90", "discipline_index", "discipline", "version", "universe")


def rows_of(raw):
    """Each player's row from the read's tuples (pure: the centiles need every player)."""
    players = []
    for r in raw:
        player, team, minutes, role = r[0], r[1], r[2], r[3]
        rest = r[4:]
        shares = []
        for i in range(len(SHARES)):
            own, expected, measured = rest[3 * i], rest[3 * i + 1], rest[3 * i + 2]
            shares.append(share(own, expected) if known(measured) and measured >= MIN_MINUTES else None)
        rest = rest[3 * len(SHARES):]
        actions, possession, mins, distance, running, sprints, phys_minutes, fouls, foul_minutes, points, team_fouls, team_points = rest[:12]
        universe = rest[12] if len(rest) > 12 else "men"
        run_minutes = rest[13] if len(rest) > 13 else phys_minutes
        sprint_minutes = rest[14] if len(rest) > 14 else phys_minutes
        card_minutes = rest[15] if len(rest) > 15 else minutes
        defence = defensive_rate(list(zip(actions or [], possession or [], mins or [])))
        physical = phys_minutes if known(phys_minutes) and phys_minutes >= MIN_MINUTES else None
        dist_p90 = 90 * distance / physical if physical and known(distance) else None
        run_p90 = 90 * running / run_minutes if physical and known(running) and known(run_minutes) and run_minutes > 0 else None
        sprint_p90 = 90 * sprints / sprint_minutes if physical and known(sprints) and known(sprint_minutes) and sprint_minutes > 0 else None
        fouls_p90 = 90 * fouls / foul_minutes if known(fouls) and known(foul_minutes) and foul_minutes > 0 else None
        players.append({
            "player": player, "team": team, "minutes": minutes, "card_minutes": card_minutes, "role": role, "universe": universe, "shares": shares,
            "defence": defence, "distance": dist_p90, "running": run_p90, "sprints": sprint_p90, "physical": physical,
            "fouls_p90": fouls_p90, "foul_minutes": foul_minutes or 0, "points": float(points or 0), "team_fouls": team_fouls, "team_points": team_points,
        })
    role_points = {}
    for p in players:
        if p["role"] and p["card_minutes"] > 0:
            key = (p["universe"], p["role"])
            total, mins_c = role_points.get(key, (0.0, 0))
            role_points[key] = (total + p["points"], mins_c + p["card_minutes"])
    for p in players:
        total, mins_c = role_points.get((p["universe"], p["role"]), (0.0, 0))
        mean = 90 * total / mins_c if mins_c else 0.0
        p["cards_p90"] = shrunk_rate(p["points"], p["card_minutes"], mean) if p["card_minutes"] > 0 else None
        f_ratio = ratio(p["fouls_p90"], p["team_fouls"]) if p["foul_minutes"] >= DISCIPLINE_MINUTES else None
        c_ratio = ratio(p["cards_p90"], p["team_points"]) if p["card_minutes"] >= DISCIPLINE_MINUTES else None
        index = discipline_index(f_ratio, c_ratio)
        p["index"] = index if p["minutes"] >= DISCIPLINE_MINUTES else None
    place = lambda key: cohort_centiles([(p["universe"], p["role"], key(p)) for p in players])
    shares_c = [place(lambda p, i=i: p["shares"][i]) for i in range(len(SHARES))]
    defence_c, distance_c, running_c, sprints_c = (
        place(lambda p: p["defence"]),
        place(lambda p: p["distance"]),
        place(lambda p: p["running"]),
        place(lambda p: p["sprints"]),
    )
    index_c = place(lambda p: p["index"])
    out = []
    for n, p in enumerate(players):
        out.append((
            p["player"], p["team"], p["role"], p["minutes"], *p["shares"], *[shares_c[i][n] for i in range(len(SHARES))],
            p["defence"], defence_c[n], p["distance"], p["running"], p["sprints"], p["physical"],
            effort(distance_c[n], running_c[n], sprints_c[n]),
            p["fouls_p90"], p["cards_p90"], p["index"], None if index_c[n] is None else 100 - index_c[n], MODEL_VERSION, p["universe"],
        ))
    return out


def refresh(conn, season):
    """Write the season's rows; returns how many."""
    params = {"season": season}
    covered = {m for (m,) in conn.execute(_COVERED_MATCHES, params).fetchall()}
    raw = players_of(conn.execute(_STATS, params).fetchall(), conn.execute(_POSSESSION, params).fetchall(),
                     conn.execute(_POINTS, params).fetchall(), conn.execute(_ROLES, params).fetchall(),
                     covered_matches=covered)
    rows = rows_of(raw)
    with conn.transaction():
        conn.execute("DELETE FROM agg.player_team_fit WHERE season_id = %s", (season,))
        if rows:
            with conn.cursor().copy(f"COPY agg.player_team_fit({', '.join(COLUMNS)}) FROM STDIN") as copy:
                for row in rows:
                    copy.write_row((season, *row))
    return len(rows)
