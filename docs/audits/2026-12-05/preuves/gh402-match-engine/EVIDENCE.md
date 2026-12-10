# Preuve E2E & TDD — GH #402 / VI-210 (P0-2 : Moteur de match, horloge Opta & vues SQL/API)

Date : 2026-12-05
Branche : `fix/p0-match-engine-and-sql`
Issue : `VegaInteligence/Vega-Sport#402` (Linear `VI-210`)
Document de modes de défaillance préalable : `docs/FAILURE_MODES_GH402_MATCH_ENGINE.md`

---

## 1. Environnement et prérequis

- PostgreSQL 18 local isolé (`pgvector/pgvector:pg18`, port `127.0.0.1:55499`, bases jetables initialisées par `python3 backend/ci/test_databases.py --suite all postgresql://postgres:v2-ci-only@127.0.0.1:55499`).
- Python `3.14.6` (`psycopg`, `numpy`), Node `v26.4.0`.

## 2. Ordre TDD vérifié

1. Modes de défaillance ME-1 à ME-7 documentés d'abord dans `docs/FAILURE_MODES_GH402_MATCH_ENGINE.md`.
2. Tests écrits avant toute implémentation (`backend/tests/test_p0_match_engine.py`, `backend/api/test/p0-match-engine.test.mjs`, `tests/p0-match-engine-live.test.mjs`) :
   - **RED avant implémentation** : 17/17 tests Python en échec (`failures=12, errors=7`), 3/3 tests Read API Node en échec, 1/1 test Site Node en échec.
3. Implémentation livrée dans :
   - `backend/vega/forecast.py` (symétrie terrain neutre `rates()`, `_knockout_play:final(..., neutral=True)`, 3-uples neutres dans `_league`/`_replays`/`_league_replays`, vraisemblance Dixon-Coles normalisée exacte `_rho_log_likelihood`/`fit`).
   - `dashboard/shared/inplay.js` (parité exacte `rates(..., neutral=True)` et `remaining()` après 90').
   - `backend/vega/inplay.py` (`normalize_clock`, `second_yellow` dédupliqué, exclusion `penalties`/`extra_time`, `coalesce(home_score_90, home_score)` + `ORDER BY m.id`, garde `spent >= 0`).
   - `backend/vega/calculator.py` (`GAME_STATE_GOALS_SQL` & `_match_states` basés sur `team_id`/`period`, temps additionnels réels & prolongations 120', `awarded` dans `STANDINGS_SQL`/`STANDINGS_STALE_SQL`, `KEEPER_ZERO_STATS` étendu aux gardiens remplaçants avérés sans toucher les joueurs de champ, garde fini `NaN`/`Infinity` sur colonnes `real`).
   - `backend/vega/probable.py` (gardien remplaçant issu de `e.sheet` dans `guess()`/`_fitted()`/`compute()`, blessures jour J `start <= day` avec garde anti-fuite `last_app < day`, support `core.opta_lineup_details` dans `SHEETS_BY_SEASON` & `_windows`).
   - `backend/vega/xg.py` (`period IS DISTINCT FROM 'penalties'` dans `_SHOTS`).
   - `backend/vega/rounds.py` (`round_state` retourne le total des matchs terminés pour déclencher `amended`, `ranked_at` sur `(season - 1, season, season + 1)`, ordre déterministe dans `GRADES`/`publish`).
   - `backend/vega/models.py` (`m.status = 'finished'` dans `refresh_squad_profiles`).
   - `backend/sql/204_p0_match_engine_and_sql.sql` (enregistrée dans `backend/vega/open_matchday_restore.py` et `backend/tests/test_deploy_migrations.py`) : `api.match_inplay_events`, `api.home_weight_v2` borné `>= 0`, `api.club_squad` sans fuite temporelle sur saisons historiques, gardes `m.status = 'finished'` et `period IS DISTINCT FROM 'penalties'` sur `api.keeper_shot_totals`, `api.player_shot_profile`, `api.player_pass_share`, `api.player_pass_partners`, `api.team_pass_edges`, `api.team_change_matches`.
   - `backend/api/src/routes/rankings.mjs` (`LIVE_SQL` + `api.match_forecasts` déclaré dans `READS`, normalisation horloge Opta, détection `extra` via `period`, alignement minute 0 sur `home_form`/`away_form`, `powerHistory` via `provisionalReason`).
   - `dashboard/frontend/src/services/forecasts.js` (`withLive` supporte `second_yellow` dédupliqué + normalisation horloge Opta).

## 3. Commandes exactes de reproduction & résultats

```bash
set -a; source /tmp/vega_test_env.sh; set +a

# 1. TDD + E2E PG18 + régression Python complète
PYTHONPATH=backend python3 -m unittest \
  backend/tests/test_p0_match_engine.py \
  backend/tests/test_forecast.py \
  backend/tests/test_inplay.py \
  backend/tests/test_rounds.py \
  backend/tests/test_probable_lineups.py \
  backend/tests/test_home_importance.py \
  backend/tests/test_deploy_migrations.py \
  backend/tests/test_open_matchday_window.py \
  backend/tests/test_vague2_worker_optimisations.py \
  backend/tests/test_bdd_optimisations.py \
  backend/tests/test_competition_logo_contract.py \
  backend/tests/test_ci_zones.py \
  backend/tests/test_models.py

# 2. Read API Node (PG18 réel, séquentiel comme CI)
node --test --test-concurrency=1 \
  backend/api/test/p0-match-engine.test.mjs \
  backend/api/test/inplay.test.mjs \
  backend/api/test/rankings.test.mjs \
  backend/api/test/home-importance.test.mjs \
  backend/api/test/profile-blocks.test.mjs \
  backend/api/test/performance.test.mjs

# 3. Site tests Node
node --test tests/p0-match-engine-live.test.mjs tests/forecasts.test.mjs tests/competition-logos-guard.test.mjs
```

### Résultats observés

| Suite | Attendu | Observé |
| --- | --- | --- |
| `test_p0_match_engine.py` | 17/17 OK (ME-1..ME-7 + E2E PG18) | **17/17 OK** |
| Régression Python (`test_forecast`, `test_inplay`, `test_rounds`, `test_probable_lineups`, `test_home_importance`, `test_deploy_migrations`, `test_vague2_worker_optimisations`, `test_bdd_optimisations`, `test_competition_logo_contract`, `test_ci_zones`, `test_models`) | 0 régression | **259/259 OK** (total 276/276 avec `test_p0_match_engine`) |
| `test_open_matchday_window.py` | 16/16 OK (vérification `REVIEWED_SCHEMAS`) | **16/16 OK** |
| Read API Node (`p0-match-engine`, `inplay`, `rankings` dont `GH141-k-n`, `home-importance`, `profile-blocks`, `performance`) | 54/54 OK, 0 `undeclared read` | **54/54 OK** |
| Site Node (`p0-match-engine-live`, `forecasts`, `competition-logos-guard`) | 19/19 OK | **19/19 OK** |

## 4. Limites résiduelles & étapes suivantes

- Ce lot P0-2 corrige strictement la justesse du moteur actuel (symétrie neutre, horloge Opta, `second_yellow`, SQL/API) sans modifier le schéma de `agg.forecast_models` ni de `agg.inplay_models`.
- Les refontes structurelles (modèle de buts Attaque/Défense unifié + CTMC in-play 1 minute + xPts Poisson-Binomial + Score Vega v10 / Issue `#125`) sont planifiées dans les lots Phase 1 et Phase 2.
