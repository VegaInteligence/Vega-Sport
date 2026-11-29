# Preuve d'exécution — Vague 2 : Optimisations Worker & BDD

Date : 29 novembre 2026  
Branche : `perf/vague2-worker-bdd` (worktree `/Users/lemonnierhugo/Agents/worktrees/vega-vague2-worker-bdd`, base `main` `35ba2f9b`)  
Issues fermées : `#159` (`VI-99`), `#160` (`VI-100`), `#161` (`VI-101`), `#162` (`VI-102`), `#163` (`VI-103`), `#164` (`VI-104`), `#165` (`VI-105`), `#168` (`VI-108`), `#169` (`VI-109`), `#170` (`VI-110`)

## 1. Environnement et prérequis

- Moteur SQL jetable : PostgreSQL 18.7 (`postgres:18-alpine`) via Colima Docker (`DOCKER_HOST=unix:///Users/lemonnierhugo/.colima/default/docker.sock`, port local `127.0.0.1:55432`), détruit en fin de validation (`docker rm -f vega-vague2-pg`).
- Python : 3.14 (`psycopg`, `urllib3==2.7.0`, `pyarrow==24.0.0`) ; Node.js : 24 (`backend/sources/bridge.mjs`).
- Modes de défaillance documentés **avant le code** dans [`docs/calculs/09-audit-2026-11/FAILURE_MODES_OPTIMISATIONS.md`](../../../calculs/09-audit-2026-11/FAILURE_MODES_OPTIMISATIONS.md) (`VAGUE2-1` à `VAGUE2-12`).

## 2. Commandes de reproduction exactes

```bash
# 1. Démarrer PostgreSQL 18 jetable et créer les bases de test Python
export DOCKER_HOST=unix:///Users/lemonnierhugo/.colima/default/docker.sock
docker run -d --name vega-vague2-pg -e POSTGRES_HOST_AUTH_METHOD=trust -p 127.0.0.1:55432:5432 postgres:18-alpine
eval "$(python3 backend/ci/test_databases.py --suite python postgresql://postgres@127.0.0.1:55432 | sed 's/^/export /')"
export PYTHONPATH=backend:backend/tests

# 2. Suite dédiée Vague 2 (écrite rouge avant implémentation : 12/12 rouges -> 12/12 verts)
python3 -m unittest backend/tests/test_vague2_worker_optimisations.py -v

# 3. Suites pures / infra / alertes / médias
python3 -m unittest \
  backend/tests/test_team_fit.py \
  backend/tests/test_transport.py \
  backend/tests/test_panna_infra.py \
  backend/tests/test_deploy_grants.py \
  backend/tests/test_cost_caps.py \
  backend/tests/test_pilot_bounds.py \
  backend/tests/test_alerts.py \
  backend/tests/test_media.py -v

# 4. Suites BDD & Worker (séquentielles) + syntaxe bridge.mjs
node --check backend/sources/bridge.mjs
python3 -m unittest \
  backend/tests/test_calculator.py \
  backend/tests/test_store.py \
  backend/tests/test_jobs.py \
  backend/tests/test_profiles.py \
  backend/tests/test_live.py \
  backend/tests/test_roles.py \
  backend/tests/test_bdd_optimisations.py \
  backend/tests/test_artwork.py \
  backend/tests/test_tm_history.py \
  backend/tests/test_deploy_migrations.py \
  backend/tests/test_worker.py \
  backend/tests/test_models.py \
  backend/tests/test_audit_models.py \
  backend/tests/test_sources.py \
  backend/tests/test_collection_wakeups.py \
  backend/tests/test_award_year_2020_order.py \
  backend/tests/test_player_grade_reasons.py \
  backend/tests/test_ci_zones.py \
  backend/tests/test_panna.py -v

# 5. Nettoyage conteneur
docker rm -f vega-vague2-pg
```

## 3. Résultats de validation

