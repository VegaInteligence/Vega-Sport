"""Build, bundle, and verify the deterministic release ZIPs:
the read API (api-index.mjs), with `live` the live read (live-index.mjs), and the account
API's two functions (backend/account/lambda, after `npm ci --prefix backend/account`).

    python3 infra/aws/package_api.py <dir>                 # the read API
    python3 infra/aws/package_api.py <dir> live            # GET /live/matches/{id}
    python3 infra/aws/package_api.py <dir> account-front   # vega-v2-account-front
    python3 infra/aws/package_api.py <dir> account-store   # vega-v2-account-store
    python3 infra/aws/package_api.py bundle <dir> --commit <40-hex>
    python3 infra/aws/package_api.py verify <dir> --commit <40-hex> [--kind <kind>] [--offline]
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile, ZipInfo

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]

SHA256_RE = re.compile(r"^[a-f0-9]{64}$")
COMMIT_RE = re.compile(r"^[a-f0-9]{40}$")
MANIFEST_SCHEMA = 1

# What a package's index.mjs must answer offline, with no configuration, before it is uploaded.
UNKNOWN_PATH_404 = """const event={version:'2.0',rawPath:'%s',rawQueryString:'',headers:{},requestContext:{http:{method:'GET'}}};
const out=await handler(event);
if(out.statusCode!==404)throw Error('offline unknown path must return 404: '+out.statusCode);"""
# The account front without its settings serves nothing: every request answers 503 NOT_CONFIGURED.
FRONT_NOT_CONFIGURED = """const event={version:'2.0',rawPath:'/account/session',rawQueryString:'',headers:{},requestContext:{http:{method:'POST'}}};
const out=await handler(event);
if(out.statusCode!==503||JSON.parse(out.body).error.code!=='NOT_CONFIGURED')throw Error('offline front must answer 503 NOT_CONFIGURED: '+out.statusCode);"""
# The account store without its database refuses every command.
STORE_NOT_CONFIGURED = """const out=await handler({command:'session',accountId:'a1'});
if(out.ok!==false||out.code!=='NOT_CONFIGURED')throw Error('offline store must refuse with NOT_CONFIGURED: '+JSON.stringify(out));"""

# entry, files beside index.mjs, bundler flags, the offline check.
KINDS = {
    "api": ("api-index.mjs", ("rds-ca.pem",), [], UNKNOWN_PATH_404 % "/api/read/nothing"),
    # The AWS SDK is the Node.js runtime's own: not bundled.
    "live": ("live-index.mjs", (), ["--external", "@aws-sdk/*"], UNKNOWN_PATH_404 % "/live/nothing"),
    # The front invokes the store with the runtime's SDK; the store verifies TLS with the bundled CA.
    "account-front": ("../../backend/account/lambda/front-index.mjs", (), ["--external", "@aws-sdk/*"], FRONT_NOT_CONFIGURED),
    "account-store": ("../../backend/account/lambda/store-index.mjs", ("rds-ca.pem",), [], STORE_NOT_CONFIGURED),
}

# Per-Lambda compressed ZIP size budgets enforced in CI and verification (GH #209 / GH #203).
BUDGETS = {
    "api": 512 * 1024,
    "live": 128 * 1024,
    "account-front": 256 * 1024,
    "account-store": 256 * 1024,
}


def offline_check(stage, kind):
    """Run the kind's offline handler contract check against stage/index.mjs."""
    _, _, _, offline = KINDS[kind]
    node = os.environ.get("BUILD_NODE", "node")
    check = "import {handler} from './index.mjs';\n" + offline
    subprocess.run(
        [node, "--input-type=module", "-e", check],
        cwd=stage,
        env={"PATH": os.environ["PATH"], "LAMBDA_TASK_ROOT": str(stage)},
        check=True,
    )


