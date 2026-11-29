# Preuves E2E & Benchmarks — Vitesse perçue globale du site (`perf/site-speed-max`)

- **Date** : 29 novembre 2026
- **Branche** : `perf/site-speed-max` (basée sur `main` `764ae386`, au-dessus de la migration `190`)
- **Tickets fermés** : `#304` ([Linear VI-181](https://linear.app/vegainteligence/issue/VI-181)), `#127`, `#131`, `#132`, `#133`, `#134`, `#135`, `#136`, `#153`, `#154`, `#179`
- **Cas d'échec documentés avant le code** : `docs/calculs/09-audit-2026-11/FAILURE_MODES_OPTIMISATIONS.md` (`SITE-SPEED-1` à `SITE-SPEED-9`)
- **Audit préalable (52 tickets Optimisation)** : Vague 0 (fermeture `#197`, `#206`, `#147`, `#166`, `#201`, mise à jour `#211`) ; Lot 1C (`#128` SSR fiches) différé pour validation visuelle dédiée.

## Environnement de vérification

- **Machine** : macOS (Apple Silicon), Python 3.14 (`psycopg 3.3.4`), Node.js, Bun
- **PostgreSQL** : PostgreSQL 18.6 (`pgvector/pgvector:pg18`) via Colima Docker (`vega-pg18-speed`, `max_connections=200`)
- **DSN** : `postgresql://postgres:v2-ci-only@127.0.0.1:5432`

## Commandes exactes de reproduction

```bash
# 1. PostgreSQL 18 jetable + création des bases de test
export DOCKER_HOST=unix:///Users/lemonnierhugo/.colima/default/docker.sock
docker run -d --name vega-pg18-speed -e POSTGRES_PASSWORD=v2-ci-only -p 127.0.0.1:5432:5432 \
  pgvector/pgvector:pg18 -c max_connections=200
set -a; eval "$(python3 backend/ci/test_databases.py postgresql://postgres:v2-ci-only@127.0.0.1:5432)"; set +a

# 2. Tests écrits avant le code (vérifiés ROUGES avant implémentation, VERTS après)
PYTHONPATH=backend:backend/tests python3 -m unittest backend/tests/test_site_speed_optimisations.py -v
node --test backend/api/test/site-speed-max.test.mjs
node --test tests/site-speed-max.test.mjs

# 3. Suites Python critiques + worker + cache CloudFront
PYTHONPATH=backend:backend/tests python3 -m unittest -v \
  backend/tests/test_site_speed_optimisations.py \
  backend/tests/test_bdd_optimisations.py \
  backend/tests/test_calculator.py \
  backend/tests/test_roles.py \
  backend/tests/test_archive_removal_guards.py \
  backend/tests/test_deploy_migrations.py \
  backend/tests/test_data_versions.py \
  backend/tests/test_open_matchday_window.py \
  backend/tests/test_ci_zones.py \
  backend/tests/test_worker.py \
  backend/tests/test_api_cache_behaviors.py

# 4. Suite complète Read API (455 tests) & Account (sans DB locale)
npm test --prefix backend/api
npm test --prefix backend/account

# 5. Suite complète Site (1 155 tests) & Build Next.js production
node --test tests/*.test.mjs
(cd dashboard && NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net bun run build)

# 6. Empaquetage Lambda minifié
tmp=$(mktemp -d)
python3 infra/aws/package_api.py "$tmp/api"
python3 infra/aws/package_api.py "$tmp/live" live
python3 infra/aws/package_api.py "$tmp/account" account-front
python3 infra/aws/package_api.py "$tmp/account" account-store
ls -lh "$tmp"/api/*.zip "$tmp"/live/*.zip "$tmp"/account/*.zip
rm -rf "$tmp"
```

## Benchmarks Frontend — Payloads CSS & JS par route (`dashboard/frontend/.next`)

Mesurés sur le build Next.js production (`bun run build`) avant (`764ae386`) et après (`perf/site-speed-max`) :

| Route / Ressource | CSS Avant (brut / gz) | CSS Après (brut / gz) | Gain CSS | JS Avant (brut / gz) | JS Après (brut / gz) | Gain JS |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| CSS global `app/layout.jsx` | 485,7 Ko / 103,3 Ko (24 feuilles) | **280,3 Ko / 59,9 Ko** (12 feuilles) | **−42,3 % / −42,0 %** | — | — | — |
| `/matchs` | 524,9 Ko / 94,9 Ko | **320,2 Ko / 65,2 Ko** | **−39,0 % / −31,3 %** | 1 322,6 Ko / 420,3 Ko | **995,6 Ko / 322,8 Ko** | **−327,0 Ko / −97,5 Ko (−23,2 %)** |
| `/joueurs` | 514,8 Ko / 92,5 Ko | **247,0 Ko / 47,8 Ko** | **−52,0 % / −48,3 %** | 1 039,9 Ko / 329,3 Ko | **958,6 Ko / 309,2 Ko** | **−81,3 Ko / −20,1 Ko** |
| `/clubs` | 482,1 Ko / 84,3 Ko | **251,6 Ko / 49,3 Ko** | **−47,8 % / −41,5 %** | 1 037,4 Ko / 328,0 Ko | **958,0 Ko / 309,1 Ko** | **−79,4 Ko / −18,9 Ko** |
| `/competitions` | 514,8 Ko / 92,5 Ko | **328,8 Ko / 66,3 Ko** | **−36,1 % / −28,3 %** | 1 117,8 Ko / 352,4 Ko | **1 076,5 Ko / 347,1 Ko** | **−41,3 Ko / −5,3 Ko** |
| `/archives` | 482,1 Ko / 84,3 Ko | **254,5 Ko / 49,2 Ko** | **−47,2 % / −41,6 %** | 1 002,1 Ko / 314,8 Ko | **959,8 Ko / 309,2 Ko** | **−42,3 Ko / −5,6 Ko** |
| `/confidentialite` | 482,1 Ko / 84,3 Ko | **236,8 Ko / 46,3 Ko** | **−50,9 % / −45,1 %** | 910,3 Ko / 285,2 Ko | **867,4 Ko / 278,7 Ko** | **−42,9 Ko / −6,5 Ko** |
| Table ISO drapeaux (`national-flags.js`) | — | — | — | 51,5 Ko (`flag-icons/country.json`) | **5,28 Ko** (`country-codes.js`) | **−89,7 %** |

## Benchmarks PostgreSQL 18.6 (`EXPLAIN (ANALYZE, BUFFERS)`)

Mesurés sur la base ensemencée `vega_v2_api_node_test` après migration `191_site_speed_optimisations.sql` :

| Requête / Chemin | Temps exécution | Tampons (`shared hit`) | Chemin d'accès vérifié |
| --- | ---: | ---: | --- |
| `/api/read/home-favourites` (indexé) | **6,51 ms** | 1 147 | `api.season_finished_matches` (`matches_finished_season_edition_kickoff`) + `UNION ALL` (`matches_upcoming_home` / `matches_upcoming_away`) |
| `/api/read/home` (éditions propres précalculées) | **21,29 ms** (froid) | — | Lecture directe `api.edition_table_form` (`agg.edition_table_form`) |
| `/api/read/home` (repli éditions sales) | **10,07 ms** (chaud) | — | Repli CTE live transparent pour `ops.dirty_editions` |
| `/api/read/clubs` annuaire (propre précalculé) | **0,72 ms** | 129 | Lecture directe `api.club_season_directory` (`agg.club_season_directory`), 0 scan `api.club_match_sides` |
| `/api/read/clubs?analysis=1` (propre précalculé) | **2,54 ms** | 297 | `api.club_season_directory` + jointure `api.club_match_sides` bornée à la seule page rendue |

## Résultats des suites de tests

- **Tests rouges-avant-code (`SITE-SPEED-1`..`12`)** :
  - `backend/tests/test_site_speed_optimisations.py` : **2/2 FAIL avant → 2/2 PASS après**
  - `backend/api/test/site-speed-max.test.mjs` : **4/4 FAIL avant → 4/4 PASS après** (+ `SITE-SPEED-12` Codex P2 : **FAIL avant → PASS après**, 5/5)
  - `tests/site-speed-max.test.mjs` : **6/6 FAIL avant → 6/6 PASS après** (+ `SITE-SPEED-10` & `SITE-SPEED-11` Codex P2 : **2/2 FAIL avant → 2/2 PASS après**, 8/8)
- **Correctifs revue Codex PR #307 (3 P2, 0 P0/P1, 0 alerte sécurité)** :
  - `SITE-SPEED-10` (`PageWorkspace.jsx`, `consent.js`) : durée `content_ready` calculée relativement au montage de `PageWorkspace` lors des navigations SPA (jamais l'âge cumulatif de session).
  - `SITE-SPEED-11` (`visitor-country.js`) : requête `/api/visitor-country` partagée par `WeakMap(fetcher)` isolée des signaux `AbortController` individuels (un démontage/Strict Mode d'un appelant n'annule plus les autres abonnés).
  - `SITE-SPEED-12` (`home.mjs`) : calcul de `rank` via `row_number() OVER (...)` directement dans `clean_ranked` après jointure des identités courantes (`e.name`, `e.team_id`) sur les ~200 lignes précalculées, garantissant un départage alphabétique exact après renommage d'un club sans invalider toute l'édition.
- **Suites Python critiques** (`test_site_speed_optimisations`, `test_bdd_optimisations`, `test_calculator`, `test_roles`, `test_archive_removal_guards`, `test_deploy_migrations`, `test_data_versions`, `test_open_matchday_window`, `test_ci_zones`) : **106/106 PASS** (36,86 s)
- **Worker DB** (`backend/tests/test_worker.py`) : **48/48 PASS** (21,96 s)
- **Cache CloudFront** (`backend/tests/test_api_cache_behaviors.py`) : **10/10 PASS**
- **Read API complet** (`npm test --prefix backend/api`) : **455/455 PASS** (0 échec, 0 sauté, 191,69 s) + **25/25 PASS** sur `site-speed-max` / `home` / `home-importance` après correctifs Codex P2
- **Account API** (`npm test --prefix backend/account`, sans DSN compte local) : **82/82 PASS** (31 tests DB sautés localement, exécutés en CI)
- **Site complet** (`node --test tests/*.test.mjs`) : **1 157/1 157 PASS** (0 échec, 8,93 s)
- **Build Next.js production** (`cd dashboard && bun run build`) : **PASS** (1,87 s, 20/20 pages statiques, route `/calendrier` supprimée)
- **Packages Lambda** (`infra/aws/package_api.py`) : `api` **145 Ko**, `live` **4,8 Ko**, `account-front` **14 Ko**, `account-store` **36 Ko** — tous sous budget, 4/4 vérifications hors-ligne OK.
