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

# The new models reviewed (10 December 2026): forecast readers and league levels

## Goal
The user, 10 Dec: « Normalement j'ai modifié le smodèle , tu peux continuer à travailler dessus si jamais tu vois des incohérences dans les nouveaux modèles de vega », then « Tu peux pousser ce que tu trouves ». Review the models now on main (`de937b0a98`), fix what is inconsistent, push it.

## Fixed: a forecast read everywhere as it was published (`claude/forecast-v4-consumers`, FAILURE_MODES § 92)
- Since `forecast-v3`/`v4` a club match's forecast is the Elo × Attack/Defense hybrid with the A/D fit's ρ, but `agg.forecast_models` stores the Elo's coefficients and ρ only, and every reader rebuilt a forecast from them.
- Measured in production, read-only (10 Dec, 39 matches to come): the kick-off point of `/api/forecasts/live` against the published forecast, home win 3.4 pt apart on average, over 5 pt on 10 matches, 15.3 pt at most. The confirmed-line-up forecast dropped the A/D half. The grid's ρ mismatch is latent (both ρ are −0.03 today).
- Fix: migration 231 (`-- vega:online`; 227–230 are taken by the open PRs #489–#492) adds `agg.match_forecast_terms` (ρ of the grid, home and away scale = hybrid ÷ Elo expected goals, the forecast's model) and `api.match_forecast_terms`; `forecast.match_terms` / `forecast.forecast_with`; the line-up forecast, the kept forecast's ρ, `/api/forecasts/live` and `/api/forecasts/match` start from them. No model changes. The table names a match without a foreign key: 141's archive guard, `snapshot.LAPSING`, `open_matchday_restore`, `test_deploy_migrations.ADDED`.
- Verified locally (PostgreSQL 18.6, Node 24): red before the code then green (`test_forecast_terms` 4, `forecast-terms.test.mjs` 7 with the seeded-base check, `test_models` 79); full Python suite still running at the push (1,290 passed; the wiring test that read `refresh`'s old text adapted; a cleanup that ran out of locks alongside the API suite, 24 of 24 alone); API suite on the base 587 of 589 alongside it, the two failures explained and rerun green. Computed with production's in-play model: the kick-off point 0.37 pt from the published home win on average (3.42 today). Evidence: `docs/calculs/09-audit-2026-11/evidence/forecast-terms/`.

## Fixed: a league's level at the start of its season (`claude/league-level-season-start`, L0-8)
- `agg.league_levels.level` was the mean of the clubs seen in the league's latest season: two clubs on a new season's first match (+135 Elo in the reviewer's example). Production, 10 Dec: NB I and Irish Premier read on 2 clubs (12 and 10 the season before); the season's row, read first by Score Vega and the Ballon d'Or, carried the same.
- Fix: a latest season stands for the league once its clubs seen are 75 % of the previous season's or have played 4 league matches each on average; until then the previous season's clubs at their strengths now, and the season's row says the same without an opening level. No migration.
- Verified locally: tests red before the code then green (module 11 of 11 on the base; the database test red on main's code); the suites that read league levels on the base, 370 passed, 1 skipped (a variable CI does not set). Evidence: `docs/calculs/09-audit-2026-11/evidence/league-level-season-start/`.

## Found, not changed (for the user's decision; several overlap open PRs #458, #479, #492)
- Forecast lane: the in-play model is fitted on Elo-only rates; cup brackets, domestic cups and the Nations League are replayed with the Elo alone; `evaluate_forecast.py backtest` replays the Elo-only model; in a made-up world the A/D half gives back 65 % of a gap between two leagues against 99 % inside one (no league levels in it), not checked on real results.
- Score Vega v11 / Ballon d'Or v3 / League Levels (two reviewers' reports, re-run by the coordinator): the keeper's Fisher prior and four blocks never run (live value 0.746× the documented one in the example); no continuous 24-month window; Ballon d'Or stakes and τ differ from the method document; the prior-season league context has two holes (women's own-Elo fallback, provisional leagues dropped); League Levels v5 has no call site.

## Coordination
Linear: skipped (the user's rule for this folder; Vega's own workspace is not connected). GitHub checked instead: no open PR or issue covers the forecast readers or `current_league_means`; #458 and #479 touch `level.py`, `award.py`, `power.py` elsewhere.

## Shipped
- Merged 10 Dec: #493 (`3a5a3d11ad`), #494 (`709c68d253`), squashed; both PRs' CI green. Deploy run 48454445585 on `709c68d253` (components auto → all, migration 231 applied), success at 02:24 UTC.
- Verified in production, 60 matches of 10–11 Dec, the same fixtures read before and after: kick-off point of `/api/forecasts/live` against the published home win, 3.3 pt on average and 15.2 at most at 02:12 UTC (before), 0.4 and 0.4 at 02:26 UTC (after); the live expected goals equal the published ones on 60 of 60. Evidence: `prod_live_check-*-deploy-2026-12-10.out` in the forecast-terms evidence folder.
- Not verified yet: the terms table fills at the worker's next forecast refresh (the grid's ρ and the line-up forecast use it; both ρ are −0.03 today, so no public read tells them apart); NB I and Irish Premier still read on 2 clubs at 02:27 UTC, until the worker's next Elo pass.

## Next Action
Recheck `/api/rankings/leagues` after the worker's next daily pass (NB I 12 clubs, Irish Premier 10, with `prod_league_cohorts.py`); then the user's choice among the findings not changed.
