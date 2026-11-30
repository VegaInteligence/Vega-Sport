# Audit de structure & d'optimisation BDD PostgreSQL 18 — Vega-Sport (29 novembre 2026)

Cet audit synthétise la structure réelle de la base PostgreSQL 18 (`vega_v2`, migrations `001` à `189`), les optimisations structurelles et applicatives livrées dans `backend/sql/189_bdd_optimisations.sql` (branche `perf/api-bdd-optimisations`), l'inventaire des vues non référencées, ainsi que les pistes structurelles restantes pour les prochaines itérations.

---

## 1. Inventaire structurel réel (`pg_catalog`, PostgreSQL 18.6)

Mesuré directement sur une base fraîchement migrée jusqu'à `189_bdd_optimisations.sql` :

| Catégorie | Volume | Détail par schéma |
| --- | --- | --- |
| **Tables de base & partitionnées** | **200** | `core`: 85 · `agg`: 83 · `ops`: 32 |
| **Tables partitionnées** (`relkind = 'p'`) | **20** | 19 tables `core.*` partitionnées par `season_id` (`LIST`) + `ops.fetch_log` partitionnée par mois (`RANGE` sur `fetched_at`) |
| **Vues** | **198** | `api`: 191 · `ops`: 5 · `agg`: 2 |
| **Vues matérialisées** | **0** | Toutes les pré-agrégations sont matérialisées explicitement dans des tables `agg.*` rafraîchies par le worker/calculateur |
| **Index (hors feuilles de partition)** | **313** | B-tree, GIN (`pg_trgm`), `text_pattern_ops`, index partiels |
| **Fonctions / procédures** | **88** | `api`: 31 · `core`: 28 · `ops`: 23 · `agg`: 6 |
| **Déclencheurs non internes (tables mères)** | **612** | Dont 32 déclencheurs de garde d'archives passés en `FOR EACH STATEMENT` (`NEW TABLE`) et 14 restants en `FOR EACH ROW` (tables partitionnées / clés polymorphes) désormais court-circuités si `ops.archive_removals` est vide |
| **Extensions actives** | **3** | `pg_trgm`, `pg_stat_statements` (+ `vector` optionnelle via migration `vector_optional`) |

### Séparation des schémas et modèle de sécurité

- **`core`** (85 tables, écriture `vega_collect`, lecture `vega_calc`) : faits normalisés multi-fournisseurs (PitchAPI, Opta/PannaData, Transfermarkt, SportScore, Wikidata, archives historiques). 19 tables de faits de match sont partitionnées par `season_id` (`core.ensure_season_partitions`), ce qui borne les index et isole les saisons passées.
- **`agg`** (83 tables, écriture `vega_calc`) : agrégats calculés par édition/saison, classements, distributions de performances, modèles statistiques (Elo, xG, prévisions, embeddings, breakouts).
- **`ops`** (32 tables, `vega_collect`/`vega_calc`) : file de collecte (`ops.fetch_jobs`), journaux partitionnés par mois (`ops.fetch_log`), versions de publication (`ops.resource_versions`, `ops.version_totals`, `ops.dirty_editions`, `ops.publication`), suivi des changements de données pour les ETags (`182_data_versions.sql`), et garde-fous de suppression d'archives (`ops.archive_removals`).
- **`api`** (191 vues, 31 fonctions, lecture seule `vega_read`) : surface unique exposée à l'API de lecture Lambda. `vega_read` n'a aucun privilège direct sur `core`, `agg` ou `ops`.

### Tables les plus larges (densité de colonnes)

| Table | Colonnes | Remarque structurelle |
| --- | ---: | --- |
| `agg.team_season_stats` | **540** | Table très large ; toute mise à jour sans garde réécrit un tuple entier (fort bloat MVCC sans `IS DISTINCT FROM` ni `fillfactor`) |
| `agg.player_season_stats` | **427** | Même profil : forte sensibilité aux mises à jour no-op du calculateur |
| `agg.player_list_editions` | **118** | Pré-calcul pour `/api/read/players` |
| `core.player_match_stats` | **79** | Partitionnée par `season_id` ; ~30–55 % de colonnes nulles sur les joueurs de champ / gardiens |
| `core.player_match_half_stats` | **79** | Partitionnée par `season_id` |
| `core.team_match_advanced` | **67** | Partitionnée par `season_id` |
| `core.team_match_stats` | **62** | Partitionnée par `season_id` |
| `core.player_match_advanced` | **61** | Partitionnée par `season_id` |

---

## 2. Problèmes structurels identifiés et corrigés (`189_bdd_optimisations.sql` + worker/API)

Chaque optimisation ci-dessous a été validée par tests rouges-avant-code (`backend/tests/test_bdd_optimisations.py`, `backend/api/test/optimisations.test.mjs`) puis mesurée avant/après sur PostgreSQL 18.6 (`186` vs `189`) :

