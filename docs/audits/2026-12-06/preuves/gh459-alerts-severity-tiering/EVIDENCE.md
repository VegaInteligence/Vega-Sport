# CloudWatch alert severity tiering verification (Vega-Sport #459)

## Context & user decision (6 Dec 2026)

Follow-up to [Vega-Sport #450](https://github.com/VegaInteligence/Vega-Sport/issues/450) (Linear `VI-232`, merged in [PR #455](https://github.com/VegaInteligence/Vega-Sport/pull/455)):

- PR #455 eliminated CloudWatch modulo-5 sliding-window flapping across all 14 non-heartbeat multi-period `Period=300` alarms and retuned `vega-v2-live-stale-feed` to `5/5 × 60s > 300s`.
- Even without flapping, all 36 CloudWatch alarms still emailed both `ALARM` and `OK` transitions to the same personal inbox (`/vega/v2/alert-email`), mixing non-outage performance/capacity warnings with hard service outages.
- User decision (6 Dec 2026):
  1. **Critical alarms (27 total: 2 in `alerts-edge.yaml`, 25 in `alerts.yaml`)**: keep **`AlarmActions: [!Ref Topic]` and `OKActions: [!Ref Topic]`** (`ALARM` + `OK` emails via `vega-v2-alerts`).
  2. **Warning alarms (9 total, all in `alerts.yaml`)**: **CloudWatch Dashboard only** (omit `AlarmActions` and `OKActions`, zero email):
     - `vega-v2-api-p95`, `vega-v2-api-route-5xx`, `vega-v2-api-copies`
     - `vega-v2-db-high-swap`, `vega-v2-db-cpu-credits`, `vega-v2-db-cpu-surplus`
     - `vega-v2-worker-score-lag`, `vega-v2-worker-provider-deferrals`
     - `vega-v2-live-stale-feed`
  3. **CloudWatch Dashboard (`vega-v2`)**: split the alarm status section into two clear widgets (`Critical alarms (email)` and `Warning alarms (dashboard only)`).

*(Linear coordination note: the Linear MCP connector in this session is bound to `Inception_technology1`, not `Vega Inteligence`, so the Linear `VI` overlap check could not be run directly; coordination was performed against GitHub #450 / merged PR #455.)*

## Failure modes, edge cases, and expected outcomes (documented before tests & edits)

| ID | Failure mode / edge case | Before (on `origin/main@5447dd56`) | Expected after #459 |
|---|---|---|---|
| **FM-ST-1** | Warning alarms still attach `AlarmActions`/`OKActions` to SNS `Topic`, emailing personal inboxes on non-outage performance/capacity/diagnostic warnings (`api-p95`, `api-route-5xx`, `api-copies`, `db-high-swap`, `db-cpu-credits`, `db-cpu-surplus`, `worker-score-lag`, `worker-provider-deferrals`, `live-stale-feed`) | All 9 warning alarms send `ALARM` + `OK` to `[!Ref Topic]` | All 9 warning alarms omit `AlarmActions` and `OKActions` (`None`), zero email, and note `(dashboard only)` in `AlarmDescription` |
| **FM-ST-2** | VI-33 silent outage regression: a critical alarm or newly added alarm lacks `AlarmActions` or `OKActions` | Enforced for all 36 alarms indiscriminately | Fail-closed contract across all `infra/aws/*.yaml`: every alarm NOT in the explicit 9-alarm `WARNING_DASHBOARD_ONLY_ALARMS` allowlist MUST have `AlarmActions: [!Ref Topic]` and `OKActions: [!Ref Topic]` (27 critical alarms); no stale names in allowlist |
| **FM-ST-3** | Heartbeat (`TreatMissingData: breaching`) or Edge (`alerts-edge.yaml`, `us-east-1`, no dashboard) alarm accidentally demoted to warning-only | All critical | `WARNING_DASHBOARD_ONLY_ALARMS` is strictly disjoint from all 5 `breaching` heartbeats and both `alerts-edge.yaml` alarms |
| **FM-ST-4** | Warning alarm becomes invisible because it is omitted from the `vega-v2` CloudWatch Dashboard, or mixed indistinguishably with critical alarms, or conditional `!Sub` interpolation produces invalid JSON for any of the 16 `(Worker, Backfill, PannaSync, Live)` toggle combinations | Single undifferentiated `"Alarms"` widget (34 alarms) | Two distinct widgets — `"Critical alarms (email)"` (11–25 alarms) and `"Warning alarms (dashboard only)"` (6–9 alarms) — forming an exact disjoint partition of all 34 `alerts.yaml` alarms with valid JSON across all 16 toggle combinations |
| **FM-ST-5** | Silencing emails breaks CloudWatch alarm state evaluation (e.g., setting `ActionsEnabled: false` or altering GH #364 / GH #450 anti-flap windows/thresholds) | All 36 alarms evaluate normally | None of the 9 warning alarms set `ActionsEnabled: false` or empty list `[]`; all preserve `TreatMissingData: notBreaching` and pass every GH #364 / GH #450 sliding-window state-transition test |
| **FM-ST-6** | CloudFormation update hazards: logical ID / `AlarmName` renames, new IAM permissions (`DeployGrants` bump), or `cfn-lint` warnings blocking `components=alerts` standalone deploy | Clean | Zero logical ID renames, zero `AlarmName` renames, zero new IAM permissions (`test_deploy_grants` passes unchanged), `cfn-lint` 0 errors / 0 warnings for `us-east-2` and `us-east-1` |
| **FM-ST-7** | Documentation drift: `infra/aws/README.md` still states every alarm sends email | Claims every alarm emails `vega-v2-alerts` | `infra/aws/README.md` documents the Critical (email `ALARM` + `OK`) vs Warning (dashboard only) split and labels each alarm's tier |

## Reproduction and results

Run from the repository root (or isolated worktree `/home/romai/Agents/worktrees/vega-gh459-alerts-severity`) with Python 3.12+ (with `psycopg` and `pyarrow`), Node 22+, `backend/api` dependencies, and `cfn-lint`:

```sh
npm ci --prefix backend/api --no-audit --no-fund
CI=true PYTHONPATH=backend:backend/tests python3 -m unittest -v \
  test_alerts test_deploy_grants test_vague3_infra_optimisations test_panna_infra
CI=true PYTHONPATH=backend:backend/tests python3 -m unittest \
  test_alerts test_deploy_grants test_vague3_infra_optimisations test_panna_infra \
  test_ci_zones test_deploy_ci_guard test_deploy_state test_cost_caps \
  test_api_capacity test_account_capacity test_account_deploy
cfn-lint --regions us-east-2 -- infra/aws/*.yaml
cfn-lint --regions us-east-1 -- infra/aws/alerts-edge.yaml
```

### Observed results (6 Dec 2026)

- **RED before template edits** (against unmodified `origin/main@5447dd56a5`):
  - `CI=true PYTHONPATH=backend:backend/tests python3 -m unittest -v test_alerts test_vague3_infra_optimisations`: ran `66` tests and **FAILED (failures=24)**:
    - `test_every_alarm_notifies_its_topic_of_alarm_and_ok`: 9 subTest failures (all 9 warning alarms still had `AlarmActions`/`OKActions: [!Ref Topic]`).
    - `test_GH459_a_warning_alarms_omit_sns_actions_and_note_dashboard_only`: 9 subTest failures (all 9 warning alarms still had SNS actions and lacked `dashboard only`).
    - `test_GH459_d_dashboard_partitions_all_alerts_yaml_alarms_by_severity` & `test_GH204_a_the_dashboard`: failed on single undifferentiated `"Alarms"` widget.
    - `test_GH459_e_readme_documents_critical_and_warning_tiers`: failed because `infra/aws/README.md` still documented all alarms as emailing `vega-v2-alerts`.
    - `test_GH340_database_swap_usage_alarm_and_dashboard_metric` & `test_VAGUE3_4_rds_cpu_credit_and_surplus_alarms_and_dashboard`: failed because `db-high-swap`, `db-cpu-credits`, and `db-cpu-surplus` still attached SNS actions.
- **GREEN after template & documentation edits**:
  - Targeted 4 suites (`test_alerts`, `test_deploy_grants`, `test_vague3_infra_optimisations`, `test_panna_infra`): **86/86 PASS** (`4.505 s`, `0` skipped, `CI=true`; `test_alerts` standalone: **53/53 PASS**).
  - Full 11 infra/alert/deploy/CI suites (unified pass with `psycopg` + `pyarrow`): **185/185 PASS** (`86.532 s`, `0` failures, `0` errors, `0` skipped).
  - `cfn-lint 1.43.0`: **0 errors / 0 warnings** across `infra/aws/*.yaml` (`us-east-2`) and `infra/aws/alerts-edge.yaml` (`us-east-1`).
- **Not yet verified**:
  - GitHub Actions full PR CI workflow (runs on PR open, including Python 3.14 and PG18 suites).
  - Live AWS post-deploy `cloudwatch describe-alarms` check (pending PR merge to `main` and `Deploy` workflow `components=alerts`).
