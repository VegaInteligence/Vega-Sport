# Track C — Reep v1 Hardening & Transfermarkt Quarantine Evidence

- **Date:** 2026-12-02
- **Branch:** `fix/reep-v1-hardening-and-tm-quarantine`
- **Base revision:** `origin/main@f857d539ffc6738c0346f98a117019102170ba6a`
- **Source audit:** Pillar 2 (`P1-6`, `P1-7`/`F07`, `P1-8`/`F08`, `P1-9`, `P1-10`, Reep P2s `F16` & `F18`)
- **Database safety:** Executed strictly against local disposable PostgreSQL 18.3 databases (`127.0.0.1:55483`, prefix `vega_v2_tc_*`), dropped cleanly in `finally:`. Zero touches to production RDS or AWS.

## 1. File Ownership Boundary

Modified strictly within Track C owned files (zero edits to `infra/aws/*`, `backend/vega/live/*`, `backend/vega/worker.py`, `backend/vega/panna/reconcile.py`, `backend/vega/panna/ownership.py`, `backend/vega/panna/ingest.py`, `backend/vega/panna/sync.py`, `backend/vega/store.py`, `backend/sql/*`, `dashboard/frontend/*`, or `WORKLOG.md`):

- `backend/vega/panna/reep.py`
- `backend/vega/panna/__main__.py`
- `backend/vega/transfermarkt.py`
- `backend/vega/sources/tm_history.py`
- `backend/tests/test_reep_bridge_e2e.py`
- `backend/tests/test_transfermarkt.py`
- `backend/tests/test_transfermarkt_history.py`
- `backend/tests/test_tm_history.py`
- `docs/audits/2026-12-02/preuves/track-c-reep-hardening/EVIDENCE.md` (this artifact)

## 2. Environment & Setup

- **Python:** Python 3.14 (`/Library/Frameworks/Python.framework/Versions/3.14/bin/python3`)
- **Packages:** `psycopg 3.3.4`, `pyarrow 24.0.0`
- **PostgreSQL:** Local PG 18.3 at `postgresql://postgres:postgres@127.0.0.1:55483/postgres`
- **Note on disposable DB path guards in owned tests:** Relaxed hardcoded single-name DSN path checks in `test_transfermarkt.py`, `test_transfermarkt_history.py`, and `test_tm_history.py` to `target.path.startswith("/vega_v2_")` (matching `test_reep_bridge_e2e.py`) so parallel disposable `vega_v2_tc_*` databases work safely. Also passed DB-synchronized `clock=lambda: self.db.execute("SELECT now()").fetchone()[0]` in `test_transfermarkt.ReserveSearchTest.reader()` to eliminate ~17 ms macOS/Docker VM clock drift on `test_45i`/`test_45k`/`test_45l`.

## 3. Finding-by-Finding Summary (RED-before-fix → GREEN-after-fix)

