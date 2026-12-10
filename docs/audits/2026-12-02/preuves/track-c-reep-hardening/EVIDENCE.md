# Track C — Reep v1 Hardening & Transfermarkt Quarantine Evidence

- **Date:** 2026-12-02
- **Branch:** `fix/reep-v1-hardening-and-tm-quarantine`
- **Base revision:** `origin/main@f857d539ffc6738c0346f98a117019102170ba6a`
- **Source audit:** Pillar 2 (`P1-6`, `P1-7`/`F07`, `P1-8`/`F08`, `P1-9`, `P1-10`, Reep P2s `F16` & `F18`) + Round-2 Adversarial Verifier Audit (`#214`: 6 P1 + 4 P2)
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

## 3. Finding-by-Finding Summary — Round 1 (RED-before-fix → GREEN-after-fix)

| Finding | Production Changes | Tests-First RED Reproducer (before fix) | Verified GREEN Result |
| --- | --- | --- | --- |
| **P1-6** (ISO-2 country code drop) | `reep.py`: completed `_ISO2_TO_FIFA` (all 250 ISO-3166-1 alpha-2 + `XK` territories) & `_ISO_TO_FIFA` plus UK subdivisions (`GB-ENG`/`GB-SCT`/`GB-WLS`/`GB-NIR`), gated `_canonical_country_code()` against `_KNOWN_COUNTRY_CODES` (rejecting bogus 3-letter tokens like `DFB`/`UNK`), and wired it into `_load_entities_meta()` (`build_reep_index`) and `_preview_reverse_transfermarkt()`. | `test_tc_p1_6_iso2_country_canonicalization_and_meta_vetoes`: **FAIL** (`AssertionError: None != 'FRA'`, `FR` vs `GER` not vetoed). | **PASS** — `FR -> FRA`, `DE -> GER`, `GB-ENG -> ENG`, `GB-SCT -> SCO`, `BD -> BAN`; `FR` & `BD` rejected against `GER` while `DE` matches `GER`, UK home nations stay distinct, and unknown tokens (`DFB`/`UNK`) return `None`. |
| **P1-7 / F07** (Migration-198 guard + merge/delete continuity) | `reep.py`: fail-closed `missing_reep_links_ledger` refusal in `claim_reep_link()` (with savepoint `_AbortClaim` rollback if `ops.reep_links` `RETURNING` misses), non-dry-run `run_reep_bridge()`, and `record_reep_attribution()` (clearing `reep_index` in `sync.py`); added atomic, conflict-safe, ascending-locked `rebind_reep_links_on_merge(conn, entity_type, loser_id, survivor_id)` (supports `Connection` & `Cursor`, supersedes conflicts/demoted/3rd-entity owners, preserves `lineup_verified` & `quarantined`, aligns `ops.provider_links(rule='reep_bridge')`) and `supersede_reep_links_on_delete(conn, entity_type, entity_id)`; narrowed `load_unverified_reep_opta_players()` fallback so superseded `ops.reep_links` keys are never reported unverified. | `test_tc_p1_7_f07_migration_198_guard_and_merge_delete_continuity`: **FAIL** (`AssertionError: True is not false` — `claim_reep_link` claimed into `core.provider_ids` with `ops.reep_links` dropped). | **PASS** — `claim_reep_link`, `run_reep_bridge`, and `record_reep_attribution` / `sync` fail closed when `ops.reep_links` is absent; merge cleanly rebinds non-conflicting links, supersedes conflicting/demoted/3rd-entity links, preserves quarantined status, keeps `mark_reep_player_lineup_verified` working post-merge, and delete cleanly supersedes active links while preserving quarantined rows & archive triggers. |
| **P1-8 / F08** (Non-self-agreeing `99.5%` precision gate) | `reep.py`: updated `_audit_existing_dual_linked_precision()` to exclude Reep-created links (`ops.reep_links` and `ops.provider_links(rule='reep_bridge')`) for both Opta and anchor sides from the ground-truth precision cohort, emit `excluded_reep_created_count`, `excluded_quarantined_count`, `independent_cohort_total`, `coverage_pct`, `ambiguity_count`, `ambiguity_rate_pct`, `missing_rate_pct`, `unresolved_count`, and enforce exact integer gate `reep_agrees_count * 1000 >= checked * 995`. | `test_tc_p1_8_f08_independent_non_self_agreeing_precision_gate`: **FAIL** (`AssertionError: 13 != 3` — 10 Reep-created pairs inflated denominator and masked disagreement). | **PASS** — 10 Reep-created links excluded (`excluded_reep_created_count=10`), independent cohort `checked=3` (`2/3 = 66.667%`, `precision_gate_passed=False`), exact integer gate rejects `1193/1199` (`99.4996%`) and passes `199/200` (`99.5%`), coverage & ambiguities reported explicitly. |
| **P1-9** (Env-var parity + single-load `build_reep_index` RAM optimization) | `__main__.py`: honor `VEGA_REEP_ENABLED` (`1/true/yes/on`), `VEGA_REEP_DIR`, and `VEGA_REEP_NO_REVERSE_TM` so `with_reep` and `reep_reverse_tm` have full parity with `--with-reep`. `reep.py`: replaced multi-pass global dict materialization with O(\|candidate_keys\|) 3-pass streaming projection (`_build_projected_slices`), single-pass `_build_full_slices`, and single-entry cached index with per-entity-type coverage tracking, atomic under-lock O(\|delta\|) updates (fetching metadata before mutating cache), and consistent projected `upstream_opta_overlap` / `upstream_opta_union`. | `test_tc_p1_9_env_var_parity_and_single_load_index_cache`: **FAIL** (`AssertionError: False is not true` — `reep_reverse_tm` stayed `False` under `VEGA_REEP_ENABLED=1` / `VEGA_REEP_DIR`). | **PASS** — `VEGA_REEP_ENABLED=1` and `VEGA_REEP_DIR` enable `reep_reverse_tm=True`; repeated/delta `build_reep_index` calls reuse cached slices cleanly, resist mid-delta failures without poisoning, and match cold builds identically. |
| **P1-10** (Transfermarkt quarantine gaps + priority-9 fairness) | `transfermarkt.py`: added `_has_reep_links()`, `_quarantine_anti_join()` (collision-proof aliases `_ql_pl`/`_ql_rl`), and `_is_quarantined_club()` enforcing key-level AND entity-level quarantines across `ops.provider_links` AND `ops.reep_links` in `_link`, `link_clubs`, `attach_teams`, `link_players`, `enqueue` (all 6 queries incl. unnamed clubs Q5 & unread squad profiles Q6), `focus` (clubs & players), `fetch_search`, `player_of`, `team_of`, and `contract()` (never superseding existing active contracts when a club is quarantined). Added bounded fairness slice (`LOW_PRIORITY_FAIRNESS_EVERY=10`, `LOW_PRIORITY_STARVATION_AGE=24h`) ordering unread oldest `club`/`profile` fairly ahead of already-read refreshes while preserving focus-first and high-priority dispatch. `tm_history.py`: added `ops.reep_links` key+entity quarantine anti-join alongside `ops.provider_links` in `_link()`. | `test_transfermarkt.py`: `test_p1_10_key_and_entity_quarantine_across_team_player_enqueue_focus_squad` **FAIL** (`91 is not None`), `test_p1_10_priority9_reverse_tm_not_starved_by_priority1_search` **FAIL**. `test_transfermarkt_history.py`: `test_p1_10_quarantined_club_not_attached_on_transfers_or_contracts` **FAIL**. `test_tm_history.py`: `test_p1_10_quarantine_key_and_entity_in_provider_links_and_reep_links` **FAIL** (`(None, 201) != (None, None)`). | **PASS** across all tests — key-level and entity-level quarantines from both `ops.provider_links` and `ops.reep_links` block every read/write/enqueue/focus/contract/history path without superseding active contracts on quarantined clubs; priority-9 unread `club`/`profile` units dispatch fairly without starvation or refresh displacement. |
| **Reep P2s (F16 & F18)** | `__main__.py` & `reep.py`: include prepare + build duration in CLI audit/bridge `resource.elapsed_seconds`; emit explicit `reep_status="degraded"`/`"locked"`/`"skipped"` (never plain `status="ok"` on degradation or `reep_status="ok"` when locked) and record degraded state on all Reep helper failures; prune `core.lineup_players` scans via `_load_player_competitions()` checking `EXISTS (SELECT 1 FROM core.lineup_players lp WHERE lp.season_id = ds.season_id)`; harden HTTP redirects via `_ReepSafeRedirectHandler` (HTTPS-only, same-host/allowlisted CDN, port & hop cap), `_validate_safe_rel_key()`, declared byte caps, pre-decode Parquet footer `total_uncompressed_size` check BEFORE `iter_batches()`, and `PARQUET_LATEST_BATCH_SIZE=4096` bounded Arrow streaming on `--latest`. | `test_tc_p2_f16_f18_timer_degraded_lineups_redirects_and_parquet_bounds`: **FAIL** (`0.094 not >= 0.14` — prepare+build time omitted, degraded hidden, unbounded redirects/Parquet decode). | **PASS** — `elapsed_seconds` covers prepare + build + DB; degraded/locked statuses explicit; archive-only seasons pruned from `core.lineup_players`; unsafe redirects/keys rejected; raw & dictionary Parquet bombs rejected within tight memory ceilings. |

