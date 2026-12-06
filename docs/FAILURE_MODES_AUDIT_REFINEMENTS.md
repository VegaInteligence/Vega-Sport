# Failure Modes — Audit Secondary Refinements (#429 / VI-221)

Every failure mode is covered by an automated test written **before** implementation.

## §4.3 Match Grades & Arrival Grades (`backend/tests/test_audit_secondary_refinements.py`)

- **REF-1 — Goalkeeper 0-shot-faced clean sheet inflates distribution weight 2.5× (`power.py`):**
  - *Failure mode:* When a goalkeeper faces 0 shots on target (`saves == 0`, `goals_conceded == 0`, `goals_prevented is None`), `match_contribution()` drops `shot_stopping` (weight `0.60`) and renormalizes the remaining `0.40` blocks up to `1.0`, grading a quiet clean sheet purely on passing/sweeping.
  - *Expected outcome:* When `role == "goalkeeper"` and `"shot_stopping"` is absent, if `r.get("saves") == 0 and r.get("goals_conceded") == 0` (or `r.get("shots_on_target_faced") == 0`), `match_contribution()` keeps `shot_stopping = 0.0` (neutral) so `distribution`/`aerial`/`depth` retain their true 40 % total share. When `saves`/`goals_conceded` are `None` (unmeasured data), existing renormalization is preserved.

- **REF-2 — Zero discipline / major-error penalty in match grades (`power.py`):**
  - *Failure mode:* Straight red cards, second yellows, own goals, and penalties conceded incur zero penalty in `match_contribution()`.
  - *Expected outcome:* `PLAYER_MATCHES` selects `own_goals`, `penalties_conceded`, `goals_conceded`, `red_card`, and `second_yellow`. `match_contribution()` deducts calibrated penalties (`-0.75` straight red, `-0.55` second yellow, `-0.60 * own_goals`, `-0.45 * penalties_conceded`), with zero effect when absent or `0`.

- **REF-3 — Correlation-aware $w^\top \Sigma w$ variance normalization (`power.py`):**
  - *Failure mode:* Renormalizing a partial subset of blocks $M$ by $1 / \sum_{b \in M} w_b$ ignores cross-block correlation $\Sigma_r$ and inflates variance on incomplete Opta rows.
  - *Expected outcome:* `block_covariances(rows, refs)` computes the empirical block covariance matrix $\Sigma_r$ per role over full matches (`>= 60` min), and `match_contribution(r, refs, *, block_cov=None)` scales partial-block weighted scores by $\sqrt{\frac{w^\top \Sigma_r w}{w_M^\top \Sigma_{r,MM} w_M}}$ when `block_cov` is provided and positive-definite, falling back to $1 / \sum_{b \in M} w_b$ otherwise.

- **REF-4 — Four drifts in `arrival_grades.py` vs `power.py`:**
  - *Failure mode:* (a) `LAST_ELO` lacks `match_id DESC` tie-breaker; (b) `_elo()` returns `None` for debut clubs without Elo history instead of seeding from their league's `agg.league_levels` (`1500.0` fallback); (c) `DUE`, `_elo()`, and retention `DELETE` require `m.kickoff_at IS NOT NULL`, skipping Opta matches carrying only `m.match_date`; (d) `refresh()` does not remove stale `agg.player_match_grades` rows when a re-graded match drops a player.
  - *Expected outcome:* All four drifts aligned with `power.py` (`ORDER BY e.team_id, e.kickoff_at DESC, e.match_id DESC`, league-level seed + `1500.0` fallback, `coalesce(m.kickoff_at, m.match_date::timestamp AT TIME ZONE 'UTC')`, and stale grade row deletion + `player_grade_editions` refresh for dropped players).

## §4.12 Rounds & Team of the Round (`backend/tests/test_audit_secondary_refinements.py`)

