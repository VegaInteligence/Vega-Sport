"""Single hosted PannaData queue runner. Source bytes stay in local scratch."""
from datetime import UTC, datetime, timedelta
from importlib.util import find_spec
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from urllib.parse import quote

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from panna import all_sources, registry, sources
from panna.db import Session
from daily import (
    ASSET, GIB, PORT, Stop, aws, await_tunnel, bridge, cli, close, dsn_from_ssm, emit,
    guard, load_env, open_tunnel, session_transcript,
)

SOURCE = "github:opta-latest"
CATALOG = "catalog:published"
RELEASE_URL = f"https://github.com/{registry.REPO}/releases/download/{registry.RELEASE}/"
LINEUPS = "opta_lineups.parquet"
LEASE = timedelta(minutes=25)
MAX_LOCAL = 8 * GIB
DB_MAX = 90 * GIB
QUEUE_PARAM = "/vega/v2/panna-daily-queue-database-url"
QUEUE_USER = "vega_panna_daily_queue"
ACTION_PARAM = "/vega/v2/panna-action-refresh-database-url"
ACTION_USER = "vega_panna_action_daily"
IDENTITY_PARAM = "/vega/v2/panna-identity-refresh-database-url"
IDENTITY_USER = "vega_panna_identity_daily"


class Queue:
    def __init__(self, conn):
        self.conn = conn

    def discovery_due(self, now):
        return self.conn.execute(
            """SELECT next_inventory_at IS NULL OR next_inventory_at<=%s OR (
                   last_inventory_at IS NOT NULL AND (last_inventory_at AT TIME ZONE 'UTC')::date < %s)
               FROM panna_sync.sources WHERE source_key=%s""",
            (now, now.date(), SOURCE),
        ).fetchone()[0]

    def catalog_due(self, now):
        return self.conn.execute(
            "SELECT next_inventory_at IS NULL OR next_inventory_at<=%s FROM panna_sync.sources WHERE source_key=%s",
            (now, CATALOG),
        ).fetchone()[0]

    def record_catalog(self, inventory, now):
        with self.conn.transaction(), self.conn.cursor() as cursor:
            if inventory is not None:
                cursor.executemany("""
                  INSERT INTO panna_sync.catalog(source_key,digest,status,asset,first_seen,last_seen)
                  VALUES (%s,%s,%s,%s,%s,%s)
                  ON CONFLICT (source_key,digest) DO UPDATE
                  SET status=excluded.status,asset=excluded.asset,last_seen=excluded.last_seen
                """, [(row["source_key"], row["sha256"] or "", row["disposition"], Jsonb(row), now, now)
                      for row in inventory["assets"]])
                cursor.executemany("""
                  INSERT INTO panna_sync.sources(source_key,last_inventory_at,state,detail)
                  VALUES (%s,%s,'handler_pending','PUBLICATION_DISCOVERED_NO_HANDLER')
                  ON CONFLICT (source_key) DO UPDATE SET last_inventory_at=excluded.last_inventory_at
                """, [(f'{row["origin"]}:{row["container"]}', now) for row in inventory["channels"]
                      if f'{row["origin"]}:{row["container"]}' != SOURCE])
            cursor.execute("""
              UPDATE panna_sync.sources SET last_inventory_at=%s,next_inventory_at=%s,state=%s,detail=%s
              WHERE source_key=%s
            """, (now, now + (timedelta(hours=22) if inventory is not None else timedelta(minutes=30)),
                  "catalog_listed" if inventory is not None else "inventory_retry",
                  None if inventory is not None else "CATALOG_LISTING_FAILED", CATALOG))

    def discover(self, assets, cutoff, now):
        fixture = next((entry for entry in assets.values() if entry["name"] == ASSET), None)
        lineups = next((entry for entry in assets.values() if entry["name"] == LINEUPS), None)
        pin = fixture["sha256"] if fixture and trusted(fixture) and not manifest_conflict(fixture) else ""
        issue = lineup_issue(fixture, lineups, cutoff) if pin else "FIXTURE_PIN_MISSING"
        alias_pin = lineups["sha256"] if issue is None else ""
        with self.conn.transaction():
            for asset in assets.values():
                name = asset["name"]
                if name == "bus_manifest.json":
                    continue
                handler = "fixtures" if name == ASSET else (
                    "actions" if registry.EVENTS.matches(asset.get("container", ""), name) else "unsupported")
                state = {
                    "fixtures": "pending", "actions": "dependency_pending", "unsupported": "handler_pending",
                }[handler] if trusted(asset) and not manifest_conflict(asset) else "unavailable"
                if handler == "actions":
                    action_issue = issue
                    if action_issue is None and publication_key(asset) != publication_key(fixture):
                        action_issue = "ACTION_PUBLICATION_NOT_VERIFIED"
                    self.insert(asset, cutoff, now, handler, state, pin, alias_pin if action_issue is None else "",
                                action_issue)
                else:
                    self.insert(asset, cutoff, now, handler, state)
            if pin:
                identity_asset = {**fixture, "lineups": lineups} if alias_pin else fixture
                self.insert(identity_asset, cutoff, now, "identity", "handler_pending" if alias_pin else "dependency_pending",
                            alias_pin=alias_pin, reason=issue)
            if not fixture:
                self.insert({"name": ASSET}, cutoff, now, "fixtures", "unavailable", reason=issue)
            self.conn.execute(
                """UPDATE panna_sync.sources SET last_inventory_at=%s,next_inventory_at=%s,state=%s,detail=%s
                   WHERE source_key=%s""",
                (now, now + (timedelta(hours=22) if issue is None else timedelta(minutes=30)),
                 "discovered" if issue is None else "partial", issue, SOURCE),
            )
        return issue is None

    def insert(self, asset, cutoff, now, handler, state, pin="", alias_pin="", reason=None):
        self.conn.execute("""
          INSERT INTO panna_sync.work(handler,asset_name,digest,cutoff,fixture_pin,alias_pin,asset,status,next_at,reason)
          VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
          ON CONFLICT (handler,asset_name,digest,cutoff,fixture_pin,alias_pin) DO UPDATE
          SET asset=excluded.asset,status=excluded.status,next_at=excluded.next_at,reason=excluded.reason
          WHERE panna_sync.work.status='unavailable' AND excluded.status<>'unavailable'
        """, (handler, asset["name"], asset.get("sha256") or "", cutoff, pin, alias_pin, Jsonb(asset), state, now, reason))

    def activate_dependencies(self, identity_enabled, actions_enabled):
        if identity_enabled:
            self.conn.execute("""
              UPDATE panna_sync.work i SET status='pending' WHERE i.handler='identity' AND i.status='handler_pending' AND i.alias_pin<>''
                AND EXISTS (SELECT 1 FROM panna_sync.work f WHERE f.handler='fixtures' AND f.status='verified'
                              AND (f.digest,f.cutoff)=(i.digest,i.cutoff))
            """)
        if actions_enabled:
            self.conn.execute("""
              UPDATE panna_sync.work a SET status='pending' WHERE a.handler='actions' AND a.status='dependency_pending'
                AND a.fixture_pin<>'' AND a.alias_pin<>'' AND EXISTS (
                  SELECT 1 FROM panna_sync.work i WHERE i.handler='identity' AND i.status='verified'
                  AND (i.digest,i.cutoff,i.alias_pin)=(a.fixture_pin,a.cutoff,a.alias_pin))
            """)

    def claim(self, now):
        with self.conn.cursor(row_factory=dict_row) as cursor:
            return cursor.execute("""
              WITH pick AS (
                SELECT id FROM panna_sync.work
                WHERE (status IN ('pending','retry','capacity_blocked') AND next_at<=%(now)s)
                   OR (status='leased' AND lease_until<=%(now)s)
                ORDER BY CASE handler WHEN 'fixtures' THEN 0 WHEN 'identity' THEN 1 ELSE 2 END, cutoff,id
                LIMIT 1 FOR UPDATE SKIP LOCKED
              )
              UPDATE panna_sync.work w SET status='leased',attempt=w.attempt+1,lease_until=%(until)s
              FROM pick WHERE w.id=pick.id RETURNING w.*,w.attempt AS fence
            """, {"now": now, "until": now + LEASE}).fetchone()

    def finish(self, job, state, reason, due, run_id=None, result=None):
        return self.conn.execute("""
          UPDATE panna_sync.work SET status=%s,reason=%s,next_at=%s,lease_until=NULL,run_id=coalesce(%s,run_id),
              result=coalesce(%s,result)
          WHERE id=%s AND attempt=%s AND status='leased'
        """, (state, reason, due, run_id, Jsonb(result) if result is not None else None,
              job["id"], job["fence"])).rowcount == 1

    def fixture_run(self, lease):
        row = self.conn.execute("""
          SELECT run_id FROM panna_sync.work WHERE handler='fixtures' AND status='verified'
            AND digest=%s AND cutoff=%s AND asset_name=%s
        """, (lease["digest"], lease["cutoff"], ASSET)).fetchone()
        return row and row[0]

    def heartbeat(self):
        state = self.conn.execute("SELECT state FROM panna_sync.sources WHERE source_key=%s", (SOURCE,)).fetchone()[0]
        counters = dict(self.conn.execute("SELECT status,count(*) FROM panna_sync.work GROUP BY status"))
        inventory_pending = self.conn.execute(
            "SELECT count(*) FROM panna_sync.sources WHERE state NOT IN ('discovered','catalog_listed')"
        ).fetchone()[0]
        catalog = dict(self.conn.execute("SELECT status,count(*) FROM panna_sync.catalog GROUP BY status"))
        emit("sync_queue", inventory=state, counters=counters, catalog=catalog,
             source_channels_open=inventory_pending, full_backfill=False)

    def idle_until(self, now):
        due = self.conn.execute("""
          SELECT least(min(s.next_inventory_at), min(w.next_at))
          FROM panna_sync.sources s
          LEFT JOIN panna_sync.work w ON w.status IN ('pending','retry','capacity_blocked')
          WHERE s.source_key IN (%s,%s)
        """, (SOURCE, CATALOG)).fetchone()[0]
        leased = self.conn.execute("SELECT EXISTS(SELECT 1 FROM panna_sync.work WHERE status='leased')").fetchone()[0]
        midnight = datetime.combine(now.date() + timedelta(days=1), datetime.min.time(), tzinfo=UTC)
        return None if leased or not due or due <= now else min(due, midnight, now + timedelta(hours=2))


