"""A made-up 20-club league through power's own functions: the end of its 2025 season, then 2026 round by round.
Prints the league's level (what agg.league_levels gets) and the 2026 row (what agg.league_level_seasons gets).

Usage: python season_start.py <path to backend>
Run it on main's backend and on the fix's to compare."""
import random
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, sys.argv[1])
from vega import power  # noqa: E402

LEAGUE, rng = 39, random.Random(7)
clubs = list(range(1, 21))
skill = {c: 1.0 - 0.07 * (c - 1) for c in clubs}  # club 1 the strongest


def game(mid, season, kickoff, home, away):
    edge = skill[home] - skill[away] + 0.25
    hs = sum(rng.random() < 0.16 + 0.05 * edge for _ in range(9))
    as_ = sum(rng.random() < 0.13 - 0.05 * edge for _ in range(9))
    return (mid, season, kickoff, home, away, hs, as_, False, kickoff.date(), LEAGUE, False, False, None, False, "League")


matches, mid, day = [], 1, datetime(2025, 8, 15, 15, tzinfo=timezone.utc)
for home in clubs:
    for away in clubs:
        if home != away:
            matches.append(game(mid, 2025, day + timedelta(hours=6 * mid), home, away))
            mid += 1


def read(label, played):
    rows = list(power.elo_updates(played))
    strengths = {team: after for _, team, _, _, _, after, _, _ in rows}
    level, teams = power.current_league_means(strengths, played)[LEAGUE]
    season = power.league_seasons(rows, played).get((LEAGUE, 2026))
    opening = power.league_seasons_opening(rows, played).get((LEAGUE, 2026))
    print(f"{label:<46} level {level:7.1f} on {teams:2d} clubs | 2026 row {season} | 2026 opening {opening}")
    return level


end = read("end of 2025", matches)
start = datetime(2026, 8, 14, 19, tzinfo=timezone.utc)
# Round 1 of 2026 in kick-off order: the Friday match is the two strongest clubs, then the others pair by pair.
pairs = [(1, 2)] + [(clubs[i], clubs[i + 1]) for i in range(2, 20, 2)]
for n in (1, 3, 7, 8, 10):
    played = matches + [game(mid + k, 2026, start + timedelta(hours=3 * k), h, a) for k, (h, a) in enumerate(pairs[:n])]
    level = read(f"2026 after {n} match{'es' if n > 1 else ''} ({2 * n} clubs of 20 seen)", played)
    print(f"{'':<46} {level - end:+.1f} Elo against the end of 2025")
