# Evidence — Phase 2d Joint-Match `opta_fixtures.parquet` Competition Code Fallback (`PN-72`)

- **Date**: 2026-12-02
- **Branch**: `fix/panna-phase2d-joint-comp-fallback` (branched from `origin/main@b18354f8`)
- **Worktree**: `/Users/lemonnierhugo/.gemini/antigravity/worktrees/d2e33795-d488-4492-b106-74247c758b94/swarm-phase2d-builder-f5d5a84b`
- **Scope**: ZERO SQL migrations (`backend/sql/` untouched), ZERO `dashboard/frontend/` edits, ZERO prod RDS touches.
- **Database**: Local PostgreSQL 18.3 (`127.0.0.1:55483`), strictly disposable databases prefixed `vega_v2_p2d_*` dropped in `finally:`.

## 1. Failure Mode Documented First (`AGENTS.md` discipline)

Documented in [`backend/vega/panna/FAILURE_MODES.md`](../../../../../backend/vega/panna/FAILURE_MODES.md) Section 14 (`PN-72`) BEFORE writing tests or editing production code:

- **Root Cause (`prod_p2c_diag_52_and_residuals.json`, board `#173`)**: `backend/vega/panna/ownership.py` built `plan_match_comp_codes[j_mid]` solely from `core.provider_ids WHERE entity_type='competition' AND provider='opta'`. All `50/50` post-Phase-2c `missing_actions_parquet` deferred Pass 1 pairs (including `728/211484` Mohamed Salah on AFCON `comp_id=240`) hit PitchAPI-created `core.competitions` rows with `opta_comp_keys=[]`, so `_load_joint_opta_parquets` never requested `events_AFCON.parquet` etc.
- **Asset Verification (`opta-latest` 116 `events_*.parquet` assets vs `COMPETITION_METADATA`)**:
  - Verified 116/116 `events_*.parquet` asset slugs in `peteowen1/pannadata` `opta-latest` normalize identically via `_normalize_opta_comp_code` (ASCII space/hyphen -> `_`, outer `_` stripped, validated strictly against `OPTA_EVENTS_RE = ^events_[A-Za-z0-9_]+\.parquet$`).
  - Verified all 12 residual competitions (`AFCON`, `Intl_Friendlies`, `Ekstraklasa`, `CONMEBOL_Libertadores`, `AFC_Asian_Cup`, `CONMEBOL_Sudamericana`, `Copa_del_Rey`, `UEFA_Nations_League`, `Coupe_de_France`, `NB_I`, `Swiss_Super_League`/`Greek_Super_League`, `Argentine_Liga_Profesional`) exist in `opta-latest`; `Tunisian_Ligue_1` genuinely lacks `events_Tunisian_Ligue_1.parquet` and must fail closed.
- **Implementation (`backend/vega/panna/ownership.py`)**:
  - Added `_normalize_opta_comp_code`, `_scan_opta_fixtures_comp_codes` (metadata schema guard + PyArrow dataset column projection `columns=["match_id", "competition"]` + C++ predicate pushdown `match_id IN needed_ma_omids`, handling `string`/`large_string`/`int64`/`double`-encoded ints and rejecting `NULL`/empty/control-char/path-traversal values), and shared `_find_local_parquet` / `_resolve_and_scan_opta_parquet` (sharing one `opta-latest` release-asset discovery cache with `_load_joint_opta_parquets` and immediately unlinking ephemeral downloads in `finally:`).
  - Unions resolved competition codes (case-insensitively deduplicated) into `plan_match_comp_codes[j_mid]` alongside existing `core.provider_ids` entries before building `needed_ma_omids_by_comp`, failing closed cleanly whenever `opta_fixtures.parquet` is missing/corrupt/schema-incomplete or `events_<comp>.parquet` is absent from `opta-latest`.

## 2. Red-Phase Run (BEFORE Production Code Edits)

Executed `test_pn72_opta_fixtures_comp_fallback_unblocks_zero_provider_id_and_fails_closed` in `backend/tests/test_panna_phase2c_e2e.py` against disposable `vega_v2_p2d_red3` BEFORE editing `ownership.py`:

- **Result**: `FAILED (failures=1)` — clean `AssertionError: 1 != 3 : Remote opta_fixtures fallback MUST unblock AFCON + Copa del Rey + linked AFCON` (`hijacks_joint_resolved_parquet=1`, `hijacks_deferred_joint_facts=4`, exact reproduction of 0-`provider_id` AFCON & stale-`provider_id` Copa del Rey deferring while only linked AFCON resolved).
- Disposable DB `vega_v2_p2d_red3` dropped cleanly in `finally:`.

## 3. Green-Phase & Full PG 18.3 Regression Results (0 Skips)

All runs executed on Python 3.14 (`psycopg 3.3.4`, `pyarrow 24.0.0`) against PostgreSQL 18.3 (`127.0.0.1:55483`), each suite in its own fresh disposable `vega_v2_p2d_*` database dropped cleanly in `finally:`:

| Suite | Disposable DB | Tests | Skips | Failures / Errors | Duration | Result |
| --- | --- | ---: | ---: | ---: | ---: | --- |
| `backend/tests/test_panna_phase2c_e2e.py` (incl. new `PN-72` E2E) | `vega_v2_p2d_s1_p2c` | 8 | 0 | 0 | 62.03s | **PASS** |
| `backend/tests/test_panna_phase2b_e2e.py` | `vega_v2_p2d_s2_p2b` | 9 | 0 | 0 | 49.83s | **PASS** |
| `backend/tests/test_panna_phase2_ownership_r2_e2e.py` | `vega_v2_p2d_s3_r2` | 20 | 0 | 0 | 274.08s | **PASS** |
| **Total** | **0 leftover `vega_v2_p2d_*` DBs** | **37** | **0** | **0** | **385.94s** | **37/37 PASS** |

Coverage verified in `test_pn72_opta_fixtures_comp_fallback_unblocks_zero_provider_id_and_fails_closed`:
1. Zero-`provider_id` PitchAPI AFCON competition (`Coupe d’Afrique des nations 2021`, `opta_comp_keys=[]`) with pure `match_actions` joint match unblocks in both `--dry-run` and live apply, preserving untouched 3rd-party `Trezeguet` actions while attributing `Mohamed Salah` vs `Salah Mohsen` accurately.
2. Stale `core.provider_ids` (`Stale_Copa_Key`) unions normalized spaced `" Copa del Rey "` -> `"Copa_del_Rey"` without dropping existing `core.provider_ids` lookups.
3. Missing `events_Tunisian_Ligue_1.parquet` and malformed/NULL/path-traversal (`../events_AFCON`, `None`, `"   "`) competitions fail closed cleanly (`UNSEPARABLE_JOINT_MATCH_FACTS` with `reason=missing_actions_parquet`, 0 mutations).
4. Missing, corrupted (non-Parquet), and column-incomplete (`competition` absent) `opta_fixtures.parquet` fail closed without error while keeping `core.provider_ids`-linked `AFCON` resolving normally.
5. Remote `opta-latest` discovery path (`allow_remote=True`) shares a single `discover_github_assets` cache across `opta_fixtures.parquet` + `events_*.parquet`, unlinks all ephemeral `*.tmp` downloads after scan, and handles `int64` / `float64` `match_id` + control-character/hyphen/path-traversal `competition` values cleanly.

## 4. Exact Rerun Command

```bash
python3 -c '
import os, subprocess, sys, psycopg

admin = "postgresql://postgres:postgres@127.0.0.1:55483/postgres"
for idx, pat in enumerate([
    "test_panna_phase2c_e2e.py",
    "test_panna_phase2b_e2e.py",
    "test_panna_phase2_ownership_r2_e2e.py",
]):
    db = f"vega_v2_p2d_rerun_{idx}"
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")
        conn.execute(f"CREATE DATABASE {db}")
    try:
        env = os.environ.copy()
        env["VEGA_V2_PANNADATA_E2E_DSN"] = f"postgresql://postgres:postgres@127.0.0.1:55483/{db}"
        env["PYTHONPATH"] = ".:tests"
        rc = subprocess.run(
            [sys.executable, "-m", "unittest", "discover", "-v", "-s", "tests", "-p", pat],
            env=env, cwd="backend",
        ).returncode
        if rc != 0:
            sys.exit(rc)
    finally:
        with psycopg.connect(admin, autocommit=True) as conn:
            conn.execute(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")
'
```
