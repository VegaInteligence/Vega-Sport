"""Coming back from an absence (returns-v3): Transfermarkt injury/suspension anchoring,
club-match-indexed recovery curves (including 0-minute DNPs between appearances), and
separate outfield vs goalkeeper curves.

Strictly as-of safe: only absences whose `start_date <= return_date` and overlapping
`[left, back]` anchor a return; future injuries never leak into historical returns.
"""

from bisect import bisect_left, bisect_right
from collections import defaultdict, deque
from datetime import timedelta

MODEL_VERSION = "returns-v3"
MIN_DAYS = 30
MIN_MISSED = 4  # club matches between the two appearances
BEFORE = 8  # appearances before the absence that give the usual minutes
MIN_BEFORE = 4
MATCHES_BACK = 8  # the curve's length in club matches
MIN_RETURNS = 30  # returns below which a point of the curve is not kept
WINDOW = timedelta(days=800)  # appearances read
RECENT = timedelta(days=90)  # a return older than this is no longer shown on a player
BUCKETS = (("30_59", 30, 60), ("60_119", 60, 120), ("120_plus", 120, 100000))


def bucket(days):
    for name, low, high in BUCKETS:
        if low <= days < high:
            return name
    return None


def role_group_of(role):
    return "goalkeeper" if role == "goalkeeper" else "outfield"


def _absence_source(left, back, absences):
    """Classify the absence over [left, back] using strictly as-of verified absences
    [(kind, start_date, end_date_or_None)] where start_date <= back and the absence
    overlaps [left, back]. Injury takes priority over suspension, else lineup_gap."""
    if not absences:
        return "lineup_gap"
    found = None
    for kind, start, end in absences:
        if start is None or start > back:
            continue
        if end is not None and end < left:
            continue
        if kind == "injury":
            return "injury"
        if kind == "suspension":
            found = "suspension"
    return found or "lineup_gap"


def returns_of(appearances, team_dates, absences=None):
    """A player's returns from absence. `appearances`: [(date, team, minutes)] in order;
    `team_dates`: {team: sorted dates of its matches}; `absences`: optional verified
    [(kind, start_date, end_date)] from Transfermarkt injuries/suspensions. Each return:
    {"index", "days", "missed", "team", "left", "back", "usual", "absence_source"}."""
    out = []
    for i in range(1, len(appearances)):
        (left, team, _), (back, team_back, _) = appearances[i - 1], appearances[i]
        days = (back - left).days
        if team != team_back or days < MIN_DAYS:
            continue
        dates = team_dates.get(team, ())
        missed = bisect_left(dates, back) - bisect_right(dates, left)
        if missed < MIN_MISSED:
            continue
        before = [minutes for _, t, minutes in appearances[max(0, i - BEFORE):i] if t == team]
        if len(before) < MIN_BEFORE:
            continue
        out.append({
            "index": i,
            "days": days,
            "missed": missed,
            "team": team,
            "left": left,
            "back": back,
            "usual": sum(before) / len(before),
            "absence_source": _absence_source(left, back, absences),
        })
    return out


def _club_match_minutes(appearances, ret, stop_index, team_dates, *, end_day=None):
    """Sequence of up to MATCHES_BACK club-match minutes starting at `ret['back']`,
    counting 0.0 for club matches in between appearances (or trailing through `end_day`
    for active returns) where the player did not feature (DNP).
    Same-day club doubleheaders consume one appearance per match slot without double-counting."""
    team = ret["team"]
    by_date = defaultdict(deque)
    last_date = ret["back"]
    for j in range(ret["index"], stop_index):
        day, t, mins = appearances[j]
        if t != team:
            break
        by_date[day].append(float(mins))
        last_date = day
    limit_date = max(last_date, end_day) if end_day is not None else last_date
    dates = team_dates.get(team, ())
    start_pos = bisect_left(dates, ret["back"])
    if start_pos >= len(dates) or dates[start_pos] != ret["back"]:
        # Fallback when team_dates omits exact dates
        out = []
        for k in range(MATCHES_BACK):
            j = ret["index"] + k
            if j >= stop_index or appearances[j][1] != team:
                break
            out.append(float(appearances[j][2]))
        return out
    out = []
    for k in range(MATCHES_BACK):
        pos = start_pos + k
        if pos >= len(dates):
            break
        d = dates[pos]
        if d > limit_date:
            break
        q = by_date.get(d)
        out.append(q.popleft() if q else 0.0)
    return out


def curve(players, team_dates, *, roles=None, absences=None, split_by_role=False):
    """Club-match-indexed recovery curve.
    When `split_by_role=False` (default): `{(bucket, match_no): (returns, minutes, usual)}`.
    When `split_by_role=True`: `{(bucket, match_no, role_group): (returns, minutes, usual)}`."""
    roles = roles or {}
    absences = absences or {}
    sums = defaultdict(lambda: [0, 0.0, 0.0])
    for player, appearances in players.items():
        group = role_group_of(roles.get(player))
        found = returns_of(appearances, team_dates, absences=absences.get(player))
        for n, ret in enumerate(found):
            name = bucket(ret["days"])
            stop = found[n + 1]["index"] if n + 1 < len(found) else len(appearances)
            seq = _club_match_minutes(appearances, ret, stop, team_dates)
            for k, mins in enumerate(seq):
                key = (name, k + 1, group) if split_by_role else (name, k + 1)
                entry = sums[key]
                entry[0] += 1
                entry[1] += mins
                entry[2] += ret["usual"]
    return {key: (count, minutes / count, usual / count) for key, (count, minutes, usual) in sums.items() if count >= MIN_RETURNS}


