"""Disposable test databases of the backend suites: one per suite, created on a local server.

Prints the suites' environment (KEY=value lines) for $GITHUB_ENV or a shell:

  python backend/ci/test_databases.py postgresql://postgres:<password>@127.0.0.1:5432 >> "$GITHUB_ENV"

Every suite refuses any database but its own local one, so this never touches a real base.
"""

import re
import sys
from pathlib import Path
from urllib.parse import urlparse

HERE = Path(__file__).resolve().parent
TESTS = HERE.parents[0] / "tests"
DSN_RE = re.compile(r"\bVEGA_V2_[A-Z0-9_]+_DSN\b")

# Environment variable -> database name; the single list of the test databases.
SUITES = {
    "VEGA_V2_TEST_DSN": "vega_v2_test",
    "VEGA_V2_JOBS_TEST_DSN": "vega_v2_jobs_test",
    "VEGA_V2_STORE_TEST_DSN": "vega_v2_store_test",
    "VEGA_V2_PILOT_TEST_DSN": "vega_v2_pilot_test",
    "VEGA_V2_PROFILES_TEST_DSN": "vega_v2_profiles_test",
    "VEGA_V2_CONCURRENCY_TEST_DSN": "vega_v2_concurrency_test",
    "VEGA_V2_UNKNOWN_TEST_DSN": "vega_v2_unknown_test",
    "VEGA_V2_VALIDATED_TEST_DSN": "vega_v2_validated_test",
    "VEGA_V2_AGG_TEST_DSN": "vega_v2_agg_test",
    "VEGA_V2_API_TEST_DSN": "vega_v2_api_test",
    "VEGA_V2_WORKER_TEST_DSN": "vega_v2_worker_test",
    "VEGA_V2_MODELS_TEST_DSN": "vega_v2_models_test",
    "VEGA_V2_GRADES_TEST_DSN": "vega_v2_grades_test",
    "VEGA_V2_ROLES_TEST_DSN": "vega_v2_roles_test",
    "VEGA_V2_SOURCES_TEST_DSN": "vega_v2_sources_test",
    "VEGA_V2_SNAPSHOTS_TEST_DSN": "vega_v2_snapshots_test",
    "VEGA_V2_SNAPSHOT_ROLES_TEST_DSN": "vega_v2_snapshot_roles_test",
    "VEGA_V2_DFB_PERIODS_TEST_DSN": "vega_v2_dfb_periods_test",
    "VEGA_V2_ARCHIVE_REPAIR_TEST_DSN": "vega_v2_archive_repair_test",
    "VEGA_V2_ARTWORK_TEST_DSN": "vega_v2_artwork_test",
    "VEGA_V2_ARCHIVE_CORRECTIONS_TEST_DSN": "vega_v2_archive_corrections_test",
    "VEGA_V2_ARCHIVE_DELETIONS_TEST_DSN": "vega_v2_archive_deletions_test",
    "VEGA_V2_ARCHIVE_GUARDS_TEST_DSN": "vega_v2_archive_guards_test",
    "VEGA_V2_ARCHIVE_TWINS_TEST_DSN": "vega_v2_archive_twins_test",
    "VEGA_V2_SCOPE_PURGE_TEST_DSN": "vega_v2_scope_purge_test",
    "VEGA_V2_MEDIA_TEST_DSN": "vega_v2_media_test",
    "VEGA_V2_ARCHIVES_TEST_DSN": "vega_v2_archives_test",
    "VEGA_V2_LIVE_TEST_DSN": "vega_v2_live_test",
    "VEGA_V2_WRITER_REPLAYS_TEST_DSN": "vega_v2_writer_replays_test",
    "VEGA_V2_API_NODE_TEST_DSN": "vega_v2_api_node_test",
    "VEGA_V2_COLLECTION_TEST_DSN": "vega_v2_collection_test",
    "VEGA_V2_IDENTITY_TEST_DSN": "vega_v2_identity_test",
    "VEGA_V2_WINDOW_TEST_DSN": "vega_v2_window_test",
    "VEGA_V2_CLASSEMENTS_TEST_DSN": "vega_v2_classements_test",
    "VEGA_V2_DEPLOY_TEST_DSN": "vega_v2_deploy_test",
    "VEGA_V2_TM_HISTORY_TEST_DSN": "vega_v2_tm_history_test",
    # The injured and suspended players (test_transfermarkt_absences.py, FAILURE_MODES.md §59).
    "VEGA_V2_ABSENCES_TEST_DSN": "vega_v2_absences_test",
    # Our probable elevens (test_probable_lineups.py, FAILURE_MODES.md §61).
    "VEGA_V2_PROBABLE_TEST_DSN": "vega_v2_probable_test",
    "VEGA_V2_ACCOUNT_TEST_DSN": "vega_v2_account_test",
    # The run of backend/account/sql by vega.migrate (test_account_migrations.py): apart from the account suite's base.
    "VEGA_V2_ACCOUNT_MIGRATE_TEST_DSN": "vega_v2_account_migrate_test",
    # The statements' statistics (test_statement_statistics.py, FAILURE_MODES_OPTIMISATIONS.md GH171).
    "VEGA_V2_STATEMENTS_TEST_DSN": "vega_v2_statements_test",
    # A Deploy's migrate task run for real by the deploy's stand-ins (test_deploy_flow.py, GH157).
    "VEGA_V2_DEPLOY_FLOW_TEST_DSN": "vega_v2_deploy_flow_test",
    # The writers' data versions (test_data_versions.py, FAILURE_MODES_OPTIMISATIONS.md GH137A).
    "VEGA_V2_DATA_VERSIONS_TEST_DSN": "vega_v2_data_versions_test",
    # The receipts' retirement (test_read_receipts_retired.py, FAILURE_MODES_OPTIMISATIONS.md GH137R.3).
    "VEGA_V2_RECEIPTS_TEST_DSN": "vega_v2_receipts_test",
    # The bases cloned from a template instead of the migrations replayed (test_template_base.py).
    "VEGA_V2_CLONE_TEST_DSN": "vega_v2_clone_test",
    # PannaData's loader, its schema and its login (test_panna.py, backend/panna/FAILURE_MODES.md GH278).
    "VEGA_V2_PANNA_TEST_DSN": "vega_v2_panna_test",
    # PannaData's S1: the half-time pair of one Vega match (test_panna_s1.py, backend/panna/FAILURE_MODES.md section 8).
    "VEGA_V2_PANNA_S1_TEST_DSN": "vega_v2_panna_s1_test",
    # Native PannaData A+B+C+D multi-provider E2E suite (test_pannadata_native_e2e.py, backend/vega/panna/FAILURE_MODES.md).
    "VEGA_V2_PANNADATA_E2E_DSN": "vega_v2_pannadata_e2e",
    # Global speed pass DB & worker suite (test_gh394_speed_and_worker.py, docs/FAILURE_MODES_GH394_SPEED.md).
    "VEGA_V2_SPEED_TEST_DSN": "vega_v2_speed_test",
}


