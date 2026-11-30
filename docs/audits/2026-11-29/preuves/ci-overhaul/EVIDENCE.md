# Preuves E2E & Benchmarks — Refonte CI (`ci/fast-clean-pipeline`)

- **Date** : 29 novembre 2026
- **Branche** : `ci/fast-clean-pipeline` (issue de `origin/main` `ef6eadd0`)
- **Tickets liés** : Closes `#200`, `#205`, `#207`, `#208` ; adresse `#209` (`shellcheck` + budgets de taille ZIP Lambda) ; répare la régression `tests/preference-render-matches.test.mjs` sur `main`
- **Cas d'échec documentés avant le code** : `docs/calculs/09-audit-2026-11/FAILURE_MODES_OPTIMISATIONS.md` (`CI-a` à `CI-g`)

## Environnement de vérification

- **Machine** : macOS (Apple Silicon), Python 3.14 (`psycopg 3.3.4`, `pyarrow 24.0.0`), Node.js, Bun, clang (`/usr/bin/cc`)
- **PostgreSQL** : PostgreSQL 18.6 (`pgvector/pgvector:pg18`) via Colima Docker (`vega-pg18-opt`, `shared_preload_libraries=pg_stat_statements`, `max_connections=200`)
- **DSN** : `postgresql://postgres:v2-ci-only@127.0.0.1:5432`

## Commandes exactes de reproduction

```bash
# 1. Zone & workflow tests (inclut la vérification CI-a..CI-g et le rééquilibrage durations.json)
PYTHONPATH=backend:backend/tests python3 -m unittest -v test_ci_zones

# 2. Réparation CI main (site + build Next.js)
node --test tests/preference-render-matches.test.mjs
node --test tests/*.test.mjs
(cd dashboard && NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net bun run build)

# 3. Modèle PostgreSQL pré-ensemencé pour la suite API (test rouge avant, vert après)
set -a; eval "$(python3 backend/ci/test_databases.py --suite api postgresql://postgres:v2-ci-only@127.0.0.1:5432)"; set +a
VEGA_V2_CLONE_TEST_DSN=postgresql://postgres:v2-ci-only@127.0.0.1:5432/vega_v2_clone_test \
  PYTHONPATH=backend:backend/tests python3 -m unittest -v test_template_base
npm test --prefix backend/api
VEGA_V2_ACCOUNT_TEST_DSN=postgresql://postgres:v2-ci-only@127.0.0.1:5432/vega_v2_account_test \
  npm test --prefix backend/account

# 4. Faux exécutables deploy (shim C99 + démon Unix isolé) : 71 tests complets
export DOCKER_HOST=unix:///Users/lemonnierhugo/.colima/default/docker.sock
set -a; eval "$(python3 backend/ci/test_databases.py --suite deploy postgresql://postgres:v2-ci-only@127.0.0.1:5432)"; set +a
PYTHONPATH=backend:backend/tests python3 -m unittest -v test_deploy_flow test_account_deploy test_panna_deploy test_deploy_state test_deploy_grants

# 5. Template cloné Panna S1 + pg_stat_statements
VEGA_V2_PANNA_TEST_DSN=postgresql://postgres:v2-ci-only@127.0.0.1:5432/vega_v2_panna_test \
  PYTHONPATH=backend:backend/tests python3 -m unittest -v test_panna_s1
VEGA_V2_PG_CONTAINER=vega-pg18-opt \
  VEGA_V2_STATEMENTS_TEST_DSN=postgresql://postgres:v2-ci-only@127.0.0.1:5432/vega_v2_statements_test \
  PYTHONPATH=backend:backend/tests python3 -m unittest -v test_statement_statistics

# 6. Empaquetage Lambda et budgets ZIP (#209)
tmp=$(mktemp -d)
for kind in api live account-front account-store; do
  python3 infra/aws/package_api.py "$tmp/$kind" "$kind"
done
rm -rf "$tmp"
```

## Résultats mesurés (avant vs après)

| Suite / Métrique | Avant (`origin/main` `ef6eadd0`) | Après (`ci/fast-clean-pipeline`) | Gain / Statut |
| --- | --- | --- | --- |
| `tests/preference-render-matches.test.mjs` | **ÉCHEC** (`0/1` — cassait `main`) | **1/1 PASS** | Régression réparée |
| Suite site `node --test tests/*.test.mjs` | 1 145/1 146 (1 échec) | **1 146/1 146 PASS** (9,4 s) | 100 % vert |
| `dashboard` `bun run build` | — | **PASS** | 100 % vert |
| `test_account_deploy` (22 tests) | 244,98 s | **91,15 s** | **2,7× plus rapide** (−63 %) |
| `test_panna_deploy` (5 tests) | 53,2 s | **19,58 s** | **2,7× plus rapide** (−63 %) |
| Suite Deploy complète (`test_deploy_flow` + `test_account_deploy` + `test_panna_deploy`, 71 tests) | ~1 151 s CI (4 parts, 287–350 s/part ; ~2 100 s local) | **870,38 s** total (71/71 PASS, équilibré par méthode sur les parts) | **~2,4× plus rapide**, 71/71 vert |
| `test_deploy_state` + `test_deploy_grants` | — | **7/7** (2,69 s) + **14/14** (0,06 s) | 100 % vert |
| `test_panna_s1` (23 tests) | 73,78 s (~30× `vega.migrate`) | **58,73 s** (1 modèle cloné en 0,1 s) | **−20 %** (23/23 PASS) |
| 5 fichiers API (`actors`, `clubs`, `cups`, `home`, `search`) | 11,34 s | **3,73 s** | **3,0× plus rapide** (−67 %) |
| Suite API complète (`npm test --prefix backend/api`) | 316 s local (`WORKLOG.md`) / 297 s CI | **189,82 s** (sous charge Docker concurrente) | **439/439 PASS** (−40 %) |
| Suite account (`npm test --prefix backend/account`) | — | **113/113 PASS** (1,86 s) | 100 % vert |
| `test_template_base` (dont `test_F3` rouge avant) | 11/11 (`F3` absent) | **12/12 PASS** | 100 % vert |
| `test_ci_zones` (zones + workflow + `durations.json`) | 23/23 | **26/26 PASS** (3,33 s) | 100 % vert |
| `test_statement_statistics` (`pg_stat_statements`) | — | **15/15 PASS** (25,87 s) | 100 % vert |
| Budgets ZIP Lambda (`api`, `live`, `account-front`, `account-store`) | 157 KB / 4 KB / 15 KB / 40 KB | **157 / 4 / 15 / 40 KB** ≤ budgets 512 / 128 / 256 / 256 KB | Tous sous budget |

## Notes & éléments vérifiés en CI GitHub Actions

- `shellcheck` n'est pas installé localement sur ce Mac (`bash -n` OK sur `infra/aws/deploy.sh` et `infra/aws/ci/secrets.sh`) ; `shellcheck -S error` est exécuté nativement par le job `infra` sur `ubuntu-latest` dans GitHub Actions.
- Le cache Buildx GHA (`docker/setup-buildx-action@v3` + `docker/build-push-action@v6`, `type=gha,scope=worker`) est vérifié par le job `image` dans GitHub Actions.