def curve_by_role(players, team_dates, *, roles=None, absences=None):
    """Club-match-indexed recovery curves split by role_group ('outfield' vs 'goalkeeper'):
    {(bucket, match_no, role_group): (returns, mean_minutes, mean_usual)}."""
    return curve(players, team_dates, roles=roles, absences=absences, split_by_role=True)


def current(appearances, team_dates, today, *, absences=None, role=None):
    """The return a player is in the middle of, or None: his last absence, when he came back
    less than RECENT ago and has played MATCHES_BACK club matches or fewer since."""
    found = returns_of(appearances, team_dates, absences=absences)
    if not found:
        return None
    last = found[-1]
    since = appearances[last["index"]:]
    if any(team != last["team"] for _, team, _ in since) or today - last["back"] > RECENT:
        return None
    dates = team_dates.get(last["team"], ())
    start_pos = bisect_left(dates, last["back"])
    end_pos = bisect_right(dates, today)
    if start_pos < len(dates) and dates[start_pos] == last["back"]:
        club_matches_since = max(len(since), end_pos - start_pos)
    else:
        club_matches_since = len(since)
    if club_matches_since > MATCHES_BACK:
        return None
    seq = _club_match_minutes(appearances, last, len(appearances), team_dates, end_day=today)
    return {
        **last,
        "bucket": bucket(last["days"]),
        "matches_back": len(seq),
        "minutes_back": sum(seq) / len(seq) if seq else 0.0,
        "role_group": role_group_of(role),
    }


APPEARANCES = """
SELECT s.player_id, coalesce(m.kickoff_at::date, m.match_date), s.team_id, s.minutes_played
FROM core.player_match_stats s
JOIN core.matches m ON m.id = s.match_id AND m.season_id = s.season_id AND m.status = 'finished'
JOIN core.teams t ON t.id = s.team_id AND t.is_national IS NOT TRUE
WHERE s.minutes_played > 0 AND coalesce(m.kickoff_at::date, m.match_date) >= %(since)s
ORDER BY s.player_id, 2, s.match_id"""
TEAM_DATES = """
SELECT t.team, t.day FROM (
  SELECT home_team_id AS team, coalesce(kickoff_at::date, match_date) AS day FROM core.matches WHERE status = 'finished'
  UNION ALL
  SELECT away_team_id, coalesce(kickoff_at::date, match_date) FROM core.matches WHERE status = 'finished') t
WHERE t.team IS NOT NULL AND t.day >= %(since)s
ORDER BY t.team, t.day"""
ABSENCES = """
SELECT player_id, 'injury' AS kind, start_date AS start_d, end_date AS end_d
FROM core.player_injuries
WHERE start_date IS NOT NULL AND coalesce(end_date, current_date) >= %(since)s
UNION ALL
SELECT player_id, 'suspension' AS kind, start_date AS start_d, end_date AS end_d
FROM core.player_suspensions
WHERE start_date IS NOT NULL AND coalesce(end_date, current_date) >= %(since)s"""
ROLES = """
SELECT DISTINCT ON (player_id) player_id, role
FROM agg.player_power
ORDER BY player_id, season_id DESC"""


def refresh(conn, today):
    """Learn the role-split curves from the last WINDOW with verified Transfermarkt absences
    and note the players coming back now; returns (points of the curve, players coming back)."""
    since = today - WINDOW
    players = defaultdict(list)
    for player, day, team, minutes in conn.execute(APPEARANCES, {"since": since}).fetchall():
        players[player].append((day, team, minutes))
    team_dates = defaultdict(list)
    for team, day in conn.execute(TEAM_DATES, {"since": since}).fetchall():
        team_dates[team].append(day)
    absences = defaultdict(list)
    for player, kind, start_d, end_d in conn.execute(ABSENCES, {"since": since}).fetchall():
        absences[player].append((kind, start_d, end_d))
    roles = dict(conn.execute(ROLES).fetchall())
    points = curve(players, team_dates, roles=roles, absences=absences, split_by_role=True)
    coming_back = [
        (player, state)
        for player, appearances in players.items()
        for state in [current(appearances, team_dates, today, absences=absences.get(player), role=roles.get(player))]
        if state
    ]
    with conn.transaction():
        conn.execute("DELETE FROM agg.player_returns")
        conn.execute("DELETE FROM agg.return_curves")
        for (name, match_no, group), (count, minutes, usual) in sorted(points.items()):
            conn.execute(
                """INSERT INTO agg.return_curves(bucket, match_no, returns, minutes, usual_minutes, version, role_group)
                   VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                (name, match_no, count, minutes, usual, MODEL_VERSION, group),
            )
        with conn.cursor().copy(
            """COPY agg.player_returns(player_id, team_id, absent_from, returned_on, days, matches_missed, matches_back, bucket,
                                       usual_minutes, minutes_back, absence_source, role_group) FROM STDIN"""
        ) as copy:
            for player, state in coming_back:
                copy.write_row((
                    player, state["team"], state["left"], state["back"], state["days"], state["missed"], state["matches_back"],
                    state["bucket"], state["usual"], state["minutes_back"], state["absence_source"], state["role_group"],
                ))
    return len(points), len(coming_back)