# Per-suite subsets of SUITES so each matrix runner only creates the databases it actually reads.
API_KEYS = frozenset({"VEGA_V2_API_NODE_TEST_DSN", "VEGA_V2_ACCOUNT_TEST_DSN"})
DEPLOY_KEYS = frozenset({"VEGA_V2_DEPLOY_FLOW_TEST_DSN"})
PYTHON_KEYS = frozenset(SUITES) - API_KEYS - DEPLOY_KEYS


def _part_keys(part):
    """Return the subset of PYTHON_KEYS referenced by the test modules assigned to `part` (python-N, panna-N, or whole group)."""
    for path in (TESTS, HERE.parents[0], HERE):
        if str(path) not in sys.path:
            sys.path.insert(0, str(path))
    import python_suites

    modules = {t.id().split(".", 1)[0] for t in python_suites.tests(python_suites.part(part))}
    found = set()
    for mod in modules:
        if mod == "test_ci_zones":
            continue
        path = TESTS / f"{mod}.py"
        if not path.is_file():
            # Fail safe: create every Python test DB if a discovered module cannot be inspected.
            return PYTHON_KEYS
        found.update(k for k in DSN_RE.findall(path.read_text(errors="ignore")) if k in PYTHON_KEYS)
    return frozenset(found)


def selected(suite="all", part=None):
    """The subset of SUITES needed by `suite` (`all`, `python`, `panna`, `deploy`, `api`) and optional matrix `part`."""
    if part:
        if part == "api-1" or part == "api":
            return {k: v for k, v in SUITES.items() if k in API_KEYS}
        if part.startswith("api-"):
            return {"VEGA_V2_API_NODE_TEST_DSN": SUITES["VEGA_V2_API_NODE_TEST_DSN"]}
        if part.startswith("deploy-"):
            return {k: v for k, v in SUITES.items() if k in DEPLOY_KEYS}
        if part.startswith(("python-", "panna-")):
            keys = _part_keys(part)
            return {k: v for k, v in SUITES.items() if k in keys}
    if suite == "all":
        return dict(SUITES)
    if suite == "panna":
        keys = _part_keys("panna")
        return {k: v for k, v in SUITES.items() if k in keys}
    keys = {"api": API_KEYS, "deploy": DEPLOY_KEYS, "python": PYTHON_KEYS}.get(suite)
    if keys is None:
        raise SystemExit(f"unknown suite {suite!r}; expected all, python, panna, deploy or api")
    return {k: v for k, v in SUITES.items() if k in keys}


def main(base, suite="all", part=None):
    import psycopg

    target = urlparse(base)
    if target.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise SystemExit("test databases are created on a local server only")
    chosen = selected(suite, part=part)
    root = base.rstrip("/")
    with psycopg.connect(root + "/postgres", autocommit=True) as db:
        for name in chosen.values():
            db.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
            db.execute(f'CREATE DATABASE "{name}"')
    for key, name in chosen.items():
        print(f"{key}={root}/{name}")


if __name__ == "__main__":
    args = sys.argv[1:]
    suite, part, pos = "all", None, []
    i = 0
    while i < len(args):
        if args[i] == "--suite" and i + 1 < len(args):
            suite, i = args[i + 1], i + 2
        elif args[i] == "--part" and i + 1 < len(args):
            part, i = args[i + 1], i + 2
        else:
            pos.append(args[i])
            i += 1
    if len(pos) != 1:
        raise SystemExit("usage: test_databases.py [--suite all|python|panna|deploy|api] [--part <part>] <postgres-base-url>")
    main(pos[0], suite, part=part)
