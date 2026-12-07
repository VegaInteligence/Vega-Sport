# Failure Modes & Mathematical Specification — Power Ranking Next (`power-ranking-v9`, `score-vega-v12`, `vega-award-v4`)

Date: 2026-12-07
Branch: `feat/power-ranking-v9-v12` (stacked cleanly on `feat/score-vega-v11` / PR #458)
Scope: `backend/vega/power.py`, `backend/vega/level.py`, `backend/vega/award.py` (zero destructive SQL migrations; preserves all existing table schemas and API view contracts).

---

## Live Production Diagnosis (2026-12-07, `dngp6kh9jx2bl.cloudfront.net`)

1. **Clubs (`power-ranking-v8`)**: Pure W/D/L Elo (`0 / 0.5 / 1`, fixed `K=20`, no goal margin, no xG blend, no inter-season mean regression) produced severe Premier League ecosystem drift: Premier League sits at `1825.9` (+121.9 Elo above LaLiga `1704.0`), placing **7 PL clubs in the Top 13 and 9 in the Top 20** (`#9 Bournemouth 1901.1`, `#12 Brighton 1874.0`, `#13 Brentford 1852.6`, `#20 Leeds United 1831.1`).
2. **League Strength (`/api/rankings/leagues`)**: Domestic knockout cups with misclassified or null `kind`/`country_code` (`#6 Taca da Liga`, `#7 Coppa Italia`) leaked into men's domestic league rankings ahead of Championship, Süper Lig, and Eredivisie.
3. **Players (`score-vega-v10.1` -> `v11`)**:
   - **Zero centre-backs in live Top 30**: event-count defensive stats (`tackles`, `clearances`, `interceptions`) reward busy defenders on weaker teams and undervalue elite positional defenders (Saliba, Van Dijk, Bastoni, Gabriel) whose teams dominate possession and suppress opponent xG.
   - **Availability / prior-season coasting**: players with low current-season minutes (e.g. `667 min` in December) carry full `PREVIOUS_WEIGHT = 0.5` from last season and can outrank durable `1,800 min` regulars with equal current performance.
   - **Match-quality blindness in Score Vega**: a match against a `2000`-Elo Champions League opponent carries the exact same component weight as a `5-0` blowout against a bottom-table opponent.
   - **Creation block double-counting**: `V10_OUTFIELD_BLOCKS["creation"]` weights `assists (0.20) + xa (0.35) + chances_created (0.25) + big_chances_created (0.20)`, counting a single assisted chance up to four times.
4. **Ballon d'Or (`vega-award-v2.2` -> `v3`)**:
   - **In-progress collective blindness**: during mid-season (`progress < 1.0`), league collective honours rely purely on raw current table rank × `progress` instead of the 10,000-replay Monte Carlo title/top-4 probabilities already stored in `agg.season_projection_places`. Early temporary leaders receive unwarranted credit while true favorites with tough opening schedules are undercredited.
   - **Symmetric Fair Play swing**: `sigmoid(z_f / 1.8)` maps clean 0-card players to `~0.64–0.70` vs `~0.36` for average carded players, creating a ~2.7–3.4 Ballon d'Or point bonus simply for taking few cards rather than acting as a disciplinary penalty + subtle tie-breaker.

---

## Failure Modes, Edge Cases & Expected Outcomes (Written BEFORE Implementation)

### A. Club Power Ranking v9 (`power-ranking-v9` in `backend/vega/power.py`)

#### `PR9-1`: Hybrid Result + Dampened Goal-Margin + xG Elo Update
- **Failure modes**:
  1. Pure W/D/L treats a dominant 4-0 win (`3.2` vs `0.2` xG) identically to a lucky 1-0 win (`0.3` vs `2.4` xG).
  2. Naive goal-margin multipliers let 2000-Elo giants farm inflated points in 6-0 cup routs against 1300-Elo opponents (autocorrelation bias).
  3. Blending xG asymmetrically or dividing by `h_xg + a_xg` breaks zero-sum conservation or produces `ZeroDivisionError` / `NaN` on `0.0 - 0.0` xG matches.
  4. Overwriting `agg.team_elo.result` with continuous hybrid performance breaks `agg.team_power` discrete `wins`/`draws`/`losses` and `result_sum == wins + 0.5 * draws`.
- **Specification**:
  - `club_xg_score(home_xg, away_xg) = 1 / (1 + exp(-CLUB_XG_SLOPE * (home_xg - away_xg)))` with `CLUB_XG_SLOPE = 0.85`. Strictly symmetric: `club_xg_score(a, h) == 1 - club_xg_score(h, a)`; handles `(0.0, 0.0) -> 0.5` cleanly.
  - `club_performance(hs, as_, h_xg=None, a_xg=None)`:
    - Discrete `result = 1.0 if hs > as_ else 0.0 if hs < as_ else 0.5`.
    - When both `h_xg` and `a_xg` are finite and `>= 0`: `perf_h = (1 - CLUB_XG_WEIGHT) * result + CLUB_XG_WEIGHT * club_xg_score(h_xg, a_xg)` (`CLUB_XG_WEIGHT = 0.35`).
    - When either xG is `None` or invalid: `perf_h = result`.
    - Guaranteed `perf_h + perf_a == 1.0`.
  - `club_margin_factor(margin, winner_elo_gap=0.0)`:
    - For `margin <= 1`: `1.0`.
    - For `margin >= 2`: `raw = min(CLUB_MARGIN_CAP, 1.0 + CLUB_MARGIN_LOG * log(margin))` (`CLUB_MARGIN_LOG = 0.36`, `CLUB_MARGIN_CAP = 1.75`).
    - Autocorrelation dampening when the winner was already heavily favored (`winner_elo_gap > 0`): `autocorr = 2.2 / (2.2 + 0.001 * winner_elo_gap)` applied to the excess `(raw - 1.0)`, keeping `G >= 1.0`.
    - Shared scalar `G` on both sides -> **strictly zero-sum** (`delta_h + delta_a == 0`).
  - `agg.team_elo.result` continues storing discrete `1.0 / 0.5 / 0.0`.
  - `elo_updates(..., hybrid=False)` preserves legacy v8 exact behavior for existing pure-Elo unit tests; `refresh_elo` and `league_model` run with `hybrid=True, xg=..., season_regression=SEASON_REGRESSION`.

#### `PR9-2`: Inter-Season Mean Regression & Anti-Inflation Control
- **Failure modes**:
  1. Multi-season Elo drift: clubs retain 100% of prior-season overperformance across summer transfer windows and squad turnover, causing mid-table clubs from high-seed leagues to camp in the global Top 15.
  2. Regressing toward global `1500` instead of the club's league anchor destroys cross-league hierarchy.
  3. Regressing mid-season (same `season_id`) or on a club's very first match corrupts within-season continuity and breaks single-season zero-sum conservation.
- **Specification**:
  - `SEASON_REGRESSION = 0.25`.
  - Triggered strictly when a club has played in an earlier `season_id` and enters a strictly greater `season_id` (`season > last_season[team]`).
  - `rating[team] = (1.0 - season_regression) * rating[team] + season_regression * anchor`, where `anchor = seeds.get(leagues.get(team), initial)`.
  - Single-season passes have zero regressions and preserve `mean(elo) == initial` identically.
  - Across seasons, a club finishing `+200` above its league anchor opens next season at `+150` above anchor (never permanently inflated).

#### `PR9-3`: Opponent-Adjusted Club Attack / Defence / Recent Form & 30-Day Trend
- **Failure modes**:
  1. Raw goals scored/conceded confuse strong clubs in weak leagues with elite teams facing tough opposition.
  2. Missing xG in lower divisions or cup matches must fall back cleanly to goals without dropping the club.
  3. `elo_delta_30d` must read Elo before the 30-day window (not total season change) and handle clubs with 0 matches in the last 30 days cleanly (`0.0`).
- **Specification**:
  - `club_attack_defence_form(matches, *, xg=None, elo_rows=None, window=10, form_matches=5, ridge=0.10, half_life_days=365.0)`:
    - Fits regularized time-decayed opponent-adjusted `attack` and `defence` (higher `defence` = fewer goals/xG conceded = stronger defence!) on blended `0.60 * xG + 0.40 * goals` (or `goals` when xG missing), centered at `0.0` with Elo-scaled equivalents (`attack_elo`, `defence_elo`).
    - Computes recent `window`-match `form_xg_diff`, last-`form_matches` `form_points` & `form_wdl` (`W`/`D`/`L`), and `elo_delta_30d` from `elo_rows`.
    - Strictly finite outputs, neutral `(0.0, 0.0)` for unmeasured teams.

#### `PR9-4`: Exclude Domestic & League Cups from League Strength Rankings
- **Failure modes**:
  1. PitchAPI/Opta domestic cups whose `core.competitions.kind` is `'league'` or `NULL` (e.g. `Taca da Liga`, `Coppa Italia`) or whose `country_code` is `NULL` enter `home_leagues()`, `league_seasons()`, and `agg.league_levels`, polluting `/api/rankings/leagues`.
  2. Legitimate leagues whose names contain substrings (e.g. `"Super League"`, `"Jupiler Pro League"`, `"Superliga"`) MUST NOT be falsely excluded.
- **Specification**:
  - `is_non_league_competition(kind, name=None, country_code=None)`:
    - `True` if `kind in ("cup", "international")` or `country_code` starts with `"INT"` or is in continental codes (`EUR`, `SAM`, `NAM`, `AFR`, `ASI`, `OCE`).
    - `True` if `name` matches explicit cup patterns (`cup`, `coupe`, `coppa`, `copa`, `taca`, `taça`, `pokal`, `beker`, `trophy`, `shield`, `supercup`, `supercopa`, `supercoppa`, `supertaca`, `supertaça`, `trophée`, `dfb`, `knvb`, `efl`, `carabao`, `libertadores`, `sudamericana`, `champions league`, `europa league`, `conference league`).
    - `False` for genuine domestic leagues (`Premier League`, `LaLiga`, `Serie A`, `Bundesliga`, `Ligue 1`, `Super League`, `Süper Lig`, `Liga Portugal`, `Eredivisie`, `Championship`, `Jupiler Pro League`).
  - Wired into `ELO_MATCHES`, `_is_non_league()`, `home_leagues()`, `league_seasons()`, and `refresh_elo()` so domestic cups never enter `agg.league_levels`.

---

### B. Player Power Ranking v12 (`score-vega-v12` in `backend/vega/level.py`)

#### `V12-1`: Regularized Team-xGDiff On-Off Impact (RAPM Proxy for Defenders & Controllers)
- **Failure modes**:
  1. Pure event-volume defence (`tackles`, `clearances`, `interceptions`) systematically penalizes elite positional centre-backs on dominant teams (0 CBs in live Top 30).
  2. Unregularized team goal/xG differential hands massive unearned credit to low-minute substitutes on super-teams or confuses team Elo expectation with actual defensive/control outperformance.
  3. Modifying `player_level` outside the 5 blocks would violate `value == sum(prices[b] * talents[b])` and `own == blocks + starts`.
- **Specification**:
  - For every club player-match where team xG (from `core.team_match_stats` passed via `team_xg={(match_id, team_id): xg}`) or match goals (`home_score`, `away_score` / `own_goals_for`, `opp_goals_for`) are known:
    - Expected team xG differential from pre-match Elo gap: `exp_xgd = TEAM_IMPACT_ELO_SLOPE * ((own_elo - opp_elo) / 400.0)` (`TEAM_IMPACT_ELO_SLOPE = 0.85`).
    - Match team impact per 90: `raw_imp = clamp((own_xg - opp_xg) - exp_xgd, -TEAM_IMPACT_MATCH_CAP, +TEAM_IMPACT_MATCH_CAP)` (`TEAM_IMPACT_MATCH_CAP = 3.0`), scaled by `minutes / 90.0`.
    - Stored inside `components[(player, position, team)]["team_xg_impact"] = [impact_sum, 0.0, minutes_eff, minutes]` (zero schema change — reuses `agg.player_level_cells.components` JSONB).
  - Conjugate shrinkage: `raw = impact_sum / (minutes + COMPONENT_PRIOR_MINUTES["team_xg_impact"])` with heavy Bayesian shrinkage `COMPONENT_PRIOR_MINUTES["team_xg_impact"] = 1800.0`, exact shrinkage factor `k_c = minutes / (minutes + 1800.0)`.
  - Positional weight inside the `defence` block (`TEAM_IMPACT_DEFENCE_WEIGHT`):
    - `centre_back`: `0.45`
    - `defensive_midfielder`: `0.30`
    - `full_back`: `0.30`
    - `central_midfielder`: `0.20`
    - Attacking positions (`centre_forward`, `winger`, `attacking_midfielder`, `wide_midfielder`): `0.00` (strikers do not earn free defence credit from team xG diff).
  - Event-based defence components carry the remaining `(1 - w_impact)` share of the `defence` block when `team_xg_impact` is measured, and 100% when absent.
  - Strictly preserves `talents[DEFENCE] in [-DEFENCE_BOUND, +DEFENCE_BOUND]`, `value == sum(prices[b] * talents[b])`, and `own == blocks + starts`.

#### `V12-2`: Match Quality Weighting & Current-Season Availability Confidence
- **Failure modes**:
  1. High-stakes UCL knockout matches against 2000-Elo teams weigh identically to 5-0 blowouts against weak opposition in `components`.
  2. Applying `stakes` to legacy `cells` would break `test_award.py:test_60a` (`reading["cells"]` must stay invariant to `stakes`).
  3. Low current-season availability (`667 min` due to injury) still receives full `PREVIOUS_WEIGHT = 0.5` from last season's 2,400+ minutes, allowing partially injured stars to outrank durable 1,800-minute peers.
- **Specification**:
  - `match_quality_weight(stakes=1.0, opponent_elo=None, goal_margin=None)`:
    - `w_stakes = 1.0 + 0.5 * max(0.0, float(stakes) - 1.0)` (league `1.00`, UCL group `1.075`, UCL final `1.16`).
    - `w_opp = clamp(1.0 + 0.10 * ((opponent_elo - 1650.0) / 400.0), 0.88, 1.15)` when `opponent_elo is not None`, else `1.0`.
    - `w_blowout = 0.85` when `goal_margin is not None and abs(goal_margin) >= 4`, else `1.0`.
    - Returns `clamp(w_stakes * w_opp * w_blowout, 0.75, 1.25)`.
  - Applied multiplicatively to BOTH numerator and denominator of `components` in `level.read()` (leaving `cells` untouched so `test_60a` stays invariant!).
  - **Current-season availability-gated prior carryover** (`availability_prev_weight(current_minutes, anchor=AVAILABILITY_FULL_MINUTES)` with `AVAILABILITY_FULL_MINUTES = 1200.0`):
    - `w_prev = PREVIOUS_WEIGHT * min(1.0, max(0.0, current_minutes) / anchor)` inside `_mixed_components()`.
    - A 1,800-min regular receives full `PREVIOUS_WEIGHT = 0.50` prior continuity; a 667-min injured player receives `0.50 * (667/1200) = 0.278`, shrinking significantly more toward 0 so the durable 1,800-min star ranks strictly ahead at equal per-90 rate.
    - In early-season cohorts (where the cohort's 90th-percentile current minutes is below `1200.0`), `anchor = max(450.0, min(AVAILABILITY_FULL_MINUTES, p90_minutes))` so August/September continuity stays smooth.

#### `V12-3`: Orthogonal Decorrelation of the `creation` Block
- **Failure modes**:
  1. `assists + xa + chances_created + big_chances_created` quadruple-counts a single assisted chance, over-rewarding noisy assist variance.
- **Specification**:
  - `V10_OUTFIELD_BLOCKS["creation"]` updated to mirror v10's orthogonal `finishing` block:
    - `("xa", "volume", 1, None, 0.45)`
    - `("big_chances_created", "volume", 1, None, 0.20)`
    - `("chances_created", "volume", 1, None, 0.20)`
    - `("assist_execution", "execution", 1, "xa", 0.15)` where `assist_execution = assists - xa`, shrunk with `EXECUTION_ALPHA_XA = 6.0`.
  - Exact execution shrinkage `k_c = xa_sum / (xa_sum + EXECUTION_ALPHA_XA)`.

---

### C. Ballon d'Or v4 (`vega-award-v4` in `backend/vega/award.py`)

#### `AW4-1`: In-Progress Collective Honours Driven by Monte Carlo Season Projections
- **Failure modes**:
  1. During in-progress seasons (`0 < progress < 1`), using `progress * LEAGUE_RANKS[current_rank]` gives temporary early-season overachievers full top-2 credit while under-crediting real title favorites in tight tables.
  2. When a league is finished (`progress >= 1.0`), projections must NEVER override the true final standings.
  3. When `agg.season_projection_places` is empty (historical seasons or tests without projections), `honour_value` must fall back identically to `LEAGUE_VALUE * factor * LEAGUE_RANKS[league_rank] * progress`.
- **Specification**:
  - `projected_league_rank_value(projected_places)`: `sum(prob * LEAGUE_RANKS.get(place, 0.0) for place, prob in projected_places.items() if prob > 0)`.
  - In `honour_value(LEAGUE, ..., projected_places=None)`:
    - If `progress is not None and 0.0 < progress < 1.0 and projected_places`:
      `rank_val = projected_league_rank_value(projected_places)`
      `maturity = sqrt(progress)` (monotonic `[0, 1]`: `0` at start, `0.632` at 40% played in December, `1.0` at season end)
      returns `LEAGUE_VALUE * factor * rank_val * maturity`.
    - Otherwise (finished season `progress >= 1.0`, `progress == 0.0`, or no projections):
      returns exact `LEAGUE_VALUE * factor * LEAGUE_RANKS.get(league_rank, 0.0) * (1.0 if progress is None else progress)`.
  - `award.read_inputs()` queries `agg.season_projection_places(competition_season_id, team_id, place, probability)` (`place <= 4`) for active leagues and attaches `projected_places` to in-progress league honours.

#### `AW4-2`: Asymmetric Bounded Fair Play Calibration
- **Failure modes**:
  1. Symmetric `sigmoid(z_f / 1.8)` grants clean 0-card players `F* ≈ 0.64–0.70` vs `0.36` for players with routine tactical yellows, letting low-duel/weak-league players leapfrog superior Ballon d'Or contenders on Fair Play alone.
  2. Flattening negative `z_f` completely would remove genuine disciplinary accountability for red cards and reckless seasons.
- **Specification**:
  - Keep owner's exact `60 / 30 / 10` weights (`WEIGHTS = {"individual": 0.6, "collective": 0.3, "fair_play": 0.1}`).
  - `fair_play_score(z_f, covered=True)`:
    - If `not covered`: strictly `0.50`.
    - If `z_f >= 0.0` (cleaner than position mean): compressed tie-breaker in `[0.50, 0.50 + FAIR_PLAY_POS_CAP]` (`FAIR_PLAY_POS_CAP = 0.08`, `FAIR_PLAY_POS_SCALE = 2.0`):
      `0.50 + FAIR_PLAY_POS_CAP * tanh(z_f / FAIR_PLAY_POS_SCALE)` -> max `+0.8` Ballon d'Or pts above neutral even at extreme `+4 SD`!
    - If `z_f < 0.0` (worse than position mean / red cards): disciplinary penalty down toward `0.50 - FAIR_PLAY_NEG_CAP` (`FAIR_PLAY_NEG_CAP = 0.35`, `FAIR_PLAY_NEG_SCALE = 2.2`):
      `0.50 + FAIR_PLAY_NEG_CAP * tanh(z_f / FAIR_PLAY_NEG_SCALE)` -> heavy red-card seasons (`z_f = -3.0`) drop to `F* ≈ 0.19` (`-3.1` Ballon d'Or pts).
  - Strictly continuous at `z_f = 0.0` (`0.50`), strictly monotonically increasing in `z_f`, strictly bounded in `(0.15, 0.58)`.
