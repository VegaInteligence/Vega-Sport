"""One part of the Read API Node suites (ci.yml, an entry api-N of the « Suites » job).

  python backend/ci/api_suites.py api-1           # part 1 of backend/api/test/*.test.mjs (of PARTS['api'])
  python backend/ci/api_suites.py api-2           # part 2
  python backend/ci/api_suites.py api             # every file (same coverage as `npm test --prefix backend/api`)
  python backend/ci/api_suites.py api-1 --list    # the test/<file>.test.mjs paths the part runs, one per line

Balances backend/api/test/*.test.mjs across PARTS["api"] by measured time (durations.json, keys `api/<file>`),
ordering verified read-only test files first in each shard so they share one pristine seeded database via
VEGA_API_SEED_MARKER while every non-allowlisted / mutating test file gets its own fast template clone.
"""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from changed_suites import PARTS  # noqa: E402
from python_suites import DURATIONS, assign  # noqa: E402

HERE = Path(__file__).resolve().parent
API_DIR = HERE.parents[0] / "api"
API_TESTS = API_DIR / "test"

# Strictly read-only contract test files (must match READ_ONLY_TESTS in backend/api/test/context.mjs).
# Every file outside this allowlist defaults to mutating: it invalidates the clean marker and clones a fresh DB.
READ_ONLY_FILES = frozenset({
    "actors.test.mjs",
    "archives.test.mjs",
    "cups.test.mjs",
    "discipline.test.mjs",
    "edge-ttl.test.mjs",
    "europe.test.mjs",
    "home.test.mjs",
    "lineup.test.mjs",
    "matches.test.mjs",
    "nations.test.mjs",
    "optimisations.test.mjs",
    "partition.test.mjs",
    "performance.test.mjs",
    "players.test.mjs",
    "presence.test.mjs",
    "rankings.test.mjs",
    "reference.test.mjs",
    "site-routes.test.mjs",
    "support.test.mjs",
    "verify-deploy.test.mjs",
})


def discover(start=API_TESTS):
    return sorted(Path(start).glob("*.test.mjs"))


def names():
    count = PARTS["api"]
    return ["api"] + [f"api-{i}" for i in range(1, count + 1)]


def part_files(name, start=API_TESTS, weights=None):
    """The test files for `api` or `api-N`, with read-only files ordered first."""
    found = discover(start)
    if name == "api":
        chosen = found
    else:
        wanted, _, number = name.partition("-")
        if wanted != "api" or not number.isdigit() or not (1 <= int(number) <= PARTS["api"]):
            raise ValueError(f"unknown api part {name!r}")
        if weights is None:
            weights = json.loads(DURATIONS.read_text())
        units = [f"api/{p.name}" for p in found]
        where = assign(units, PARTS["api"], weights)
        chosen = [p for p in found if where[f"api/{p.name}"] == int(number)]
    # Read-only files run first so they share the initial pristine seed; mutating/other files follow.
    return sorted(chosen, key=lambda p: (0 if p.name in READ_ONLY_FILES else 1, p.name))


def main(argv):
    if not argv or argv[0] not in names() or argv[1:] not in ([], ["--list"]):
        sys.exit("usage: api_suites.py " + "|".join(names()) + " [--list]")
    files = part_files(argv[0])
    rel_paths = [f"test/{p.name}" for p in files]
    if argv[1:] == ["--list"]:
        print("\n".join(rel_paths))
        return 0
    ro_paths = [f"test/{p.name}" for p in files if p.name in READ_ONLY_FILES]
    rw_paths = [f"test/{p.name}" for p in files if p.name not in READ_ONLY_FILES]
    print(f"{argv[0]}: {len(files)} test files ({len(ro_paths)} read-only shared, {len(rw_paths)} isolated)", flush=True)
    env = dict(os.environ)
    marker_path = None
    dsn = env.get("VEGA_V2_API_NODE_TEST_DSN")
    try:
        if dsn:
            prep = subprocess.run(
                [sys.executable, str(API_TESTS / "seed.py"), "--prepare", dsn],
                capture_output=True,
                text=True,
            )
            if prep.returncode != 0:
                sys.stderr.write(prep.stderr)
                return prep.returncode
            seed_key = prep.stdout.strip().splitlines()[-1].strip()
            env["VEGA_API_SEED_KEY"] = seed_key
            if ro_paths:
                fd, marker_path = tempfile.mkstemp(prefix="vega-api-seed-clean-", suffix=".marker")
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(seed_key)
                env["VEGA_API_SEED_MARKER"] = marker_path
        # Run read-only files first in their own `node --test` pass (node --test sorts CLI files
        # alphabetically inside a single invocation) so they share one pristine seeded DB.
        rc = 0
        if ro_paths:
            done_ro = subprocess.run(
                ["node", "--test", "--test-concurrency=1", *ro_paths],
                cwd=str(API_DIR),
                env=env,
            )
            rc = rc or done_ro.returncode
        if marker_path:
            try:
                os.unlink(marker_path)
            except OSError:
                pass
            marker_path = None
        env.pop("VEGA_API_SEED_MARKER", None)
        if rw_paths:
            done_rw = subprocess.run(
                ["node", "--test", "--test-concurrency=1", *rw_paths],
                cwd=str(API_DIR),
                env=env,
            )
            rc = rc or done_rw.returncode
        return rc
    finally:
        if marker_path:
            try:
                os.unlink(marker_path)
            except OSError:
                pass


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
