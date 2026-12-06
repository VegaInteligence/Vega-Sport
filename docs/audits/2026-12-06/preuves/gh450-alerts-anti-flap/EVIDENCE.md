# CloudWatch anti-flap & live freshness tuning verification (Vega-Sport #450 / VI-232)

## Live CloudWatch forensics (29 Nov – 6 Dec 2026, `us-east-2` & `us-east-1`)

After GH #364 (VI-195) fixed `vega-v2-db-high-swap`, AWS SNS (`Vega alerts <no-reply@sns.amazonaws.com>`) still delivered **~115 alert emails in 48 hours** (Dec 5–6, 2026: `40` on Saturday Dec 5, `75` on Sunday Dec 6 before 14:51 CET).

Direct inspection of AWS CloudWatch (`describe-alarm-history` and 1-minute metrics across 7 days, `242` `StateUpdate` events in `us-east-2` and `0` in `us-east-1`; `120` transitions in the 48h window Dec 4 16:45 UTC – Dec 6 13:51 UTC) established two systemic root causes:

1. **Matchday false-positive flood on `vega-v2-live-stale-feed` (`46` transitions in 48h; `38` on Saturday Dec 5 alone):**
   - Previous config: `Vega/Live MaxFreshnessAgeSeconds`, `Statistic: Maximum`, `Period: 60`, `EvaluationPeriods: 3`, `DatapointsToAlarm: 3`, `Threshold: 180`.
   - Across Sat Dec 5 matchday (`13:00–18:00 UTC`, `n = 300` active 1-min samples): `p50 = 154s`, `p75 = 224s`, `p90 = 275s`, `p95 = 302s`, `max = 383s`, breaching `> 180s` in `114 / 300` minutes (`38%`), producing **19 false ALARM/OK cycles (38 emails)** in a single Saturday.
   - Across the real Dec 4 live stall (`21:17–23:25 UTC`), `MaxFreshnessAgeSeconds` climbed monotonically (`232s -> 291s -> 351s -> ... -> 8,043s`).
   - Exact 7-day 1-minute replay (`5,577` minutes, `3,134` active in-play minutes): **`Period: 60`, `EvaluationPeriods: 5`, `DatapointsToAlarm: 5`, `Threshold: 300`** reduces transitions from **`46 -> 2`** (**0** false alarms on Sat Dec 5 and Sun Dec 6) while still detecting Dec 4's real stall at `21:20 UTC` (+4 min vs `21:16 UTC`, 5 min after crossing 300s). Because `Period = 60` equals CloudWatch's 1-minute evaluation cadence, there is zero modulo-P bucket aliasing.

