# Vague 3 — Infra, FinOps, Edge Cache, BDD Tuning & CI Budgets — Verification Evidence (30 Nov 2026)

- **Branch**: `perf/vague3-infra-finops-cache` (branched from `origin/main` `38e77c9a`)
- **Delivered issues (13)**: `#148` (`VI-88`), `#152` (`VI-92`), `#172` (`VI-112`), `#181` (`VI-121`), `#182` (`VI-122`), `#187` (`VI-127`), `#188` (`VI-128`), `#190` (`VI-130`), `#192` (`VI-132`), `#193` (`VI-133`), `#198` (`VI-138`), `#209` (`VI-149`), `#210` (`VI-150`) + `#186` template `AllowedValues` unlock
- **Closed with live production evidence (3)**: `#185` (`VI-125`), `#155` (`VI-95`), `#199` (`VI-139`)
- **Failure modes**: `docs/calculs/09-audit-2026-11/FAILURE_MODES_OPTIMISATIONS.md` (`VAGUE3-1`..`VAGUE3-11`)

---

## 1. Live Production Measurements (30 Nov 2026, `AWS_PROFILE=statarena`, `us-east-2` / `us-east-1`)

### 1.1 CloudFront 48h Edge Cache Report (`#149`, `#152`, `#155`)
Command:
```bash
AWS_PROFILE=statarena AWS_DEFAULT_REGION=us-east-2 \
  node infra/aws/edge-cache-report.mjs --live --from 2026-11-28T08:36:09Z --to 2026-11-30T08:36:09Z
```
Key results (`38,383` total requests; `34,315` `(health)`):
- `matches.id.summary`: `238` reqs — hit `30.0 %`, refresh `19.6 %` (`45` RefreshHit)
- `dashboard.manifest`: `174` reqs — hit `33.9 %`, refresh `31.6 %` (`54` RefreshHit, `6.87 MB`)
- `read.home`: `148` reqs — hit `29.9 %`, refresh `23.0 %` (`20` RefreshHit)
- `read.home-favourites`: `107` reqs — `0.0 %` hit (private)
- `read.home-local`: `87` reqs — hit `44.4 %`
- `clubs.europe.matches`: `80` reqs — hit `48.4 %`
- `standings`: `51` reqs — hit `35.7 %`, refresh `33.3 %` (`14` RefreshHit)

### 1.2 Lambda `/aws/lambda/vega-v2-api` 48h 304/Conditional Breakdown (`#152`)
CloudWatch Logs Insights on `/aws/lambda/vega-v2-api` (`48h`, `request = "read" and route != "health"`):
- `dashboard.manifest`: `74` origin `304` (`cond=1`) vs `54` CloudFront `RefreshHit` → **20 Miss-304s left CloudFront edge cache empty**
- `matches.id.summary`: `56` origin `304` (`cond=1`) vs `45` CloudFront `RefreshHit` → **11 Miss-304s left CloudFront edge cache empty**
- `standings`: `18` origin `304` (`cond=1`) vs `14` CloudFront `RefreshHit` → **4 Miss-304s left CloudFront edge cache empty**
- Fix: isolated `api/read/home-favourites` into its own `CacheBehavior` keeping `OriginRequestPolicyId: !Ref Validators`, and removed `Validators` from `DefaultCacheBehavior` and `api/league-history`.

### 1.3 RDS Temporary File Spills & Parameter Group (`#181`)
- `vega-v2-database` parameter group lacked `random_page_cost` (default `4.0` HDD on `gp3` SSD) and `effective_io_concurrency` (default `1`).
- 24h RDS PostgreSQL logs (`/aws/rds/instance/vega-football-db-postgres/postgresql`, `log_temp_files = 10240`):
  - `vega_v2_calc`: temporary file spills of `25.1 MB`, `27.1 MB`, `31.3 MB`, `32.0 MB`, `34.7 MB`, `37.4 MB`.
  - `vega_v2_collect`: temporary file spills of `10.8 MB`, `10.9 MB`.
- Fix: dynamic `random_page_cost: '1.1'` + `effective_io_concurrency: '200'` in `database.yaml`, and login-level `ALTER ROLE vega_v2_<role> SET work_mem` (`read: 8MB`, `collect: 16MB`, `calc: 32MB`, `account: 8MB`, `panna: 32MB`) in `backend/vega/migrate.py`.

### 1.4 RDS CPU Credit Balance Drop (`#188`)
- `vega-football-db-postgres` (`db.t4g.medium`, `us-east-2a`, `subnet-0233a9567335f56ce`):
  - `CPUCreditBalance` dropped from `249.2` (`03:36 CET`) → `202.0` → `162.3` → `122.3` → `82.3` → `44.0` → **`26.4`** (`09:32 CET`) under sustained `52.8 %` CPU.
