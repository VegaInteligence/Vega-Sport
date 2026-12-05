# Failure Modes — GH #125 / VI-66 (Score Vega v10, Season Trophy / Award v2 & Walk-Forward Evaluation Harnesses)

> Documented **before** implementation per repository TDD policy (`AGENTS.md`).
> Incorporates the validated audit decisions (2026-12-05) and adversarial mathematical review with Astra 6.2 max & Fable 5.2 max.

---

## Part 1 — Score Vega v10 (`backend/vega/level.py`, `LEVEL_VERSION = "score-vega-v10"`)

### V10-1 — Finishing block contradiction (`-big_chances_missed`) and execution/generation conflation
- **Failure mode**: v9.1 reused `power.OUTFIELD_BLOCKS["finishing"]` containing both `+npxg` and `-big_chances_missed` (`r ≈ +0.65`), penalizing high-volume strikers (Haaland/Kane), and shrank all finishing stats with a single block-level `λ`, either erasing chance-generation signal or overfitting shot-conversion noise.
- **Expected outcome**:
  - `level.py` uses `V10_OUTFIELD_BLOCKS` for v10 reading: `-big_chances_missed` is completely removed from `finishing`.
  - `finishing` explicitly separates **chance generation** (`npxg`, weight `0.70`, low shrinkage horizon; `shots_on_target`, weight `0.10`) from **finishing execution** (`np_goals - npxg`, weight `0.20`, shrunk against shot-volume variance `sum_npxg + alpha_exec` rather than minutes alone).
  - Effective weights are explicit and documented; adding a missed big chance never lowers a striker's finishing block.

### V10-2 — Per-component conjugate shrinkage & Jensen bias correction across all 5 blocks
- **Failure mode**: In v9.1, only `defence` had competition-season effects and context regression; the other 4 blocks were raw uncontextualized sums with no outlier guard, letting a single sparse Opta component explode to `+4.53 σ` (Kanga). Naive `log((X + α) / (H + α))` also introduces negative Jensen bias `≈ -Var(X) / (2 (H + α)^2)` on low-minute players, and position-wide conditional averages leak context bias.
- **Expected outcome**:
  - Context expectations `x_hat` are fitted for **all 5 blocks** strictly on **pre-match** context `(match_elo_gap, team_dominance, league_elo_z)` plus shrunk competition-season random effect `(X_cs + 50) / (H_cs + 50)` — never realized possession.
  - Per-component sufficient statistics are persisted in additive `agg.player_level_cells.components jsonb` and pooled across 2 seasons (`now + 0.5 * before`, variance pooled as `1.0 + 0.25`).
  - Volume components apply Gamma-Poisson shrinkage `log((X + α_c) / (H + α_c)) + H_var / (2 (H + α_c)^2)` with minutes-equivalent `α_c = λ_c · r_ref / 90` (exposure-dependent Bayes shrinkage; never constant in `H`).
  - Conditional rate components apply context-centered Beta-Binomial shrinkage `(M - H_m) / (T + α_c)` where `H_m = Σ a_m t_m p_hat_m`; when `T == 0`, the component is marked unmeasured (never zero-imputed).
  - All block talents are bounded (`DEFENCE_BOUND = 2.0`, `BLOCK_BOUND = 3.5`).

### V10-3 — 2-Index Club Context (`league_elo` vs `dominance`) and Revealed-Preference Start-Share Prior
- **Failure mode**: v9.1 combined `league_elo` and `club_elo - league_elo` into one scalar `PSI = 10.0` across all 9 positions, double-rewarding dominant clubs in weak leagues (Red Star / Celtic) while undervaluing off-ball positions (CB/DM/GK). Furthermore, `start_shares` took `max()` across clubs without league context, letting a 100% starter at Viking FK outscore a 65% starter at Real Madrid.
- **Expected outcome**:
  - `club_level` is decomposed into `league_level = (league_elo - R_REF) / 400` and `dominance = (own_elo - league_elo) / 400` (using fixed `R_REF = 1500.0`).
  - Position-specific `PSI_BY_POSITION` (`CB`, `DM`, `GK` > `CM`, `FB` > `CF`, `WG`, `AM`, `WM`) applies to `league_level + DOM_CLUB_WEIGHT * dominance` (`DOM_CLUB_WEIGHT = 0.35`), preventing weak-league domestic dominance from earning full elite-league Elo credit.
  - `start_shares` uses **minutes-weighted** club share (not `max()`) transformed via `Φ⁻¹(clip(share, 0.05, 0.95))`. Positive start-share bonuses (`Φ⁻¹ > 0`) are gated by league quality `g(league_level) = clamp((league_level + 0.75) / 1.5, 0, 1)`, while negative penalties (`Φ⁻¹ < 0`) apply at full weight `1.0`. At equal measured play, a 65% starter at Real Madrid strictly beats a 100% starter at Viking FK, and a Viking FK benchwarmer strictly sits below a Viking FK starter.

