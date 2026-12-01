"""One part of the Read API Node suites (ci.yml, an entry api-N of the « Suites » job).

  python backend/ci/api_suites.py api-1           # part 1 of backend/api/test/*.test.mjs (of PARTS['api'])
  python backend/ci/api_suites.py api-2           # part 2
  python backend/ci/api_suites.py api             # every file (same coverage as `npm test --prefix backend/api`)
  python backend/ci/api_suites.py api-1 --list    # the test/<file>.test.mjs paths the part runs, one per line

Balances backend/api/test/*.test.mjs across PARTS["api"] by measured time (durations.json, keys `api/<file>`),
pre-builds the seeded template database once via `seed.py --prepare`, and exports `VEGA_API_SEED_KEY` so every
test file clones its own clean isolated DB directly via Node `pg` (~0.2 s/file, 100% isolation, no shared DB).
"""

import json
import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
from changed_suites import PARTS  # noqa: E402
from python_suites import DURATIONS, assign  # noqa: E402

HERE = Path(__file__).resolve().parent
API_DIR = HERE.parents[0] / "api"
API_TESTS = API_DIR / "test"


def discover(start=API_TESTS):
    return sorted(Path(start).glob("*.test.mjs"))


def names():
    count = PARTS["api"]
    return ["api"] + [f"api-{i}" for i in range(1, count + 1)]


def part_files(name, start=API_TESTS, weights=None):
    """The test files for `api` or `api-N`, in sorted order."""
    found = discover(start)
    if name == "api":
        return found
    wanted, _, number = name.partition("-")
    if wanted != "api" or not number.isdigit() or not (1 <= int(number) <= PARTS["api"]):
        raise ValueError(f"unknown api part {name!r}")
    if weights is None:
        weights = json.loads(DURATIONS.read_text())
    units = [f"api/{p.name}" for p in found]
    where = assign(units, PARTS["api"], weights)
    return [p for p in found if where[f"api/{p.name}"] == int(number)]


def validate_api_dsn(dsn):
    """Enforce the same dedicated local API test DB boundary as context.mjs before invoking seed.py."""
    target = urlparse(dsn)
    if target.hostname not in {"localhost", "127.0.0.1", "::1"} or target.path != "/vega_v2_api_node_test":
        raise ValueError(f"dedicated local API test DB required (got {target.hostname!r} {target.path!r})")


def main(argv):
    if not argv or argv[0] not in names() or argv[1:] not in ([], ["--list"]):
        sys.exit("usage: api_suites.py " + "|".join(names()) + " [--list]")
    files = part_files(argv[0])
    rel_paths = [f"test/{p.name}" for p in files]
    if argv[1:] == ["--list"]:
        print("\n".join(rel_paths))
        return 0
    print(f"{argv[0]}: {len(files)} test files", flush=True)
    env = dict(os.environ)
    dsn = env.get("VEGA_V2_API_NODE_TEST_DSN")
    if dsn:
        try:
            validate_api_dsn(dsn)
        except ValueError as exc:
            sys.stderr.write(f"api_suites: {exc}\n")
            return 1
        prep = subprocess.run(
            [sys.executable, str(API_TESTS / "seed.py"), "--prepare", dsn],
            capture_output=True,
            text=True,
        )
        if prep.returncode != 0:
            sys.stderr.write(prep.stderr)
            return prep.returncode
        env["VEGA_API_SEED_KEY"] = prep.stdout.strip().splitlines()[-1].strip()
    done = subprocess.run(
        ["node", "--test", "--test-concurrency=1", *rel_paths],
        cwd=str(API_DIR),
        env=env,
    )
    return done.returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
