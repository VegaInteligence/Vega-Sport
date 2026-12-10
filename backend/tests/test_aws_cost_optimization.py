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
        from vega.live.ingestor import Ingestor
        from vega.live.store import INGESTOR, MemoryStore

        # Unsettled finished match (core_complete_at is None) MUST throttle hand_over to <= 1/30s
        # instead of firing on every 0.5s tick (which caused 520k queries & 598k UpdateItems in 48h).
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

    def test_FM_COST_5_worker_and_live_emf_alerts_mode_and_templates(self):
        import io
        import json
        import os
        from unittest.mock import patch

        from vega import worker as worker_mod
        from vega.live import ingestor as ingestor_mod

        worker_yaml = (AWS_DIR / "worker.yaml").read_text()
        live_yaml = (AWS_DIR / "live.yaml").read_text()

        # Templates must use VEGA_EMF_METRICS=alerts (<= 8 total custom metrics inside Free Tier)
        self.assertIn("{Name: VEGA_EMF_METRICS, Value: 'alerts'}", worker_yaml)
        self.assertNotIn("{Name: VEGA_EMF_METRICS, Value: '1'}", worker_yaml)
        self.assertIn("{Name: VEGA_EMF_METRICS, Value: 'alerts'}", live_yaml)
        self.assertNotIn("{Name: VEGA_EMF_METRICS, Value: '1'}", live_yaml)
        self.assertIn("{Name: VEGA_PANNA_RECENT_DAYS, Value: '60'}", worker_yaml)

        # Worker emit_metric under alerts mode: emits ONLY JobLagSeconds for Lane=score,
        # never StepDuration/JobsDone/other lanes, while keeping plain text log lines intact.
        with patch.dict(os.environ, {"VEGA_EMF_METRICS": "alerts"}):
            buf = io.StringIO()
            with patch("sys.stdout", buf):
                worker_mod.emit_metric("daily_once", 120.0, outcome="ok", jobs_done=5)
                worker_mod.emit_metric("run_one", 45.0, outcome="ok", lane="fixtures", lag_seconds=12.0)
                worker_mod.emit_metric("run_one", 32.0, outcome="ok", lane="score", lag_seconds=18.5, jobs_done=1)
            lines = [ln for ln in buf.getvalue().splitlines() if ln.strip()]
            text_lines = [ln for ln in lines if not ln.startswith("{")]
            json_lines = [json.loads(ln) for ln in lines if ln.startswith("{")]
            self.assertEqual(len(text_lines), 3)
            self.assertTrue(any("step=daily_once" in ln and "outcome=ok" in ln for ln in text_lines))
            self.assertEqual(len(json_lines), 1)
            emf = json_lines[0]
            self.assertEqual(emf["Lane"], "score")
            self.assertEqual(emf["JobLagSeconds"], 18.5)
            self.assertNotIn("StepDuration", emf)
            self.assertNotIn("JobsDone", emf)
            cw = emf["_aws"]["CloudWatchMetrics"][0]
            self.assertEqual(cw["Namespace"], "Vega/Worker")
            self.assertEqual(cw["Dimensions"], [["Lane"]])
            self.assertEqual([m["Name"] for m in cw["Metrics"]], ["JobLagSeconds"])

        # Diagnostic mode VEGA_EMF_METRICS=1 remains backwards-compatible for E2E tests
        with patch.dict(os.environ, {"VEGA_EMF_METRICS": "1"}):
            buf = io.StringIO()
            with patch("sys.stdout", buf):
                worker_mod.emit_metric("run_one", 32.0, outcome="ok", lane="score", lag_seconds=18.5, jobs_done=1)
            json_lines = [json.loads(ln) for ln in buf.getvalue().splitlines() if ln.startswith("{")]
            self.assertEqual(len(json_lines), 1)
            self.assertIn("StepDuration", json_lines[0])
            self.assertIn("JobLagSeconds", json_lines[0])
            self.assertIn("JobsDone", json_lines[0])

        # Live _emit_live_emf under alerts mode: emits ONLY MaxFreshnessAgeSeconds
        now_dt = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
        emitted = []
        ingestor_mod._emit_live_emf(
            {
                "ActiveSseStreams": (12, "Count"),
                "CommitToBroadcastMs": (85.0, "Milliseconds"),
            },
            now_dt,
            log=emitted.append,
            env={"VEGA_EMF_METRICS": "alerts"},
        )
        self.assertEqual(emitted, [], "non-alarmed live metrics must be suppressed under VEGA_EMF_METRICS=alerts")

        ingestor_mod._emit_live_emf(
            {
                "ActiveSseStreams": (12, "Count"),
                "MaxFreshnessAgeSeconds": (9, "Seconds"),
            },
            now_dt,
            log=emitted.append,
            env={"VEGA_EMF_METRICS": "alerts"},
        )
        self.assertEqual(len(emitted), 1)
        live_emf = json.loads(emitted[0])
        self.assertEqual(live_emf["MaxFreshnessAgeSeconds"], 9)
        self.assertNotIn("ActiveSseStreams", live_emf)
        self.assertEqual([m["Name"] for m in live_emf["_aws"]["CloudWatchMetrics"][0]["Metrics"]], ["MaxFreshnessAgeSeconds"])

        emitted_diag = []
        ingestor_mod._emit_live_emf(
            {"ActiveSseStreams": (12, "Count")},
            now_dt,
            log=emitted_diag.append,
            env={"VEGA_EMF_METRICS": "1"},
        )
        self.assertEqual(len(emitted_diag), 1)
        self.assertEqual(json.loads(emitted_diag[0])["ActiveSseStreams"], 12)

    def test_FM_COST_6_settled_and_unsettled_handoff_backoff(self):
        from vega.live.adapters import LiveAdapter
        from vega.live.broadcast import MemoryPublisher
        from vega.live.ingestor import (
            HANDOFF_CHECK_INTERVAL,
            Ingestor,
            SETTLED_HANDOFF_CHECK_INTERVAL,
            UNSETTLED_HANDOFF_FAST_CHECKS,
            UNSETTLED_HANDOFF_MAX_INTERVAL,
        )
        from vega.live.store import INGESTOR, MemoryStore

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
        now_box = {"t": kickoff + timedelta(hours=3)}
        store = MemoryStore()
        store.lease(INGESTOR, "o1", (kickoff + timedelta(hours=10)).timestamp(), now_box["t"].timestamp())

        # 1) Settled finished match (core_complete_at already set): throttled to 30 min (1800s)
        store.put_state(
            {
                "match": "m_settled",
                "match_id": 101,
                "provider": "pitchapi",
                "provider_match": "m_settled",
                "home_name": "H",
                "away_name": "A",
                "home_team": "t_1",
                "away_team": "t_2",
                "kickoff_at": _iso(kickoff),
                "status": "finished",
                "live_finalized": True,
                "core_complete_at": _iso(kickoff + timedelta(hours=2, minutes=10)),
                "core_families": ["match_summary", "events", "lineups", "team_stats", "player_stats"],
                "revision": 20,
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

        # Tick every 30s for 29 minutes -> only 1 check at t=0
        for sec in range(0, int(SETTLED_HANDOFF_CHECK_INTERVAL), 30):
            now_box["t"] = kickoff + timedelta(hours=3, seconds=sec)
            ing.hand_over(store.get_state("m_settled"), now_box["t"])
        self.assertEqual(lease_calls[0], 1, f"settled match must check once per {SETTLED_HANDOFF_CHECK_INTERVAL}s")
        sql_after_1 = sql_calls[0]

        # At t=1800s -> second check fires
        now_box["t"] = kickoff + timedelta(hours=3, seconds=int(SETTLED_HANDOFF_CHECK_INTERVAL))
        ing.hand_over(store.get_state("m_settled"), now_box["t"])
        self.assertEqual(lease_calls[0], 2)
        sql_after_2 = sql_calls[0]
        self.assertGreater(sql_after_2, sql_after_1)

        # Revision bump -> immediate bypass (even 5s later while match lease is still warm)
        st = store.get_state("m_settled")
        st["revision"] = int(st.get("revision", 0)) + 1
        store.put_state(st)
        now_box["t"] = kickoff + timedelta(hours=3, seconds=int(SETTLED_HANDOFF_CHECK_INTERVAL) + 5)
        ing.hand_over(store.get_state("m_settled"), now_box["t"])
        self.assertGreater(sql_calls[0], sql_after_2, "revision bump must bypass settled 30-min throttle immediately")

        # 2) Long-unsettled finished match: 30s for first UNSETTLED_HANDOFF_FAST_CHECKS checks,
        # then exponential backoff up to UNSETTLED_HANDOFF_MAX_INTERVAL (600s).
        lease_calls[0] = 0
        store.put_state(
            {
                "match": "m_stuck",
                "match_id": 102,
                "provider": "pitchapi",
                "provider_match": "m_stuck",
                "home_name": "H",
                "away_name": "A",
                "home_team": "t_1",
                "away_team": "t_2",
                "kickoff_at": _iso(kickoff),
                "status": "finished",
                "live_finalized": True,
                "core_complete_at": None,
                "core_families": [],
                "revision": 5,
                "expires_at": int((kickoff + timedelta(hours=48)).timestamp()),
            }
        )
        t_cur = kickoff + timedelta(hours=3)
        # First 10 checks succeed at 30s intervals
        for _ in range(UNSETTLED_HANDOFF_FAST_CHECKS):
            now_box["t"] = t_cur
            ing.hand_over(store.get_state("m_stuck"), now_box["t"])
            t_cur += timedelta(seconds=int(HANDOFF_CHECK_INTERVAL))
        self.assertEqual(lease_calls[0], UNSETTLED_HANDOFF_FAST_CHECKS)

        # Check #11 at +30s is now skipped because streak=10 backs off to 60s
        now_box["t"] = t_cur
        ing.hand_over(store.get_state("m_stuck"), now_box["t"])
        self.assertEqual(lease_calls[0], UNSETTLED_HANDOFF_FAST_CHECKS)

        # Simulate 2 full hours of 10s ticks -> capped at 600s backoff, so <= 18 more checks (not 240!)
        before_2h = lease_calls[0]
        for sec in range(0, 7200, 10):
            now_box["t"] = t_cur + timedelta(seconds=sec)
            ing.hand_over(store.get_state("m_stuck"), now_box["t"])
        checks_in_2h = lease_calls[0] - before_2h
        self.assertGreaterEqual(checks_in_2h, 10)
        self.assertLessEqual(checks_in_2h, int(7200 / UNSETTLED_HANDOFF_MAX_INTERVAL) + 6)

    def test_FM_COST_7_spot_run_task_exception_falls_back_to_ondemand(self):
        from vega import worker as worker_mod

        run_calls = []

        class RaisingSpotEcs:
            def list_tasks(self, **kw):
                return {"taskArns": []}

            def run_task(self, **kw):
                run_calls.append(kw)
                if "capacityProviderStrategy" in kw:
                    raise RuntimeError("ClientError: Capacity is unavailable at this time")
                return {"tasks": [{"taskArn": "arn:ondemand-after-exc"}], "failures": []}

        class FakeWorker:
            conn = None
            calc_conn = None

            def clock(self):
                return datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)

        disp = worker_mod.EcsDailyDispatcher(
            cluster="vega-v2",
            task_definition="vega-v2-daily:1",
            subnets=(RDS_AZ_SUBNET,),
            security_groups=("sg-1",),
            clock=lambda: 1000.0,
            ecs_client=RaisingSpotEcs(),
            due_check=lambda c, cc, t, check_sources=True: ["due_seasons"],
            capacity_provider="FARGATE_SPOT",
        )
        self.assertEqual(disp.tick(FakeWorker(), force=True), "launched")
        self.assertEqual(len(run_calls), 2)
        self.assertEqual(run_calls[0]["capacityProviderStrategy"], [{"capacityProvider": "FARGATE_SPOT", "weight": 1}])
        self.assertEqual(run_calls[1]["launchType"], "FARGATE")

    def test_FM_COST_8_panna_recent_days_cli_and_env_resolution(self):
        import os
        from unittest.mock import patch

        from vega.panna.__main__ import _resolve_recent_days

        with patch.dict(os.environ, {"VEGA_PANNA_RECENT_DAYS": "60"}, clear=False):
            self.assertEqual(_resolve_recent_days(None, mode="sync", force=False), 60)
            self.assertEqual(_resolve_recent_days(30, mode="sync", force=False), 30)
            self.assertIsNone(_resolve_recent_days(0, mode="sync", force=False))
            self.assertIsNone(_resolve_recent_days(None, mode="sync", force=True))
            self.assertIsNone(_resolve_recent_days(60, mode="sync", force=True))
            self.assertIsNone(_resolve_recent_days(None, mode="backfill", force=False))
            self.assertIsNone(_resolve_recent_days(60, mode="backfill", force=False))

        with patch.dict(os.environ, {"VEGA_PANNA_RECENT_DAYS": ""}, clear=False):
            self.assertIsNone(_resolve_recent_days(None, mode="sync", force=False))
            self.assertEqual(_resolve_recent_days(45, mode="sync", force=False), 45)

    def test_FM_COST_9_detail_views_uses_targeted_batch_get_item_not_full_scan(self):
        from vega.live.adapters import LiveAdapter
        from vega.live.broadcast import MemoryPublisher
        from vega.live.ingestor import Ingestor
        from vega.live.store import DynamoStore, MemoryStore, VIEW_PREFIX

        # 1) DynamoStore.detail_views(matches=...) MUST call batch_get_item (NEVER scan!),
        # return {} with 0 calls when matches=[], chunk >100 keys, retry UnprocessedKeys, and filter expired items.
        calls = {"scan": 0, "batch": []}

        class FakeDdb:
            def __init__(self, responses):
                self._resps = list(responses)

            def scan(self, **kw):
                calls["scan"] += 1
                return {"Items": []}

            def batch_get_item(self, **kw):
                calls["batch"].append(kw)
                return self._resps.pop(0)

        # Empty matches -> 0 DynamoDB calls
        empty_ddb = FakeDdb([])
        dstore_empty = DynamoStore({"state": "s", "events": "e", "stats": "st"}, client=empty_ddb)
        self.assertEqual(dstore_empty.detail_views(now=1000.0, matches=[]), {})
        self.assertEqual(calls["scan"], 0)
        self.assertEqual(calls["batch"], [])

        # Targeted matches with UnprocessedKeys retry + expired item filtered out
        fake_ddb = FakeDdb([
            {
                "Responses": {
                    "s": [
                        {
                            "match": {"S": f"{VIEW_PREFIX}m_live1"},
                            "target": {"S": "m_live1"},
                            "detail_viewed_at": {"N": "995"},
                            "expires_at": {"N": "1100"},
                        },
                        {
                            "match": {"S": f"{VIEW_PREFIX}m_expired"},
                            "target": {"S": "m_expired"},
                            "detail_viewed_at": {"N": "800"},
                            "expires_at": {"N": "950"},
                        },
                    ]
                },
                "UnprocessedKeys": {
                    "s": {"Keys": [{"match": {"S": f"{VIEW_PREFIX}m_live2"}}]}
                },
            },
            {
                "Responses": {
                    "s": [
                        {
                            "match": {"S": f"{VIEW_PREFIX}m_live2"},
                            "target": {"S": "m_live2"},
                            "detail_viewed_at": {"N": "998"},
                            "expires_at": {"N": "1120"},
                        }
                    ]
                },
                "UnprocessedKeys": {},
            },
        ])
        dstore = DynamoStore({"state": "s", "events": "e", "stats": "st"}, client=fake_ddb)
        got = dstore.detail_views(now=1000.0, matches=["m_live1", "m_expired", "m_live2", "m_live1"])
        self.assertEqual(got, {"m_live1": 995.0, "m_live2": 998.0})
        self.assertEqual(calls["scan"], 0, "targeted detail_views must NEVER call full-table Scan")
        self.assertEqual(len(calls["batch"]), 2, "must batch_get_item and retry UnprocessedKeys")
        # Deduplicated keys on first batch
        first_keys = [k["match"]["S"] for k in calls["batch"][0]["RequestItems"]["s"]["Keys"]]
        self.assertEqual(first_keys, [f"{VIEW_PREFIX}m_live1", f"{VIEW_PREFIX}m_expired", f"{VIEW_PREFIX}m_live2"])

        # 2) Ingestor._refresh_detail_views passes ONLY active non-finished/non-settled match keys
        seen_matches = []
        mem = MemoryStore()
        orig_dv = mem.detail_views

        def spy_dv(*, now=None, matches=None):
            seen_matches.append(None if matches is None else list(matches))
            return orig_dv(now=now, matches=matches)

        mem.detail_views = spy_dv

        class IdleAdapter(LiveAdapter):
            name = "pitchapi"
            provider = "pitchapi"
            def fixtures(self, start, end): return []
            def poll(self, fixture): return None

        now = datetime(2026, 12, 8, 17, 0, tzinfo=timezone.utc)
        mem.touch_detail_view("m_inplay", now=now.timestamp())
        mem.touch_detail_view("m_done", now=now.timestamp())
        ing = Ingestor(None, IdleAdapter(), mem, MemoryPublisher(), clock=lambda: now, owner="o1")
        ing._states_cache = {
            "m_inplay": {"match": "m_inplay", "status": "in_play", "expires_at": int(now.timestamp()) + 3600},
            "m_sched": {"match": "m_sched", "status": "scheduled", "expires_at": int(now.timestamp()) + 3600},
            "m_done": {"match": "m_done", "status": "finished", "core_complete_at": _iso(now), "expires_at": int(now.timestamp()) + 3600},
            "m_fin_unsettled": {"match": "m_fin_unsettled", "status": "finished", "expires_at": int(now.timestamp()) + 3600},
            "m_oos": {"match": "m_oos", "status": "in_play", "out_of_scope": True, "expires_at": int(now.timestamp()) + 3600},
        }
        ing._refresh_detail_views(now)
        self.assertEqual(len(seen_matches), 1)
        self.assertEqual(set(seen_matches[0]), {"m_inplay", "m_sched"})
        self.assertIn("detail_viewed_at", ing._states_cache["m_inplay"])
        self.assertNotIn("detail_viewed_at", ing._states_cache["m_done"])

        # 3) live.yaml IngestorRole MUST grant dynamodb:BatchGetItem
        live_yaml = (AWS_DIR / "live.yaml").read_text()
        self.assertIn("'dynamodb:BatchGetItem'", live_yaml)

    def test_FM_COST_10_live_schedules_and_worker_service_use_fargate_spot(self):
        live_yaml = (AWS_DIR / "live.yaml").read_text()
        worker_yaml = (AWS_DIR / "worker.yaml").read_text()

        # Both IngestorSchedule and RolloverSchedule in live.yaml must use FARGATE_SPOT with FARGATE fallback
        self.assertNotIn("LaunchType: FARGATE", live_yaml)
        self.assertGreaterEqual(live_yaml.count("CapacityProvider: FARGATE_SPOT"), 2)
        self.assertGreaterEqual(live_yaml.count("CapacityProvider: FARGATE,"), 2)

        # Worker Service in worker.yaml must use FARGATE_SPOT with FARGATE fallback
        service_blk = worker_yaml.split("\n  Service:\n", 1)[1].split("\n  BackfillService:\n", 1)[0]
        self.assertNotIn("LaunchType: FARGATE", service_blk)
        self.assertIn("CapacityProvider: FARGATE_SPOT", service_blk)
        self.assertIn("CapacityProvider: FARGATE,", service_blk)

    def test_FM_COST_11_lambda_api_and_account_pinned_to_rds_az_subnet(self):
        api_yaml = (AWS_DIR / "api.yaml").read_text()
        account_yaml = (AWS_DIR / "account.yaml").read_text()

        self.assertIn(f"SubnetIds: [{RDS_AZ_SUBNET}]", api_yaml)
        self.assertNotIn("subnet-04c9af303f55d9718", api_yaml)
        self.assertNotIn("subnet-0e72516f361932c15", api_yaml)

        self.assertIn(f"SubnetIds: [{RDS_AZ_SUBNET}]", account_yaml)
        self.assertNotIn("subnet-04c9af303f55d9718", account_yaml)
        self.assertNotIn("subnet-0e72516f361932c15", account_yaml)

    def test_FM_COST_12_deploy_sh_supports_ssm_waf_deploy_opt_out(self):
        deploy_sh = (AWS_DIR / "deploy.sh").read_text()
        self.assertIn("/vega/v2/waf-deploy", deploy_sh)
        self.assertIn("WAF_DEPLOY=off", deploy_sh)
        self.assertIn("waf_preflight", deploy_sh)
        # Keep original waf stack deploy line intact for backwards compatibility when WAF_DEPLOY=on
        self.assertIn("stack vega-v2-waf waf.yaml --region us-east-1", deploy_sh)


if __name__ == "__main__":
    unittest.main()
