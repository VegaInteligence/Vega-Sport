# Evidence — PN-108: `--mode unhijack-team` CLI & Permanent Identity CLI Operator Runbook

Date: `2026-12-05`
Branch: `feat/unhijack-team-cli-and-docs`
Scope:
- **`PN-108` (`backend/vega/panna/identity_cli.py`, `__main__.py`, `FAILURE_MODES.md`)**: Reusable, atomic, role-separated (`vega_collect` + `vega_calc`) CLI `--mode unhijack-team --canon-id <id> --dup-id <id> [--canon-name ...] [--detached-name ...] [--dry-run]` to repair homonym club hijacks (isolating amateur Opta matches + Opta/distinct-FBref keys onto a clean team row, cleaning stale hijacker names from `core.entity_names`, merging the Opta duplicate into `canon_id`, updating `ops.provider_links -> ops.reep_links` in universal lock order, and purging stale `agg.*` / `agg.team_elo` rows via `calc_conn`).
- **Permanent operator runbook**: [`docs/IDENTITY_CLI.md`](../../../../IDENTITY_CLI.md) documenting `--mode review`, `--mode resolve-item`, `--mode entity-alias`, `--mode unhijack-team`, `--mode reep-audit`, and `--mode sync --with-reep` (local + AWS ECS Fargate `vega-v2-panna-sync`), linked from `README.md`, `backend/README.md`, and `infra/aws/README.md`.

## Pre-Change Production Diagnosis (Read-Only)

- **Pair 1 (`5412` Amiens SC vs `15387` Amiens SC Opta dup)**:
  - `5412` holds PitchAPI Ligue 2 (`t_1yTLn3`, 34 matches), OpenFootball Ligue 1/2 (190 matches), `transfermarkt:1416` (confirmed **Amiens SC** on Wikidata `Q866884`), yet was renamed `"Amiens AC"` with `opta:1140jjj3l16fbvusg4nbje4ui`, `fbref:6917ef41`, and 2 amateur Opta Coupe de France matches (`732954`, `732847`).
  - `15387` holds `opta:5191cnvhmuct5kn7yvr0nvd9d`, `fbref:25622401` (confirmed **Amiens SC** on Wikidata `Q866884 P8642=25622401`), and 22 Coupe de France Opta matches (`2021–2026`) matching `5412`'s OpenFootball/archive Coupe de France schedule on 14/14 dates.
- **Pair 2 (`5527` FC Schaffhausen vs `18826` FC Schaffhausen Opta dup)**:
  - `5527` holds PitchAPI Challenge League (`t_1Rl6fZ`, 36 matches), Super League/Challenge League archives (168 matches), `transfermarkt:1277` (confirmed **FC Schaffhausen** on Wikidata `Q172247`), yet was renamed `"SV Schaffhausen"` with `opta:8bjaxz7gjdlt11y1c8xju7v4z` and 2 amateur Opta Schweizer Pokal matches (`787664`, `787740`).
  - `18826` holds `opta:dq5oz9wt0um36ookq3ke0xzws` and 14 Schweizer Pokal Opta matches matching `5527`'s Swiss Cup schedule on 4/4 dates.
- **Verified untouched (`4509` Linares Deportivo)**: Wikidata `Q5976634` confirms `tm:12351` and `fbref:0b1d333e` belong to `Linares Deportivo` (Vega is right; the remaining Team Tier 0a disagreement is upstream in Reep).

## Reproducible Local PostgreSQL 18.3 E2E Verification

```bash
# Tests-first RED confirmed before implementation (ImportError on unhijack_team), then GREEN:
VEGA_V2_PANNADATA_E2E_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_idcli_test" \
  PYTHONPATH=backend:backend/tests python3 -m unittest -v test_panna_identity_cli_e2e
# Observed: Ran 9 tests in 2.6s — OK (0 skips, incl. vega_collect + vega_calc split-role test)

VEGA_V2_PANNADATA_E2E_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_idcli_test" \
  PYTHONPATH=backend:backend/tests python3 -m unittest \
    test_panna_identity_cli_e2e test_reep_audit_lot3_e2e test_ci_zones \
    test_panna_fargate_infra test_vague3_infra_optimisations
# Observed: Ran 68 tests in 20.4s — OK (0 skips)
```
