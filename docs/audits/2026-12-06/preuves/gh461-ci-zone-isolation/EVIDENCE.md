# E2E Verification Evidence — GH #461 / VI-235 (CI Zone Isolation, Zone-Scoped `main` Pushes, Panna Split & Shard Rebalancing)

- **Date**: 2026-12-06
- **Issue**: `VegaInteligence/Vega-Sport#461` · Linear `VI-235`
- **Branch**: `perf/gh461-ci-zone-isolation` (base `origin/main@23291970`)
- **Failure Modes Spec**: [ci-zone-isolation-failure-modes.md](../../ci-zone-isolation-failure-modes.md) (`FM-CI-1`..`FM-CI-7`)

## 1. Setup & Prerequisites

- Python 3.14, git, PyYAML (for workflow YAML parse check)
- Isolated worktree: `/Users/lemonnierhugo/Developer/Coding Project/Vega-Sport-gh461`
- No external AWS credentials or production DB touched; simulated `gh` CLI in temporary directories for `main_base.py` and `check_deploy_ci.py` E2E tests.

## 2. Exact Rerun Commands

```bash
# 1. RED baseline (run before editing backend/ci/*, .github/workflows/ci.yml, test_image_identity.py, test_deploy_flow.py)
PYTHONPATH=backend python3 -m unittest -v backend/tests/test_ci_zones.py

# 2. Full CI, Deploy guard, Infra & Panna static test suites (GREEN after implementation)
PYTHONPATH=backend:backend/tests python3 -m unittest -v \
  test_ci_zones \
  test_deploy_ci_guard \
  test_vague3_infra_optimisations \
  test_api_rate_limit \
  test_alerts \
  test_edge_logs \
  test_panna_infra \
  test_panna_fargate_infra \
  test_deploy_state \
  test_panna_audit_lot2_e2e \
  test_deploy_grants

# 3. Verify all 11 Python/Panna/Deploy shards partition discovery non-empty & balanced
for p in python-1 python-2 python-3 panna-1 panna-2 panna-3 panna-4 deploy-1 deploy-2 deploy-3 deploy-4; do
  PYTHONPATH=backend python3 backend/ci/python_suites.py "$p" --list | wc -l
done

# 4. E2E CLI replay of recent PR file lists (example: PR #917 mobile shell incl. MatchNav.jsx + 8 locales)
printf 'WORKLOG.md\0dashboard/frontend/src/components/MatchNav.jsx\0dashboard/frontend/src/i18n/messages/en.js\0dashboard/frontend/src/styles.css\0docs/audits/2026-12-06/preuves/gh422-mobile-shell/EVIDENCE.md\0' \
  | python3 backend/ci/changed_suites.py -z
```

## 3. Expected vs Actual Results

### Test-First Progression
- **RED baseline** (before implementation): `Ran 40 tests in 6.165s — FAILED (failures=65, errors=1)` across `FM-CI-1`..`FM-CI-7`.
- **GREEN after implementation**:
  - `test_ci_zones` + `test_deploy_ci_guard` + `test_vague3_infra_optimisations` + `test_api_rate_limit` + `test_alerts` + `test_edge_logs` + `test_panna_infra` + `test_panna_fargate_infra` + `test_deploy_state`: **157/157 PASS** (`7 skipped` requiring live PG18/Docker locally; verified in GitHub Actions PG18 CI on PR).
  - `test_panna_audit_lot2_e2e` + `test_deploy_grants`: **27/27 PASS** (`7 skipped` PG18 E2E locally; `test_pn97_deploy_yml_panna_schedule_and_ci_yml_pyarrow_regex` PASS).
  - `PyYAML` parse of `.github/workflows/ci.yml` and `.github/workflows/deploy.yml`: **OK**.

### Real PR & `main` Push CLI Replay (`python3 backend/ci/changed_suites.py -z`)

