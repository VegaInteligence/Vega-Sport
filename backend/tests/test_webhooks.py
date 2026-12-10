"""Unit tests for PitchAPI webhook worker consumer, job accelerator, and CLI (no DB required)."""

from contextlib import contextmanager
from datetime import datetime, timezone
import io
import json
import unittest
from unittest.mock import MagicMock, patch

from vega import jobs, open_matchday_restore, webhooks
from vega.worker import Worker


class _FakeResult:
    def __init__(self, row=None):
        self._row = row

    def fetchone(self):
        return self._row

    def fetchall(self):
        return []


class _FakeConn:
    def __init__(self, responses=None):
        self.responses = list(responses or [])
        self.executed = []
        self.tx_count = 0

    @contextmanager
    def transaction(self):
        self.tx_count += 1
        yield

    def execute(self, sql, params=None):
        self.executed.append((sql, params))
        row = self.responses.pop(0) if self.responses else None
        return _FakeResult(row)


class _FakeResourceNotFound(Exception):
    def __init__(self):
        super().__init__("Requested resource not found")
        self.response = {"Error": {"Code": "ResourceNotFoundException"}}


class WebhookConsumerTests(unittest.TestCase):
    def test_resolve_match_id_rejects_invalid_key_before_query(self):
        conn = _FakeConn([(42,)])
        self.assertIsNone(webhooks.resolve_match_id(conn, "bad_key"))
        self.assertIsNone(webhooks.resolve_match_id(conn, None))
        self.assertEqual(conn.executed, [])

        self.assertEqual(webhooks.resolve_match_id(conn, "m_08LEIz"), 42)
        self.assertEqual(len(conn.executed), 1)
        self.assertEqual(conn.executed[0][1], ("m_08LEIz",))

    def test_process_event_match_finished_wakes_watch_and_accelerates_summary(self):
        now = datetime(2026, 12, 7, 18, 0, tzinfo=timezone.utc)
        conn = _FakeConn([(101,)])
        with patch.object(jobs, "enqueue_or_accelerate", return_value=7) as accel:
            outcome = webhooks.process_event(
                conn,
                {"event_id": "evt_1", "event_type": "match.finished", "match_key": "m_08LEIz"},
                now=now,
            )
        self.assertEqual(outcome, "woke_summary")
        self.assertEqual(len(conn.executed), 2)
        self.assertIn("UPDATE ops.match_watch", conn.executed[1][0])
        accel.assert_called_once_with(
            conn,
            "score",
            "summary",
            entity_type="match",
            entity_id=101,
            run_after=now,
            priority=webhooks.WEBHOOK_PRIORITY,
        )

    def test_process_event_match_status_wakes_summary(self):
        now = datetime(2026, 12, 7, 18, 5, tzinfo=timezone.utc)
        conn = _FakeConn([(202,)])
        with patch.object(jobs, "enqueue_or_accelerate", return_value=9) as accel:
            outcome = webhooks.process_event(
                conn,
                {"event_id": "evt_2", "event_type": "match.status", "match_key": "m_AbC123"},
                now=now,
            )
        self.assertEqual(outcome, "woke_summary")
        accel.assert_called_once()

    def test_process_event_match_lineups_accelerates_lineups_only(self):
        now = datetime(2026, 12, 7, 17, 15, tzinfo=timezone.utc)
        conn = _FakeConn([(303,)])
        with patch.object(jobs, "enqueue_or_accelerate", return_value=11) as accel:
            outcome = webhooks.process_event(
                conn,
                {"event_id": "evt_3", "event_type": "match.lineups", "match_key": "m_9zK2Lp"},
                now=now,
            )
        self.assertEqual(outcome, "woke_lineups")
        # Only provider_ids lookup executed directly; match_watch untouched.
        self.assertEqual(len(conn.executed), 1)
        accel.assert_called_once_with(
            conn,
            "details",
            "lineups",
            entity_type="match",
            entity_id=303,
            run_after=now,
            priority=webhooks.WEBHOOK_PRIORITY,
        )

    def test_process_event_unknown_match_and_ignored_type(self):
        conn = _FakeConn([None])
        with patch.object(jobs, "enqueue_or_accelerate") as accel:
            self.assertEqual(
                webhooks.process_event(
                    conn, {"event_id": "evt_u", "event_type": "match.finished", "match_key": "m_08LEIz"}
                ),
                "unknown_match",
            )
            self.assertEqual(
                webhooks.process_event(
                    conn, {"event_id": "evt_i", "event_type": "export.completed", "match_key": "m_08LEIz"}
                ),
                "ignored_type",
            )
        accel.assert_not_called()

    def test_dynamo_queue_list_pending_and_missing_table(self):
        ddb = MagicMock()
        ddb.query.return_value = {
            "Items": [
                {
                    "event_id": {"S": "evt_1"},
                    "event_type": {"S": "match.finished"},
                    "match_key": {"S": "m_08LEIz"},
                    "created_at": {"S": "2026-12-07T18:00:00Z"},
                    "received_at": {"N": "1765000000123"},
                },
                {"event_id": {"S": "evt_missing_type"}},
            ]
        }
        queue = webhooks.DynamoWebhookQueue("vega-v2-live-webhooks", client=ddb)
        items = queue.list_pending(limit=25)
        self.assertEqual(
            items,
            [
                {
                    "event_id": "evt_1",
                    "event_type": "match.finished",
                    "match_key": "m_08LEIz",
                    "created_at": "2026-12-07T18:00:00Z",
                    "received_at": 1765000000123,
                }
            ],
        )

        # Missing table during staged deploy returns [] rather than crashing worker.
        ddb.query.side_effect = _FakeResourceNotFound()
        self.assertEqual(queue.list_pending(), [])

        # mark_done updates state='done' + processed_at ms
        now = datetime(2026, 12, 7, 18, 1, tzinfo=timezone.utc)
        queue.mark_done("evt_1", outcome="woke_summary", now=now)
        ddb.update_item.assert_called_once()
        kwargs = ddb.update_item.call_args.kwargs
        self.assertEqual(kwargs["TableName"], "vega-v2-live-webhooks")
        self.assertEqual(kwargs["Key"], {"event_id": {"S": "evt_1"}})
        self.assertEqual(kwargs["ExpressionAttributeValues"][":done"], {"S": "done"})
        self.assertEqual(kwargs["ExpressionAttributeValues"][":outcome"], {"S": "woke_summary"})

    def test_drain_runs_transactions_and_marks_each_event_done(self):
        now = datetime(2026, 12, 7, 18, 2, tzinfo=timezone.utc)
        conn = _FakeConn([(55,), None])
        queue = MagicMock()
        queue.list_pending.return_value = [
            {"event_id": "evt_a", "event_type": "match.lineups", "match_key": "m_08LEIz"},
            {"event_id": "evt_b", "event_type": "match.finished", "match_key": "m_9zK2Lp"},
        ]
        with patch.object(jobs, "enqueue_or_accelerate", return_value=1):
            counts = webhooks.drain(conn, queue, now=now, limit=10)
        self.assertEqual(dict(counts), {"woke_lineups": 1, "unknown_match": 1})
        self.assertEqual(conn.tx_count, 2)
        self.assertEqual(queue.mark_done.call_count, 2)
        queue.mark_done.assert_any_call("evt_a", outcome="woke_lineups", now=now)
        queue.mark_done.assert_any_call("evt_b", outcome="unknown_match", now=now)

    def test_enqueue_or_accelerate_updates_existing_pending_job(self):
        now = datetime(2026, 12, 7, 18, 3, tzinfo=timezone.utc)
        conn = _FakeConn([(88,)])
        with patch.object(jobs, "enqueue_or_revive", return_value=None):
            job_id = jobs.enqueue_or_accelerate(
                conn,
                "score",
                "summary",
                entity_type="match",
                entity_id=500,
                run_after=now,
                priority=25,
            )
        self.assertEqual(job_id, 88)
        sql, params = conn.executed[0]
        self.assertIn("LEAST(run_after, %s)", sql)
        self.assertIn("GREATEST(priority, %s)", sql)
        self.assertEqual(params, ("score", now, 25, now, "summary", "match", 500))

    def test_worker_drain_webhooks_isolates_errors_and_skips_backfill(self):
        store = MagicMock()
        store.conn = _FakeConn()
        client = MagicMock()
        queue = MagicMock()

        # Disabled when backfill is active
        w_bf = Worker(store, client, backfill=MagicMock(), webhook_queue=queue)
        self.assertEqual(dict(w_bf.drain_webhooks()), {})
        queue.list_pending.assert_not_called()

        # Error in queue is logged and swallowed so main worker loop stays up
        queue.list_pending.side_effect = RuntimeError("transient ddb error")
        w = Worker(store, client, webhook_queue=queue)
        with patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(dict(w.drain_webhooks()), {})