def trusted(asset):
    name = asset.get("name", "")
    return (
        asset.get("origin") == "github" and asset.get("container") == registry.RELEASE
        and bool(re.fullmatch(r"[0-9a-f]{64}", asset.get("sha256") or ""))
        and isinstance(asset.get("bytes"), int) and asset["bytes"] > 0 and bool(asset.get("asset_id"))
        and bool(asset.get("updated_at")) and asset.get("url") == RELEASE_URL + quote(name, safe="._-")
    )


def manifest_conflict(asset):
    return (asset.get("publication") or {}).get("status") == "generation_conflict"


def publication_key(asset):
    publication = asset.get("publication") or {}
    if (publication.get("status") == "manifest_attested" and publication.get("generation")
            and re.fullmatch(r"[0-9a-f]{64}", publication.get("sha256") or "")):
        return publication["generation"], publication["sha256"]
    return None


def lineup_issue(fixture, lineups, cutoff):
    if lineups is None:
        return "LINEUPS_PIN_MISSING"
    if not trusted(lineups) or not trusted(fixture) or manifest_conflict(lineups) or manifest_conflict(fixture):
        return "LINEUPS_PIN_CONTRADICTORY"
    try:
        dates = [datetime.strptime(asset["updated_at"], "%Y-%m-%dT%H:%M:%SZ").date()
                 for asset in (fixture, lineups)]
    except (TypeError, ValueError):
        return "LINEUPS_PIN_CONTRADICTORY"
    if max(dates) > cutoff or fixture["asset_id"] == lineups["asset_id"]:
        return "LINEUPS_PIN_CONTRADICTORY"
    lineup_publication = publication_key(lineups)
    fixture_publication = publication_key(fixture)
    if not lineup_publication or not fixture_publication:
        return "LINEUPS_PUBLICATION_NOT_VERIFIED"
    if lineup_publication != fixture_publication:
        return "LINEUPS_PIN_CONTRADICTORY"
    return None


