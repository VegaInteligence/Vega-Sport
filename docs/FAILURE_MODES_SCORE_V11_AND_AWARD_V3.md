# Failure Modes & Expected Outcomes — Score Vega v11 & Award v3 (Delta on `v10.1` / `v2.1`)

Written **before** tests and implementation per `AGENTS.md` strict TDD rules.
Builds cleanly on top of PR #434 (`1e13f773ad`, `score-vega-v10.1` / `vega-award-v2.1`), preserving all of its gains (Opta defender repair, domestic-league xGOT bias centering, shot-exposure shrinkage, per-universe `keeper_scale` spread matching, uniform `PSI = 10.0`, minute-weighted position-centered `start_share_prior`, 2-feature non-defence `prematch_ctx`, per-universe exact-role centering, deterministic row sorting, 9-decimal JSONB rounding, and Award v2.1 `K_gk` / shot-volume dampening / `REPLACEMENT_RATE = -6.0`).

---

## Observed Residual Production Failures Under Live `v10.1` / `Award v2.1` (2026-12-06 13:11 UTC)

Audited directly against live `/api/rankings/award?season=2026/2027` and `/api/rankings/level?season=2026/2027`:

1. **Live Ballon d'Or (`vega-award-v2.1`) places 6 lower-tier league players in the World Top 10**:
   - `#3 M. Sylla` (Union Saint-Gilloise, Belgium, `ind = 575.7`, `lvl_rank = #63`)
   - `#5 B. van Rooij` (FC Twente, Netherlands, `ind = 523.5`, `lvl_rank = #89`)
   - `#6 Ammar Ramadan` (DAC 1904 Dunajská Streda, Slovakia, `ind = 503.8`, `lvl_rank = #268`)
   - `#7 Joel Pereira` (KKS Lech Poznań, Poland, `ind = 441.2`, `lvl_rank = #106`)
   - `#9 Alemão` (LASK Linz, Austria, `ind = 482.1`, `lvl_rank = #603`)
   - `#10 Akram Afif` (Al Sadd SC, Qatar, `ind = 473.4`, `lvl_rank = #184`)
   - Root causes:
     - `level.read()` passes raw `comp_elo` as `env_elo` in `award_matches` (dropping Barcelona/Real Madrid/Bayern/Arsenal/PSG's `+250..+310` Elo club dominance!).
     - `award.match_vor_value()` has **zero league translation factor** on positive `block_elo` / GK VOR, so farming Slovakia/Qatar/Poland/Austria earns 100% of Top-5 Elo per match.
     - Single-match unshrunk `x / sd` in `award.individual()` has no high-tail outlier guardrail, letting defensive blowout games in weak leagues push CB/FB players into the Ballon d'Or Top 9.
2. **Flat `DOM_CLUB_WEIGHT = 0.85` everywhere (`level.py`)**:
   - Rewards domestic dominance equally in Serbia (`1200` Elo), Qatar (`1320` Elo), and Slovakia (`1380` Elo) as in Premier League/LaLiga/Bundesliga, inflating weak-league giants (`Red Star`, `Al Sadd`).
3. **Zero league translation on positive `blocks` (`level.py`)**:
   - Outperforming league average by `+2 SD` in Qatar, Slovakia, Ligue 2, or Serie B earns the exact same Elo as `+2 SD` in Premier League or LaLiga (`Akram Afif` `own = 9.0`, `Ammar Ramadan` `own = 8.9`, above Harry Kane `own = 7.8` and Kylian Mbappé `own = 8.5` in live `v10.1`!).
4. **Residual Empirical Bayes SD compression & inconsistent `finishing_execution` shrinkage (`level.py`)**:
   - `_component_scales()` computes raw `sqrt(var)` on already-shrunk conjugate scores without dividing by `mean(k_c)`, compressing SD by `~sqrt(mean_k)`.
   - `_conjugate_component_raw()` passes hardcoded `prior_m = 3500` for `finishing_execution` instead of its exact `npxg / (npxg + 12.0)` shrinkage factor `k_c`, and `_conjugate_block_obs()` lacks a per-component z-guardrail (`±4.0`) while `BLOCK_BOUND` remains `3.5`.
5. **Single-stat goalkeeper model (`level.py`)**:
   - `Bart Verbruggen` (Brighton) remains `#6` in the world ahead of Kane (`#7`), Mbappé (`#10`), Pedri (`#11`), Rice (`#12`), and Vitinha (`#15`) because `v10.1` evaluates goalkeepers exclusively on `goals_prevented`, ignoring distribution (`accurate_passes`, `long_balls_accurate`), aerial control (`high_claims`, `punches`), and sweeping (`sweeper_actions`).

---

## Delta Contracts (`V11-1` .. `V11-4`, `AW3-1`)

| ID | Brick | Edge Cases | Expected Outcome |
| --- | --- | --- | --- |
| **V11-1** | League-quality-gated `dom_club_weight(league_c)` on top of uniform `PSI = 10.0` | Weak-league giant (`Red Star`: league `1200`, club `1650`; `Al Sadd`: league `1320`, club `1620`) vs mid-table PL (`league 1750, club 1650`); Top-5 elite clubs (`Real Madrid`, `Barcelona`, `Bayern`, `PSG`, `Arsenal`) vs Bournemouth/Leeds; negative `dom_c < 0`; continuity at `dom_c = 0` | `dom_club_weight(league_c)` interpolates linearly from `DOM_WEIGHT_MIN = 0.25` (Elo `<= 1400`) to `DOM_WEIGHT_MAX = 0.85` (Elo `>= 1700`), with negative `dom_c < 0` always weighted at `0.85`. Preserves uniform `PSI = 10.0` and all Top-5 `RC-3` values identically while pushing weak-league giants cleanly down. |
| **V11-2** | Asymmetric `league_translation(league_c)` on positive `blocks` | Identical `+15` raw blocks in PL (`1824`), LaLiga (`1705`), Serie B (`1531`), Slovakia (`1380`), Weak (`1300`); identical `-10` raw blocks across leagues; unmeasured GK (`blocks = 0.0`) | `league_translation(league_c)` ∈ `[0.55, 1.00]` (`Elo 1300 → 1740`) scales `blocks > 0` only; `blocks <= 0` stays at `1.0`. Positive blocks strictly order `PL > LaLiga > Serie B > Slovakia > Weak`; negative blocks are never forgiven; `own = blocks + starts` and `level = own + club` stay exact. |
| **V11-3** | Empirical Bayes de-attenuated `_component_scales` + exact `k_c` + `BLOCK_BOUND = 3.0` | Zero-SD exact role (PR #434 edge case); `finishing_execution` shrinkage factor `npxg / (npxg + 12)`; multi-position `CM + DM` player at `+1.5 SD` in both roles; adding 70% low-minute subs (`180 min`) | `_conjugate_component_raw()` returns exact `(raw, k_c)`; `_component_scales()` computes de-attenuated `tau = sqrt(var / max(mean_k, 0.05))` while preserving PR #434's zero-SD fallback and per-universe exact-role structure; `_conjugate_block_obs()` clips component `z_c` at `±4.0` and uses exact `w_r = mean(k_c)`; `BLOCK_BOUND = 3.0`. |
| **V11-4** | Multi-dimensional goalkeeper model (`60%` xGOT-bias-centered shot-stopping + `20%` distribution + `10%` aerial + `10%` depth) | Matches with secondary GK stats (`accurate_passes`, `long_balls_accurate`, `high_claims`, `punches`, `sweeper_actions`) vs legacy/unit-test matches with only `keeper_exposure` (`RC-2a` preservation); unmeasured GK (`measured = False` → `blocks = 0.0`); 1D hot shot-stopper (`Verbruggen`) vs complete elite GK (`Arsenal GK`) | `level.read()` accumulates GK secondary components alongside PR #434's `keeper_exposure`; `_value()` keeps exact `shot_value` when no secondary stats exist (100% preserving `RC-2a` / `test_review_edge_cases` #3) and combines `0.60 * shot_value + E * (0.20 * z_dist + 0.10 * z_aer + 0.10 * z_dep)` when present, followed by PR #434's per-universe `keeper_scale` spread matching and `tau(league_c)`. |
| **AW3-1** | Award v3 (`vega-award-v3`) league-translated VOR + league-gated club `env_elo` + per-match outlier guards | Live 2026/2027 Ballon d'Or pathology (`Yamal`, `Mbappé`, `Kane`, `Raphinha`, `Rice` vs `Ammar Ramadan` Slovakia, `Akram Afif` Qatar, `Alemão` Austria, `Joel Pereira` Poland, `M. Sylla` Belgium, `B. van Rooij` Netherlands); single-match GK Opta glitch (`+6.0 GP`); single-match outfield defence outlier (`+15 SD`); `RC-2b` dampening & men-only `k_gk` preservation | `level.read()` sets club `env_elo = R_REF + 400 * (lg_c + w_dom * dom_c)` and passes `league_c` on `award_matches`; `award.match_vor_value()` applies `league_translation(league_c)` to positive individual match value, caps single-match `goals_prevented` at `±3.0` per 90; `award.individual()` guards single-match `x / sd` at `±10.0` (`±8.0` defence). Top-5 elite stars cleanly occupy the Ballon d'Or Top 10 ahead of Slovakia/Qatar/Poland/Austria leaders. |