2. **Modulo-5 CloudWatch sliding-window flapping on multi-period `Period: 300` alarms (`66` emails in 90 min on Dec 6 + ghost echoes on `worker-score-lag`):**
   - CloudWatch evaluates standard-resolution alarms (`Period >= 60`, `Period * EvaluationPeriods <= 86400`) **every 1 minute** on `EvaluationPeriods` disjoint sliding buckets of width `Period`. Any single dip or spike near a threshold is re-hit every 5 minutes as the bucket edges slide modulo 5, creating 1-minute `ALARM <-> OK` ping-pong storms:
     - **`vega-v2-api-p95`** (`6/6 x 300s p95 >= 3000ms`): **34 emails in 90 min** on Dec 6 (`13:15–14:42 CET`) during one continuous 2h DB overload (451s SQL migration for PR #434 + autovacuum + `vega_v2_calc` recomputes). Two single 5-min buckets (`12:18:00` at `2,900.6 ms` and `12:20:00` at `2,984.8 ms`) were re-hit 4–6 times each. Live AWS `get-metric-data` confirmed `Period: 1800` `p95` returns `StatusCode: Complete` with sustained `4,613–7,782 ms` throughout the incident (**`34 -> 2`** transitions) and also fixes false negatives on Nov 29/30 & Dec 1 real outages (`4,572–8,161 ms` 30m p95).
     - **`vega-v2-api-route-5xx`** (`3/3 x 300s MaxContributorValue >= 2`): **28 emails in 82 min** on Dec 6 (**58** in 7d). Live 1-min `get-insight-rule-report` replay proved `Period: 900, 1/1 >= 6` still produced `14` transitions and `>= 8` still produced `10`; **`Period: 900, 1/1 >= 10`** (verified `StatusCode: Complete` in AWS) reduces Dec 6 from **`28 -> 2`** transitions while catching every real 7d incident (`11-29T21:45 = 11`, `11-30T21:45..22:15 = 10/14/11`, `12-06T13:30 = 11`) and GH #220-scale failures (`133` errors/h) within minutes.
     - **`vega-v2-api-5xx`** (`2/2 x 300s Sum >= 10`): **4 emails in 8 min** on Dec 6 (**8** in 7d). Exact 7-day 1-min replay (`10,080` mins) proved `Period: 600, 1/1 >= 20` still gave `4` transitions on Dec 6, whereas **`Period: 900, 1/1 >= 25`** drops Dec 6 from **`4 -> 2`** and 7d from **`8 -> 6`** (exactly 2 emails per real incident: Nov 29, Nov 30, Dec 6).
     - **`vega-v2-worker-score-lag`** (`2/3 x 300s p95 >= 300s`): **8 ghost-echo emails** on Nov 29 & Nov 30 from two 2-minute spikes (`21:35–21:36` and `09:28–09:29`) split across adjacent 5-min buckets, echoing 5–10 minutes later (`21:41->21:42`, `21:46->21:47`; `09:34->09:35`, `09:44->09:45`). **`Period: 900, 1/1 p95 >= 300`** eliminates `2/3` modulo-5 echoes without hiding a slow stalled worker.
     - **`vega-v2-db-cpu-credits`** (`3/3 x 300s Minimum < 40`): RDS publishes `CPUCreditBalance` every 5 min (`2,016` pts in 7d). **`Period: 900, 1/1 Average < 40`** produces the exact same `10` transitions (5 real credit depletions) in 7d while smoothing single-sample boundary jitter.
     - All remaining non-heartbeat multi-period `Period: 300` alarms (`vega-v2-api-errors`, `vega-v2-api-throttles`, `vega-v2-api-slow`, `vega-v2-api-copies`, `vega-v2-db-low-memory`, `vega-v2-db-high-cpu`, `vega-v2-db-connections`, `vega-v2-live-read-errors`, and `us-east-1` `vega-v2-api-edge-5xx`) are converted to single rolling windows (`EvaluationPeriods: 1`, `DatapointsToAlarm: 1`) using burst-resistant statistics (`Sum`, `Average`, `p90`/`p95`, or guarded `Average` — never `Maximum`/`Minimum` over `Period >= 600`).

### Live 7-day / 48-hour replay summary

| Alarm | Live before (48h / 7d) | Proposed config | Live after (48h / 7d) |
| --- | ---: | --- | ---: |
| `vega-v2-live-stale-feed` | 46 / 47 | `P=60, 5/5, Maximum > 300` | **2 / 2** |
| `vega-v2-api-p95` | 34 / 34 | `P=1800, 1/1, p95 >= 3000` | **2 / 8** (catches 11-29/30, 12-01, 12-06 once each) |
| `vega-v2-api-route-5xx` | 28 / 58 | `P=900, 1/1, MaxContrib >= 10` | **2 / ~8** |
| `vega-v2-api-5xx` | 4 / 8 | `P=900, 1/1, Sum >= 25` | **2 / 6** |
| `vega-v2-db-cpu-credits` | 2 / 10 | `P=900, 1/1, Average < 40` | **2 / 10** |
| `vega-v2-worker-score-lag` | 0 / 8 (non-init) | `P=900, 1/1, p95 >= 300` | **0 modulo-5 echoes** |

## Failure modes and inputs (specified before template edit)

All scenarios below are verified via an exact **1-minute CloudWatch sliding-window evaluator** (`alarm_transitions_1m` in `backend/tests/test_alerts.py`) and structural contract guards across `infra/aws/alerts.yaml` and `infra/aws/alerts-edge.yaml`:

| ID | Failure mode / input (1-minute production-shaped series) | Previous template | Expected after fix |
| --- | --- | --- | --- |
| **FM-1** | `vega-v2-live-stale-feed`: Sat Dec 5 matchday waves (`150–383s` with 3-minute peaks at `310–383s` and repeated 4–10m waves at `190–295s`) | Flaps repeatedly (`>= 6` emails) | `[]` (0 emails) |
| **FM-2** | `vega-v2-live-stale-feed`: Real Dec 4 live stall (`120s -> 180s -> 240s -> 300s -> 360s -> ... -> 900s`, then recovery to `60s`) | `["ALARM", "OK"]` | `["ALARM", "OK"]` within `<= 6 min` of crossing `300s` |
| **FM-3** | `vega-v2-api-p95`: Sustained 60-minute degradation at `5,000–7,500 ms` with two single 5-min dips to `2,900 ms` (Dec 6 pattern) | Flaps modulo-5 (`>= 6` emails) | `["ALARM", "OK"]` (exactly 2 emails) |
| **FM-4** | `vega-v2-api-p95` & `vega-v2-api-slow`: Brief 1-minute latency spike (`6,000 ms` / `22,000 ms`) amid `400 ms` calm traffic (`< 5%` of 30m window / `< 10%` of 15m window), and sustained `22,000 ms` slowdown with a 5-min dip to `18,000 ms` | Flaps modulo-5 on mid-incident dip | `[]` on 1-min spike; `["ALARM", "OK"]` on sustained slowdown with dip |
| **FM-5** | `vega-v2-api-route-5xx`: Dec 6 sustained route 5xx wave (`1–2` errors/min with a 5-min dip to `0–1`, peaking at `12` in 15m) vs stray `1–2` errors/5m background noise | Flaps modulo-5 (`>= 6` emails on wave, fires on stray `2/5m`) | `[]` on stray noise (`<= 9` in 15m); `["ALARM", "OK"]` on sustained wave (`>= 10` in 15m) |
| **FM-6** | `vega-v2-api-5xx`: Dec 6 sustained 5xx burst (`2–3` errors/min with a 4-min lull at `0`) vs minor 10-error blip | Flaps modulo-5 (`4` emails on lull) | `[]` on minor blip (`< 25` in 15m); `["ALARM", "OK"]` on real outage (`>= 25` in 15m) |
| **FM-7** | `vega-v2-api-errors`, `vega-v2-api-throttles`, `vega-v2-live-read-errors`: Burst followed by calm, or sustained incident with a brief 3-min lull | `2/3 x 5m` ghost-echoes (`4` emails) or modulo-5 flaps | `["ALARM", "OK"]` (exactly 2 emails) |
| **FM-8** | `vega-v2-db-high-cpu`, `vega-v2-db-cpu-credits`, `vega-v2-db-low-memory`, `vega-v2-db-connections`, `vega-v2-api-copies`: Single 1–2 min spike does NOT alert (`Average`, never `Maximum`/`Minimum` over `Period >= 600`); sustained 15–30m breach with brief mid-incident dip alerts ONCE (`["ALARM", "OK"]`) | Modulo-5 flaps on mid-incident dip | `[]` on 2-min spike; `["ALARM", "OK"]` on sustained incident with dip |
| **FM-9** | `vega-v2-worker-score-lag`: 2-minute spike straddling a 5-min boundary (Nov 29/30 pattern) never produces modulo-5 ghost echoes (`<= 2` transitions, never `4`) | `4` emails (two 1-min ALARM/OK echoes 5m apart) | `<= 2` transitions (zero ghost echoes) |
| **FM-10** | Systemic anti-flap invariant across ALL alarms in `alerts.yaml` & `alerts-edge.yaml`: (a) every non-heartbeat (`TreatMissingData != breaching`) alarm with `Period > 60` MUST have `EvaluationPeriods == 1` and `DatapointsToAlarm == 1`; (b) no alarm with `Period >= 600` and `EvaluationPeriods == 1` may use `Maximum` or `Minimum`; (c) all logical IDs, `AlarmName`s, `AlarmActions: [!Ref Topic]`, `OKActions: [!Ref Topic]`, and Dashboard ARNs remain intact | Fails on 14 alarms (`EvaluationPeriods > 1` with `Period = 300`) | Passes across all 36 alarms (`34` in `alerts.yaml`, `2` in `alerts-edge.yaml`) |

## Reproduction and results

Run from the repository root (or isolated worktree `/Users/lemonnierhugo/Agents/worktrees/vega-gh450-alerts`) with Python 3.14, Node 24, `backend/api` dependencies, and `cfn-lint` (`uvx cfn-lint`):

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

### Observed results (6 Dec 2026)

- **RED before template edits** (against unmodified `origin/main@5ba28871` templates): `CI=true PYTHONPATH=backend:backend/tests python3 -m unittest -v test_alerts test_vague3_infra_optimisations` ran `61` tests and **FAILED (failures=28)**:
  - `test_GH450_a`: `['ALARM', 'OK', 'ALARM', 'OK', 'ALARM', 'OK'] != []` (6 false emails on Sat Dec 5 matchday waves).
  - `test_GH450_c`: `vega-v2-api-p95` flapped modulo-5 repeatedly (`['ALARM', 'OK', ... + 90 chars] != ['ALARM', 'OK']`).
  - `test_GH450_d`: `vega-v2-api-route-5xx` fired on stray 2-per-5m background noise (`['ALARM', 'OK'] != []`).
  - `test_GH450_e`: `vega-v2-api-5xx` flapped (`['ALARM', 'OK', 'ALARM', 'OK'] != ['ALARM', 'OK']`).
  - `test_GH450_f`: `vega-v2-api-errors` and `vega-v2-live-read-errors` ghost-echoed (`['ALARM', 'OK', 'ALARM', 'OK']`).
  - `test_GH450_g`: `vega-v2-db-high-cpu` missed sustained overload due to a 3-min dip (`[] != ['ALARM', 'OK']`).
  - `test_GH450_h`: `vega-v2-worker-score-lag` reproduced the Nov 29/30 4-email modulo-5 ghost echo (`['ALARM', 'OK', 'ALARM', 'OK']`).
  - `test_GH450_i`: flagged all 14 non-heartbeat multi-period `Period=300` alarms across `alerts.yaml` (13) and `alerts-edge.yaml` (1).
  - Contract assertions updated for GH #450 (`test_GH204_a_the_p95_alarm`, `test_GH204_a_the_route_alarm_reads_the_rule`, `test_GH348_live_ingestor_alarms_split_launch_crash_scheduler_and_freshness`, `test_no_alarm_sounds_on_a_handful_of_requests`, `test_GH364_i_the_low_memory_alarm_keeps_its_own_settings`, `test_VAGUE3_4_rds_cpu_credit_and_surplus_alarms_and_dashboard`).
- **GREEN after template edits**:
  - Targeted 4 suites (`test_alerts`, `test_deploy_grants`, `test_vague3_infra_optimisations`, `test_panna_infra`): **81/81 PASS** (`7.310 s`, `0` skipped, `CI=true`); `test_alerts` standalone after adding `vega-v2-api-slow` sub-check: **48/48 PASS** (`0.418 s`).
  - Expanded 11 infra/alert/deploy/CI suites: **179/180 PASS** (`140.109 s`) on first pass with 1 transient local `wrong AWS account` failure in `test_account_deploy.AccountDeployTest.test_GH220_s_the_last_step_checks_the_home_s_personal_read_through_the_distribution`; isolated rerun **1/1 PASS** (`4.519 s`). Full clean CI verification runs on GitHub Actions PR workflow.
  - `uvx cfn-lint` (`1.61.0`): **0 errors / 0 warnings** across all `infra/aws/*.yaml` (`us-east-2`) and `infra/aws/alerts-edge.yaml` (`us-east-1`).
- **Live AWS post-deploy verification**: *(pending PR merge, `main` CI green, and `Deploy` workflow `components=alerts`)*
