"""Read-only: the public league ranking, each league's clubs counted in its latest season against the season before.
Usage: python prod_league_cohorts.py leagues.json   (leagues.json = GET /api/rankings/leagues)"""
import json, sys
d = json.load(open(sys.argv[1]))
leagues = d["leagues"]
rows = []
for l in leagues:
    s = l.get("seasons") or []
    if len(s) < 2:
        continue
    last, prev = s[-1], s[-2]
    rows.append((last["teams"] / prev["teams"], l["name"], l.get("country"), l["universe"], last["season"], last["teams"], prev["season"],
                 prev["teams"], last["level"], prev["level"], l["level"], l["teams"], l.get("rank"), l.get("onScale")))
print(f"leagues served: {len(leagues)}; with two seasons or more: {len(rows)}")
low = sorted(r for r in rows if r[0] < 0.75)
print(f"latest season counted on fewer than 75 % of the previous season's clubs: {len(low)}")
for share, name, country, universe, ls, lt, ps, pt, ll, pl, level, teams, rank, on in low:
    print(f"  {name} ({country}, {universe}) {ls}: {lt} clubs v {pt} in {ps} ({share:.0%}); season level {ll} v {pl} ({ll - pl:+.1f}); "
          f"league level {level} on {teams} clubs; rank {rank}, on scale {on}")
moved = sorted((abs(r[8] - r[9]), r) for r in rows)
print("largest moves between the two latest seasons (all leagues):")
for gap, (share, name, country, universe, ls, lt, ps, pt, ll, pl, level, teams, rank, on) in moved[-8:][::-1]:
    print(f"  {name} ({country}) {ps} -> {ls}: {pl} -> {ll} ({ll - pl:+.1f}), clubs {pt} -> {lt}")