| Axe / Issue | Constat structurel avant | Correction livrée | Mesure avant → après (PG 18.6) |
| --- | --- | --- | --- |
| **#177 (B7)** — Index de recherche & `OR` bloquant | `core.players` et `core.teams` n'avaient aucun index trigramme sur `search_name` (`players_name_trgm` portait sur `name`, inutilisé ; `entity_names_trgm` inutilisé) ; `search.mjs` combinait `LIKE ANY` et `OR player_id IN (alias_hits)` empêchant l'usage d'index. | Création de `players_search_name_trgm` et `teams_search_name_trgm` (`USING gin (search_name gin_trgm_ops) WITH (fastupdate = off)`), `teams_search_initials` (`text_pattern_ops`), suppression des 2 index morts, et réécriture en `UNION` dans `search.mjs`. `fastupdate = off` élimine les listes d'attente GIN qui provoquaient des replis `Seq Scan` après insertions en masse. | Recherche joueur sur 20 000 lignes : **1,983 ms (Seq Scan) → 0,035 ms (Bitmap Index Scan GIN)** (**56,7× plus rapide**) |
| **#180 (B10)** — Fonctions `api.public_id()` par ligne dans les vues | `api.competitions`, `api.team_countries`, `api.editions` appelaient la fonction PL/pgSQL `SECURITY DEFINER` `api.public_id()` pour chaque ligne (barrière d'optimiseur + N lookups). | Réécriture en `LEFT JOIN core.provider_ids` (sur `entity_type`, `provider = 'pitchapi'`, `is_current`). | `api.competitions` (300) : **1,593 ms → 0,516 ms (3,1×)** · `api.team_countries` (2 000) : **7,376 ms → 0,512 ms (14,4×)** |
| **#174 (B4)** — Déclencheurs de garde d'archives ligne à ligne (`to_jsonb(NEW)`) | Chaque insertion/mise à jour dans les tables massives (`agg.team_elo`, `agg.standings`, etc.) sérialisait chaque ligne en `jsonb` et exécutait un lookup par ligne dans `ops.archive_removals`. | Migration automatique des triggers `archive_removed_match_id` et `archive_removed_competition_season_id` sur toutes les tables non partitionnées vers des triggers ensemblistes `FOR EACH STATEMENT REFERENCING NEW TABLE AS new_rows` (un seul `JOIN` par statement, court-circuité si aucune tombe du type concerné). Ajout d'un court-circuit `NOT EXISTS (SELECT 1 FROM ops.archive_removals LIMIT 1)` dans la fonction row-level restante pour les tables partitionnées/polymorphes. | Bulk insert 50 000 lignes `agg.team_elo` : **697,3 ms → 455,2 ms** (0 tombe, **−35 %**) ; **1 571,9 ms → 432,0 ms** (100 tombes, **3,64× plus rapide, −73 %**) |
| **#175 (B5)** — Scan `sum(version)` + rafraîchissement global `agg.editions` | `worker.publish()` scannait tout `ops.resource_versions` à chaque minute et recalculait les ~300 éditions dans `ops.refresh_editions()` dès qu'une ressource changeait. | Compteur O(1) `ops.version_totals` + file de marques `ops.dirty_editions` maintenus par triggers statement-level sur `ops.resource_versions`, et surcharge `ops.refresh_editions(only_editions integer[])`. `publish()` draine atomiquement `DELETE FROM ops.dirty_editions RETURNING competition_season_id` (indépendant de l'horloge) et ne rafraîchit que les éditions modifiées (`force=True` ou table vide conserve le rafraîchissement complet). | Lecture du total sur 20 000 versions : **1,869 ms → 0,007 ms (267× plus rapide)** |
| **#176 (B6)** — Bloat MVCC & réécritures no-op du calculateur | `PLAYER_SQL` (427 cols), `TEAM_SQL` (540 cols) et `STANDINGS_SQL` (`DELETE` + `INSERT`) réécrivaient systématiquement toutes les lignes à chaque passe, même identiques ; index redondant `ops.fetch_jobs_pending`. | Garde `WHERE (...) IS DISTINCT FROM (...)` découpée par blocs de 40 colonnes sur `PLAYER_SQL`, `TEAM_SQL` et `STANDINGS_SQL` (+ `STANDINGS_STALE_SQL` utilisant `UNIQUE NULLS NOT DISTINCT`), suppression de `ops.fetch_jobs_pending`, et réglages `fillfactor` (80/90) + `autovacuum` agressif sur les 9 tables chaudes. | 2e passe identique `refresh_competition_season()` : **`xmin` et `updated_at` 100 % inchangés (0 dead tuple créé)** |
| **#178 (B8)** — Croissance illimitée de `ops.fetch_log` & appels répétés DDL | Aucune purge des anciennes partitions mensuelles `ops.fetch_log_YYYYMM` ; `Store.log_attempt()` appelait `ops.ensure_fetch_log_partition()` à chaque requête HTTP PitchAPI. | Ajout de `ops.purge_old_fetch_log(retain_months integer DEFAULT 3)` appelée 1×/jour UTC par `Worker.daily()` + mémoïsation par mois UTC (`_fetch_log_months`) dans `Store.log_attempt()` avec reprise propre sur `CheckViolation`. | **−1 aller-retour SQL par log PitchAPI** + rétention bornée à 3 mois |
| **#183 (B13)** — Migrations sans `lock_timeout` | `store.migrate()` pouvait bloquer indéfiniment sur un verrou `ACCESS EXCLUSIVE` et empiler toute la file de lectures derrière lui. | `SET LOCAL lock_timeout = '3s'` au début de chaque transaction de `store.migrate()` et en tête de `189_bdd_optimisations.sql`. | Échec rapide `LockNotAvailable` en ~3 s au lieu d'un blocage infini |
| **#184 (F5)** — Élagage de partitions manquant | `agg.refresh_archive_seasons()` scannait toutes les partitions de `core.match_events` (y compris les saisons PitchAPI > 2020) ; `/api/read/presence` et `/api/read/discipline` filtraient sur `a.season` (texte) au lieu d'un `season_id` lié. | Prédicat `e.season_id <= 2020` dans `agg.refresh_archive_seasons()` ; passage de `presence.mjs` et `discipline.mjs` à `resolveEditions()` + `idScopeWhere()`. | Partitions planifiées sur `api.player_appearances` (3 saisons) : **6 → 2** (**3× moins**, élagage compile-time sur 1 saison) |

