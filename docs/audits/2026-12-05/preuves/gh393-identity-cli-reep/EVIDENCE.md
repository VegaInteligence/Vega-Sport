# Evidence — GH #393 / VI-206: Identity Buffer CLI, Historical Aliases & Alias De-Hardcoding (PR #1)

Date: `2026-12-05`
Issue: [GH #393](https://github.com/VegaInteligence/Vega-Sport/issues/393) / Linear `VI-206`
Branch: `feat/identity-cli-dehardcode-reep`
Scope (PR #1):
- **PN-104**: Enriched `ops.identity_review` buffer listing/filtering (`--mode review`) and atomic manual adjudication (`--mode resolve-item`: `link` / `create` / `ignore`, `merged_into` root resolution, historical name recording under `source='other'`, `--retire-old-key` + `ops.reep_links` supersession, `core.player_native_aliases` preservation, strict 5-phase lock order, zero-write `--dry-run`).
- **PN-105**: Entity historical names, renames, retired `old_id`s, verified anchor replacement, Wikidata reset, and quarantine mirroring (`--mode entity-alias` with repeatable 1-to-1 `--name-kind`, plus `reconcile_teams()` support for non-quarantined retired `is_current=false` Opta keys).
- **PN-106**: Removed hardcoded `CURATED_LINK_TEAM_KEYS` and `CURATED_CREATE_TEAM_KEYS` from `backend/vega/panna/reconcile.py`; replaced `resolve_pending_team_reviews()` with deterministic competition-tier / continental / gender / national-team rules.
- **PN-107**: Consolidated all 539 legacy hardcoded club & nation alias dicts out of `backend/vega/sources/curated.py`, `backend/vega/sources/identity.py`, and `backend/vega/panna/reconcile.py` into `backend/vega/sources/data/team_aliases_seed.json` (loaded immutably via `backend/vega/sources/alias_seed.py`), with AST contract guards in `backend/tests/test_panna_identity_cli_e2e.py`.

*(PR #2 will follow immediately after worker deployment to execute the 3 verified prod Wikidata club fixes via `--mode entity-alias`, verify read-only `--mode reep-audit` passes 4/4 precision gates `>= 99.5%`, and enable `--with-reep` in `infra/aws/worker.yaml`.)*

---

## 1. Read-Only Production Diagnostic (Pre-Change)

Executed via ephemeral ECS Fargate task cloning `vega-v2-panna-sync:39` (task `c646fb5622934f50b27d52c01e8415a0`, `exitCode=0`, ephemeral TD auto-deregistered):
- Confirmed all `55/55` entries of legacy `CURATED_LINK_TEAM_KEYS` + `CURATED_CREATE_TEAM_KEYS` are already bound in production `core.provider_ids` (`0` missing, `0` pending).
- Confirmed `core.entity_names` currently has `0` rows with `kind='historical'`.
- Verified all 3 prod Team Tier 0b Wikidata disagreements against live Wikidata `Special:EntityData` + SPARQL:
  - Team `739` (`KSC Lokeren`, BEL, `tm:7773`, `opta:2l6z0ulpzbhb039sj5n4q2rmy`): currently holds defunct `Q221940` (*K.S.C. Lokeren Oost-Vlaanderen*, 1923–2020, `TM=498`) -> verified modern QID `Q95183770` + historical name `KSC Lokeren-Temse` (`2020-04-22..2025-06-30`).
  - Team `804` (`CA Sarmiento`, ARG, `tm:12454`, `opta:1tsjuhn8qeikaj837w2ybx77n`): currently holds homonym `Q5773314` (*Sarmiento de La Banda*, `TM=30079`) -> verified QID `Q519966` (*Club Atlético Sarmiento* Junín, `P7223=12454`) + alias `Sarmiento de Junín`.
  - Team `4793` (`Vanspor`, TUR, `tm:3173`, `opta:9736jslztwc016ke50bzld3n5`): currently holds defunct `Q6080023` (*Vanspor*, 1974–2014, `TM=40181`) -> verified QID `Q815349` (*Vanspor F.K.*) + historical names `Belediye Vanspor` (`1982-01-01..2014-06-30`), `Van Büyükşehir Belediyespor` (`2014-07-01..2019-06-30`) + alias `Vanspor FK`.

---

## 2. Reproducible Local PostgreSQL 18.3 E2E Verification

### Setup & Prerequisites
- Local disposable PostgreSQL 18.3 on `127.0.0.1:55483` with Python 3.14 (`psycopg` + `pyarrow`).
- All E2E suites run sequentially against local disposable test DBs (zero skips).

### Exact Rerun Commands & Observed Results

```bash
# 1) New PN-104..PN-107 contract + PostgreSQL 18.3 E2E suite (incl. vega_collect role & R1/R2 regressions)
VEGA_V2_PANNADATA_E2E_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_idcli_test" \
  PYTHONPATH=backend:backend/tests python3 -m unittest -v test_panna_identity_cli_e2e
# Observed: Ran 8 tests in 1.941s — OK (0 skips)

# 2) Post-R2 combined regression suite (identity CLI + Lot 3 Reep AST/E2E + sources + CI zones + infra)
VEGA_V2_PANNADATA_E2E_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_idcli_test" \
VEGA_V2_SOURCES_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_sources_test" \
  PYTHONPATH=backend:backend/tests python3 -m unittest \
    test_panna_identity_cli_e2e test_reep_audit_lot3_e2e test_source_identity \
    test_sources test_ci_zones test_panna_fargate_infra
# Observed: Ran 114 tests in 25.863s — OK (0 skips)

# 3) Full PannaData native, Reep bridge, Lot 2 reconcile & identity corrections regression suites
VEGA_V2_PANNADATA_E2E_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_pannadata_e2e" \
  PYTHONPATH=backend:backend/tests python3 -m unittest test_pannadata_native_e2e test_reep_bridge_e2e
# Observed: Ran 45 tests in 116.405s — OK (0 skips)

VEGA_V2_PANNADATA_E2E_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_p2_test" \
  PYTHONPATH=backend:backend/tests python3 -m unittest test_panna_audit_lot2_e2e test_panna_phase2_reconcile_r2_e2e
# Observed: Ran 35 tests in 146.123s — OK (0 skips)

VEGA_V2_IDENTITY_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_identity_test" \
  PYTHONPATH=backend:backend/tests python3 -m unittest test_identity_corrections test_vague3_infra_optimisations
# Observed: Ran 24 tests — OK (0 skips)
```

### Independent Adversarial Audit
- **Round 1** (`328e2ea7-2ded-4b8d-a6a7-51b2e675ef0e`): 2 P0 / 7 P1 / 8 P2 — all 17 fixed and covered by E2E regression tests (`vega_collect` role, `source='other'` survival past `curated.py`, strict 5-phase lock order, `player_native_aliases` preservation, merged-loser key rebinding, date-range conflict pre-checks, domestic-cup / women / national-team arbitration).
- **Round 2**: 0 P0 / 1 P1 / 3 P2 — all 4 fixed (`--name-kind` repeatable 1-to-1 pairing, Phase-4 `ops.identity_review` lock, single unified ascending pass without double-counting in `_apply_ops_links_phases`, `_NAT_COMP_EXACT` + existing `core.provider_ids` guard).
- **Round 3**: **`0 P0 / 0 P1 / 0 P2 — APPROVED`**.

---

## 3. Production Execution (PR #1 Deployed + Option A Repairs + Read-Only `reep-audit` 4/4 PASS)

- **PR #395** merged into `main` at `1a0d5ca4` (`main` CI `47511710852` green).
- **AWS Worker Deploy**: GitHub Actions run `47512989798` (`components=worker`, `success` in 8m09s) updated `vega-v2-panna-sync:40`.

### 3.1 Dry-Run & Live `--mode entity-alias` Repairs on Production Fargate (`vega-v2-panna-sync:40`)

All 4 dry-run tasks exited `0` (`3bc33408680c4f90bfc7c430768fc212`, `4437e341c5114caeba2bfd0348392c79`, `889629b1f3244373822b70e15303b03a`, `394b17c6cd424cecb3fe4f61f793b88d`) before live apply:

| Club | Fargate Task ID | Mutations Applied (`exitCode=0`, `status="ok"`) |
| --- | --- | --- |
| Team `739` (`KSC Lokeren`, BEL) | `db31bc206d8647d3a4eb696c4fdd23b2` | Removed wrong `wikidata:Q221940`, set `wikidata:Q95183770`, `wikidata_reset=true`, added historical name `KSC Lokeren-Temse` (`2020-04-22..2025-06-30`, `source='other'`) |
| Team `804` (`CA Sarmiento`, ARG) | `0fa4504eb61a46d6a2e014712cb126d8` | Removed wrong `wikidata:Q5773314`, set `wikidata:Q519966`, `wikidata_reset=true`, added alias `Sarmiento de Junín` (`source='other'`) |
| Team `4793` (`Vanspor`, TUR — part 1) | `820a94ed0c394a67966417532a0de46f` | Removed wrong `wikidata:Q6080023`, set `wikidata:Q815349`, `wikidata_reset=true`, added historical name `Belediye Vanspor` (`1982-01-01..2014-06-30`, `source='other'`) |
| Team `4793` (`Vanspor`, TUR — part 2) | `9fa8109e39144b1d9a9a2d0ccb7180f1` | Added historical name `Van Büyükşehir Belediyespor` (`2014-07-01..2019-06-30`) and alias `Vanspor FK` (`source='other'`) |

### 3.2 Production Read-Only `--mode reep-audit` (`1bcf182bc27f4559aeca5191894910b3`, `exitCode=0`)

- Release pinned & verified: `2026-11-23.1` (`sha256: 7ca74fef0fad78304cd2aeaa1f6e7230e0cccc9001de217ca65427f7eaf85271`, `7,916/7,916` valid redirects, `0` cycles/dangling/conflicts).
- Resource usage on ARM64 Fargate: **`peak_rss_mib = 852.99 MiB`** (budget `<= 2,500 MiB`), `elapsed_seconds = 233.75s`.

| Precision Gate (`>= 99.5%`) | Before Repair | After Repair (`1bcf182bc27f4559aeca5191894910b3`) | Result |
| --- | --- | --- | --- |
| Team Tier 0a (TM / UEFA / FIFA) | `99.837%` | `1,844 / 1,847 = 99.838%` (UEFA `285/285 = 100.0%`, FIFA `185/185 = 100.0%`, TM `1,374/1,377 = 99.782%`) | **PASS** |
| **Team Tier 0b (Wikidata)** | `99.435%` (`3` disagreements) | **`528 / 528 = 100.000%` (`0` disagreements)** | **PASS** |
| Player Tier 0a (Transfermarkt) | `99.899%` | `37,675 / 37,713 = 99.899%` | **PASS** |
| Player Tier 0b (Wikidata) | `99.856%` | `4,856 / 4,863 = 99.856%` | **PASS** |

### 3.3 PR #2 Infra Gate (`--with-reep` enabled in `infra/aws/worker.yaml`)

```bash
PYTHONPATH=backend:backend/tests python3 -m unittest -v test_panna_fargate_infra test_vague3_infra_optimisations test_ci_zones
```

