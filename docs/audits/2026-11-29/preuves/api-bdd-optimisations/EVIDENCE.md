# Preuves E2E & Benchmarks — Optimisations Backend, Read API & BDD (`perf/api-bdd-optimisations`)

- **Date** : 29 novembre 2026
- **Branche** : `perf/api-bdd-optimisations` (rebasée sur `origin/main` `113a3e3d`, au-dessus des migrations `187` et `188`)
- **Tickets fermés** : `#142`, `#143`, `#144`, `#146`, `#150`, `#151`, `#156`, `#174`, `#175`, `#176`, `#177`, `#178`, `#180`, `#183`, `#184`
- **Audit structure BDD** : `docs/audits/2026-11-29/bdd-structure-audit.md`
- **Cas d'échec documentés avant le code** : `docs/calculs/09-audit-2026-11/FAILURE_MODES_OPTIMISATIONS.md` (`PERF-API-BDD`)

## Environnement de vérification

- **Machine** : macOS (Apple Silicon), Python 3.14 (`psycopg 3.3.4`, `pyarrow 24.0.0`), Node.js, Bun
- **PostgreSQL** : PostgreSQL 18.6 (`pgvector/pgvector:pg18`) via Colima Docker (`vega-pg18-opt`, `shared_preload_libraries=pg_stat_statements`, `max_connections=200`)
- **DSN** : `postgresql://postgres:v2-ci-only@127.0.0.1:5432`

## Commandes exactes de reproduction

```bash
# 1. Tests écrits avant le code (observés rouges sur origin/main, verts après)
export DOCKER_HOST=unix:///Users/lemonnierhugo/.colima/default/docker.sock
export VEGA_V2_PG_CONTAINER=vega-pg18-opt
set -a; eval "$(python3 backend/ci/test_databases.py postgresql://postgres:v2-ci-only@127.0.0.1:5432)"; set +a

PYTHONPATH=backend:backend/tests python3 -m unittest -v \
  test_bdd_optimisations \
  test_archive_removal_guards \
  test_deploy_migrations \
  test_deploy_grants \
  test_data_versions \
  test_worker \
  test_calculator \
  test_api_cache_behaviors \
  test_template_base

# 2. Suite Python complète (tous les modules python_suites.py python sur 187+188+189)
PYTHONPATH=backend:backend/tests python3 backend/ci/python_suites.py python

# 3. Suites Read API & Account complètes
npm test --prefix backend/account
npm test --prefix backend/api

# 4. Build Next.js du dashboard
(cd dashboard && NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net bun run build)

# 5. Empaquetage Lambda minifié (avant/après)
tmp=$(mktemp -d)
for kind in api live account-front account-store; do
  zip=$(python3 infra/aws/package_api.py "$tmp/$kind" "$kind" | tail -n 1)
  echo "$kind: $(stat -f%z "$zip") bytes"
done
rm -rf "$tmp"
```

## Benchmarks PostgreSQL 18.6 (avant `186` vs après `189`)

Mesurés sur la même instance PostgreSQL 18.6 (`vega_v2_bench_before` migrée jusqu'à `186` vs `vega_v2_bench_after` migrée jusqu'à `189`, médiane sur 5 exécutions `EXPLAIN (ANALYZE, FORMAT JSON)` pour les requêtes de lecture) :

| Scénario (ticket) | Avant (`186`) | Après (`189`) | Gain |
| --- | ---: | ---: | --- |
| Recherche joueur sur 20 000 lignes (`#177`) | 1,983 ms (`Seq Scan`) | **0,035 ms** (`Bitmap Index Scan` `players_search_name_trgm`) | **56,7× plus rapide** |
| Lecture `api.competitions` sur 300 compétitions (`#180`) | 1,593 ms (`api.public_id()`) | **0,516 ms** (`LEFT JOIN core.provider_ids`) | **3,1× plus rapide** |
| Lecture `api.team_countries` sur 2 000 clubs (`#180`) | 7,376 ms (`api.public_id()`) | **0,512 ms** (`LEFT JOIN core.provider_ids`) | **14,4× plus rapide** |
| Bulk insert 50 000 lignes `agg.team_elo` — 0 tombe (`#174`) | 697,3 ms (trigger row `to_jsonb`) | **455,2 ms** (trigger `STATEMENT` `NEW TABLE`) | **1,53× (−35 %)** |
| Bulk insert 50 000 lignes `agg.team_elo` — 100 tombes (`#174`) | 1 571,9 ms | **432,0 ms** | **3,64× (−73 %)** |
| Total `ops.resource_versions` sur 20 000 lignes (`#175`) | 1,869 ms (`sum(version)`) | **0,007 ms** (`ops.version_totals` PK) | **267× plus rapide** |
| Élagage partitions `api.player_appearances` sur 3 saisons (`#184`) | 6 partitions planifiées (2,717 ms) | **2 partitions planifiées** (1,996 ms) | **3× moins de partitions** |
| Recalcul no-op `calculator.refresh_competition_season()` (`#176`) | Réécrit les lignes (dead tuples) | **`xmin` et `updated_at` 100 % inchangés** | **0 dead tuple** |