def clock():
    return datetime.now(UTC)


def discover_live():
    token = os.environ.get("GITHUB_TOKEN")
    available = sources.list_release(registry.GITHUB_API, registry.REPO, registry.RELEASE, token)
    try:
        attestation = all_sources.attest_listing(registry.RELEASE, available, token=token)
    except all_sources.DiscoveryError as error:
        emit("publication_attestation_unavailable", code=error.code)
        return {name: asset.to_plan() for name, asset in available.items()}
    return {name: {**asset.to_plan(), "publication": {
        "status": attestation.status_for(asset), "generation": attestation.generation,
        "sha256": attestation.manifest_sha256,
    }} for name, asset in available.items()}


def record_live_catalog(queue, now):
    command = [sys.executable, "-c",
               "import json, os; from panna.all_sources import discover_inventory; "
               "print(json.dumps(discover_inventory(token=os.environ.get('GITHUB_TOKEN'))))"]
    environment = load_env(None)
    if token := os.environ.get("GITHUB_TOKEN"):
        environment["GITHUB_TOKEN"] = token
    try:
        process = subprocess.run(command, env=environment, capture_output=True, text=True, check=True, timeout=90)
        inventory = json.loads(process.stdout)
    except (subprocess.SubprocessError, ValueError) as error:
        emit("catalog_discovery_pending", code=type(error).__name__)
        queue.record_catalog(None, now)
        return
    queue.record_catalog(inventory, now)
    metric("PublishedCatalogListed", 1)


