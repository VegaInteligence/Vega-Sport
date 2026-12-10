"""Read-only check on the public API: does the score grid served for a match add up to the published 1X2?
Usage: python3 -I prod_grid_check.py <path to backend> <fixtures.json> [n] ; fetches /api/forecasts/match for each upcoming match."""
import json, sys, urllib.request, time
sys.path.insert(0, sys.argv[1])
from vega import forecast

B = "https://dngp6kh9jx2bl.cloudfront.net"
matches = json.load(open(sys.argv[2]))["data"]["matches"]
rows = []
for m in matches[: int(sys.argv[3]) if len(sys.argv) > 3 else 30]:
    try:
        with urllib.request.urlopen(f"{B}/api/forecasts/match?match={m['id']}", timeout=40) as r:
            d = json.load(r)
    except Exception as e:  # noqa: BLE001
        print(m["id"], "read failed", e); continue
    f = d.get("forecast") or {}
    g = f.get("grid")
    if not g:
        print(m["id"], "no grid"); continue
    n = len(g)
    home = sum(g[i][j] for i in range(n) for j in range(n) if i > j)
    draw = sum(g[i][i] for i in range(n))
    away = sum(g[i][j] for i in range(n) for j in range(n) if i < j)
    top = max(((g[i][j], (i, j)) for i in range(n) for j in range(n)))[1]
    lh, la = m["rates"]["home"], m["rates"]["away"]
    # the rho that reproduces the published 1X2 from the published rates
    best = min(forecast.RHO_GRID, key=lambda rho: sum((a - b) ** 2 for a, b in zip(forecast.outcome(forecast.score_grid(lh, la, rho)), (f["home"], f["draw"], f["away"]))))
    # the rho the served grid was built with (cell 0-0 against Poisson)
    served = min(forecast.RHO_GRID, key=lambda rho: abs(forecast.score_grid(lh, la, rho)[0][0] - g[0][0]))
    rows.append((m["id"], m["league"]["name"][:18], f["home"], f["draw"], f["away"], round(home, 4), round(draw, 4), round(away, 4), best, served, tuple(f["score"]), top, d["model"]["version"]))
    time.sleep(0.2)
print("match      league             published 1X2          grid's 1X2             rho(pub) rho(grid) score pub/grid")
for r in rows:
    print(f"{r[0]:10} {r[1]:18} {r[2]:.4f} {r[3]:.4f} {r[4]:.4f}  {r[5]:.4f} {r[6]:.4f} {r[7]:.4f}  {r[8]:+.2f}   {r[9]:+.2f}   {r[10]} {r[11]}  {r[12]}")
gap = [abs(r[3] - r[6]) for r in rows]
print(f"\n{len(rows)} matches; draw gap published vs grid: mean {sum(gap)/len(gap)*100:.2f} pt, max {max(gap)*100:.2f} pt; "
      f"rho(pub) != rho(grid) on {sum(r[8] != r[9] for r in rows)}; likely score differs on {sum(r[10] != r[11] for r in rows)}")
