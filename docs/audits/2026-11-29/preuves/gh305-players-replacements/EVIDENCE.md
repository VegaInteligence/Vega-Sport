# Preuves E2E & Benchmarks — `/joueurs` Performances (`l_v\d{7}`) & Remplaçant (`57014`)

- **Date** : 29 novembre 2026
- **Branche** : `main`
- **Issue** : [GitHub #305](https://github.com/VegaInteligence/Vega-Sport/issues/305) / [Linear VI-182](https://linear.app/vegainteligence/issue/VI-182)
- **Cas d'échec documentés avant le code** : `docs/calculs/09-audit-2026-11/FAILURE_MODES_OPTIMISATIONS.md` (`GH305-a` à `GH305-f`)
- **Artefacts bruts** : `evidence.json`, `01-joueurs-performances-desktop.png`, `02-joueurs-remplacant-unfiltered-desktop.png`, `03-joueurs-remplacant-filtered-desktop.png`, `04-joueurs-remplacant-mobile.png`

## Environnement & prérequis

- **Machine** : macOS (Apple Silicon), Python 3.14.6, Node.js v26.4.0, Bun 1.4.4, Playwright `chromium_headless_shell-1255`
- **PostgreSQL** : PostgreSQL 18.3 (`postgres:18.3`) via Colima Docker (`vega-vi182-pg18`, port local `127.0.0.1:55499`, arrêté et supprimé après validation)

## Commandes exactes de reproduction

```bash
# 1. Démarrer PostgreSQL 18 jetable et initialiser les bases de test
DOCKER_HOST="unix://$HOME/.colima/default/docker.sock" \
  docker run -d --rm --name vega-vi182-pg18 \
  -e POSTGRES_PASSWORD=vega -p 127.0.0.1:55499:5432 postgres:18.3
set -a; eval "$(python3 backend/ci/test_databases.py postgresql://postgres:vega@127.0.0.1:55499)"; set +a

# 2. Tests ciblés GH #305 (observés rouges avant implémentation, verts après)
node --test tests/vega-native-ids.test.mjs
PYTHONPATH=backend python3 -m unittest -v backend/tests/test_gh305_replacement_perf.py
node --test backend/api/test/gh305-players-and-replacements.test.mjs

# 3. Suites de non-régression Backend / SQL / API / Site / Build / Lambda
PYTHONPATH=backend python3 -m unittest -v \
  backend/tests/test_gh305_replacement_perf.py \
  backend/tests/test_deploy_migrations.py \
  backend/tests/test_roles.py \
  backend/tests/test_data_versions.py \
  backend/tests/test_open_matchday_window.py \
  backend/tests/test_bdd_optimisations.py \
  backend/tests/test_ci_zones.py \
  backend/tests/test_template_base.py
npm test --prefix backend/api
node --test tests/*.test.mjs
(cd dashboard && NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net bun run build)
tmp=$(mktemp -d) && python3 infra/aws/package_api.py "$tmp/api" && rm -rf "$tmp"

# 4. E2E Playwright complet (Chromium -> Next.js -> Read API vega_read -> PostgreSQL 18)
node tests/e2e/gh305-players-replacements.e2e.mjs docs/audits/2026-11-29/preuves/gh305-players-replacements
```

## Benchmarks PostgreSQL 18 (`EXPLAIN (ANALYZE, BUFFERS)`)

Mesurés sur 9 000 joueurs avec vecteur de profil, 60 000 joueurs, 30 000 `ops.provider_links`, 24 000 `core.player_market_values`, 170 saisons, 27 000 `agg.player_grade_editions` :

| Requête `/api/players/{id}/similar` | Avant (`189`) | Après (`190` + `profiles.mjs`) | Réduction I/O |
| --- | ---: | ---: | ---: |
| `gate` sans filtre (`limit=40`) | 62 458 buffers | **102 buffers** (10,2 ms) | **612×** |
| `gate` avec `maxAge=25` | 28 081 buffers | **387 buffers** (36,3 ms) | **72×** |
| `gate` avec `maxValue=50M` | 69 437 buffers | **197 buffers** (15,1 ms) | **352×** |
| `gate` avec `maxAge=25` & `maxValue=50M` | ~62 000 buffers | **485 buffers** (41,9 ms) | **128×** |
| `people` (40 candidats dans `player_replacement_facts`) | 5 496 buffers | **1 131 buffers** (2,2 ms) | **4,9×** |

Parité exacte vérifiée sur 5 000 joueurs (`test_gh305_e_exact_parity_with_player_replacement_facts`) : `0` divergence entre `api.player_replacement_ages` / `api.player_replacement_values` et `api.player_replacement_facts`.

## Résultats observés

- **Rouge avant implémentation** :
  - `tests/vega-native-ids.test.mjs` : **0/3** (échec sur `l_v0000292`, `p_v0009401`, `m_v0009401` et regex `{6}` statiques)
  - `backend/tests/test_gh305_replacement_perf.py` : **0/3** (index et vues absents avant migration `190`)
  - `backend/api/test/gh305-players-and-replacements.test.mjs` : **0/3** (`400 Périmètre invalide.`, `400 Compétition invalide.`, `gate` joignant `api.player_replacement_facts`)
- **Vert après implémentation** :
  - `tests/vega-native-ids.test.mjs` : **3/3 PASS** (99 ms)
  - `backend/tests/test_gh305_replacement_perf.py` : **3/3 PASS** (0,95 s)
  - `backend/api/test/gh305-players-and-replacements.test.mjs` : **3/3 PASS** (6,0 s)
  - 8 suites Python critiques (`deploy_migrations`, `roles`, `data_versions`, `open_matchday_window`, `bdd_optimisations`, `ci_zones`, `template_base`, `gh305_replacement_perf`) : **103/103 PASS** (72 s)
  - Suite Read API (`backend/api`) : **442/442 PASS** sur les tests exécutables localement (`test/home-importance.test.mjs` 13/13 rejoué isolé ; seul `test/edge-logs.test.mjs` échoue sur un bug préexistant `new URL(...).pathname` avec l'espace du chemin macOS `Coding%20Project`)
  - Tests site (`tests/*.test.mjs`) : **1 147/1 149 PASS** (2 échecs préexistants identiques sur le chemin macOS `Coding%20Project` dans `api-edge-key.test.mjs` et `publication-changed.test.mjs`)
  - Build Next.js 16.4.6 (`bun run build`) : **OK** (21/21 pages statiques générées)
  - Empaquetage Lambda Read API (`package_api.py`) : **OK** (`144 Ko`, budget 512 Ko, contrôle hors-ligne OK)
  - Playwright E2E (`tests/e2e/gh305-players-replacements.e2e.mjs`) : **6/6 PASS** (`E1-performances-native-league`, `E2-remplacant-unfiltered`, `E3-remplacant-maxAge-25`, `E4-remplacant-maxAge-and-maxValue`, `E5-mobile-remplacant`, `X1-zero-console-errors`) ; les 4 captures ont été inspectées visuellement (zéro bannière d'erreur, rendu bureau et mobile `393×852` conforme).

## Périmètre non exécuté ici

- Le push sur `origin/main`, le déploiement AWS (`infra/aws/deploy.sh`, qui appliquera `190_player_replacement_performance.sql` sur RDS et déploiera la Lambda Read API) et le redéploiement Vercel en production n'ont pas été exécutés sans feu vert explicite.