## 4. Round-2 Verifier Findings (`#214`, 6 P1 + 4 P2) — RED → GREEN

| # | Verifier Finding (`#214`) | RED Reproducer (before Round-2 fix) | Verified GREEN Result |
| --- | --- | --- | --- |
| **1 (P1)** | `contract()` superseded active contracts when club was quarantined (`team_of -> None`) | `test_p1_10_contract_does_not_supersede_on_quarantined_club`: **FAIL** (`(11, date(2026, 12, 3)) != (11, None)`) | **PASS** — `_is_quarantined_club()` guards `contract()` against superseding on key- or entity-quarantined clubs while still superseding on genuinely unlinked clubs. |
| **2 (P1)** | Delta cache poisoned & mutated unlocked when `_load_entities_meta()` failed | `test_tc_verifier_round2_hardening_regressions` (delta failure sub-case) | **PASS** — `_load_entities_meta()` runs before any cache mutation; all slice/entity/cands updates commit atomically under `_REEP_INDEX_CACHE_LOCK`. |
| **3 (P1)** | `precision_gate_passed` rounded `1193/1199 = 99.4996%` up to `99.5%` | `test_tc_verifier_round2_hardening_regressions` (`1193/1199` & `199/200`) | **PASS** — Exact integer check `reep_agrees_count * 1000 >= chk * 995` rejects `1193/1199` and passes `199/200`. |
| **4 (P1)** | Incomplete ISO-2 map (`BD`/`CW`/`BB`/`BM`/`SS`/`SZ`/`PG`/`GD`/`GY` -> `None`) + bogus 3-letter `DFB`/`UNK` false vetoes | `test_tc_verifier_round2_hardening_regressions`: **FAIL** (`AssertionError: None != 'BAN' : ISO-2 BD`) | **PASS** — Complete 250-entry ISO-3166-1 alpha-2 + `XK` map + `_KNOWN_COUNTRY_CODES` gate; `BD -> BAN` rejects `GER`, `DFB`/`UNK -> None`. |
| **5 (P1)** | `--latest` Parquet decompression bomb allocated RAM before `batch.nbytes` check | `test_tc_verifier_round2_hardening_regressions` (50k × 4 KiB raw & dict zstd bombs) | **PASS** — Pre-decode footer `total_uncompressed_size` check rejects raw zstd bomb BEFORE `iter_batches()`; `PARQUET_LATEST_BATCH_SIZE=4096` caps dict-encoded bomb batches to `<= 4096` rows. |
| **6 (P1)** | `--mode sync --with-reep` without migration `198` left `reep_index` live via `record_reep_attribution()` | `test_tc_verifier_round2_hardening_regressions` (dropped `ops.reep_links` + CLI sync) | **PASS** — `record_reep_attribution()` raises `ReepSchemaError("missing_reep_links_ledger")`, records degraded state, clears `reep_index=None` in `sync.py`, and surfaces `reep_status="degraded", status="degraded"`. |
| **7 (P2)** | `enqueue()` Query 5 (unnamed clubs) & Query 6 (unread squad profiles) bypassed entity/key quarantines | `test_p1_10_enqueue_q5_q6_quarantine_and_low_priority_fairness_ordering`: **FAIL** (`{'9611','9612','9613'} != {'9613'}`) | **PASS** — Both Q5 and Q6 enforce key-level AND linked entity-level quarantine anti-joins across `ops.provider_links` and `ops.reep_links`. |
| **8 (P2)** | `_low_priority_batch` displaced unread profiles with 100 already-read profiles & starved older unread clubs behind profiles | `test_p1_10_enqueue_q5_q6_quarantine_and_low_priority_fairness_ordering` (105 read profiles + 1 unread 30h profile + 1 unread 72h club) | **PASS** — Oldest unread 72h club `'888888'` dispatches first, then unread `'999999'` leads the profile batch ahead of already-read refreshes in both `starved_only=True` and `starved_only=False`. |
| **9 (P2)** | `rebind_reep_links_on_merge` kept `active` when key belonged to 3rd entity & locked loser before survivor | `test_tc_verifier_round2_hardening_regressions` (3rd entity `903` holding `'op_third'`) | **PASS** — Single ascending `WHERE entity_id IN (%s, %s) ORDER BY entity_id, target_provider::text, target_key FOR UPDATE` lock; supersedes when `core.provider_ids` owner is outside `(loser_id, survivor_id)`. |
| **10 (P2)** | (a) Locked sync emitted `reep_status="ok"` + reverse helpers didn't record degraded; (b) `cold_proj` vs `cached_from_full` `upstream_opta_union` mismatch; (c) `_load_player_competitions` didn't prune archive-only match seasons | `test_tc_verifier_round2_hardening_regressions` (sub-cases 10a, 10b, 10c) | **PASS** — (a) Locked sync emits `reep_status="locked"` and all 4 helpers record degraded on error; (b) `_project_from_full_index` & subset cache hits compute matching `_compute_overlap_counts(proj_r2e)`; (c) `EXISTS (SELECT 1 FROM core.lineup_players lp WHERE lp.season_id = ds.season_id)` prunes archive-only season `2005`. |