### V10-4 — Fixed Inter-Season `/100` Reference Anchor
- **Failure mode**: v9.1 centered `/100` on each season's moving reference median, causing career trajectories to shift whenever weaker PannaData leagues enter the pool.
- **Expected outcome**:
  - `score = 100 / (1 + 10 ** (-(level - SCORE_ANCHOR) / SCALE))` with fixed `SCORE_ANCHOR = 0.0` anchored to `R_REF = 1500.0`. Adding 20 weaker leagues to the season does not change an existing player's `/100` score.

---

## Part 2 — Season Trophy / Award v2 (`backend/vega/award.py`, `AWARD_VERSION = "vega-award-v2"`)

### AW2-1 — Retrospective Cumulative VOR without Predictive Shrinkage & Centered Stakes
- **Failure mode**: v1.1 applied predictive shrinkage (`λ_finishing = 3440`, `KEEPER_LAMBDA = 13291`) to a single retrospective season, erasing ~55% of Kane's finishing and ~79% of a goalkeeper's goals prevented; it also multiplied uncentered attacking block values by `w_m`, creating a `(w_m - 1) μ_r` bias on finals, and carried `start_share` / predictive prior artifacts.
- **Expected outcome**:
  - Individual criterion is cumulative **Value Over Replacement (VOR)** computed strictly over **measured** matches of the award year (no previous season, no predictive shrinkage, no zero-filling unobserved matches with free replacement credit):
    $$I_p = \sum_{m \text{ measured}} w_m \left[ V_{pm} - \frac{M_{pm}}{90} r_{\text{rep}} \right]$$
  - $V_{pm}$ is the realized common-scale match value in Elo-points (combining realized context-adjusted match residual + match environment Elo $\psi_{\text{pos}} (\text{env\_elo}_m - R_{\text{ref}}) / 400$, and full realized `GOAL * goals_prevented` for goalkeepers on matches with non-null `goals_prevented`).
  - $r_{\text{rep}} = -12.0$ Elo/90 is a fixed global replacement level: playing more minutes above global replacement increases $I_p$ (solving 900' cameos naturally without predictive shrinkage), playing below global replacement decreases $I_p$, and a Premier League / UCL star at 2,800' strictly outscores an equal-residual Serbian league star at 3,600'.
  - $w_m$ multiplies the entire centered difference, guaranteeing zero uncentered `(w_m - 1) μ_r` drift.

### AW2-2 — Bounded `[0, 1]` Concave Collective Criterion & Verified Participation
- **Failure mode**: v1.1 z-scored zero-inflated honours (`z_C = 6.75`, letting Cubarsí #243 jump to #10 overall) and awarded a blind `50%` national-team participation proxy without verified minutes (`NATIONAL_PROXY_SHARE = 0.5`).
- **Expected outcome**:
  - Raw honour points $H_p = \sum_k h_k q_{pk}$ are mapped through a concave bounded saturation curve:
    $$C_p^* = 1 - \exp\!\left(-\frac{H_p}{c}\right) \in [0, 1), \quad c = 0.85$$
  - `NATIONAL_PROXY_SHARE = 0.0`: national tournaments without verified player appearance minutes yield `0.0` (never an unverified 50% gift).
  - All three criteria sit on explicit `[0, 1]` budgets (`60% / 30% / 10%`):
    - $I_p^* = 1 / (1 + \exp(-(z_I - 1.5) / 1.8)) \in (0, 1)$ (wide tail-calibrated logistic preserving strong separation between `+2`, `+3`, and `+5 SD` candidates so trophies cannot trivially erase an all-time individual season),
    - $C_p^* = 1 - \exp(-H_p / 0.85) \in [0, 1)$,
    - $F_p^* \in (0, 1)$: `0.5` (strictly neutral, `fair_play_covered = False`) when `fair_play_minutes == 0`, else `1 / (1 + exp(-z_F / 1.8))` with `z_F` capped at `±4.0` (`fair_play_covered = True`), distinguishing missing card coverage from a verified clean `0`-card season.
    - Combined $B_p = 0.60 I_p^* + 0.30 C_p^* + 0.10 F_p^* \in [0, 1]$, `score = 100 * B_p`.

### AW2-3 — Canonical Provider-Agnostic Prestige, Auto-Weighted Domestic Cups & Event Shoot-Outs (Issue #125 #2, #3, #4)
- **Failure mode**: `_prestige()` ignored Opta competitions (`UEFA_Euros`, `Copa_America`, `AFCON`, `Club_World_Cup`, `UEFA_Nations_League`, `CONMEBOL_Libertadores`, etc.); `read_inputs()` classified Opta domestic cups with `league_level` into `LEAGUE` before checking `kind == 'cup'`; `NATIONAL_CUP_COUNTRIES` blocked all domestic cups unless a hardcoded 5-country set was present; shoot-outs skipped `core.match_events` / `core.shots` penalty periods before falling back to hardcoded lists.
- **Expected outcome**:
  - `core.competition_prestige` table (migration `205_score_v10_and_award_v2.sql`) stores canonical provider-agnostic prestige, and `_prestige()` resolves `db_prestige` → PitchAPI/Opta canonical maps → `cup_key`.
  - In `read_inputs()`, `prestige > 1.0` → `INTERNATIONAL`, then **`kind == 'cup'` or `_cup_country(cup_key)` → `NATIONAL_CUP`** (checked BEFORE `league_level is not None`!), and domestic cups are auto-weighted by `league_factor(club_league_elo, strongest)` with no 5-country hardcode gate.
  - `with_shootouts()` checks: (1) `home_penalty_score / away_penalty_score` on the match row, (2) `period = 'penalties'` goal counts from `core.shots` / `core.match_events`, (3) `lent_shootouts` from another source copy, (4) residual `REVIEWED_SHOOTOUTS`.

---

## Part 3 — Walk-Forward Evaluation Harnesses (`backend/tools/`)

### EV-1 — `backend/tools/evaluate_level.py` (New)
- **Expected outcome**: Deterministic CLI with `synthetic` + `from-db` + `report` modes evaluating Score Vega v9.1 vs v10 on transfer panels & out-of-sample seasons:
  - Addition diagnostic (`mean XI own ~ c`),
  - 2-index transfer split (`Δleague` vs `Δ(club - league)`),
  - Out-of-sample next-season / incoming-transfer correlation & RMSE,
  - Scale-interaction challenger `b(league)` comparison,
  - Canonical sorted JSON output with verified SHA-256 digest.

### EV-2 — Shin Devigging in `backend/tools/evaluate_forecast.py`
- **Failure mode**: `add_odds()` used naive proportional devigging (`(1/o) / sum(1/o)`), which suffers from favourite-longshot bias.
- **Expected outcome**: Export `shin_devig(prices)` solving the exact Shin insider-trading equation `Σ p_i(z) = 1` via bisection (`z ∈ [0, 1)`), plus inverse-margin weighting across multi-bookmaker quotes (`weighted_market_probs`), default in `add_odds()` with `--devig shin|proportional`. On asymmetric odds (e.g. `1.20 / 6.50 / 15.0`), Shin shifts probability mass toward the heavy favourite relative to proportional devigging and sums to `1.0` within `1e-9`.

### EV-3 — Real DB Snapshot Mode in `backend/tools/evaluate_xg.py`
- **Failure mode**: `evaluate_xg.py` only supported synthetic inputs and lacked `(0, 0)` coordinate and penalty-shoot-out filtering for DB reads.
- **Expected outcome**: Add `--from-db` command reading `core.shots` via `VEGA_EVALUATE_DSN`, strictly excluding `(x = 0 AND y = 0)` and `period = 'penalties'`, computing `snapshot_sha256`, and reporting provider-stratified (`pitchapi` vs `opta`) evaluation metrics.
