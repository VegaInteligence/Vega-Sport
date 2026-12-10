"""Read-only check on the public API: does the live curve's kick-off point equal the pre-match forecast?
Usage: python prod_live_check.py <fixtures.json> [n]"""
import json, sys, urllib.request, time
B = "https://dngp6kh9jx2bl.cloudfront.net"
matches = json.load(open(sys.argv[1]))["data"]["matches"]
rows = []
for m in matches[: int(sys.argv[2]) if len(sys.argv) > 2 else 30]:
    try:
        with urllib.request.urlopen(f"{B}/api/forecasts/live?match={m['id']}", timeout=40) as r:
            d = json.load(r)
    except Exception as e:  # noqa: BLE001
        print(m["id"], "read failed", e); continue
    p0 = d["points"][0]
    f, r = m["forecast"], m["rates"]
    rows.append((m["id"], m["league"]["name"][:18], f["home"], f["draw"], f["away"], r["home"], r["away"],
                 p0["home"], p0["draw"], p0["away"], d["rates"]["home"], d["rates"]["away"], bool(d.get("lineups")), d["status"]))
    time.sleep(0.2)
print("match      league             pre-match 1X2 (rates)                  live minute 0 (rates)                  gap on home, pt")
for x in rows:
    print(f"{x[0]:10} {x[1]:18} {x[2]:.3f} {x[3]:.3f} {x[4]:.3f} ({x[5]:.2f}-{x[6]:.2f})   {x[7]:.3f} {x[8]:.3f} {x[9]:.3f} ({x[10]:.2f}-{x[11]:.2f})   {100*(x[7]-x[2]):+6.1f}{'  line-ups' if x[12] else ''}")
gaps = [abs(x[7] - x[2]) * 100 for x in rows if not x[12]]
print(f"\n{len(rows)} matches ({sum(x[12] for x in rows)} with confirmed line-ups). Without line-ups: gap on the home win, mean {sum(gaps)/len(gaps):.1f} pt, max {max(gaps):.1f} pt, over 2 pt on {sum(g > 2 for g in gaps)}, over 5 pt on {sum(g > 5 for g in gaps)}")