def materialize(job, scratch):
    manifest = scratch / "manifest.json"
    manifest.write_text(json.dumps({"assets": [job["asset"]]}))
    return sources.read_manifest(manifest)[job["asset_name"]]


def writer_for(handler):
    if handler == "fixtures":
        return dsn_from_ssm()
    if handler == "actions":
        if os.environ.get("PANNA_ACTIONS_READY") != "true":
            raise Stop("ACTIONS_ROLE_NOT_READY")
        return dsn_from_ssm(ACTION_PARAM, ACTION_USER)
    raise Stop("HANDLER_NOT_READY")


def observe(writer, endpoint, job):
    with product_connection(writer, endpoint) as db:
        return db.execute("""
          SELECT run_id,status FROM panna.runs
          WHERE plan->>'sync_job_id'=%s
          ORDER BY run_id DESC LIMIT 1
        """, (str(job["id"]),)).fetchone()


def product_connection(dsn, endpoint):
    import psycopg
    from panna.db import connect_kwargs

    return psycopg.connect(dsn, **connect_kwargs(dsn, endpoint))


def verify_generation(writer, endpoint, run_id, asset, job):
    with product_connection(writer, endpoint) as db:
        return db.execute("""
          SELECT EXISTS (
            SELECT 1 FROM panna.runs r
              JOIN panna.loads l ON l.run_id=r.run_id
              JOIN panna.streams s ON s.stream_id=l.stream_id
              JOIN panna.receipts p ON p.receipt_id=l.receipt_id
            WHERE r.run_id=%s AND r.status='complete' AND l.status='complete'
              AND s.name=%s AND s.origin=%s AND s.container=%s
              AND p.sha256=%s AND l.as_of=%s
          )
        """, (run_id, asset.name, asset.origin, asset.container, bytes.fromhex(asset.sha256), job["cutoff"])).fetchone()[0]


