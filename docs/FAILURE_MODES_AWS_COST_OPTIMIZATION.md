# Failure Modes — AWS Cost Optimization (December 2026)

Cost Explorer + CloudWatch forensic audit on AWS account `361769570630` (Nov–Dec 2026, run rate ~$135/mo HT / ~$162/mo TTC) identified four concrete, non-user-facing waste mechanisms:

## FM-COST-1: Unthrottled `Ingestor.hand_over()` spin loop on unsettled finished matches
- **Observed evidence (Dec 5–6, 48h)**: `vega-v2-live-state` logged `1,636,838 GetItem`, `597,847 UpdateItem`, `9,625 Scan`; `vega-v2-live-events` logged `520,478 Query` (~$9.63/mo DynamoDB for 340 KB total data, plus RDS CPU/IO load).
- **Root cause**: `backend/vega/live/ingestor.py` only checked `self._handoff_next_check` (`HANDOFF_CHECK_INTERVAL = 30.0s`) inside `if state.get("core_complete_at"):`. Finished matches waiting for core reconciliation (`core_complete_at is None`, lasting 15 min – 6+ hours) fell through on every `0.5s` loop tick, firing 1 `UpdateItem` (`lease`), 3 `GetItem`s, 1 `Query` (`events`), and 1 Postgres `reconcile_locked()` query twice per second per match.
- **Expected outcome**:
  1. Throttle `hand_over()` to `HANDOFF_CHECK_INTERVAL` (30 s) for **both** unsettled (`core_complete_at is None`) and settled (`core_complete_at is not None`) finished matches.
  2. Immediately bypass throttle on: first check (`entry is None`), revision change (`state.get("revision") != last_rev`), pending funnel retry (`state.get("pending_handoff_funnel")`), or pending child expiry propagation.
  3. Align `DETAIL_VIEWS_REFRESH_INTERVAL = 60.0` with `STATE_REFRESH_INTERVAL = 60.0` (eliminating 75 % of redundant 221 KB table `Scan` calls).

## FM-COST-2: Cross-AZ ECS -> RDS data transfer (`USE2-DataTransfer-Regional-Bytes`)
- **Observed evidence**: `$1.07` in 7 days (`~$4.42/mo` HT). `vega-football-db-postgres` lives in `us-east-2a` (`subnet-0233a9567335f56ce`), whereas ECS services and scheduled tasks launch across all 3 AZs (`2a`, `2b`, `2c`), paying `$0.02/GB` inter-AZ transfer ~67 % of the time.
- **Expected outcome**: Pin ECS tasks (`worker.yaml` `Service`, `BackfillService`, `PannaDailySchedule`, `VEGA_DAILY_SUBNETS`; `live.yaml` `IngestorSchedule`, `RolloverSchedule`; `deploy.sh` `SUBNETS`) to `[subnet-0233a9567335f56ce]` (`us-east-2a`) while keeping `database.yaml` `DBSubnetGroup` and Lambda multi-AZ.

## FM-COST-3: Excess RDS backup storage (`USE2-RDS:ChargedBackupUsage`)
- **Observed evidence**: `$2.72` in 7 days (`~$11.24/mo` HT) with `0` manual snapshots; 7-day automated snapshot + WAL retention exceeds the 120 GB free backup tier.
- **Expected outcome**: Set `BackupRetentionPeriod: 2` in `infra/aws/database.yaml` (zero-downtime dynamic update preserving 48 h PITR + daily snapshots while keeping backup storage inside the 120 GB free quota).

## FM-COST-4: On-Demand Fargate on interruptible 1 vCPU / 4 GB batch tasks
- **Observed evidence**: ECS Fargate billed `$6.79` in 7 days (`~$28.08/mo` HT), of which only `~$7.80/mo` is the always-on worker (`0.25 vCPU / 1 GB`) and `~$20/mo` is on-demand `DailyTask` / `PannaSyncTask` (`1 vCPU / 4 GB`).
- **Expected outcome**:
  1. Grant `ecs:PutClusterCapacityProviders` in `infra/aws/deploy-roles.yaml` (deployed by account owner prior to CI/Deploy).
  2. Attach `CapacityProviders: [FARGATE, FARGATE_SPOT]` on `Cluster` in `infra/aws/worker.yaml`, configure `PannaDailySchedule` with `CapacityProviderStrategy` (`FARGATE_SPOT` weight 4, `FARGATE` weight 1), and pass `VEGA_DAILY_CAPACITY_PROVIDER: FARGATE_SPOT` to `WorkerTask` (keeping `BackfillService` untouched to prevent CFN service replacement).
  3. Update `EcsDailyDispatcher` in `backend/vega/worker.py` to launch with `FARGATE_SPOT` when configured and fall back automatically in the same tick to on-demand `FARGATE` on Spot capacity failure.