- **REF-5 — `rounds.py` TOTW slot differentiation & double-gameweek single-match minutes gate:**
  - *Failure mode:* (a) `SLOT_ROLES["DM"]` allows `central_midfielder` and `SLOT_ROLES["WB"]` allows `winger` (allowing 4 wingers in 3-4-3 or 4-2-3-1 with 0 DMs); (b) in double-gameweek rounds, `publish()` sums two 30-min cameos to `60 min`, bypassing the `>= 60 min` threshold.
  - *Expected outcome:* `SLOT_ROLES["WB"] = ("full_back",)` and `SLOT_ROLES["DM"] = ("defensive_midfielder",)`; `team_of_round()` and `publish()` gate eligibility on `max_match_minutes >= minutes` (longest single match in the round, never sum of short cameos).

## §4.17 Home Stakes, Season Progress, Paired Finishing & Local Leagues (`backend/api/test/audit-secondary-refinements.test.mjs`)

- **REF-6 — `home.mjs` & migration `210`:**
  - *Failure mode:* (a) `api.home_importance_v2` only matches 4 PitchAPI keys in `core.home_stakes`, giving `1.0` to Euro, Copa América, AFCON/CAN, Libertadores, Opta Champions/Europa/Conference League, Club World Cup; (b) `table_totals` hardcodes `(count(*) - 1) * 2` even when the real schedule has 38 (Scotland) or 34 (MLS) matches; (c) `clinical`/`wasteful` drops players with any single match lacking xG instead of using paired `finishing_goals`/`finishing_xg`; (d) `localCompetitions()` ignores leagues with `kind IS NULL`.
  - *Expected outcome:* (a) Migration `210` expands `api.home_importance_v2` prestige lookup by competition name/cup_key/Opta key while keeping `171_home_importance_v2.sql` intact; (b) `table_totals` respects full non-double-round-robin schedules (`max(scheduled) > (count(*) - 1) * 2` or `max(scheduled) >= 24`); (c) `api.home_season_players` exposes `finishing_goals`, `finishing_xg`, `finishing_count`, and `home.mjs` uses them for `clinical`/`wasteful`; (d) `localCompetitions()` falls back to `kind == null && level != null` while strictly excluding cups.

## §4.18 Exact Pitch Thirds, Opta `core.match_actions` Porting & Docs (`backend/api/test/audit-secondary-refinements.test.mjs` + `backend/tests/test_audit_secondary_refinements.py`)

- **REF-7 — Exact `33.3/66.7` thirds & Opta `core.match_actions` fallback across `/style`, `/partners`, `/passing`, `/halves`:**
  - *Failure mode:* (a) `api.player_zones` splits 16 columns as `5/6/5` (middle third 20 % wider); (b) Opta-only players without PitchAPI heatmaps / pass networks / half stats get empty `/style` zones, `/partners`, `/passing`, and `/halves` even when `core.match_actions` holds full finished-match Opta events.
  - *Expected outcome:* Migration `210` updates `api.player_zones` to exact geometric thirds (`1/3` boundary splits on columns 5 and 10, summing to `actions`) + Opta `core.match_actions` fallback (`x < 100/3`, `100/3 <= x < 200/3`, `x >= 200/3`; `y < 100/3` right, `100/3 <= y < 200/3` centre, `y >= 200/3` left; excluding `type_code IN (17, 43)`); updates `THIRD_CELLS` / `THIRD_CELLS_SHARE` to `[1, 1, 1]`; adds Opta `core.match_actions` fallback for `api.player_pass_partners`, `api.team_pass_edges`, `api.player_pass_share`, and `api.player_half_coverage` (all strictly filtering `m.status = 'finished'`) and runs `SELECT ops.track_data_changes()`.

- **REF-8 — `docs/calculs/` narrative alignment:**
  - *Expected outcome:* `docs/calculs/02-metriques-attendues/04-note-du-match.md`, `docs/calculs/06-accueil-et-matchs/05-journees.md`, `docs/calculs/10-score-vega-v9/02-mise-en-service.md`, `04-ballon-d-or-trois-criteres.md`, and `docs/calculs/README.md` reflect all shipped formulas and cutover state.
