"""Component selection and SQL migration digest for `infra/aws/deploy.sh` (VI-135 / GH #195).

No AWS calls: reads only local files from the clean export and committed git objects from the caller's git directory.

    python3 infra/aws/deploy_components.py sql-digest
    python3 infra/aws/deploy_components.py decide --git-dir <dir> --target <sha> ...

`sql-digest` hashes every SQL migration file (core, account, Panna) and `backend/vega/migrate.py` so `api`-only
deploys refuse a commit whose schema files differ from the last full Deploy.

`decide` classifies committed git diffs from the per-component deployed commits stored in `state.json` and emits
`AUTO_COMPONENT=<all|api|worker|alerts|none>` and `AUTO_REASON=<reason>` (shell assignments). Any ambiguity,
missing history, shared file, migration change, template change outside API/alerts, or unfinished full Deploy falls
back safely to `all`.
"""
import argparse
from fnmatch import fnmatchcase
import hashlib
from pathlib import Path
import re
import shlex
import subprocess
import sys

SQL_ROOTS = ("backend/sql", "backend/account/sql", "backend/panna/sql")
MIGRATE_ENTRY = "backend/vega/migrate.py"
ONLINE_RE = re.compile(r"^-- vega:online[ \t]*$", re.M)

# Files that always require a full Deploy (shared infrastructure, migrations, DB, live, account, deploy machinery).
FORCE_ALL_EXACT = {
    MIGRATE_ENTRY,
    "backend/Dockerfile",
    "backend/Dockerfile.dockerignore",
    "backend/requirements.txt",
    "backend/certs/rds-us-east-2.pem",
    "backend/api/src/live.mjs",
    "backend/api/src/webhooks.mjs",
    "backend/api/src/http.mjs",
    "backend/vega/sources/__init__.py",
    "backend/vega/pitchapi.py",
    "backend/vega/scope.py",
    "backend/vega/store.py",
    "backend/vega/normalize.py",
    "backend/vega/seasons.py",
    "infra/aws/database.yaml",
    "infra/aws/worker.yaml",
    "infra/aws/live.yaml",
    "infra/aws/live-index.mjs",
    "infra/aws/transport.mjs",
    "infra/aws/account.yaml",
    "infra/aws/deploy-roles.yaml",
    "infra/aws/budget.yaml",
    "infra/aws/package_api.py",
    "infra/aws/deploy.sh",
    "infra/aws/deploy_state.py",
    "infra/aws/deploy_components.py",
    "infra/aws/run_lock.py",
    "infra/aws/image_identity.py",
    "infra/aws/migration_manifest.py",
    ".github/workflows/deploy.yml",
}
FORCE_ALL_PREFIXES = (
    "backend/sql/",
    "backend/account/",
    "backend/panna/sql/",
    "backend/vega/live/",
    "backend/archives/",
    "infra/aws/ci/",
)

# Read API component (package + WAF + API stack + edge logs + verification scripts).
API_EXACT = {
    "infra/aws/api.yaml",
    "infra/aws/api-index.mjs",
    "infra/aws/waf.yaml",
    "infra/aws/edge-logs.yaml",
    "infra/aws/verify-deploy.mjs",
    "infra/aws/smoke-public-reads.mjs",
    "infra/aws/smoke-favourites.mjs",
}
API_PREFIXES = (
    "backend/api/",
    "dashboard/shared/",
)
API_EXCLUDE_PREFIXES = (
    "backend/api/test/",
)

# Alerts component (regional alerts + edge alerts).
ALERTS_EXACT = {
    "infra/aws/alerts.yaml",
    "infra/aws/alerts-edge.yaml",
}

# Files that never affect any AWS backend deployment (site-only, docs, tests, offline loader, other workflows).
NO_DEPLOY_EXACT = {
    "README.md",
    "WORKLOG.md",
    "AGENTS.md",
    ".gitignore",
    "infra/aws/README.md",
    "infra/aws/edge-cache-report.mjs",
    "backend/panna/README.md",
    "backend/panna/FAILURE_MODES.md",
    "backend/panna/ROLLBACK.sql",
    "dashboard/package.json",
    "dashboard/bun.lock",
    "dashboard/next.config.js",
    "dashboard/next.config.mjs",
    "dashboard/next.config.ts",
    "dashboard/AGENTS.md",
    ".github/workflows/ci.yml",
    ".github/workflows/pilot.yml",
}
NO_DEPLOY_PREFIXES = (
    "docs/",
    "tests/",
    "backend/tests/",
    "backend/api/test/",
    "backend/ci/",
    "backend/panna/",
    "dashboard/frontend/",
)


