# RDS swap alarm verification (Vega-Sport #364 / VI-195)

## Live CloudWatch forensics (20 Nov – 4 Dec 2026, `us-east-2`)

Direct inspection of AWS CloudWatch (`describe-alarm-history` and 1-minute `AWS/RDS` `SwapUsage`, `FreeableMemory`, `ReadLatency`, `CPUCreditBalance` — `21,083` 1-minute samples across 14.6 days) established three root causes behind the daily alert flood on `vega-v2-db-high-swap`:

1. **Primary source of inbox flood (`76%` of non-init SNS notifications on Dec 2–4)**:
   - `vega-v2-db-high-swap` fired **47 state transitions in 3 days** (`20` on Dec 2, `12` on Dec 3, `15` on Dec 4 before 17:00 CET) after being created in PR #343 (`2026-12-01T14:01:27 CET`).
   - Exact 1-minute CloudWatch replay of the live rule (`Period=300`, `3/3`, `> 256 MiB`) reproduces live AWS transition counts with 100% fidelity (`20 / 12 / 15` on Dec 2–4; `159` transitions over 14.6 days).
2. **Threshold `256 MiB` sits inside `db.t4g.medium`'s normal operating envelope**:
   - Across 14.6 days (`4,224` five-minute windows, including calm production days Nov 23–28 with `ReadLatency <= 1.18 ms` and `CPUCreditBalance > 317`), `SwapUsage` has `p50 = 151.9 MiB`, `p90 = 243.5 MiB`, `p95 = 295.1 MiB`, `p98 = 387.6 MiB`, `p99 = 483.3 MiB`.
   - Meanwhile, `FreeableMemory` stayed between `1,192` and `2,000 MiB` on calm and Dec 2–4 days (standard Linux `vm.swappiness` paging inactive anonymous pages to keep hot file page cache on a 4 GiB instance with 1 GiB `shared_buffers`).
   - Even on calm days (Nov 23–24), the `256 MiB / 3×5m` rule would have sent `14–18` emails/day (`36` emails across Nov 23–28).
3. **Modulo-5 sliding-window phase flapping (and why `3 of 4 × 5m @ 256 MiB` makes it worse)**:
   - CloudWatch evaluates standard-resolution alarms **every minute** on sliding buckets of size `Period`.
   - On Dec 2 (`06:57`, `07:02`, `07:07 CET`), the **exact same single 5-minute bucket** (`05:52:00 UTC`, `224 MiB`) caused **3 separate `ALARM -> OK` and 3 `OK -> ALARM` transitions in 12 minutes** as the 5-minute bucket boundaries shifted modulo 5.
   - Replaying the draft PR #365 rule (`Period=300`, `3/4`, `> 256 MiB`) on the real 1-minute dataset **increases** notifications by **+48%** over 14.6 days (`159 -> 235` emails) and **+30%** on Dec 2–4 (`47 -> 61` emails, including **33 emails in a single morning on Dec 4**), because `3/4` lowers the entry bar while preserving modulo-5 sliding phase oscillation near `256 MiB`.

### Live 14.6-day replay comparison (`21,083` 1-minute production samples)

| Configuration | 14.6-day emails | Calm days (Nov 23–28) | GH #340 storm (Nov 30) | Heavy DB work (Dec 2–4) | Max emails / day |
| --- | ---: | ---: | ---: | ---: | ---: |
| Previous (`Period=300`, `3/3`, `> 256 MiB`) | 159 | 36 | 19 (10 ALARM flaps) | 47 (`20 / 12 / 15`) | 30 |
| Draft PR #365 (`Period=300`, `3/4`, `> 256 MiB`) | 235 | 46 | 35 (18 ALARM flaps) | 61 (`14 / 14 / 33`) | 44 |
| **New (`Period=3600`, `1/1`, `> 512 MiB`)** | **6** | **0** | **4** (`2 ALARM / 2 OK`) | **2** (`0 / 2 / 0`) | **4** |

- Daily max 60-minute rolling average across calm days (Nov 20–29): `211.7 – 331.4 MiB` (`+180 to +300 MiB` headroom below `512 MiB`).
- Daily max 60-minute rolling average on Dec 2 (`360.8 MiB`) and Dec 4 (`264.5 MiB`): **0 emails**.
- Real sustained high-swap episodes — Nov 30 GH #340 storm (`558.9 MiB` 60m avg, `1,206 MiB` peak) and Dec 3 40-minute `800+ MiB` surge (`642.3 MiB` 60m avg) — are both detected cleanly.

## Failure modes and inputs (specified before template edit)

All scenarios below are evaluated with an exact **1-minute CloudWatch sliding-window evaluator** (`Period = 3600`, `EvaluationPeriods = 1`, `DatapointsToAlarm = 1`, `Threshold = 536870912` bytes / `512 MiB`, `Statistic = Average`, `ComparisonOperator = GreaterThanThreshold`). Every scenario opens on a 120-minute calm baseline at `150 MiB`.

