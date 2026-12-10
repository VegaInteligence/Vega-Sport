"""forecast-v4 on main de937b0a98: unit-level checks of what refresh() computed before §92, no base needed.
Usage: python3 -I hybrid_checks.py <path to backend>"""
import sys
from math import exp
sys.path.insert(0, sys.argv[1])
from vega import forecast as F

elo = {"home": (0.30, 0.90), "away": (0.05, 0.88), "rho": -0.03, "matches": 100000}
ad = {"league_mu": {7: 0.20}, "attack": {1: 0.35, 2: -0.10}, "defense": {1: -0.25, 2: 0.15}, "home_adv": 0.22, "rho": -0.08}

def refresh_rates(home, away, eh, ea, shifts, neutral):
    """What refresh() does on the hybrid path (forecast.py 1803-1808)."""
    lh, la = F.hybrid_rates(elo, ad, 7, home, away, eh, ea, neutral=neutral)
    d = (shifts[0] - shifts[1]) / 400.0
    lh = max(0.05, min(6.0, lh * exp(elo["home"][1] * d)))
    la = max(0.05, min(6.0, la * exp(-elo["away"][1] * d)))
    return lh, la

print("1. Neutral ground, same two clubs, sides swapped, each with a form/line-up shift (+40 for club 1, 0 for club 2):")
a = refresh_rates(1, 2, 1700, 1600, (40.0, 0.0), True)
b = refresh_rates(2, 1, 1600, 1700, (0.0, 40.0), True)
print(f"   club 1 listed first : club1 {a[0]:.4f}  club2 {a[1]:.4f}")
print(f"   club 1 listed second: club1 {b[1]:.4f}  club2 {b[0]:.4f}   -> swap changes club 1's rate by {100*(a[0]/b[1]-1):+.2f} %")
p = F.forecast(elo, 1700 + 40, 1600, True); q = F.forecast(elo, 1600, 1700 + 40, True)
print(f"   Elo-only path (forecast()): club1 {p['home_goals']:.4f} vs {q['away_goals']:.4f} -> symmetric")

print("\n2. Confirmed line-ups, both elevens exactly the usual ones (deviation 0): lineup.forecast_matches calls forecast.forecast(model, elo+form, ...)")
pub = refresh_rates(1, 2, 1700, 1600, (0.0, 0.0), False)
g = F.score_grid(pub[0], pub[1], ad["rho"]); pub_p = F.outcome(g)
lu = F.forecast(elo, 1700, 1600, False)
print(f"   published before line-ups (hybrid, AD rho): rates {pub[0]:.3f}-{pub[1]:.3f}  1X2 {pub_p[0]:.3f} {pub_p[1]:.3f} {pub_p[2]:.3f}")
print(f"   after two usual line-ups (Elo only, Elo rho): rates {lu['home_goals']:.3f}-{lu['away_goals']:.3f}  1X2 {lu['home']:.3f} {lu['draw']:.3f} {lu['away']:.3f}")
print(f"   -> home win moves by {100*(lu['home']-pub_p[0]):+.1f} pt with no information in the line-ups")

print("\n3. The rho stored in agg.forecast_models is the Elo fit's; the published 1X2 uses the A/D fit's:")
g2 = F.outcome(F.score_grid(pub[0], pub[1], elo["rho"]))
print(f"   grid rebuilt by a consumer with the stored rho {elo['rho']}: 1X2 {g2[0]:.3f} {g2[1]:.3f} {g2[2]:.3f}; published with {ad['rho']}: {pub_p[0]:.3f} {pub_p[1]:.3f} {pub_p[2]:.3f}"
      f" -> draw differs by {100*(g2[1]-pub_p[1]):+.2f} pt per 0.05 of rho gap")