def run_product(job, scratch, endpoint, seconds, monitor):
    handler = job["handler"]
    asset = materialize(job, scratch)
    if asset.bytes > MAX_LOCAL or shutil.disk_usage(scratch).free < asset.bytes + 3 * GIB:
        raise Stop("ASSET_CAPACITY")
    writer = writer_for(handler)
    previous = observe(writer, endpoint, job)
    prefix = ["actions"] if handler == "actions" else []
    common = ["--via", endpoint]
    bounds = ["--scratch", str(scratch), "--max-seconds", str(seconds), "--chunk-rows", "10000",
              "--database-ceiling-bytes", str(DB_MAX), "--scratch-ceiling-bytes", str(MAX_LOCAL)]
    if not previous:
        asset.dataset = "opta_events" if prefix else "opta_fixtures"
        plan = scratch / "plan.json"
        plan.write_text(json.dumps({"as_of": job["cutoff"].isoformat(), "release": registry.RELEASE,
                                    "assets": [asset.to_plan()], "fixtures": "sha256:" + job["fixture_pin"] if prefix else "current",
                                    "sync_job_id": job["id"]}))
        cli(scratch, "run", [*common, *bounds, "--plan", str(plan)], writer, monitor,
            prefix=prefix, hard_timeout=seconds + 30)
    elif previous[1] != "complete":
        cli(scratch, "retry", [*common, *bounds, "--run", str(previous[0])], writer, monitor,
            prefix=prefix, hard_timeout=seconds + 30)
    last = observe(writer, endpoint, job)
    if not last or last[1] != "complete" or not verify_generation(writer, endpoint, last[0], asset, job):
        raise Stop("PIN_NOT_VERIFIED")
    cli(scratch, "verify", [*common, "--run", str(last[0])], writer, monitor, prefix=prefix, hard_timeout=180)
    return last[0]


def identity_ready():
    return (os.environ.get("PANNA_IDENTITY_READY") == "true"
            and find_spec("panna.teams") is not None and find_spec("panna.team_aliases") is not None)


def identity_inputs(lease, scratch, monitor):
    fixture = lease["asset"]
    lineups = fixture.get("lineups")
    issue = lineup_issue(fixture, lineups, lease["cutoff"])
    if issue is not None or fixture["name"] != ASSET or lineups["name"] != LINEUPS:
        raise Stop(issue or "LINEUPS_PIN_CONTRADICTORY")
    if fixture["sha256"] != lease["digest"] or lineups["sha256"] != lease["alias_pin"]:
        raise Stop("LINEUPS_PIN_CONTRADICTORY")
    size = fixture["bytes"] + lineups["bytes"]
    if size > MAX_LOCAL or shutil.disk_usage(scratch).free < size + 3 * GIB:
        raise Stop("ASSET_CAPACITY")
    manifests = scratch / "identity-inputs.json"
    manifests.write_text(json.dumps({"assets": [fixture, lineups]}))
    assets = sources.read_manifest(manifests)
    paths = {}
    for name in (ASSET, LINEUPS):
        monitor()
        paths[name], _ = sources.fetch(assets[name], scratch, MAX_LOCAL)
    monitor()
    return paths[ASSET], paths[LINEUPS], lineups["bytes"]


def identity_load(writer, endpoint, fixture_run, lease):
    with product_connection(writer, endpoint) as db:
        rows = db.execute("""
          SELECT l.load_id FROM panna.loads l
          JOIN panna.runs r ON r.run_id=l.run_id
          JOIN panna.receipts p ON p.receipt_id=l.receipt_id
          JOIN panna.streams s ON s.stream_id=l.stream_id
          WHERE r.run_id=%s AND r.status='complete' AND l.status='complete'
            AND l.extension='opta_fixtures_ext' AND coalesce(jsonb_typeof(r.plan->'scope'),'null')='null'
            AND s.name=%s AND s.origin='github' AND s.container='opta-latest'
            AND s.dataset='opta_fixtures' AND p.sha256=%s AND l.as_of=%s
        """, (fixture_run, ASSET, bytes.fromhex(lease["digest"]), lease["cutoff"])).fetchall()
    if len(rows) != 1:
        raise Stop("IDENTITY_FIXTURE_LOAD_NOT_VERIFIED")
    return rows[0][0]


def identity_receipt(writer, endpoint, load_id, reviewer, lease):
    with product_connection(writer, endpoint) as db:
        return db.execute("""
          SELECT u.run_id,u.receipt,u.sha256=p.sha256 AND u.as_of=l.as_of AS matches_load
          FROM panna.identity_runs u
          JOIN panna.loads l ON l.load_id=u.load_id
          JOIN panna.runs r ON r.run_id=l.run_id
          JOIN panna.receipts p ON p.receipt_id=l.receipt_id
          JOIN panna.streams s ON s.stream_id=l.stream_id
          WHERE u.load_id=%s AND u.reviewer=%s AND u.finished_at IS NOT NULL AND u.run_id>0
            AND r.status='complete' AND l.status='complete'
            AND l.extension='opta_fixtures_ext' AND coalesce(jsonb_typeof(r.plan->'scope'),'null')='null'
            AND s.name=%s AND s.origin='github' AND s.container='opta-latest'
            AND s.dataset='opta_fixtures' AND p.sha256=%s AND l.as_of=%s
        """, (load_id, reviewer, ASSET, bytes.fromhex(lease["digest"]), lease["cutoff"])).fetchone()