| ID | Failure mode / input (1-minute `SwapUsage`) | Previous (`3/3 × 5m > 256`) | Draft PR #365 (`3/4 × 5m > 256`) | Expected (`1/1 × 60m > 512`) |
| --- | --- | --- | --- | --- |
| **FM-1** | Routine `db.t4g.medium` oscillation (`240–350 MiB` for 2h, then `150 MiB`) | `ALARM, OK` (flaps) | `ALARM, OK` (flaps) | `[]` (0 emails) |
| **FM-2** | Modulo-5 phase flapping around `256 MiB` (`300–420 MiB` with brief 5-min dip to `224 MiB`, Dec 2/4 pattern) | Multiple `ALARM/OK` flaps | Multiple `ALARM/OK` flaps | `[]` (0 emails) |
| **FM-3** | Transient heavy batch spike (`850 MiB` for 30 min, then `150 MiB`) | `ALARM, OK` | `ALARM, OK` | `[]` (0 emails) |
| **FM-4** | Sustained chronic pressure (`600 MiB` for 65 min, 10-min dip to `200 MiB`, `600 MiB` for 30 min; also `900 MiB` variant) | Flaps on dip | Flaps on 10-min dip | `["ALARM", "OK"]` (1 alert, 1 recovery) |
| **FM-5** | Catastrophic GH #340 storm (`1,264 MiB` for 60 min, then `150 MiB`) | `ALARM, OK` | `ALARM, OK` | `["ALARM", "OK"]` with detection latency `<= 20 min` |
| **FM-6** | Recovery followed by a second distinct incident (`900 MiB` × 45m, `150 MiB` × 120m, `900 MiB` × 45m, `150 MiB` × 120m) | `["ALARM", "OK", "ALARM", "OK"]` | `["ALARM", "OK", "ALARM", "OK"]` | `["ALARM", "OK", "ALARM", "OK"]` |
| **FM-7** | Exact threshold boundary (`512 MiB` × 60m vs `512 MiB + 1 B` × 60m) | Fires on both | Fires on both | `[]` at exact `512 MiB`; `["ALARM"]` at `512 MiB + 1 B` |
| **FM-8** | Slow noisy ramp (`100 -> 700 -> 100 MiB` over 4h with `±35 MiB` 1-min jitter) | Flaps near 256 | Flaps near 256 | `["ALARM", "OK"]` (2 transitions total) |
| **FM-9** | Alarm contract & isolation (`DatabaseHighSwapAlarm` logical ID, `AlarmActions`/`OKActions`, `DatabaseLowMemoryAlarm` untouched) | Preserved | Preserved | Preserved |

## Reproduction and results

Run from the repository root (or isolated worktree `/Users/lemonnierhugo/Agents/worktrees/vega-vi195-alerts`) with Python 3.14, Node 24, `backend/api` dependencies, and `cfn-lint` (`uvx cfn-lint` 1.61.0):

```sh
npm ci --prefix backend/api
CI=true PYTHONPATH=backend:backend/tests python3 -m unittest -v \
  test_alerts test_deploy_grants test_vague3_infra_optimisations test_panna_infra
CI=true PYTHONPATH=backend:backend/tests python3 -m unittest -v \
  test_alerts test_deploy_grants test_vague3_infra_optimisations test_panna_infra \
  test_ci_zones test_deploy_ci_guard test_deploy_state test_cost_caps \
  test_api_capacity test_account_capacity test_account_deploy
uvx cfn-lint --regions us-east-2 -- infra/aws/*.yaml
uvx cfn-lint --regions us-east-1 -- infra/aws/alerts-edge.yaml
```

### Observed results (4 Dec 2026)

- **RED before template change** (on draft PR #365 `3/4 × 5m > 256 MiB` rebased onto `origin/main@3c8d5076`): `test_alerts` ran 39 tests and **FAILED (failures=10)** — `FM-1` (240–350 MiB oscillation), `FM-2` (modulo-5 phase dip), `FM-3` (20m/30m batch at 850 MiB), `FM-4` (sustained 600 MiB and 900 MiB with 10m dip both emitted **8 emails** `['ALARM', 'OK', 'ALARM', 'OK', 'ALARM', 'OK', 'ALARM', 'OK']` instead of `['ALARM', 'OK']`), `FM-7` (threshold boundary), and `test_GH340_database_swap_usage_alarm_and_dashboard_metric`.
- **GREEN after template change** (`Period: 3600`, `EvaluationPeriods: 1`, `DatapointsToAlarm: 1`, `Threshold: 536870912` / `512 MiB`):
  - Targeted 4 suites (`test_alerts`, `test_deploy_grants`, `test_vague3_infra_optimisations`, `test_panna_infra`): **72/72 PASS** (`6.495 s`, `0` skipped, `CI=true`).
  - Expanded 11 infra/alert/deploy/CI suites: **171/171 PASS** (`160.560 s`, `0` skipped, `CI=true`).
  - `uvx cfn-lint` (`1.61.0`): **0 errors / 0 warnings** across all `infra/aws/*.yaml` in `us-east-2` and `infra/aws/alerts-edge.yaml` in `us-east-1`.
- **Remaining production verification (post-deploy)**: deploy `components=alerts` (via GitHub Actions `Deploy` after PR #365 merges into `main`) and verify `aws cloudwatch describe-alarms --region us-east-2 --alarm-names vega-v2-db-high-swap` reports `Period=3600`, `EvaluationPeriods=1`, `DatapointsToAlarm=1`, `Threshold=536870912`, and `StateValue=OK`.
