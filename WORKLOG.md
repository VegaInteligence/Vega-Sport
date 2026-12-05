# WORKLOG — GH #418 / VI-218

- **Goal**: Prevent and surgically repair cross-provider exact same-day match duplicates (`PN-109`, 6 prod pairs in MLS / Liga MX / Liga Profesional) and same-provider mid-season team-key splits (`PN-110`, Serie B Italia `LR Vicenza` `813`/`t_3ve04n` vs `Vicenza` `13539`/`t_0oRsTk`, 27 overlapping fixtures), then deploy AWS + Vercel prod, run guarded `--dry-run` → apply Fargate repairs, and verify live production end-to-end.
- **Issue**: `GH #418` / `VI-218` (In Progress)
- **Key decisions**:
  - Completed dual adversarial code review (**Claude Fable 5.2 High** + **Codex Astra 6.2 High**) on Round-1 and resolved ALL 22 verified findings in Round-2:
    - Hoisted `_KEYED_MATCH_TABLES`, `_load_core_match_table_cols`, and `_find_fk_table_conflict` to module scope in `reconcile.py`.
    - Fixed `Store._has_identity_review` (initialized in `Store.__init__`, zero `_cache_get("meta", ...)`) and `ops.identity_review.candidate_entity_ids` column + pending-only conflict guard.
    - Tightened `SAME_PROVIDER_TEAM_SPLIT` (incremental fixture tracking + 3-day window + all-score-phase unplayed ghost evidence + tie suppression) and `CROSS_PROVIDER_DUPLICATE_MATCH` (includes `moved` + verified `core.provider_ids` bindings + fixed `item["fx"]` review label).
    - Added `ignore_pre_match=True` to `_find_played_fact_mids` so pre-match h2h/forecast lineups on unplayed ghosts never block or misclassify `rotate_team_key`, and discarded ghost pre-match tables before keyed merge.
    - Unified `rotate_team_key` Beat 1 + Beat 2 into ONE atomic Postgres transaction with Store-aligned lock order (`fixture_ed` → `core.matches` → `core.teams` → `ops.provider_links` incl. `extra_dup_pl` → `ops.reep_links`), rolling back completely if `merged_ov != len(overlap_specs)`, plus post-commit Beat-3 recovery if `dup.merged_into == canon_id` with 0 remaining dup matches.
    - Replaced pre-lock destructive forecast move/delete with non-destructive `INSERT ... ON CONFLICT (match_id) DO NOTHING` + explicit non-autocommit commit + Step B `allow_loser_forecasts` verification + `ON DELETE CASCADE`.
    - Preserved dated `core.entity_names` (`valid_from`/`valid_to`), newer `as_of` on `core.standings_official`, coalesced non-match team payloads, closed pending `ops.identity_review` rows (`status='linked'`), rekeyed retained `agg.*` rows (`player_match_grades.team_id` preserving `first_z`, `round_teams`, `player_power*`, etc.), purged rebuildable `agg.*` tables, and audited 0 residual `dup_id` references across all `agg.*`.
    - Enforced strict 1-to-1 `parse_match_pair_specs`, `round_id` validation on `explicit_match_pair`, per-pair locked `loser_is_opta_only` gating of `adopt_opta_date`, `keep_src` on unplayed `explicit_match_pair`, `_can_delete_agg(require_grade_write=True)`, `AGG_NOT_INSPECTED` dry-run guard, and `_drain_fixture_agg_pending` `incomplete` propagation.
  - Zero overlap with `#186`, `VI-210`, `VI-214`, `VI-215`.
- **Progress**:
  - Track 1 (`GH #417` / `VI-217`, PR `#420`) merged to `main` (`54383be9`) with 17/17 CI checks green and Linear `VI-217` marked Done.
  - Track 2 (`GH #418` / `VI-218`) Round-2 fixes applied and unit-verified locally.
- **Next action**: Run targeted Round-2 self-audit + Python tests, commit & open PR for `GH #418`, verify all PG18 CI suites green, squash-merge to `main`, trigger AWS `deploy.yml`, execute guarded Fargate `--dry-run` → apply repairs, and verify live production end-to-end.