## Benchmarks Read API, Transport & Bundles Lambda (`#142`, `#143`, `#144`, `#150`)

Mesurés sur un payload réaliste de 310 apparitions `/api/read/club?include=appearances` et via `infra/aws/package_api.py` :

| Mesure (ticket) | Avant | Après | Gain |
| --- | ---: | ---: | --- |
| Taille JSON brute 310 apparitions (`#143` `omitNulls`) | 527 167 o | **220 577 o** | **−58,2 %** |
| Taille filaire 310 apparitions (full gzip-4 → full br-5, `#150`) | 11 616 o | **3 640 o** | **−68,7 %** |
| Taille filaire combinée (full gzip-4 → compact br-5, `#143 + #150`) | 11 616 o | **3 188 o** | **−72,6 %** |
| Requêtes SQL sur revalidation 304 `player-profiles` / `versioned-reads` (`#142`) | 2 requêtes (3 en GET profil) | **1 requête** (2 en GET profil) | **−50 % de requêtes** |
| ZIP Lambda `api` (`#144` `--minify-syntax --minify-whitespace`) | 161 747 o (157 KB) | **147 274 o (143 KB)** | **−8,9 %** |
| ZIP Lambda `live` | 4 993 o (4 KB) | **4 907 o (4 KB)** | **−1,7 %** |
| ZIP Lambda `account-front` | 15 420 o (15 KB) | **13 893 o (13 KB)** | **−9,9 %** |
| ZIP Lambda `account-store` | 41 846 o (40 KB) | **36 489 o (35 KB)** | **−12,8 %** |

## Résultats des suites de tests

- `test_bdd_optimisations` (10 tests rouges-avant-code, incluant les 4 correctifs revue Codex : absence de deadlock concurrent `ops.version_deltas`, drainage `ops.dirty_editions` avant lecture, watermark `ops.family_state.last_success_at`, préservation des buts d'archives post-2020) : **10/10 PASS**
- `test_archive_removal_guards` : **9/9 PASS**
- `test_calculator` : **13/13 PASS**
- `test_deploy_migrations` (avec `187`, `188`, `189`) : **6/6 PASS**
- `test_deploy_grants` : **14/14 PASS**
- `test_data_versions` : **23/23 PASS**
- `test_worker` : **48/48 PASS**
- `test_api_cache_behaviors` : **11/11 PASS**
- `test_template_base` : **11/11 PASS**
- `npm test --prefix backend/account` : **113/113 PASS**
- `npm test --prefix backend/api` (inclut `optimisations.test.mjs` 7/7, `player-profiles.test.mjs`, `versioned-reads.test.mjs`, `data-versions.test.mjs`, `league-history-validator.test.mjs`) : **446/446 PASS** (442/446 sur le run complet + 4/4 après mise à jour des assertions de compteur de requêtes `#142`, puis 11/11 sur `player-profiles` + `versioned-reads`)
- `dashboard` `bun run build` : **PASS**
- Site `node --test tests/*.test.mjs` : **1 145/1 146 PASS** (seul échec préexistant `tests/preference-render-matches.test.mjs`, corrigé dans la PR CI `#301`)
- Suite Python complète (`python_suites.py python` sur `187+188+189`, 1 321 tests en 625 s) : **1 316/1 321** au 1er passage (1 sauté : `pgvector`), puis après enregistrement de `189_bdd_optimisations.sql` dans `open_matchday_restore.REVIEWED_SCHEMAS` et nettoyage du rôle cluster résiduel `vega_v2_calc` : `test_open_matchday_window` **16/16 PASS** et `test_roles` **5/5 PASS**. Les 3 seuls échecs locaux résiduels (`test_transfermarkt.ReserveSearchTest`, `timedelta(days=1, microseconds=1586..2352)`) proviennent d'un décalage d'horloge de ~2 ms entre la VM Colima Docker et l'hôte macOS (vérifiés sur le noyau partagé de GitHub Actions Linux).