class WebhookManagementCliTests(unittest.TestCase):
    def test_client_validation_and_secret_redaction(self):
        with self.assertRaises(ValueError):
            webhooks.WebhookApiClient("not_a_key")

        api = webhooks.WebhookApiClient("pk_test_abc123")
        with self.assertRaises(ValueError):
            api.create(url="http://insecure.example.com/hooks")
        with self.assertRaises(ValueError):
            api.delete("../evil")
        with self.assertRaises(ValueError):
            api.redeliver("wh_123", "../evil")

        redacted = webhooks._redact_secret({"id": "wh_1", "secret": "whsec_supersecret", "nested": [{"secret": "x"}]})
        self.assertEqual(redacted["secret"], "<stored>")
        self.assertEqual(redacted["nested"][0]["secret"], "<stored>")
        self.assertNotIn("whsec_supersecret", json.dumps(redacted))

    def test_cli_register_stores_secret_in_ssm_without_printing_it(self):
        fake_api = MagicMock()
        fake_api.list.return_value = []
        fake_api.create.return_value = {
            "id": "wh_abc123",
            "url": "https://example.lambda-url.us-east-2.on.aws/hooks/events",
            "events": list(webhooks.DEFAULT_EVENTS),
            "active": True,
            "secret": "whsec_top_secret_value",
        }
        buf = io.StringIO()
        with (
            patch.object(webhooks, "_load_api_key", return_value="pk_live_abc123"),
            patch.object(webhooks, "WebhookApiClient", return_value=fake_api),
            patch.object(webhooks, "_put_ssm_secret") as put_ssm,
            patch("sys.stdout", buf),
        ):
            rc = webhooks.main(
                [
                    "register",
                    "--url",
                    "https://example.lambda-url.us-east-2.on.aws/hooks/events",
                    "--ssm-param",
                    "/vega/v2/pitchapi-webhook-secret",
                ]
            )
        self.assertEqual(rc, 0)
        put_ssm.assert_called_once_with(
            "/vega/v2/pitchapi-webhook-secret",
            "whsec_top_secret_value",
            region="us-east-2",
            keep_previous=False,
        )
        out = buf.getvalue()
        self.assertNotIn("whsec_top_secret_value", out)
        self.assertIn("<stored>", out)
        self.assertEqual(json.loads(out)["status"], "created")

    def test_walking_migration_registered_in_restore_schema_list(self):
        self.assertIn("220_physical_walking_read.sql", open_matchday_restore.REVIEWED_SCHEMAS)


if __name__ == "__main__":
    unittest.main()
