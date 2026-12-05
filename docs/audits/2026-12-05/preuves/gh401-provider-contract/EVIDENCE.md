# Preuve E2E — GH #401 / VI-209 (P0 Contrat fournisseur Opta / PitchAPI)

- **Date** : 2026-12-05
- **Branche** : `fix/p0-provider-contract`
- **Issue** : [#401](https://github.com/VegaInteligence/Vega-Sport/issues/401) / [VI-209](https://linear.app/vegainteligence/issue/VI-209)
- **Modes de défaillance documentés avant tests/code** : `docs/FAILURE_MODES_GH401_PROVIDER_CONTRACT.md`

## Setup & Prérequis

- Conteneur local `pgvector/pgvector:pg18` (`127.0.0.1:55499`, mêmes options initdb que `.github/workflows/ci.yml`).
- Provisionnement des bases jetables : `python3 backend/ci/test_databases.py --suite all postgresql://postgres:v2-ci-only@127.0.0.1:55499`.
- Runtimes : Python `3.14.6` (`psycopg`, `numpy`, `pyarrow 24.0.0`), Node `v26.4.0`.

## Commandes de reproduction exactes

```bash
python3 backend/ci/test_databases.py --suite all postgresql://postgres:v2-ci-only@127.0.0.1:55499 > /tmp/vega_test_env.sh
set -a && source /tmp/vega_test_env.sh && set +a

# 1. TDD + E2E contrat fournisseur + suites core (284 tests)
PYTHONPATH=backend:backend/tests python3 -m unittest \
  test_p0_provider_contract test_models test_power test_forecast test_rounds test_award test_level test_ci_zones

# 2. Agrégats joueurs + garde logos + PannaData PN-36..40 + Lot 2 E2E
PYTHONPATH=backend:backend/tests python3 -m unittest \
  test_audit_player_aggregates test_competition_logo_contract test_panna_audit_lot2_e2e \
  test_pannadata_native_e2e.PannaDataNativeE2ETest.test_PN36_to_PN40_player_dedup_metrics_and_repair

# 3. Read API performance & rankings (23 tests)
node --test --test-concurrency=1 backend/api/test/performance.test.mjs backend/api/test/rankings.test.mjs
```

## Résultats attendus vs observés

| Suite | Attendu | Observé | Statut |
|---|---|---|---|
| `test_p0_provider_contract` (phase rouge avant code) | Échecs PC-1/PC-2/PC-3/PC-4 | 2 FAIL + 4 ERROR conformes aux modes de défaillance | Vérifié |
| `test_p0_provider_contract` + `test_models` + `test_power` + `test_forecast` + `test_rounds` + `test_award` + `test_level` + `test_ci_zones` | 284 pass, 0 fail | **284/284 OK** (42.8 s), 0 coupe dans `agg.league_levels`, parité SQL/Python `opta_position_id` 25/25, parité bi-fournisseurs `agg.performance_distribution` | **PASS** |
| `test_audit_player_aggregates` + `test_competition_logo_contract` | Tous verts | **PASS** | **PASS** |
| `test_panna_audit_lot2_e2e` + `test_PN36_to_PN40_player_dedup_metrics_and_repair` | PN-38 préservé + lot2 vert | **13/13 + 1/1 OK** (10.3 s) | **PASS** |
| Read API `performance.test.mjs` + `rankings.test.mjs` | 23 pass, 0 fail | **23/23 OK** (2.5 s) | **PASS** |