def sql_digest(root=Path(".")):
    """Deterministic SHA-256 of all migration SQL files and backend/vega/migrate.py."""
    h = hashlib.sha256()
    files = []
    for folder in SQL_ROOTS:
        base = root / folder
        if base.is_dir():
            for path in base.rglob("*.sql"):
                if path.is_file():
                    files.append(path.relative_to(root).as_posix())
    entry = root / MIGRATE_ENTRY
    if entry.is_file():
        files.append(MIGRATE_ENTRY)
    for rel in sorted(files):
        h.update(rel.encode())
        h.update(b"\0")
        h.update((root / rel).read_bytes())
        h.update(b"\0")
    return h.hexdigest()


def worker_patterns(root=Path(".")):
    """Positive patterns from backend/Dockerfile.dockerignore (what the worker image copies)."""
    ignore = root / "backend/Dockerfile.dockerignore"
    patterns = []
    if not ignore.is_file():
        return patterns
    for raw in ignore.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or not line.startswith("!"):
            continue
        patterns.append(line[1:])
    return patterns


def in_worker_image(path, patterns):
    for pat in patterns:
        if pat.endswith("/**"):
            prefix = pat[:-3] + "/"
            if path.startswith(prefix):
                return True
        elif path == pat or path.startswith(pat + "/") or fnmatchcase(path, pat):
            return True
    return False


def classify_path(path, patterns):
    """Classify one repo-relative path into {'all'} | subset of {'api', 'worker', 'alerts'} | set()."""
    if path in FORCE_ALL_EXACT or any(path.startswith(p) for p in FORCE_ALL_PREFIXES):
        return {"all"}
    comps = set()
    if path in ALERTS_EXACT:
        comps.add("alerts")
    if path in API_EXACT or (
        any(path.startswith(p) for p in API_PREFIXES)
        and not any(path.startswith(p) for p in API_EXCLUDE_PREFIXES)
    ):
        comps.add("api")
    if in_worker_image(path, patterns):
        comps.add("worker")
    if comps:
        return comps
    if path in NO_DEPLOY_EXACT or any(path.startswith(p) for p in NO_DEPLOY_PREFIXES):
        return set()
    # Unknown path: fail safe to full Deploy.
    return {"all"}


def git_changed(git_dir, base, target):
    """List of files changed between commits `base` and `target`, or None if git history cannot verify it."""
    if not git_dir or not base or not target:
        return None
    for rev in (base, target):
        check = subprocess.run(["git", "--git-dir", git_dir, "cat-file", "-e", f"{rev}^{{commit}}"], capture_output=True)
        if check.returncode != 0:
            return None
    done = subprocess.run(["git", "--git-dir", git_dir, "diff", "--no-renames", "--name-only", base, target], capture_output=True, text=True)
    if done.returncode != 0:
        return None
    return [line.strip() for line in done.stdout.splitlines() if line.strip()]


LIVE_DEFAULTS = (
    ("live_provider", "deployed_live_provider", "", "LIVE_PROVIDER"),
    ("live_exposure", "deployed_live_exposure", "off", "LIVE_EXPOSURE"),
    ("live_poll_interval", "deployed_live_poll_interval", "10", "LIVE_POLL_INTERVAL"),
    ("live_max_rpm", "deployed_live_max_rpm", "50", "LIVE_MAX_RPM"),
    ("live_daily_budget", "deployed_live_daily_budget", "4000", "LIVE_DAILY_BUDGET"),
    ("live_quota_reserve", "deployed_live_quota_reserve", "3000", "LIVE_QUOTA_RESERVE"),
    ("live_stream", "deployed_live_stream", "auto", "LIVE_STREAM"),
)


def live_digest(args):
    """Deterministic SHA-256 of effective desired live parameters (normalized with live.yaml defaults)."""
    h = hashlib.sha256()
    for flag, _, default_val, label in LIVE_DEFAULTS:
        raw = getattr(args, flag, "")
        val = raw if raw != "" else default_val
        h.update(f"{label}={val}\n".encode("utf-8"))
    return h.hexdigest()


