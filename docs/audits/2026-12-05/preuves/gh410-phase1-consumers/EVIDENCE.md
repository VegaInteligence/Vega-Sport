# Evidence — GH #410 / VI-214 : Phase 1.2 Backend/API Consumers on Score Vega v10 + RDS & Substitutions Reformulation

- **Branch**: `feat/phase1-api-consumers-v10`
- **Worktree**: `/Users/lemonnierhugo/.gemini/antigravity/scratch/worktrees/vega-phase1-consumers`
- **Migration**: `backend/sql/206_phase1_consumers_v10_and_substitutions.sql` (registered in `backend/vega/open_matchday_restore.py` and `backend/tests/test_deploy_migrations.py`)
- **Date**: 2026-12-05

## Setup & Environment
- PostgreSQL 18 container (`vega-calc-audit-pg18`) on `127.0.0.1:55499`, DSNs loaded via:
  ```bash
  set -a && source /tmp/vega_test_env.sh && set +a
  ```
- Node.js v26.4.0, Python 3.13.

## Exact Rerun Commands & Observed Results

### 1. TDD RED phase (pre-implementation)
- Wrote `docs/FAILURE_MODES_GH410_PHASE1_CONSUMERS.md`, `backend/tests/test_phase1_consumers_v10.py`, and `backend/api/test/phase1-consumers.test.mjs` before editing production code.
- Confirmed **6/6 RED** in Python and **RED** in Node before implementation.

### 2. Full Python PG18 Suite
```bash
cd /Users/lemonnierhugo/.gemini/antigravity/scratch/worktrees/vega-phase1-consumers
set -a && source /tmp/vega_test_env.sh && set +a
python3 -m unittest \
  backend.tests.test_phase1_consumers_v10 \
  backend.tests.test_lineup \
  backend.tests.test_breakout_rule \
  backend.tests.test_returns \
  backend.tests.test_team_fit \
  backend.tests.test_deploy_migrations \
  backend.tests.test_open_matchday_window \
  backend.tests.test_models \
  backend.tests.test_profiles
```
- **Observed**: `Ran 134 tests in 86.549s — OK` (**134/134 PASS**, 0 failures, 0 errors).

### 3. Read API Node PG18 Suite
```bash
cd /Users/lemonnierhugo/.gemini/antigravity/scratch/worktrees/vega-phase1-consumers/backend/api
set -a && source /tmp/vega_test_env.sh && set +a
node --test --test-concurrency=1 \
  test/phase1-consumers.test.mjs \
  test/lineup.test.mjs \
  test/player-form.test.mjs \
  test/player-replacements.test.mjs \
  test/player-team-fit.test.mjs \
  test/rankings.test.mjs \
  test/players.test.mjs \
  test/data-versions.test.mjs \
  test/wave2-api-batching.test.mjs
```
- **Observed**: **95/95 PASS**, 0 failures (`duration_ms 26384`).

## Summary of Verified Fixes
- `lineup.py` (`lineup-v2`) & `lineup.mjs` & `/api/forecasts/swap`: EWMA `usual` with current pre-match player rates (zero drift on unchanged XIs), measured GK inclusion (`GK_WEIGHT = 0.5`), exact `N-1` league opponent average in `points_against_league` / `replace` (eliminating Jensen's inequality).
- `breakout.py` (`breakout-v3`): Score Vega v10 `agg.player_level.own` primary per role+universe with clean fallback, unified `coalesce(core.players.birth_date, core.provider_players.birth_date)` (Transfermarkt/Opta, excluding quarantined links), men/women `universe` separation, conjugate posterior `exceedance_prob`.
- `returns.py` (`returns-v3`) & `player-form.mjs`: Transfermarkt `core.player_injuries`/`player_suspensions` strictly as-of anchoring, club-match indexing counting DNP 0-min between appearances, GK vs outfield split curves; linear `z_delta` ordering in `/api/player-form`, single-club non-national window, `injury_return` flag.
- `team_fit.py` (`team-fit-v2`) & `profiles.mjs` (`compatibility()`): H/F universe split, separate minute denominators for `distance`/`running`/`sprints` (no silent `0.0` imputation), FIFA `bool_or` card deduplication on event-covered matches; missing-axis-neutral `notBelow` deficit penalty (eliminating +2..+5 Premier League inflation) and `score >= 0` clamp.
- `/api/teams/{id}/substitutions` (Decision #4): `period IS DISTINCT FROM 'penalties'` in `api.team_change_matches` (migration `206`), strictly descriptive `framing: "descriptive_non_causal"`.
- `rankings.mjs`: fixed Elo anchor `FIXED_ELO_ANCHOR = 1500` in `outOf100()`, exact Shin devigging + inverse-margin weighting in `matchOdds()`, venue-adjusted difficulty (`±65` Elo) in `comingMatches()`, competition tie-ranking (`1, 1, 3`) in `matchGrades()`.

## CI Follow-up Verification (2026-12-05)
- Fixed IEEE-754 non-finite (`NaN`/`Infinity`) comparison in `rankings.mjs` `matchGrades()` competition tie-ranking.
- Fixed same-day club doubleheader slot consumption in `returns.py` `_club_match_minutes()` using per-date `deque` (prevents double-counting minutes when a club plays two matches on the same date).
- Aligned `backend/api/test/public-cold-reads.test.mjs` (`framing: "descriptive_non_causal"`) and `backend/tests/test_audit_models.py` (`returns-v3` club-match-indexed zero-minute DNP contract).
- Re-verified locally against PG18:
  - Node Read API (`match-grade-precision`, `public-cold-reads`, `phase1-consumers`): **45/45 PASS**.
  - Python (`test_audit_models`, `test_models`, `test_phase1_consumers_v10`): **100/100 PASS**.