## 5. Exact Rerun Command

```bash
python3 -c "
import os, subprocess, sys, time, psycopg
admin_dsn = 'postgresql://postgres:postgres@127.0.0.1:55483/postgres'
suites = [
    ('test_reep_bridge_e2e.py', 'vega_v2_tc_reep_r2_green', 'VEGA_V2_PANNADATA_E2E_DSN'),
    ('test_transfermarkt.py', 'vega_v2_tc_tm_r2_green', 'VEGA_V2_SOURCES_TEST_DSN'),
    ('test_transfermarkt_history.py', 'vega_v2_tc_tmhist_r2_green', 'VEGA_V2_SOURCES_TEST_DSN'),
    ('test_tm_history.py', 'vega_v2_tc_tmh_r2_green', 'VEGA_V2_TM_HISTORY_TEST_DSN'),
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

## 6. Final Verification Results (Round 2, 2026-12-02)

| Test Suite | Disposable DB (dropped in `finally:`) | Total | Passed | Skipped | Duration | Status |
| --- | --- | ---: | ---: | ---: | ---: | --- |
| `backend/tests/test_reep_bridge_e2e.py` | `vega_v2_tc_reep_r2_green` | 30 | 30 | 0 | 14.66s | **PASS** |
| `backend/tests/test_transfermarkt.py` | `vega_v2_tc_tm_r2_green` | 17 | 17 | 0 | 2.24s | **PASS** |
| `backend/tests/test_transfermarkt_history.py` | `vega_v2_tc_tmhist_r2_green` | 41 | 35 | 6* | 7.41s | **PASS (0 PG/pure skips)** |
| `backend/tests/test_tm_history.py` | `vega_v2_tc_tmh_r2_green` | 8 | 8 | 0 | 0.56s | **PASS** |

- **Leftover `vega_v2_tc_*` databases:** `[]` (0 leftover DBs confirmed).
- \* **Residual note on the 6 skipped tests in `test_transfermarkt_history.py`:** Those 6 tests (`test_20aj`, `test_the_profile_route_publishes_what_the_view_holds`, `test_35w`–`test_35z`) are Node.js Express HTTP route tests gated on `backend/api/node_modules/pg`, which is not installed in this isolated worktree. Every PostgreSQL 18.3 and pure Python test across all 4 suites executed with **0 skips and 0 failures** (`90/90` PG/pure tests passing).