| Finding | Production Changes | Tests-First RED Reproducer (before fix) | Verified GREEN Result |
| --- | --- | --- | --- |
| **P1-6** (ISO-2 country code drop) | `reep.py`: extended `_canonical_country_code()` with UK subdivisions (`GB-ENG`/`GB-SCT`/`GB-WLS`/`GB-NIR`), called `_canonical_country_code()` in `_load_entities_meta()` (`build_reep_index`) and `_preview_reverse_transfermarkt()` so ISO-2 codes (`FR -> FRA`, `DE -> GER`, `GB-ENG -> ENG`) survive index loading and activate `meta.country` vetoes. | `test_tc_p1_6_iso2_country_canonicalization_and_meta_vetoes`: **FAIL** (`AssertionError: None != 'FRA'`, `FR` vs `GER` not vetoed). | **PASS** — `FR -> FRA`, `DE -> GER`, `GB-ENG -> ENG`, `GB-SCT -> SCO`; `FR` rejected against `GER` in forward & reverse TM while `DE` matches `GER` and UK home nations stay distinct. |
| **P1-7 / F07** (Migration-198 guard + merge/delete continuity) | `reep.py`: fail-closed `missing_reep_links_ledger` refusal in `claim_reep_link()` (plus savepoint `_AbortClaim` rollback if `ops.reep_links` `RETURNING` does not confirm) and non-dry-run `run_reep_bridge()`; added atomic, conflict-safe `rebind_reep_links_on_merge(conn, entity_type, loser_id, survivor_id)` (supports both `Connection` and `Cursor`, safe before or after `_rebind_provider_ids()`, preserves `lineup_verified` & `quarantined` status, supersedes on conflict, aligns `ops.provider_links(rule='reep_bridge')`) and `supersede_reep_links_on_delete(conn, entity_type, entity_id)`; narrowed `load_unverified_reep_opta_players()` fallback so superseded `ops.reep_links` keys are never reported unverified. | `test_tc_p1_7_f07_migration_198_guard_and_merge_delete_continuity`: **FAIL** (`AssertionError: True is not false` — `claim_reep_link` claimed into `core.provider_ids` with `ops.reep_links` dropped). | **PASS** — `claim_reep_link` & `run_reep_bridge` refuse writes when `ops.reep_links` is absent; merge cleanly rebinds non-conflicting links, supersedes conflicting/demoted links, preserves quarantined status, keeps `mark_reep_player_lineup_verified` working post-merge, and delete cleanly supersedes active links while preserving quarantined rows & archive triggers. |
| **P1-8 / F08** (Non-self-agreeing `99.5%` precision gate) | `reep.py`: updated `_audit_existing_dual_linked_precision()` to exclude Reep-created links (`ops.reep_links` and `ops.provider_links(rule='reep_bridge')`) for both Opta and anchor sides from the ground-truth precision cohort, and emit explicit `excluded_reep_created_count`, `excluded_quarantined_count`, `independent_cohort_total`, `coverage_pct`, `ambiguity_count`, `ambiguity_rate_pct`, `missing_rate_pct`, `unresolved_count`, and `precision_gate_passed`. | `test_tc_p1_8_f08_independent_non_self_agreeing_precision_gate`: **FAIL** (`AssertionError: 13 != 3` — 10 Reep-created pairs inflated denominator and masked disagreement). | **PASS** — 10 Reep-created links excluded (`excluded_reep_created_count=10`), independent cohort `checked=3` (`2/3 = 66.667%`, `precision_gate_passed=False`), missing + non-bijective ambiguities reported explicitly (`coverage_pct`, `ambiguity_count`, `ambiguity_rate_pct`, `missing_rate_pct`). |
| **P1-9** (Env-var parity + single-load `build_reep_index` RAM optimization) | `__main__.py`: honor `VEGA_REEP_ENABLED` (`1/true/yes/on`), `VEGA_REEP_DIR`, and `VEGA_REEP_NO_REVERSE_TM` so `with_reep` and `reep_reverse_tm` have full parity with `--with-reep`. `reep.py`: replaced multi-pass global dict materialization with O(\|candidate_keys\|) 3-pass streaming projection (`_build_projected_slices`), single-pass `_build_full_slices`, and single-entry `(release_dir, sha256, file_sig, entity_types, latest_mode, agg_limit)` cache with per-entity-type coverage tracking and O(\|delta\|) incremental updates (`clear_reep_index_cache()`, `get_reep_index_cache_stats()`). | `test_tc_p1_9_env_var_parity_and_single_load_index_cache`: **FAIL** (`AssertionError: False is not true` — `reep_reverse_tm` stayed `False` under `VEGA_REEP_ENABLED=1` / `VEGA_REEP_DIR`). | **PASS** — `VEGA_REEP_ENABLED=1` and `VEGA_REEP_DIR` enable `reep_reverse_tm=True` (honoring `--no-reverse-tm` / `VEGA_REEP_NO_REVERSE_TM=1`); repeated/delta `build_reep_index` calls reuse cached slices (`hits`, `delta_hits`) without rebuilding global dicts and produce identical resolutions to cold builds. |
| **P1-10** (Transfermarkt quarantine gaps + priority-9 fairness) | `transfermarkt.py`: added `_has_reep_links()` and `_quarantine_anti_join()` (using collision-proof aliases `_ql_pl` / `_ql_rl`) enforcing BOTH key-level AND entity-level quarantines across `ops.provider_links` AND `ops.reep_links` in `_link`, `link_clubs`, `attach_teams`, `link_players`, `enqueue` (4-unit players, suspensions, club squads, club search, unread squad profiles), `focus` (clubs & players), `fetch_search`, `player_of`, and `team_of`. Added bounded fairness slice (`LOW_PRIORITY_FAIRNESS_EVERY=10`, `LOW_PRIORITY_STARVATION_AGE=24h`, `_low_priority_batch`, `next_units`) so priority-9 reverse TM reads are never starved by priority-1 `/quick-search` while preserving focus-first and high-priority preference. `tm_history.py`: added `ops.reep_links` key+entity quarantine anti-join alongside `ops.provider_links` in `_link()`. | `test_transfermarkt.py`: `test_p1_10_key_and_entity_quarantine_across_team_player_enqueue_focus_squad` **FAIL** (`91 is not None` — `team_of` returned quarantined club), `test_p1_10_priority9_reverse_tm_not_starved_by_priority1_search` **FAIL** (starved under priority-1 search). `test_transfermarkt_history.py`: `test_p1_10_quarantined_club_not_attached_on_transfers_or_contracts` **FAIL** (attached quarantined clubs to transfers & contracts). `test_tm_history.py`: `test_p1_10_quarantine_key_and_entity_in_provider_links_and_reep_links` **FAIL** (`(None, 201) != (None, None)`). | **PASS** across all 4 tests — key-level and entity-level quarantines from both `ops.provider_links` and `ops.reep_links` block `team_of`, `player_of`, `enqueue`, `focus`, `fetch_search`, `attach_teams`, `write_transfers`, `contract`, and `tm_history._link`; priority-9 reverse TM profile/club batches dispatch fairly alongside sustained priority-1 `/quick-search` and across restarts, with focus units always first. |
| **Reep P2s (F16 & F18)** | `__main__.py` & `reep.py`: include prepare + build duration in CLI audit/bridge `resource.elapsed_seconds` (`prepare_seconds`, `build_index_seconds`, `db_audit_seconds`); surface explicit `status="degraded"` & `reep_status="degraded"` (never plain `status="ok"`) on Reep load/build failure in `reep-audit`, `reep-bridge`, and CLI `sync`; prune `core.lineup_players` scans via `_load_player_competitions()` (deferred to surviving candidates, `lp.season_id = ANY(active_seasons)` partition pruning, 500-PID chunking); harden HTTP redirects via `_ReepSafeRedirectHandler` (HTTPS-only, same-host / allowlisted CDN, port & hop cap), `_validate_safe_rel_key()`, declared byte caps (`REEP_MAX_FILE_BYTES`, `REEP_MAX_TOTAL_DOWNLOAD_BYTES`), and bounded Arrow streaming (`_iter_bounded_parquet_batches` replacing `read_row_group()`, enforcing row, per-batch, per-file, and `--latest` aggregate decoded-byte ceilings). | `test_tc_p2_f16_f18_timer_degraded_lineups_redirects_and_parquet_bounds`: **FAIL** (`0.094 not >= 0.14` — prepare+build time omitted from `elapsed_seconds`, degraded state hidden, unbounded redirects/Parquet decode). | **PASS** — `elapsed_seconds` covers prepare + build + DB audit; failed `reep-audit`/`reep-bridge`/`sync` emit explicit `reep_status="degraded"` and `status="degraded"`; `EXPLAIN` confirms `core.lineup_players` partition pruning; off-host/HTTP/path-traversal redirects & keys rejected; decoded Parquet bomb / `--latest` ceiling enforced cleanly. |