| Suite | Attendu | Résultat observé |
| --- | --- | --- |
| `test_vague2_worker_optimisations.py` (avant code) | 12/12 + 6/6 Codex en échec (rouge) | **12/12 + 6/6 FAIL/ERROR** confirmés avant implémentation |
| `test_vague2_worker_optimisations.py` (après code + correctifs Codex `VAGUE2-13`..`18`) | 18/18 PASS | **18/18 PASS** en `4,97 s` |
| Enchaînement shard `python-1` (`test_gh305_replacement_perf` → `test_vague2_worker_optimisations` → `test_schema` → `test_calculator`) | 46/46 PASS | **46/46 PASS** (`1 skipped` pgvector) en `11,06 s` |
| Suites pures & infra (`test_team_fit`, `test_transport`, `test_panna_infra`, `test_deploy_grants`, `test_cost_caps`, `test_pilot_bounds`, `test_alerts`, `test_media`) | 105/105 PASS | **105/105 PASS** (`78 + 25 + 2`) |
| Batch 1 BDD (`test_calculator`, `test_jobs`, `test_profiles`, `test_live`, `test_roles`, `test_bdd_optimisations`, `test_tm_history`, `test_deploy_migrations`) | 53/53 PASS | **53/53 PASS** |
| Suites BDD séquentielles (`test_store`, `test_artwork`, `test_vague2_worker_optimisations`, `test_models`, `test_audit_models`, `test_sources`, `test_collection_wakeups`, `test_award_year_2020_order`, `test_ci_zones`) | PASS | **212/212 PASS** (`6 skipped` préexistants sans dépendances réseau) |
| `test_worker.py` (après alignement de 2 assertions `#165`/`#168`) | 48/48 PASS | **48/48 PASS** en `20,94 s` |
| `test_player_grade_reasons.py` | 12/12 PASS | **12/12 PASS** |
| `test_panna.py` (`pyarrow 24.0.0`) | 55/55 PASS | **55/55 PASS** en `125,33 s` |
| `node --check backend/sources/bridge.mjs` | exit 0 | **Syntax OK** |

## 4. Benchmarks mesurés sur PostgreSQL 18.7

| Mesure | Avant / Référence | Après Vague 2 | Gain |
| --- | --- | --- | --- |
| `Store.save_family` (15 joueurs existants) — requêtes `core.provider_ids` | 62+ (resolve × 2 + Opta séparé) | **16** (1 par entité unique, `resolve` + `EXISTS` Opta sur `provider_ids_current` fusionnés, 0 en `_row()`) | **−74 %** de round-trips `provider_ids` |
| `Store.save_family` — `INSERT core.countries` / `core.assets` | 16 / 15 | **1 / 1** (cache transactionnel `_tx_cache()` savepoint-safe) | **−94 %** |
| `Store.save_family` — `INSERT core.player_match_stats` | 15 `execute()` ligne par ligne | **1 `executemany`** de 15 lignes (`0` `execute()`) | **15× moins** d'allers-retours |
| `core.assets` `n_tup_upd` sur 20 conflits répétés | 20 dead tuples | **0 dead tuple** (`ON CONFLICT DO NOTHING` CTE) | **−100 %** bloat |
| `power._percentile_sorted` (3 000 joueurs, écart `< 1e-12`) | `289,29 ms` (O(n²)) | **`1,31 ms`** (O(n log n)) | **220,8×** plus rapide |
| `team_fit.cohort_centiles` (3 000 joueurs, bit-exact) | `289,75 ms` (O(n²)) | **`3,12 ms`** (O(n log n)) | **92,9×** plus rapide |
| `models` calcul de rangs `bisect_right` (3 000 joueurs, bit-exact) | `197,08 ms` (O(n²)) | **`0,73 ms`** (O(n log n)) | **270,0×** plus rapide |
| `rounds.refresh` sur journée ouverte inchangée | Réécriture complète + TX | **0 écriture, 0 transaction** | **−100 %** écritures inutiles |
| `level.stale` après recalcul `S-1` sans changement de cellules | Cascade `S-1 → S` systématique | **`[]`** (0 cascade) ; **`[2025]`** dès mutation réelle (`agg.level_cells_digest`) | **0** recalcul en cascade inutile |

## 5. Couverture par issue

