"""Disposable test databases of the backend suites: one per suite, created on a local server.

Prints the suites' environment (KEY=value lines) for $GITHUB_ENV or a shell:

  python backend/ci/test_databases.py postgresql://postgres:<password>@127.0.0.1:5432 >> "$GITHUB_ENV"

Every suite refuses any database but its own local one, so this never touches a real base.
"""

import sys
from urllib.parse import urlparse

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
}


# Per-suite subsets of SUITES so each matrix runner only creates the databases it actually reads.
API_KEYS = frozenset({"VEGA_V2_API_NODE_TEST_DSN", "VEGA_V2_ACCOUNT_TEST_DSN"})
DEPLOY_KEYS = frozenset({"VEGA_V2_DEPLOY_FLOW_TEST_DSN"})
PYTHON_KEYS = frozenset(SUITES) - API_KEYS - DEPLOY_KEYS


def selected(suite="all"):
    """The subset of SUITES needed by `suite` (`all`, `python`, `deploy`, `api`)."""
    if suite == "all":
        return dict(SUITES)
    keys = {"api": API_KEYS, "deploy": DEPLOY_KEYS, "python": PYTHON_KEYS}.get(suite)
    if keys is None:
        raise SystemExit(f"unknown suite {suite!r}; expected all, python, deploy or api")
    return {k: v for k, v in SUITES.items() if k in keys}


def main(base, suite="all"):
    import psycopg

    target = urlparse(base)
    if target.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise SystemExit("test databases are created on a local server only")
    chosen = selected(suite)
    root = base.rstrip("/")
    with psycopg.connect(root + "/postgres", autocommit=True) as db:
        for name in chosen.values():
            db.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
            db.execute(f'CREATE DATABASE "{name}"')
    for key, name in chosen.items():
        print(f"{key}={root}/{name}")


if __name__ == "__main__":
    args = sys.argv[1:]
    suite = "all"
    if len(args) >= 2 and args[0] == "--suite":
        suite, args = args[1], args[2:]
    elif len(args) >= 3 and args[1] == "--suite":
        suite, args = args[2], [args[0], *args[3:]]
    if len(args) != 1:
        raise SystemExit("usage: test_databases.py [--suite all|python|deploy|api] <postgres-base-url>")
    main(args[0], suite)