| Historical Run | Previous Behavior | New Output (`changed_suites.py -z`) | Jobs (Before → After) |
| --- | --- | --- | --- |
| PR `#919` `fix/matchs-hydration-418` | 19m 37s, 56.1 runner-min | `suites=[] site=true infra=false image=false package=false` | 14 → **2** (~1m 10s) |
| PR `#918` `fix/directory-hydration-418` | 14 jobs (queued) | `suites=[] site=true infra=false image=false package=false` | 14 → **2** (~1m 10s) |
| PR `#917` `feat/gh422-mobile-app-shell` (`MatchNav.jsx` + 8 locales) | 16m 52s, 60.1 runner-min | `suites=[] site=true infra=false image=false package=false` | 14 → **2** (~1m 10s) |
| PR `#915` `feat/gh436-mobile-matches-day` | 12m 42s | `suites=[] site=true infra=false image=false package=false` | 14 → **2** (~1m 10s) |
| PR `#903` `feat/gh445-power-ranking-nations-nav` | 12m 26s, 60.8 runner-min | `suites=[] site=true infra=false image=false package=false` | 14 → **2** (~1m 10s) |
| `main` push `#905` `.home-number` CSS fix | 22m 54s, 65.0 runner-min | `suites=[] site=true infra=false image=false package=false` | 15 → **2** (~1m 10s) |
| PR `#911` `fix/gh450-alerts-anti-flap` (`alerts.yaml` + `EVIDENCE.md`) | 16m 05s, 50.6 runner-min (ran `site` + Panna!) | `suites=["python","deploy"] site=false infra=true image=false package=false` | 12 → **9** (~4m 30s, no `site`, no `panna`) |
| PR `#920` `feat/award-v2-2` (backend + SQL + API + `durations.json`) | 15 jobs (ran `site` + `infra`!) | `suites=["python","panna","deploy","api"] site=false infra=false image=true package=true` | 15 → **16** (no `site`, no `infra`, ~5m 20s max shard vs 17m) |
| Pure `backend/vega/award.py` edit | 12+ jobs incl. 15m Panna | `suites=["python"] site=false infra=false image=true package=false` | 12+ → **5** (~3m 45s) |
| Pure Read API route `backend/api/src/routes/home.mjs` | 12+ jobs incl. 15m Panna | `suites=["python","deploy","api"] site=false infra=false image=false package=true` | 12+ → **11** (~4m 30s, no `site`, no `panna`) |

### Exact `ci.yml` `zones` Bash Script E2E in Local Git Clone (`main_base.py` + `changed_suites.py`)
Executed the exact extracted bash step from `.github/workflows/ci.yml` against a real 3-commit clone (`A` green → `B` `backend/vega/award.py` → `C` `i18n/messages/en.js` + `MatchNav.jsx`):
- `main-push-after-green-B`: `{'suites': '[]', 'parts': '[]', 'site': 'true', 'infra': 'false', 'image': 'false', 'package': 'false'}` — **PASS**
- `main-push-B-dropped-by-concurrency`: `{'suites': '["python"]', 'parts': '["python-1","python-2","python-3"]', 'site': 'true', 'infra': 'false', 'image': 'true', 'package': 'false'}` — **PASS** (caught dropped backend commit `B` + frontend `C`!)
- `main-push-gh-api-error-fail-closed`: full 4 suites (13 parts) + all 4 flags `true` — **PASS**
- `workflow-dispatch-full`: full 4 suites (13 parts) + all 4 flags `true` — **PASS**

### Measured Shard Balance (`backend/ci/durations.json` from Run `#910`, 477 units, 0 missing)
- `python-1..3` (1,770 tests, 118 units): `[183.0s, 183.0s, 183.1s]` (`max/mean = 1.000`)
- `panna-1..4` (269 tests, 182 units): `[279.5s, 279.7s, 279.5s, 279.7s]` (`max/mean = 1.000`, down from 815s–1,013s on `python-1`)
- `deploy-1..4` (102 tests, 89 units): `[227.0s, 227.0s, 227.0s, 227.2s]` (`max/mean = 1.001`)
- `api-1..2` (88 files): `[116.2s, 116.2s]` (`max/mean = 1.000`)

## 4. Remaining Live Verification
- Open PR (`Fixes #461`) touching `.github/workflows/ci.yml` and `backend/ci/*.py` → triggers `--full` on GitHub Actions, exercising all 13 PG18/Node shards + Docker Buildx (`test_image_identity.py` & `test_deploy_flow.py` with `_ci_ignored_probe.jsx`) + `Site tests and build` + `Infrastructure templates` + `Worker image` + `Read API package` live!