def run_identity(lease, queue, scratch, endpoint, seconds, monitor):
    if not identity_ready():
        raise Stop("IDENTITY_HANDLER_NOT_READY")
    fixture_run = queue.fixture_run(lease)
    if fixture_run is None:
        raise Stop("IDENTITY_FIXTURE_LOAD_NOT_VERIFIED")
    writer = dsn_from_ssm(IDENTITY_PARAM, IDENTITY_USER)
    load_id = identity_load(writer, endpoint, fixture_run, lease)
    reviewer = f"panna:hosted:{lease['id']}"
    receipt = identity_receipt(writer, endpoint, load_id, reviewer, lease)
    if receipt is None:
        fixtures_path, lineups_path, lineups_bytes = identity_inputs(lease, scratch, monitor)
        cli(scratch, "run", ["--via", endpoint, "--load", str(load_id), "--reviewer", reviewer,
                             "--fixtures-path", str(fixtures_path), "--lineups-path", str(lineups_path),
                             "--lineups-sha256", lease["alias_pin"], "--lineups-bytes", str(lineups_bytes)],
            writer, monitor, prefix=["teams"], hard_timeout=seconds, report_reason=True)
        receipt = identity_receipt(writer, endpoint, load_id, reviewer, lease)
    if receipt is None:
        raise Stop("IDENTITY_RECEIPT_PENDING")
    run_id, proof, matches_load = receipt
    expected = {"run": run_id, "load": load_id, "sha256": lease["digest"], "as_of": lease["cutoff"].isoformat(),
                "rule": "opta-teams-v2", "reviewer": reviewer}
    groups = ("teams", "fixtures", "editions", "memberships", "writes")
    aliases = proof.get("aliases") if isinstance(proof, dict) else None
    expected_aliases = {"fixtures_sha256": lease["digest"], "lineups_sha256": lease["alias_pin"],
                        "as_of": expected["as_of"]}
    if (matches_load is not True or not isinstance(proof, dict)
            or any(proof.get(field) != value for field, value in expected.items())
            or not isinstance(aliases, dict) or not lease["alias_pin"]
            or any(aliases.get(field) != value for field, value in expected_aliases.items())
            or any(not isinstance(proof.get(field), dict) for field in groups)):
        raise Stop("IDENTITY_RECEIPT_PENDING")
    emit("identity_snapshot_receipt", run_id=run_id, load_id=load_id, as_of=expected["as_of"],
         sha256=expected["sha256"], lineup_sha256=lease["alias_pin"], full_backfill=False,
         **{field: proof[field] for field in groups})
    return run_id, proof