## 4. Exact Rerun Command

```bash
python3 -c "
import os, subprocess, sys, time, psycopg
admin_dsn = 'postgresql://postgres:postgres@127.0.0.1:55483/postgres'
suites = [
    ('test_reep_bridge_e2e.py', 'vega_v2_tc_reep_final', 'VEGA_V2_PANNADATA_E2E_DSN'),
    ('test_transfermarkt.py', 'vega_v2_tc_tm_final', 'VEGA_V2_SOURCES_TEST_DSN'),
    ('test_transfermarkt_history.py', 'vega_v2_tc_tmhist_final', 'VEGA_V2_SOURCES_TEST_DSN'),
    ('test_tm_history.py', 'vega_v2_tc_tmh_final', 'VEGA_V2_TM_HISTORY_TEST_DSN'),
]
failed = []
for pattern, db, env_var in suites:
    with psycopg.connect(admin_dsn, autocommit=True) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS {db} WITH (FORCE)')
        conn.execute(f'CREATE DATABASE {db}')
    try:
        env = dict(os.environ)
        env[env_var] = f'postgresql://postgres:postgres@127.0.0.1:55483/{db}'
        rc = subprocess.call([sys.executable, '-m', 'unittest', 'discover', '-s', 'backend/tests', '-p', pattern, '-v'], env=env)
        if rc != 0:
            failed.append(pattern)
    finally:
        with psycopg.connect(admin_dsn, autocommit=True) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS {db} WITH (FORCE)')
with psycopg.connect(admin_dsn, autocommit=True) as conn:
    assert not conn.execute(\"SELECT datname FROM pg_database WHERE datname LIKE 'vega_v2_tc_%'\").fetchall()
sys.exit(1 if failed else 0)
"
```

## 5. Final Verification Results (2026-12-02)

| Test Suite | Disposable DB (dropped in `finally:`) | Total | Passed | Skipped | Duration | Status |
| --- | --- | ---: | ---: | ---: | ---: | --- |
| `backend/tests/test_reep_bridge_e2e.py` | `vega_v2_tc_reep_final` | 29 | 29 | 0 | 9.95s | **PASS** |
| `backend/tests/test_transfermarkt.py` | `vega_v2_tc_tm_final` | 16 | 16 | 0 | 2.23s | **PASS** |
| `backend/tests/test_transfermarkt_history.py` | `vega_v2_tc_tmhist_final` | 40 | 34 | 6* | 7.37s | **PASS (0 PG/pure skips)** |
| `backend/tests/test_tm_history.py` | `vega_v2_tc_tmh_final` | 8 | 8 | 0 | 0.52s | **PASS** |

- **Leftover `vega_v2_tc_*` databases:** `[]` (0 leftover DBs confirmed).
- \* **Residual note on the 6 skipped tests in `test_transfermarkt_history.py`:** Those 6 tests (`test_20aj`, `test_the_profile_route_publishes_what_the_view_holds`, `test_35w`–`test_35z`) are Node.js Express HTTP route tests gated on `backend/api/node_modules/pg`, which is not installed in this isolated worktree. Every PostgreSQL 18.3 and pure Python test across all 4 suites executed with **0 skips and 0 failures** (`87/87` PG/pure tests passing).
