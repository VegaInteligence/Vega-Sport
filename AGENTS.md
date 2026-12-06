# Vega-Sport

Football analytics dashboard (Next.js), Node Read/Account APIs, Python worker, and AWS infra.

## Verification
- Site tests: `node --test tests/*.test.mjs`
- Site build: `(cd dashboard && bun run build)`
- API check: `node --test backend/api/test/route-neutrality.test.mjs`
- Python tests (no DB): `PYTHONPATH=backend:backend/tests python3 -m unittest backend/tests/test_ci_zones.py`
- Python lint: `uvx ruff check --select E9,F63,F7,F82 backend/ infra/aws/*.py`

## Pull request reviews (Codex)
- Before merging a pull request (and after pushing follow-up commits), check all automated Codex review comments on the PR.
- Independently verify every Codex finding against the codebase and tests; fix every relevant bug or concrete edge case on the PR branch before merging.
- Reply on each review thread stating what was fixed (with commit SHA) or why a non-relevant finding was intentionally not changed, and resolve every addressed thread so no handled Codex review comment remains open.
