# Failure Modes & Acceptance Invariants — Lot 5 (Quantitative Upgrades v12 & Complete Live Wiring)

1. **L5-1 — Possession-Adjusted Defence (PAdj)**:
   - *Failure mode*: Raw defensive counts (`tackles`, `interceptions`, `clearances`) penalize `CB`/`DM` playing in dominant 68% possession teams versus 40% possession teams.
   - *Expected invariant*: `unified_engine.possession_adjusted_defence(count, team_possession)` returns exact `count` at `team_possession == 0.50` or `None`, scales strictly up for `team_possession > 0.50` and strictly down for `team_possession < 0.50`, and clamps extreme possession smoothly inside `[0.25, 0.78]`.

2. **L5-2 — Inter-Block Covariance Normalization ($\sqrt{w^\top \Sigma_r w}$)**:
   - *Failure mode*: Linearly summing correlated blocks (`Ledger` + `Progression` with $\rho \approx 0.55$) inflates variance for hybrid roles (`AM`/`W`/`FB`) relative to orthogonal roles (`CB`).
   - *Expected invariant*: `unified_engine.covariance_normalized_blend(block_z, weights, cov_matrix)` divides by $\sqrt{w^\top \Sigma w}$, producing unit empirical standard deviation ($\mathrm{SD} = 1.0$) on multivariate normal draws for arbitrary PSD $\Sigma$, and falls back safely to $\sqrt{\sum w_b^2}$ when `cov_matrix` is `None` or non-PSD.

3. **L5-3 — Empirical Bayes GK Prior $v_0$ Estimator**:
   - *Failure mode*: A manually guessed $v_0 = 55$ can over- or under-shrink keepers relative to true between-keeper variance $\tau_{\mathrm{GK}}^2$.
   - *Expected invariant*: `unified_engine.estimate_gk_eb_v0(gk_observations)` estimates $\hat\tau_{\mathrm{GK}}^2$ via variance-weighted method of moments (DerSimonian–Laird), recovers the true $v_0 = 1 / \tau_{\mathrm{GK}}^2$ within tight tolerance on synthetic ground-truth panels, and clamps cleanly into `[20.0, 120.0]`.

4. **L5-4 — Transfer Fixed-Effects Identification of $(\Psi, \tau)$**:
   - *Failure mode*: Estimating club-prior $\Psi$ or league translation from cross-sectional correlations confounds player skill with team quality.
   - *Expected invariant*: `unified_engine.estimate_transfer_psi_tau(movers)` uses within-player differences $(\Delta y, \Delta L, \Delta \mathrm{dom})$ across transfers to recover true league-difficulty and team-context slopes without selection bias.

5. **L5-5 — Elo v2 Ternary Davidson Model, True RPS, and Glicko-2 Uncertainty**:
   - *Failure mode*: Binary fractional Elo `{0, 0.5, 1}` omits explicit draw probability (`~26%` in football) and fixed $K$ ignores team uncertainty on newly promoted clubs or infrequent nations.
   - *Expected invariant*: `elo_v2.davidson_outcome_probs()` sums to exact `1.0`, maximizes draw probability at $\Delta\mathrm{Elo} = 0$, and matches exact ternary RPS via `elo_v2.evaluate_elo_predictions_ternary()`; `elo_v2.elo_glicko_update()` moves high-RD clubs strictly more than low-RD clubs while shrinking RD monotonically on observations and keeping RD bounded.

6. **L5-6 — Pre-Season Probabilistic Title Difficulty $p_{\mathrm{champ}}(i)$**:
   - *Failure mode*: Top-3 rivals (`facteur_rivaux`) has a discrete cutoff at rank #4 and can dilute 2-horse races.
   - *Expected invariant*: `award.preseason_title_probabilities(opening_elos)` sums to `1.0` across clubs in the league, gives a dominant favorite strictly higher $p_{\mathrm{champ}}$ than outsiders, and `award.probabilistic_title_factor()` yields strictly higher title value for an outsider dethroning a monopoly than for the dominant favorite while never exceeding Premier League (`1.0`).

7. **L5-7 — Complete Live Wiring of Remaining v11/v3 Paper Paths**:
   - *`award.individual(..., mode="stationary_v3")`* wires `stationary_individual_index()` ($J_p$): neutral performance (`V_pr = 0`) produces exact `0.0` regardless of minutes played, and `award.asymmetric_fair_play_score()` bounds clean-record upside in `[0.50, 0.58]` while keeping full red-card penalties.
   - *`level.py`* wires full 4-block GK (`60%` Fisher ledger + `20%` distribution + `10%` aerial + `10%` depth, neutral `0.0` imputation without re-scaling) inside `_value()`, plus continuous 24-month rolling aggregation `level.mix_continuous_matches()` (`time_weight`, exact $\phi(z)$ per-group asymmetric $\tau_g$, national-cup guard) directly callable by `level.levels(..., continuous_matches=...)`.
   - *`rounds.py`* wires `season_race_v11()` live into `season_race_enriched(..., edition_meta=...)` / `_race_after_enriched()` when edition metadata (`planned_matches`, `closed_ko_rounds`) is provided, preserving exact `grade == score` scale parity and backward compatibility.