def decide(args):
    if args.inherited:
        return "all", "unfinished full Deploy state must be reconciled first"
    if args.import_archives == "true":
        return "all", "IMPORT_ARCHIVES=true requires a full Deploy"
    if args.worker_count and args.worker_count != "keep":
        return "all", f"WORKER_DESIRED_COUNT={args.worker_count} requires a full Deploy"
    if args.backfill_count:
        return "all", f"BACKFILL_DESIRED_COUNT={args.backfill_count} requires a full Deploy"
    deployed_live_sha = getattr(args, "deployed_live_sha", "")
    if deployed_live_sha == "dirty":
        return "all", "previous live configuration deploy did not finish"
    has_explicit_deployed_live = any(getattr(args, dep_flag, None) is not None for _, dep_flag, _, _ in LIVE_DEFAULTS)
    if deployed_live_sha:
        if live_digest(args) != deployed_live_sha:
            return "all", "live configuration changed; requires a full Deploy"
    elif has_explicit_deployed_live:
        for flag, dep_flag, default_val, label in LIVE_DEFAULTS:
            raw_want = getattr(args, flag, "")
            want = raw_want if raw_want != "" else default_val
            raw_cur = getattr(args, dep_flag, None)
            cur = default_val if (raw_cur is None or raw_cur == "") else raw_cur
            if want != cur:
                return "all", f"{label} changed ({cur!r} -> {want!r}) requires a full Deploy"
    else:
        # Astra P2-01: missing deployed.live_sha baseline MUST reconcile once so a kill-switch clear is never skipped!
        return "all", "no baseline live configuration digest in state.json"
    if not args.deployed_all:
        return "all", "no baseline full-Deploy commit in state.json"
    if args.deployed_all == "dirty":
        return "all", "previous full Deploy did not finish"

    patterns = worker_patterns()
    all_diff = git_changed(args.git_dir, args.deployed_all, args.target)
    if all_diff is None:
        return "all", "git history unavailable for deployed baseline"

    # Any full-Deploy file changed since the last full Deploy forces `all`.
    for path in all_diff:
        if "all" in classify_path(path, patterns):
            return "all", f"full-Deploy file changed ({path})"

    needed = set()
    reasons = {}
    bases = {
        "api": args.deployed_api or args.deployed_all,
        "worker": args.deployed_worker or args.deployed_all,
        "alerts": args.deployed_alerts or args.deployed_all,
    }
    for comp, base in bases.items():
        if base == "dirty":
            needed.add(comp)
            reasons.setdefault(comp, f"previous {comp} deploy did not finish")
            continue
        diff = all_diff if base == args.deployed_all else git_changed(args.git_dir, base, args.target)
        if diff is None:
            return "all", f"git history unavailable for {comp} baseline"
        for path in diff:
            cats = classify_path(path, patterns)
            if "all" in cats:
                return "all", f"full-Deploy file changed ({path})"
            if comp in cats:
                needed.add(comp)
                reasons.setdefault(comp, path)
            # A file shared across two components (e.g. dashboard/shared copied into worker image) triggers both.
            if len(cats) > 1 and comp in cats:
                needed.update(cats)

    if args.waf_mode:
        needed.add("api")
        reasons.setdefault("api", f"WAF_MODE={args.waf_mode}")
    if args.waf_probes:
        needed.add("api")
        reasons.setdefault("api", f"WAF_PROBES={args.waf_probes}")

    if not needed:
        return "none", "only non-deployed files changed"
    if len(needed) == 1:
        only = next(iter(needed))
        if only == "worker" and args.deploy_grants != "3":
            return "all", "worker-only change requires DeployGrants 3; falling back to all"
        return only, f"only {only} changed ({reasons.get(only, only)})"
    return "all", f"multiple components changed ({', '.join(sorted(needed))})"


def git_sql_digest(git_dir, rev):
    """Deterministic SHA-256 of all migration SQL files and backend/vega/migrate.py at git commit `rev`, or None."""
    ls = subprocess.run(
        ["git", "--git-dir", git_dir, "ls-tree", "-r", "--name-only", rev, "--", *SQL_ROOTS, MIGRATE_ENTRY],
        capture_output=True,
        text=True,
    )
    if ls.returncode != 0:
        return None
    files = sorted(
        rel.strip()
        for rel in ls.stdout.splitlines()
        if rel.strip() == MIGRATE_ENTRY or rel.strip().endswith(".sql")
    )
    h = hashlib.sha256()
    for rel in files:
        blob = subprocess.run(["git", "--git-dir", git_dir, "show", f"{rev}:{rel}"], capture_output=True)
        if blob.returncode != 0:
            return None
        h.update(rel.encode())
        h.update(b"\0")
        h.update(blob.stdout)
        h.update(b"\0")
    return h.hexdigest()