- Fix: `DatabaseCpuCreditBalanceAlarm` (`CPUCreditBalance < 40`) & `DatabaseCpuSurplusCreditsAlarm` (`CPUSurplusCreditsCharged > 0`) in `alerts.yaml` + dashboard widget.

### 1.5 FinOps & Inventory Verification (`#185`, `#187`, `#191`, `#192`, `#193`, `#210`)
- `vega-v2-backfill`: `desiredCount = 0`, `runningCount = 0`.
- Manual RDS snapshots: **0** (`aws rds describe-db-snapshots --snapshot-type manual` empty).
- Orphaned `statarena-*` Lambda log groups / ECR repos: **0** (only `vega-v2-worker` ECR repo, latest image `157,722,111` bytes ≈ `150.4 MB`).
- `vega-v2-waf` (`us-east-1`): `Mode = Count` (`ApiLimit = 1500`, `AllLimit = 6000`).
- `/aws/lambda/vega-v2-api`: `47.7 MB` stored logs (14-day retention) → `LoggingConfig: {LogFormat: JSON, ApplicationLogLevel: INFO, SystemLogLevel: WARN}` drops ~60–75 % system lines while keeping raw JSON stdout (`GH204`).

---

## 2. Red-Before-Code Verification

All new tests were written and confirmed RED before any implementation edit:
1. `PYTHONPATH=backend:backend/tests python3 -m unittest -v test_vague3_infra_optimisations` → **11/11 FAILED** (`VAGUE3-1`..`11`).
2. `cd backend/api && node --test --test-name-pattern "GH148" test/edge-logs.test.mjs` → **1/1 FAILED** (query keys unsorted, tracking params retained).
3. `PYTHONPATH=backend:backend/tests VEGA_V2_ROLES_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55440/vega_v2_roles_test" python3 -m unittest -v test_roles.RolesTest.test_migration_task_sets_login_work_mem` → **1/1 FAILED** (`AssertionError: 'work_mem=16MB' not found in []`).

---

## 3. Green Verification & Rerun Commands

Disposable local PostgreSQL 18 container (`vega-pg-vague3`, port `55440`, `shared_preload_libraries=pg_stat_statements`, removed after run):

| Suite / Check | Exact Command | Result |
|---|---|---|
| Shell syntax | `bash -n infra/aws/deploy.sh && bash -n infra/aws/ci/secrets.sh` | **PASS** |
| Python infra & contracts (13 modules) | `PYTHONPATH=backend:backend/tests python3 -m unittest test_vague3_infra_optimisations test_alerts test_api_cache_behaviors test_api_security_headers test_api_geo_block test_api_capacity test_api_rate_limit test_cost_caps test_edge_logs test_deploy_grants test_deploy_state test_ci_zones test_panna_infra` | **147/147 OK** (`7.40 s`) |
| Node Read API edge tests | `cd backend/api && node --test test/edge-logs.test.mjs test/edge-ttl.test.mjs` | **13/13 PASS** (`1.66 s`, 1 DB-gated skipped) |
| Frontend build + Next.js bundle budgets | `cd dashboard && NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net bun run build` + budget script | **4/4 OK** (`total CSS gz`: `124,474 / 163,840 B`, `max CSS gz`: `18,791 / 32,768 B`, `max JS gz`: `74,279 / 112,640 B`, `total JS gz`: `982,742 / 1,310,720 B`) |
| PG 18 roles & live `SHOW work_mem` | `PYTHONPATH=backend:backend/tests VEGA_V2_ROLES_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55440/vega_v2_roles_test" python3 -m unittest -v test_roles` | **7/7 OK** (`3.10 s`) |
| PG 18 `pg_stat_statements` & `database.yaml` params | `DOCKER_HOST=... VEGA_V2_PG_CONTAINER=vega-pg-vague3 VEGA_V2_STATEMENTS_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55440/vega_v2_statements_test" python3 -m unittest -v test_statement_statistics` | **15/15 OK** (`32.83 s`) |
| Deploy E2E (`deploy.sh` + BuildKit + fake AWS) | `DOCKER_HOST=... VEGA_V2_DEPLOY_FLOW_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55440/vega_v2_deploy_flow_test" python3 -m unittest -v test_deploy_flow.DeployFlowTest.test_GH157_a_production_then_the_same_commit_again test_deploy_flow.DeployFlowTest.test_VI135_b_the_worker_alone_its_image_a_no_op_and_its_counts` | **2/2 OK** (`55.96 s`) |

*Unverified locally (verified by GitHub Actions CI `infra` job)*: `cfn-lint==1.43.0` and `shellcheck -S error` (not installed locally).
