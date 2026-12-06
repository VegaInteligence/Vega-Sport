"""Resolve the newest verified-green first-parent ancestor on main for zone-scoped CI (GH #461 / VI-235).

Called by .github/workflows/ci.yml on non-forced pushes to refs/heads/main.
Prints the 40-char base commit SHA on stdout if and only if a strictly-older first-parent ancestor within
MAX_ANCESTORS commits has its newest eligible ci.yml run on main (verified across all API pages, GH196-c)
completed with conclusion == "success".

Fails closed: on any missing env, API error, malformed response, or absence of a verified green ancestor,
prints nothing to stdout (diagnostics on stderr) and exits 0 so ci.yml falls back to `--full`.
"""

import json
import os
import re
import subprocess
import sys

WORKFLOW = ".github/workflows/ci.yml"
EVENTS = ("push", "workflow_dispatch")
SHA = re.compile(r"[0-9a-f]{40}")
REPOSITORY = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
GH_SECONDS = 30
MAX_ANCESTORS = 50


def positive(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def command(argv):
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=GH_SECONDS)
    except (OSError, subprocess.SubprocessError):
        return None


def eligible(run, sha, repository_id):
    path = run.get("path")
    return (
        isinstance(run, dict)
        and run.get("head_sha") == sha
        and run.get("head_branch") == "main"
        and run.get("event") in EVENTS
        and isinstance(path, str)
        and path.split("@", 1)[0] == WORKFLOW
        and all(
            isinstance(run.get(side), dict) and run[side].get("id") == repository_id
            for side in ("repository", "head_repository")
        )
    )


def valid_run(run):
    return (
        all(positive(run.get(key)) for key in ("id", "run_number", "run_attempt"))
        and isinstance(run.get("status"), str)
        and "conclusion" in run
        and isinstance(run["conclusion"], (str, type(None)))
    )


def verify_sha_green(repository, repository_id, sha):
    """GH196-c: paginated check that the newest eligible ci.yml run on main for `sha` is completed/success."""
    query = command([
        "gh", "api", "--method", "GET", "--paginate", "--slurp",
        f"repos/{repository}/actions/workflows/ci.yml/runs",
        "-f", "branch=main", "-f", f"head_sha={sha}", "-F", "per_page=100",
    ])
    if query is None or query.returncode != 0:
        return False
    try:
        pages = json.loads(query.stdout)
    except ValueError:
        return False
    if not isinstance(pages, list) or not pages:
        return False
    runs = []
    for page in pages:
        if not isinstance(page, dict) or not isinstance(page.get("workflow_runs"), list):
            return False
        runs += page["workflow_runs"]
    candidates = [r for r in runs if eligible(r, sha, repository_id)]
    if not candidates or not all(valid_run(r) for r in candidates):
        return False
    newest = max(candidates, key=lambda r: (r["run_number"], r["run_attempt"]))
    return (newest["status"], newest["conclusion"]) == ("completed", "success")


def resolve(env):
    """Return (base_sha, reason_if_none)."""
    for name in ("GITHUB_REPOSITORY", "GITHUB_REPOSITORY_ID", "GITHUB_SHA"):
        if not env.get(name):
            return None, f"{name} not set"
    repository = env["GITHUB_REPOSITORY"]
    sha = env["GITHUB_SHA"]
    if not REPOSITORY.fullmatch(repository) or not re.fullmatch(r"[1-9][0-9]*", env["GITHUB_REPOSITORY_ID"]):
        return None, "GITHUB_REPOSITORY or GITHUB_REPOSITORY_ID is malformed"
    if not SHA.fullmatch(sha):
        return None, f"GITHUB_SHA {sha!r} is not a 40-char SHA"
    repository_id = int(env["GITHUB_REPOSITORY_ID"])

    rev = command(["git", "rev-list", "--first-parent", "-n", str(MAX_ANCESTORS), "HEAD"])
    if rev is None or rev.returncode != 0:
        return None, "git rev-list failed"
    ancestors = [line.strip() for line in rev.stdout.splitlines() if SHA.fullmatch(line.strip())]
    if not ancestors or ancestors[0] != sha:
        return None, "checkout HEAD does not match GITHUB_SHA"
    older = [cand for cand in ancestors[1:] if cand != sha]
    if not older:
        return None, "no strictly-older first-parent ancestor in checkout"

    recent = command([
        "gh", "api", "--method", "GET",
        f"repos/{repository}/actions/workflows/ci.yml/runs",
        "-f", "branch=main", "-F", "per_page=100",
    ])
    if recent is None or recent.returncode != 0:
        return None, "gh api recent main runs failed"
    try:
        data = json.loads(recent.stdout)
    except ValueError:
        return None, "gh api answer is not JSON"
    if not isinstance(data, dict) or not isinstance(data.get("workflow_runs"), list):
        return None, "gh api answer missing workflow_runs"

    older_set = set(older)
    by_sha = {}
    for run in data["workflow_runs"]:
        cand = run.get("head_sha") if isinstance(run, dict) else None
        if isinstance(cand, str) and cand in older_set and eligible(run, cand, repository_id) and valid_run(run):
            by_sha.setdefault(cand, []).append(run)

    for cand in older:
        cand_runs = by_sha.get(cand)
        if not cand_runs:
            continue
        newest_seen = max(cand_runs, key=lambda r: (r["run_number"], r["run_attempt"]))
        if (newest_seen["status"], newest_seen["conclusion"]) != ("completed", "success"):
            continue
        if verify_sha_green(repository, repository_id, cand):
            return cand, None

    return None, f"no verified CI-green main ancestor found in the last {len(older)} commits"


def main():
    base, reason = resolve(os.environ)
    if base:
        print(base)
    elif reason:
        print(f"main_base: falling back to full CI ({reason})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
