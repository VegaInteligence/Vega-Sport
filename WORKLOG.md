# WORKLOG — Lot 7: Club Elo v2 (`E8`) & `forecast-v4` (`F4`) (`feat/lot7-elo-v2-forecast-v4`)

## Goal
Wire the two largest RDS-proven, zero-migration model upgrades live in production:
1. **Club Elo v2 (`E8`)** in `elo_v2.py` + `power.py`: zero-bias normalized goal-margin multiplier + strictly causal per-league pooled home advantage.
2. **`forecast-v4` (`F4`)** in `forecast.py`: L2-regularized (`ridge=1.50`) xG-blended Attack/Defense (`0.45 goals + 0.55 xG`, integer-goal Dixon-Coles `rho`) combined in a 50/50 geometric hybrid with Elo Poisson rates, aligned across match forecasts and season projections (`simulate` / `simulate_cup`).

## Constraints
- Isolated worktree `/home/romai/Perso/Vega/.claude/worktrees/lot7-elo-v2-forecast-v4` (main checkout untouched).
- Zero SQL schema migrations (`cs.competition_id` already in `power.ELO_MATCHES`, `sh.xg`/`sa.xg` already in `forecast.FITTED`, all columns already present in `agg.match_forecasts`).
- Preserve exact zero-sum Elo conservation, neutral-ground symmetry, legacy `margin=False, pooled_home=False` opt-out, `simulate()` bit-for-bit parity with `_replays()`, and numpy-lazy `probable`/`power` imports.
- Zero AWS infra/cost changes (billing observation window active).

## Key Decisions & RDS OOS Evidence
- **Club Elo v2 (`E8`, read-only RDS walk-forward OOS on 79,974 club matches 2023–2026, warmup 2021–2022 margin normalizer `a=-1.7686, b=0.6031, lam=0.5`, pooled home `prior=250` clamped `[15, 115]`)**:
  - OOS RPS: `0.215688 -> 0.213998` (`-0.001690`, 3.8× larger than Lot 6 Davidson `nu` gain).
  - OOS 1X2 Log-Loss: `1.022822 -> 1.018176` (`-0.004646`); Binary Brier: `0.170137 -> 0.167693`.
  - High-favorite calibration `cal_75`: `1.0099` (zero drift).
  - Global inter-season regression (`E5`) explicitly rejected (`+0.0136` RPS OOS).
- **`forecast-v4` (`F4`, read-only RDS fresh 30-day rolling OOS across 3 cutoffs: Oct 2025, Jan 2026, Mar 2026, `n=5,519` matches)**:
  - Live `forecast-v3` (`ridge=0.05`, goals-only) overfit goal rates (`Goal LL 2.96410` vs Elo `2.96010`; `O/U 2.5 0.69721` vs Elo `0.69058`).
  - `F4` (`ridge=1.50` + `0.45 goals + 0.55 xG` + 50/50 geometric Elo × A/D hybrid) beats live `forecast-v3` on every metric: RPS `0.208255 -> 0.207497` (`-0.000758`), 1X2 LL `1.010756 -> 1.006193` (`-0.004563`), Goal Poisson LL `2.96410 -> 2.93123` (`-0.03287`), O/U 2.5 LL `0.69721 -> 0.67865` (`-0.01856`; `-0.0295` in international club cups).

## Progress
- Red-first tests written (`backend/tests/test_lot7_elo_v2_and_forecast_v4.py`), verified RED, implemented in `elo_v2.py`, `power.py`, `forecast.py`, verified GREEN locally (78 unit tests passing).

## Next Action
Commit, push, open PR, wait for full GitHub Actions PG 18 CI green, squash-merge into `main`, and verify live AWS deployment.

# React error 418 on the entity pages (9 December 2026, `claude/hydration-418`)

- Goal (user, 9 Dec): find and fix React error 418 on a player's, a club's and a match's page in production (24 loads of 24 at 16:15 UTC).
- Cause: `usePhoneTab` called a page an entity's page from `usePathname()`. Vercel renders a static page with the internal path (`/loc/<lang>/joueurs/e/<id>`): top bar served « detail » with the back link. The browser's path is the public one and the query is read after mount: first render « tab root ». `next start` renders with the public path, so nothing showed locally.
- Decision: the entity route says it has an id (`Providers entity`, `EntityRouteContext`); `usePhoneTab` reads that until the query is known. No visual change on Vercel; with `next start` the back link is now served instead of arriving after mount.
- New tool: `tests/e2e/support/vercel-mode-server.cjs` serves a build as Vercel runs it (the matched internal path, no proxy); `tests/e2e/entity-hydration.e2e.mjs` uses it.
- Validated locally: the test red on `main` (2 of 10), green on the fix (10 of 10, three runs); 0 error on 32 loads served as Vercel serves them (12 of 12 before); unit tests and `mobile-app-shell.e2e.mjs` fail the same before and after (9 of 1,490; M11 and M14). Evidence: `~/Agents/claude-runs/vega-hydration-418-20261209/EVIDENCE.md`.
- Shipped: pushed to `main` (`fc857876c7`) at 17:45 UTC, deployed by Vercel. Verified in production at 17:59 UTC: 0 error 418 on 48 loads (a player's, a club's, a match's page, a player with a season, the directory; 24 of 24 before); bar served « detail » with the back link on a player's page, « tab root » on the directory. Chromium only.
- Found, not fixed: with `next start` the home breaks after a link from a player's page (« reading 'competitions' » of null, 11 loads of 12, before the fix as after); not seen in production on 6 loads.
- Linear: not consulted (the user's rule for this repository's folder).
- Next action: none for this defect.