def work(lease, queue, scratch, endpoint, deadline):
    remaining = int(deadline - time.monotonic())
    try:
        def monitor():
            if time.monotonic() >= deadline:
                raise Stop("SYNC_DEADLINE")
            guard()

        monitor()
        result = None
        if lease["handler"] == "identity":
            # The resolver is one SQL transaction, unlike the resumable data-loader chunks.
            run_id, result = run_identity(lease, queue, scratch, endpoint, min(remaining - 45, 1200), monitor)
        else:
            run_id = run_product(lease, scratch, endpoint, min(remaining - 45, 420), monitor)
        if not queue.finish(lease, "verified", "RECEIPT_VERIFIED", clock(), run_id, result):
            raise Stop("SYNC_LEASE_LOST")
    except (Stop, sources.SourceError) as error:
        code = error.args[0]
        state = {
            "ASSET_CAPACITY": "capacity_blocked",
            "SCRATCH_CEILING": "capacity_blocked",
            "LINEUPS_PIN_MISSING": "dependency_pending",
            "LINEUPS_PIN_CONTRADICTORY": "dependency_pending",
            "LINEUPS_PUBLICATION_NOT_VERIFIED": "dependency_pending",
            "FIXTURE_LOADER_FAILED": "retry",
            "ACTIONS_ROLE_NOT_READY": "dependency_pending",
            "IDENTITY_HANDLER_NOT_READY": "handler_pending",
            "IDENTITY_FIXTURE_LOAD_NOT_VERIFIED": "dependency_pending",
            "OLDER_SNAPSHOT": "dependency_pending",
            "NOT_A_FULL_SNAPSHOT": "dependency_pending",
            "REVISION_MISSING": "dependency_pending",
            "DIGEST_MISMATCH": "unavailable",
        }.get(code, "retry")
        due = clock() + timedelta(minutes=min(720, 15 * 2 ** min(lease["attempt"], 6)))
        if not queue.finish(lease, state, code, due):
            raise Stop("SYNC_LEASE_LOST")
        emit("sync_item_open", id=lease["id"], handler=lease["handler"], reason=code, status=state)
        return
    if lease["handler"] == "fixtures":
        metric("FixtureIndexVerified", 1)


def metric(name, value):
    dimension = ",Dimensions=[{Name=Revision,Value=" + os.environ["GITHUB_SHA"] + "}]" if name == "QueueIdleUntil" else ""
    aws("cloudwatch", "put-metric-data", "--namespace", "Vega/Panna", "--metric-data",
        f"MetricName={name},Value={value}{dimension}")


def idle_hint(now):
    if os.environ.get("GITHUB_EVENT_NAME") != "schedule" or os.environ.get("PANNA_IDLE_HINT") != "true":
        return False
    try:
        data = aws("cloudwatch", "get-metric-statistics", "--namespace", "Vega/Panna",
                   "--metric-name", "QueueIdleUntil", "--period", "60", "--statistics", "Minimum",
                   "--dimensions", "Name=Revision,Value=" + os.environ["GITHUB_SHA"], "--start-time", (now - timedelta(hours=2)).isoformat(), "--end-time", now.isoformat())
        points = data["Datapoints"]
        return bool(points and max(points, key=lambda point: point["Timestamp"])["Minimum"] > now.timestamp())
    except (Stop, KeyError):
        return False


def tick(scratch):
    if idle_hint(clock()):
        emit("sync_idle_hint")
        return
    guard()
    transcript = session_transcript(scratch)
    tunnel = None
    started = time.monotonic()
    try:
        target = bridge("start", scratch)["target"]
        tunnel = open_tunnel(target, transcript)
        await_tunnel(tunnel, transcript)
        endpoint = "127.0.0.1:" + PORT
        session = Session(dsn_from_ssm(QUEUE_PARAM, QUEUE_USER), via=endpoint, lock=False)
        try:
            if not session.conn.execute("SELECT pg_try_advisory_lock(hashtext('vega-panna-sync'))").fetchone()[0]:
                emit("sync_busy")
                return
            queue = Queue(session.conn)
            now = clock()
            if queue.discovery_due(now) and queue.discover(discover_live(), now.date(), now):
                metric("OptaLatestInventoryVerified", 1)
            queue.heartbeat()
            action_ready = os.environ.get("PANNA_ACTIONS_READY") == "true"
            for sequence in range(4):
                deadline = started + 24 * 60
                if time.monotonic() + 240 >= deadline:
                    break
                queue.activate_dependencies(identity_ready(), action_ready)
                lease = queue.claim(clock())
                if not lease:
                    break
                unit = scratch / f"unit-{sequence}"
                unit.mkdir(mode=0o700)
                try:
                    work(lease, queue, unit, endpoint, deadline)
                finally:
                    shutil.rmtree(unit)
            queue.heartbeat()
            now = clock()
            if time.monotonic() + 120 < deadline and queue.catalog_due(now):
                record_live_catalog(queue, now)
            if os.environ.get("PANNA_IDLE_HINT") == "true":
                now = clock()
                until = queue.idle_until(now)
                metric("QueueIdleUntil", int((until or now).timestamp()))
        finally:
            session.close()
    finally:
        close(tunnel, transcript, scratch)