def build(output, kind="api"):
    entry, files, flags, _ = KINDS[kind]
    node = os.environ.get("BUILD_NODE", "node")
    if kind == "api":
        digest = subprocess.run(
            [node, "--input-type=module", "-e",
             "import { codeDigest } from './backend/api/src/data-versions.mjs'; console.log(codeDigest())"],
            cwd=ROOT, check=True, text=True, capture_output=True,
        ).stdout.strip()
        flags = [*flags, "--define", "VEGA_BUNDLED_CODE_DIGEST=" + json.dumps(digest)]
    with tempfile.TemporaryDirectory(prefix=f"vega-v2-{kind}-") as staging:
        stage = Path(staging)
        subprocess.run(
            ["bun", "build", str(HERE / entry), "--target=node", "--format=esm", "--minify-syntax", "--minify-whitespace", *flags, "--outfile=" + str(stage / "index.mjs")],
            cwd=ROOT,
            check=True,
        )
        if "rds-ca.pem" in files:
            shutil.copyfile(ROOT / "backend/certs/rds-us-east-2.pem", stage / "rds-ca.pem")
        # Offline: the bundled file answers predictably without touching the database or AWS.
        offline_check(stage, kind)
        with ZipFile(stage / "release.zip", "w") as z:
            for name in ("index.mjs", *files):
                info = ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
                info.external_attr = 0o100644 << 16
                z.writestr(info, (stage / name).read_bytes(), compress_type=ZIP_DEFLATED)
        sha = hashlib.sha256((stage / "release.zip").read_bytes()).hexdigest()
        output.mkdir(parents=True, exist_ok=True)
        target = output / (sha + ".zip")
        shutil.copyfile(stage / "release.zip", target)
        return target


def bundle(output, commit):
    """Build all 4 deterministic Lambda packages into <output>/<kind>/<sha>.zip + manifest.json (GH #203)."""
    if not COMMIT_RE.fullmatch(commit or ""):
        raise ValueError(f"invalid commit SHA: {commit!r}")
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    packages = {}
    exceeded = []
    for kind in KINDS:
        target = build(output / kind, kind)
        size = target.stat().st_size
        sha = target.stem
        limit = BUDGETS[kind]
        print(f"{kind} ({target.name}): {size} bytes (budget {limit} bytes)")
        if size > limit:
            exceeded.append(f"{kind} {target.name}: {size} > {limit}")
        packages[kind] = {
            "filename": target.name,
            "path": f"{kind}/{target.name}",
            "sha256": sha,
            "size": size,
        }
    if exceeded:
        raise ValueError("Lambda ZIP budget exceeded:\n" + "\n".join(exceeded))
    manifest_path = output / "manifest.json"
    manifest_path.write_text(json.dumps({"schema": MANIFEST_SCHEMA, "commit": commit, "packages": packages}, indent=2) + "\n", encoding="utf-8")
    return manifest_path


def _verify_one(root_resolved, kind, entry, *, offline=False):
    if not isinstance(entry, dict):
        raise ValueError(f"{kind}: manifest entry must be an object")
    filename = entry.get("filename")
    sha = entry.get("sha256")
    rel_path = entry.get("path")
    size = entry.get("size")
    if not isinstance(sha, str) or not SHA256_RE.fullmatch(sha):
        raise ValueError(f"{kind}: invalid sha256 {sha!r}")
    if filename != f"{sha}.zip":
        raise ValueError(f"{kind}: filename {filename!r} does not match sha256 {sha!r}")
    if not isinstance(rel_path, str) or not rel_path or Path(rel_path).is_absolute():
        raise ValueError(f"{kind}: invalid relative path {rel_path!r}")
    if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
        raise ValueError(f"{kind}: invalid size {size!r}")
    resolved = (root_resolved / rel_path).resolve()
    if not resolved.is_relative_to(root_resolved):
        raise ValueError(f"{kind}: path escapes package root: {rel_path!r}")
    if resolved.name != filename:
        raise ValueError(f"{kind}: resolved filename {resolved.name!r} != {filename!r}")
    if not resolved.is_file():
        raise ValueError(f"{kind}: missing package file {resolved}")
    raw = resolved.read_bytes()
    if len(raw) != size:
        raise ValueError(f"{kind}: size mismatch ({len(raw)} != {size})")
    actual_sha = hashlib.sha256(raw).hexdigest()
    if actual_sha != sha:
        raise ValueError(f"{kind}: sha256 mismatch ({actual_sha} != {sha})")
    limit = BUDGETS[kind]
    if len(raw) > limit:
        raise ValueError(f"{kind}: size {len(raw)} exceeds budget {limit}")
    _, files, _, _ = KINDS[kind]
    expected_members = ("index.mjs", *files)
    try:
        with ZipFile(resolved, "r") as z:
            names = z.namelist()
            if len(names) != len(expected_members) or set(names) != set(expected_members):
                raise ValueError(f"{kind}: unexpected ZIP members {names!r}, expected {list(expected_members)!r}")
            if offline:
                with tempfile.TemporaryDirectory(prefix=f"vega-v2-verify-{kind}-") as staging:
                    stage = Path(staging)
                    for name in expected_members:
                        (stage / name).write_bytes(z.read(name))
                    try:
                        offline_check(stage, kind)
                    except subprocess.CalledProcessError as error:
                        raise ValueError(f"{kind}: offline handler check failed (exit {error.returncode})") from None
    except BadZipFile as error:
        raise ValueError(f"{kind}: invalid ZIP archive: {error}") from None
    return resolved