def migrate_plan(args):
    """Static pre-check for pending SQL migrations between `deployed_all` and `target`.

    Returns `(plan, reason)` where `plan` is `'offline'`, `'online'`, or `'unknown'`.
    Fail-safe: returns `'unknown'` unless `deployed_all` is a strict ancestor of `target`,
    `prior_sql_sha` (when supplied) matches the exact git tree SQL digest at `deployed_all`,
    `backend/vega/migrate.py` is unchanged, no existing SQL file was modified or deleted, and
    only newly added SQL files exist under `backend/sql`. This guarantees rollback/downgrade
    protection (exit 4) and checksum verification are never bypassed.
    """
    git_dir, base, target = args.git_dir, args.deployed_all, args.target
    if not git_dir or not base or not target or base == "dirty":
        return "unknown", "no clean deployed baseline or git directory"
    for rev in (base, target):
        check = subprocess.run(["git", "--git-dir", git_dir, "cat-file", "-e", f"{rev}^{{commit}}"], capture_output=True)
        if check.returncode != 0:
            return "unknown", f"git commit unavailable ({rev[:12]})"
    if args.prior_sql_sha:
        if not re.fullmatch(r"[a-f0-9]{64}", args.prior_sql_sha):
            return "unknown", "deployed sql_sha is dirty or malformed"
        base_digest = git_sql_digest(git_dir, base)
        if base_digest != args.prior_sql_sha:
            return "unknown", "deployed sql_sha does not match git baseline tree"
    anc = subprocess.run(["git", "--git-dir", git_dir, "merge-base", "--is-ancestor", base, target], capture_output=True)
    if anc.returncode != 0:
        return "unknown", "target does not descend from deployed baseline (possible rollback)"
    diff = subprocess.run(
        ["git", "--git-dir", git_dir, "diff", "--no-renames", "--name-status", base, target, "--", *SQL_ROOTS, MIGRATE_ENTRY],
        capture_output=True,
        text=True,
    )
    if diff.returncode != 0:
        return "unknown", "git diff failed for migration files"
    added_core = []
    for line in diff.stdout.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t", 1)
        if len(parts) != 2:
            return "unknown", f"unexpected diff status ({line})"
        status, rel = parts[0].strip(), parts[1].strip()
        if rel == MIGRATE_ENTRY:
            return "unknown", "backend/vega/migrate.py changed"
        if status != "A":
            return "unknown", f"existing migration changed ({status} {rel})"
        if rel.startswith("backend/sql/") and rel.endswith(".sql"):
            if args.vector != "1" and "vector_optional" in Path(rel).name:
                continue
            added_core.append(rel)
    if not added_core:
        return "unknown", "no new core SQL migrations in diff"
    root = Path(args.root)
    blocking = []
    for rel in sorted(added_core):
        p = root / rel
        if not p.is_file():
            return "unknown", f"missing exported migration ({rel})"
        if not ONLINE_RE.search(p.read_text(encoding="utf-8")):
            blocking.append(p.name)
    if blocking:
        return "offline", f"{len(blocking)} pending migration(s) without '-- vega:online': {', '.join(blocking)}"
    return "online", f"{len(added_core)} pending migration(s) marked '-- vega:online'"


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("sql-digest")
    ld = sub.add_parser("live-digest")
    ld.add_argument("--live-provider", default="")
    ld.add_argument("--live-exposure", default="")
    ld.add_argument("--live-poll-interval", default="")
    ld.add_argument("--live-max-rpm", default="")
    ld.add_argument("--live-daily-budget", default="")
    ld.add_argument("--live-quota-reserve", default="")
    ld.add_argument("--live-stream", default="")
    dec = sub.add_parser("decide")
    dec.add_argument("--git-dir", default="")
    dec.add_argument("--target", required=True)
    dec.add_argument("--deployed-all", default="")
    dec.add_argument("--deployed-api", default="")
    dec.add_argument("--deployed-worker", default="")
    dec.add_argument("--deployed-alerts", default="")
    dec.add_argument("--deployed-live-sha", default="")
    dec.add_argument("--waf-mode", default="")
    dec.add_argument("--waf-probes", default="")
    dec.add_argument("--worker-count", default="keep")
    dec.add_argument("--backfill-count", default="")
    dec.add_argument("--import-archives", default="false")
    dec.add_argument("--deploy-grants", default="")
    dec.add_argument("--live-provider", default="")
    dec.add_argument("--live-exposure", default="")
    dec.add_argument("--live-poll-interval", default="")
    dec.add_argument("--live-max-rpm", default="")
    dec.add_argument("--live-daily-budget", default="")
    dec.add_argument("--live-quota-reserve", default="")
    dec.add_argument("--live-stream", default="")
    dec.add_argument("--deployed-live-provider", default=None)
    dec.add_argument("--deployed-live-exposure", default=None)
    dec.add_argument("--deployed-live-poll-interval", default=None)
    dec.add_argument("--deployed-live-max-rpm", default=None)
    dec.add_argument("--deployed-live-daily-budget", default=None)
    dec.add_argument("--deployed-live-quota-reserve", default=None)
    dec.add_argument("--deployed-live-stream", default=None)
    dec.add_argument("--inherited", action="store_true")
    mp = sub.add_parser("migrate-plan")
    mp.add_argument("--git-dir", default="")
    mp.add_argument("--deployed-all", default="")
    mp.add_argument("--prior-sql-sha", default="")
    mp.add_argument("--target", required=True)
    mp.add_argument("--root", default=".")
    mp.add_argument("--vector", default="")
    chk = sub.add_parser("check-ecs-stopped")
    chk.add_argument("--aged-out", action="append", default=[])
    chk.add_argument("--resolved-file", default="")
    chk.add_argument("--active-file", default="")
    chk.add_argument("expected", nargs="*")
    args = parser.parse_args(argv)
    if args.command == "sql-digest":
        print(sql_digest())
        return 0
    if args.command == "live-digest":
        print(live_digest(args))
        return 0
    if args.command == "check-ecs-stopped":
        import json

        try:
            doc = json.loads(sys.stdin.read())
        except Exception as err:
            print(f"INVALID_JSON({err})")
            return 2
        if not isinstance(doc, dict):
            print("INVALID_PAYLOAD")
            return 2
        aged_out = set(args.aged_out or [])
        by_arn = {}
        for t in doc.get("tasks") or []:
            if isinstance(t, dict) and t.get("taskArn"):
                by_arn[t["taskArn"]] = t.get("lastStatus")
        fail_by_arn = {}
        extra_failures = []
        for f in doc.get("failures") or []:
            if isinstance(f, dict):
                f_arn = f.get("arn")
                f_reason = f.get("reason") or "FAILURE"
                if f_arn:
                    fail_by_arn[f_arn] = f_reason
                else:
                    extra_failures.append(f"FAILURE:{f_reason}")
        bad = list(extra_failures)
        resolved = []
        active_seen = []
        for arn in args.expected:
            if arn in by_arn and by_arn[arn] == "STOPPED":
                resolved.append(arn)
            elif arn in fail_by_arn:
                if fail_by_arn[arn] == "MISSING" and arn in aged_out:
                    resolved.append(arn)
                else:
                    bad.append(f"{arn}(FAILURE:{fail_by_arn[arn]})")
            elif arn not in by_arn:
                bad.append(f"{arn}(UNREPORTED)")
            else:
                active_seen.append(arn)
                bad.append(f"{arn}({by_arn[arn]})")
        for f_arn, f_reason in fail_by_arn.items():
            if f_arn not in args.expected:
                if not (f_reason == "MISSING" and f_arn in aged_out):
                    bad.append(f"{f_arn}(FAILURE:{f_reason})")
        if args.resolved_file and resolved:
            with open(args.resolved_file, "a", encoding="utf-8") as rf:
                for arn in resolved:
                    rf.write(arn + "\n")
        if args.active_file and active_seen:
            with open(args.active_file, "a", encoding="utf-8") as af:
                for arn in active_seen:
                    af.write(arn + "\n")
        if bad:
            print(" ".join(bad))
            return 1
        return 0
    if args.command == "migrate-plan":
        plan, reason = migrate_plan(args)
        print(f"MIGRATE_PLAN={shlex.quote(plan)}")
        print(f"MIGRATE_PLAN_REASON={shlex.quote(reason)}")
        return 0
    component, reason = decide(args)
    print(f"AUTO_COMPONENT={shlex.quote(component)}")
    print(f"AUTO_REASON={shlex.quote(reason)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