---

## 3. Audit des vues `api.*` non appelées par le Read API

L'inspection statique initiale des 191 vues `api.*` avait isolé 6 vues non référencées par `backend/api/src/`. Une vérification croisée complète sur l'ensemble du dépôt (`backend/sql/`, `backend/tests/`, `backend/README.md`, `dashboard/`, `infra/`, `tests/`) donne le verdict précis suivant :

| Vue | Origine | Statut vérifié | Action recommandée |
| --- | --- | --- | --- |
| `api.confirmed_player_contracts` | `106` / `139` | **Active (interne SQL)** — jointe par les vues de `114_transfermarkt_reader.sql` et `139_transfermarkt_history.sql` | **Conserver** |
| `api.embedding_models` | `081` | **Active (testée)** — lue par `backend/tests/test_models.py:2510` | **Conserver** |
| `api.provider_reader_progress` | `114` | **Active (documentée & testée)** — citée dans `backend/README.md:171`, testée par `test_transfermarkt.py:422` et `test_transfermarkt_history.py:543` | **Conserver** |
| `api.ops_backlog` | `043` | **Morte / obsolète** — `050_ops_status_reads.sql:67` indique explicitement qu'elle n'est plus lue ; 0 référence code/test/SQL | **Candidate au retrait** dans une migration dédiée après vérification de `Vega-Status` |
| `api.player_seasons` | `024` | **Morte / obsolète** — remplacée par `api.player_match_keys` (`057`) ; 0 référence code/test/SQL | **Candidate au retrait** dans une migration dédiée après vérification de `Vega-Status` |
| `api.team_age_minutes` | `100` | **Morte / obsolète** — remplacée par `api.team_age_profile` ; 0 référence code/test/SQL | **Candidate au retrait** dans une migration dédiée après vérification de `Vega-Status` |

> Par prudence (règle multi-dépôts), aucune de ces 3 vues mortes n'a été supprimée dans `189` avant vérification que le dépôt externe `VegaInteligence/Vega-Status` ne les interroge pas.

---

## 4. Recommandations structurelles pour la suite

1. **Nettoyage des 3 vues `api.*` mortes** (`api.ops_backlog`, `api.player_seasons`, `api.team_age_minutes`) dans une migration ultérieure une fois l'absence de référence dans `Vega-Status` confirmée.
2. **Suivi des 2 tables ultra-larges (`agg.team_season_stats` 540 cols, `agg.player_season_stats` 427 cols)** : `fillfactor=80`, autovacuum à 2 % et le garde `IS DISTINCT FROM` résorbent le bloat à court terme. Si le volume de métriques continue de croître au-delà de ~600 colonnes, envisager une séparation verticale (base vs avancées/paires) pour garder les lectures de listes/classements dans des tuples plus compacts.
3. **Audit périodique des index via `pg_stat_user_indexes` & `pg_stat_statements`** : maintenant que `179_statement_statistics.sql` est en place en production, exploiter un relevé hebdomadaire sur RDS pour repérer tout index à `idx_scan = 0` sur 30 jours et les requêtes à plus fort `total_exec_time` / `shared_blks_read`.
4. **Discipline de migrations sans blocage** : conserver systématiquement `SET LOCAL lock_timeout = '3s'` (désormais appliqué par défaut par `store.migrate()`) et privilégier `CREATE INDEX CONCURRENTLY` hors transaction pour tout index futur sur les partitions historiques déjà peuplées (> 1M lignes, notamment `core.match_actions` et `core.player_match_stats`).