- `#159` (`VI-99`) : processus dédié `--calc-work {inline,process,only,off}` (`worker.yaml`), verrou non bloquant `pg_try_advisory_xact_lock(92002, cs)` dans `calculator.process_dirty()`, portée sélective `edition_wide=False` dans `save_family()` sautant `STANDINGS_SQL`, arrêt parallèle `_stop_children()`.
- `#160` (`VI-100`) : ordre `elo` → `S-1` → `S` dans `models.refresh_daily()`, colonne `agg.level_runs.prev_digest` + fonction `agg.level_cells_digest(smallint, text)` (migration `192`), garde de digest dans `level.stale()`.
- `#161` (`VI-101`) : `_tx_cache()` savepoint-safe, fusion `resolve` + Opta `EXISTS`, `core.assets` sans dead tuples, `SELECT` unique sur entités Opta existantes, `queue_first_seen` limité à `was_new`, `executemany` par groupe de colonnes dans `save_family()`.
- `#162` (`VI-102`) : `ops.rate_bucket` + `ops.acquire_rate_slot` / `ops.slow_rate_bucket` (migration `192`), `DbPacer` partagé inter-tâches ECS, jitter `[0 %, +50 %]`, plafond `Retry-After` à 30 s, interruption immédiate sur `stop()`.
- `#163` (`VI-103`) : `urllib3==2.7.0` épinglé + `PoolManager` keep-alive dans `pitchapi.py`, `sources/http.py` et `media.py` avec redirections strictes et lectures bornées.
- `#164` (`VI-104`) : `ops.daily_steps` (migration `192`), hydratation/persistance inter-redémarrages ECS, découplage `scope` / `archive twins`.
- `#165` (`VI-105`) : `SIDE_DAILY_EVERY = 300`, `SIDE_IDLE_MAX = 600`, `CALC_EVERY = 15`, remontée d'`inplay.refresh` et `returns.refresh` à 1× par passe `worker.daily()`, vérification `stop()` entre étapes.
- `#168` (`VI-108`) : `emit_metric()` (logs `step=... ms=... outcome=...` + EMF `Vega/Worker` faible cardinalité sous `VEGA_EMF_METRICS=1`), `jobs.claim()` renvoie `run_after` (`JobLagSeconds`), alarme CloudWatch `ScoreLagAlarm` + widget tableau de bord (`alerts.yaml`), déduplication `h2h_already_collected` dans `jobs.after_finished()` et `planner.after_summary()`.
- `#169` (`VI-109`) : sortie rapide `SIGTERM` (arrêt sans `calculate()` final, `StopTimeout: 60` sur `BackfillTask`), rangs/percentiles O(n log n) + `COPY` dans `models`/`power`/`team_fit`, `rounds.refresh` no-op, classe de verrou `92006` pour `ops.ensure_fetch_log_partition`, vérification S3 `HEAD` + `ChecksumSHA256` sans `GET` dans `media.py`, préparation Wikidata / `player_facts` hors transaction DB + commandes batchées `clubs`/`stadiums` dans `bridge.mjs`.
- `#170` (`VI-110`) : `handoff.is_settled()` accepte `unavailable` et `SETTLED_STATUSES` (`abandoned`/`postponed`/`cancelled`/`canceled`/`suspended`), scan unique `store.states()` + plafond `HANDOFF_MAX_WAIT` 6 h dans `Ingestor.step()`, cache joueurs `_player_cache` dans `Ingestor.follow()`.

## 6. Correctifs suite à la revue Codex PR #311 (1 P1 + 5 P2, 0 sécurité) et CI `python-1`

- **P1 (`VAGUE2-13`, `jobs.py` / `worker.py`)** : `jobs.release()` remet le job en `pending` (`attempts` décrémenté, `last_error_code = NULL`, 0 entrée `ops.parse_failures`, `ops.match_watch` préservé) sur `PitchError("STOPPED")` au lieu d'échouer définitivement et couper la veille de match lors d'un `SIGTERM`.
- **P2 (`VAGUE2-14`, `store.py`)** : `SELECT id FROM core.assets WHERE source_url=%s` dans un second ordre SQL si la CTE `ON CONFLICT DO NOTHING` renvoie 0 ligne sous conflit d'insertion concurrente MVCC (`0` dead tuple conservé).
- **P2 (`VAGUE2-15`, `worker.py`)** : persistance du jalon quotidien `"award due"` différée dans `ops.daily_steps` jusqu'à drainage complet de `_award_due` afin de préserver les années en attente et le `retry_at` 1 h après redémarrage ECS.
- **P2 (`VAGUE2-16`, `calculator.py`)** : comparaison par empreinte MD5 de `agg.match_zeros` avant/après `agg.refresh_match_zeros(cs)` en mode incrémental ; si le support édition d'une statistique rare bascule et modifie un match antérieur, élargissement automatique de `PLAYER_SQL` à toute l'édition (tout en sautant `STANDINGS_SQL`).
- **P2 (`VAGUE2-17`, `sources/wikidata.py`)** : découpage `BRIDGE_CHUNK = 5` sur `_prepare_clubs()` et `_prepare_stadiums()` avec isolation par lot pour persister l'avancement partiel en cas de timeout Node.
- **P2 (`VAGUE2-18`, `media.py` / `sources/http.py` / `pitchapi.py`)** : fermeture explicite de la réponse non lue et de sa socket (`resp.close()` + `resp._connection.close()`) avant `release_conn()` sur redirection, erreur HTTP ou corps tronqué, empêchant tout `ProtocolError`/`ResponseNotReady` sur le pool keep-alive.
- **CI `python-1` (`test_gh305_replacement_perf.py` / `test_vague2_worker_optimisations.py`)** : bascule de `test_gh305_replacement_perf.py` sur `VEGA_V2_AGG_TEST_DSN` et nettoyage séquentiel `DROP SCHEMA IF EXISTS ... CASCADE` dans `tearDownClass` pour garantir des bases vides à `test_schema` et `test_calculator`.