def verify(root, commit, *, kind=None, offline=False):
    """Verify manifest.json + ZIP integrity (and optional offline Node check) for commit SHA."""
    if not COMMIT_RE.fullmatch(commit or ""):
        raise ValueError(f"invalid commit SHA: {commit!r}")
    root_path = Path(root)
    if not root_path.is_dir():
        raise ValueError(f"prebuilt packages directory not found: {root_path}")
    root_resolved = root_path.resolve()
    manifest_path = root_resolved / "manifest.json"
    if not manifest_path.is_file():
        raise ValueError(f"manifest.json missing in {root_resolved}")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError(f"unreadable manifest.json: {error}") from None
    if not isinstance(manifest, dict) or manifest.get("schema") != MANIFEST_SCHEMA:
        raise ValueError(f"unsupported manifest schema: {manifest.get('schema') if isinstance(manifest, dict) else None!r}")
    found_commit = manifest.get("commit")
    if found_commit != commit:
        raise ValueError(f"manifest commit {found_commit!r} does not match expected commit {commit!r}")
    packages = manifest.get("packages")
    if not isinstance(packages, dict):
        raise ValueError("manifest.packages must be an object")
    if kind is not None:
        if kind not in KINDS:
            raise ValueError(f"unknown package kind: {kind!r}")
        return _verify_one(root_resolved, kind, packages.get(kind), offline=offline)
    return {k: _verify_one(root_resolved, k, packages.get(k), offline=offline) for k in KINDS}


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["bundle"]:
        p = argparse.ArgumentParser(prog="package_api.py bundle")
        p.add_argument("output")
        p.add_argument("--commit", required=True)
        args = p.parse_args(argv[1:])
        try:
            print(bundle(Path(args.output), args.commit))
            return 0
        except ValueError as error:
            print(f"package_api bundle: {error}", file=sys.stderr)
            return 1
    if argv[:1] == ["verify"]:
        p = argparse.ArgumentParser(prog="package_api.py verify")
        p.add_argument("root")
        p.add_argument("--commit", required=True)
        p.add_argument("--kind", choices=tuple(KINDS))
        p.add_argument("--offline", action="store_true")
        args = p.parse_args(argv[1:])
        try:
            result = verify(Path(args.root), args.commit, kind=args.kind, offline=args.offline)
        except ValueError as error:
            print(f"package_api verify: {error}", file=sys.stderr)
            return 1
        if args.kind:
            print(result)
        else:
            for k, path in result.items():
                print(f"{k}={path}")
        return 0
    if not argv:
        print("usage: package_api.py <dir> [kind] | bundle <dir> --commit <sha> | verify <dir> --commit <sha> [--kind <kind>] [--offline]", file=sys.stderr)
        return 2
    print(build(Path(argv[0]), argv[1] if len(argv) > 1 else "api"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
