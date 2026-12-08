"""Red-first tests for December 2026 AWS cost optimizations (FM-COST-1..4)."""
from __future__ import annotations

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

AWS_DIR = ROOT / "infra" / "aws"
RDS_AZ_SUBNET = "subnet-0233a9567335f56ce"


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class TestAwsCostOptimization(unittest.TestCase):
    def test_FM_COST_1_unsettled_finished_match_handoff_throttles_and_bypasses_on_revision_change(self):
        from vega.live.adapters import LiveAdapter
        from vega.live.broadcast import MemoryPublisher
        from vega.live.ingestor import DETAIL_VIEWS_REFRESH_INTERVAL, Ingestor
        from vega.live.store import INGESTOR, MemoryStore

        # 1. DETAIL_VIEWS_REFRESH_INTERVAL aligned with 60s scan cadence.
        self.assertGreaterEqual(DETAIL_VIEWS_REFRESH_INTERVAL, 60.0)

        # 2. Unsettled finished match (core_complete_at is None) MUST throttle hand_over to <= 1/30s
        #    instead of firing on every 0.5s tick (which caused 520k queries & 598k UpdateItems in 48h).
        sql_calls = [0]

        class CountingCur:
            def fetchone(self):
                return None

            def fetchall(self):
                return []

        class CountingConn:
            def execute(self, sql, params=None):
                sql_calls[0] += 1
                return CountingCur()

            def transaction(self):
                class _T:
                    def __enter__(self):
                        return self

                    def __exit__(self, *a):
                        return False

                return _T()

        class IdleAdapter(LiveAdapter):
            name = "pitchapi"
            provider = "pitchapi"

            def fixtures(self, start, end):
                return []

            def poll(self, fixture):
                return None

        kickoff = datetime(2026, 12, 6, 14, 0, tzinfo=timezone.utc)
        now_box = {"t": kickoff + timedelta(hours=2)}
        store = MemoryStore()
        store.lease(INGESTOR, "o1", (kickoff + timedelta(hours=4)).timestamp(), now_box["t"].timestamp())
        store.put_state(
            {
                "match": "m_unsettled",
                "match_id": 42,
                "provider": "pitchapi",
                "provider_match": "m_unsettled",
                "home_name": "H",
                "away_name": "A",
                "home_team": "t_1",
                "away_team": "t_2",
                "kickoff_at": _iso(kickoff),
                "status": "finished",
                "live_finalized": True,
                "core_complete_at": None,
                "core_families": [],
                "revision": 10,
                "expires_at": int((kickoff + timedelta(hours=48)).timestamp()),
            }
        )

        orig_lease = store.lease
        lease_calls = [0]

        def counting_lease(*a, **kw):
            lease_calls[0] += 1
            return orig_lease(*a, **kw)

        store.lease = counting_lease
        ing = Ingestor(CountingConn(), IdleAdapter(), store, MemoryPublisher(), clock=lambda: now_box["t"], owner="o1")

        # 12 ticks over 55 seconds (every 5s) -> MUST trigger at most 2 hand_over attempts (t=0s and t=30s)
        for sec in range(0, 60, 5):
            now_box["t"] = kickoff + timedelta(hours=2, seconds=sec)
            ing.hand_over(store.get_state("m_unsettled"), now_box["t"])
        self.assertLessEqual(
            lease_calls[0],
            2,
            f"unsettled finished match hand_over must throttle to <=1/30s (got {lease_calls[0]} lease UpdateItems)",
        )
        self.assertLessEqual(
            sql_calls[0],
            4,
            f"unsettled finished match hand_over must throttle SQL calls (got {sql_calls[0]})",
        )

        # Revision bump (e.g., late frame or finalize) MUST bypass throttle immediately!
        prev_leases = lease_calls[0]
        st = store.get_state("m_unsettled")
        st["revision"] = 11
        store.put_state(st)
        now_box["t"] = kickoff + timedelta(hours=2, seconds=56)
        ing.hand_over(store.get_state("m_unsettled"), now_box["t"])
        self.assertGreater(lease_calls[0], prev_leases, "revision change must bypass hand_over throttle immediately")

    def test_FM_COST_2_ecs_tasks_pinned_to_rds_az_subnet(self):
        worker_yaml = (AWS_DIR / "worker.yaml").read_text()
        live_yaml = (AWS_DIR / "live.yaml").read_text()
        deploy_sh = (AWS_DIR / "deploy.sh").read_text()
        database_yaml = (AWS_DIR / "database.yaml").read_text()

        # Worker, DailyTask, PannaSchedule, LiveSchedule, and deploy.sh one-off tasks pinned to us-east-2a subnet
        self.assertIn(f"Value: '{RDS_AZ_SUBNET}'", worker_yaml)
        self.assertNotIn("subnet-04c9af303f55d9718", worker_yaml)
        self.assertNotIn("subnet-0e72516f361932c15", worker_yaml)
        self.assertNotIn("subnet-04c9af303f55d9718", live_yaml)
        self.assertNotIn("subnet-0e72516f361932c15", live_yaml)
        self.assertIn(f"Subnets: [{RDS_AZ_SUBNET}]", live_yaml)
        self.assertIn(f"SUBNETS={RDS_AZ_SUBNET}\n", deploy_sh)

        # RDS DBSubnetGroup MUST remain multi-AZ (>=2 subnets required by AWS RDS)
        self.assertIn("subnet-04c9af303f55d9718", database_yaml)
        self.assertIn(RDS_AZ_SUBNET, database_yaml)

    def test_FM_COST_3_rds_backup_retention_reduced_to_2_days(self):
        database_yaml = (AWS_DIR / "database.yaml").read_text()
        self.assertIn("BackupRetentionPeriod: 2", database_yaml)
        self.assertNotIn("BackupRetentionPeriod: 7", database_yaml)

    def test_FM_COST_4_fargate_spot_capacity_provider_and_daily_fallback(self):
        from vega import worker as worker_mod

        roles_yaml = (AWS_DIR / "deploy-roles.yaml").read_text()
        worker_yaml = (AWS_DIR / "worker.yaml").read_text()

        self.assertIn("ecs:PutClusterCapacityProviders", roles_yaml)
        self.assertIn("CapacityProviders: [FARGATE, FARGATE_SPOT]", worker_yaml)
        self.assertIn("VEGA_DAILY_CAPACITY_PROVIDER", worker_yaml)
        self.assertIn("FARGATE_SPOT", worker_yaml)

        # EcsDailyDispatcher with capacity_provider="FARGATE_SPOT":
        # 1) tries FARGATE_SPOT first (without launchType)
        # 2) falls back in the same tick to on-demand FARGATE when Spot returns capacity failure
        run_calls = []

        class FakeEcs:
            def __init__(self, responses):
                self._resps = list(responses)

            def list_tasks(self, **kw):
                return {"taskArns": []}

            def run_task(self, **kw):
                run_calls.append(kw)
                return self._resps.pop(0)

        class FakeWorker:
            conn = None
            calc_conn = None

            def clock(self):
                return datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)

        # Spot succeeds directly
        ecs_ok = FakeEcs([{"tasks": [{"taskArn": "arn:spot"}], "failures": []}])
        disp = worker_mod.EcsDailyDispatcher(
            cluster="vega-v2",
            task_definition="vega-v2-daily:1",
            subnets=(RDS_AZ_SUBNET,),
            security_groups=("sg-1",),
            clock=lambda: 1000.0,
            ecs_client=ecs_ok,
            due_check=lambda c, cc, t, check_sources=True: ["due_seasons"],
            capacity_provider="FARGATE_SPOT",
        )
        self.assertEqual(disp.tick(FakeWorker(), force=True), "launched")
        self.assertEqual(len(run_calls), 1)
        self.assertNotIn("launchType", run_calls[0])
        self.assertEqual(
            run_calls[0]["capacityProviderStrategy"],
            [{"capacityProvider": "FARGATE_SPOT", "weight": 1}],
        )

        # Spot capacity failure -> immediate same-tick fallback to on-demand FARGATE
        run_calls.clear()
        ecs_fb = FakeEcs(
            [
                {"tasks": [], "failures": [{"reason": "CAPACITY"}]},
                {"tasks": [{"taskArn": "arn:ondemand"}], "failures": []},
            ]
        )
        disp_fb = worker_mod.EcsDailyDispatcher(
            cluster="vega-v2",
            task_definition="vega-v2-daily:1",
            subnets=(RDS_AZ_SUBNET,),
            security_groups=("sg-1",),
            clock=lambda: 1000.0,
            ecs_client=ecs_fb,
            due_check=lambda c, cc, t, check_sources=True: ["due_seasons"],
            capacity_provider="FARGATE_SPOT",
        )
        self.assertEqual(disp_fb.tick(FakeWorker(), force=True), "launched")
        self.assertEqual(len(run_calls), 2)
        self.assertEqual(
            run_calls[0]["capacityProviderStrategy"],
            [{"capacityProvider": "FARGATE_SPOT", "weight": 1}],
        )
        self.assertEqual(run_calls[1]["launchType"], "FARGATE")
        self.assertNotIn("capacityProviderStrategy", run_calls[1])


if __name__ == "__main__":
    unittest.main()
