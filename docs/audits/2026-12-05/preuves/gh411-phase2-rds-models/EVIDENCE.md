# Preuves de validation — GH #411 / VI-215 (Phase 2 : Modèles RDS unifiés)

- **Branche** : `feat/phase2-rds-models`
- **Issue GitHub / Linear** : `#411` / `VI-215`
- **Migration SQL** : `backend/sql/207_phase2_rds_models.sql` (enregistrée dans `backend/vega/open_matchday_restore.py` et `backend/tests/test_deploy_migrations.py`)
- **Date d'exécution** : `2026-12-05`
- **Base PG18 jetable locale** : `vega-calc-audit-pg18` (`127.0.0.1:55499`, PostgreSQL 18 via Colima Docker)

## 1. Discipline TDD stricte (RED → GREEN)

1. Modes de défaillance documentés en amont : `docs/FAILURE_MODES_GH411_PHASE2_RDS_MODELS.md` (`P2-1a..P2-6c`).
2. Tests écrits avant toute implémentation et confirmés en échec (`RED`) :
   - Python : `backend/tests/test_phase2_rds_models.py` (**9/9 RED** avant implémentation).
   - Node Read API & parité JS/Python : `backend/api/test/phase2-rds-models.test.mjs` (**RED** avant implémentation).

## 2. Changements livrés

- **Forecast v3 (`backend/vega/forecast.py`)** : `fit_attack_defense()` (Poisson attaque/défense avec décroissance exponentielle temporelle, intercept par ligue, régularisation L2 et symétrie neutre exacte), `fit_dixon_coles_rho()` vérifiant la positivité universelle `τ > 0` sur tout le corpus, `fit_national_model()` (demi-vie 730 j), `prematch_lineup_shift()` (pont `probable.py` → `lineup.py`, shrinkage 0,65 avant confirmation).
- **In-Play CTMC v3 (`backend/vega/inplay.py`, `dashboard/shared/inplay.js`)** : chaîne de Markov à pas 1 minute sur `d ∈ [-8, +8]` (`ctmc_outcome`/`ctmcOutcome`, `ctmc_timeline`/`ctmcTimeline`) avec intensités dépendantes de l'état et mélange stochastique de temps additionnel `{2, 4, 6, 8}` min. **Parité numérique Python–JS vérifiée : écart maximal absolu `5.551e-17`**.
- **xPts v3 Poisson-Binomial (`backend/vega/xpts.py`, `backend/vega/calculator.py`, `207_phase2_rds_models.sql`)** : convolution exacte tir par tir avec fusion des rebonds `≤ 6 s` (`1 - Π(1 - p_i)`), suppression du plancher artificiel `0.01` sur `0` tir (`agg.xpts_v3(0, 0) = (0, 1, 0, 1)` exact), persistance de `xw_total`, `xd_total`, `xl_total`.
- **Indicateurs clubs & PPDA zonal (`backend/vega/club_indicators.py`, `backend/vega/models.py`, `207_phase2_rds_models.sql`)** : `zonal_ppda()` et vue `agg.match_zonal_ppda` (passes adverses réussies `x ≤ 60` / actions défensives `x ≥ 40`), vue `agg.team_match_stats_enriched` (backfill Opta possession, grosses occasions, xG jeu ouvert/CPA), ajout de `red_pm` (`api.team_season` + `agg.metric_definitions`), garde `MIN_COVERED_MATCHES = 5` dans `models.py` (préserve les valeurs brutes sans polluer les centiles).
- **xG v3 bi-niveau (`backend/vega/xg.py`, `207_phase2_rds_models.sql`)** : calibration géométrique Opta par morceaux `opta_to_meters()` (point de penalty `(88.5, 50) → (94.0, 34.0)` = exactement `11.0 m`, bord surface `(83.0, 21.1) → (88.5, 13.84)` = exactement `16.5 m`), filtre pré-tir strict `extract_preshot_qualifiers()` rejetant tout qualifieur post-tir (`POSTSHOT_QUALIFIER_IDS`), terme monotone `log_distance`.
- **Actions v3, Embeddings v3 & `/faced` (`backend/vega/actions.py`, `backend/vega/embedding.py`, `backend/api/src/routes/profiles.mjs`, `207_phase2_rds_models.sql`)** : shrinkage Bayes empirique `eb_shrink()` + table/vue séparément étiquetée `agg.player_opta_xmetrics` / `api.player_opta_xmetrics`, Gram-Schmidt modifié `orthonormalise()` + séparation explicite `goalkeeper`/`outfield` et `men`/`women` (`profile-embedding-v3`), shrinkage gardien `KEEPER_PRIOR_SHOTS = 60` (`shrunkPer100`) et backfill Opta `gsaa`/`xgot_faced` dans `api.keeper_shot_totals`.

## 3. Commandes exactes de reproduction et résultats

```bash
set -a && source /tmp/vega_test_env.sh && set +a

# 1. Core Python PG18 (10 suites)
PYTHONPATH=backend:backend/tests python3 -m unittest \
  backend.tests.test_calculator backend.tests.test_audit_models \
  backend.tests.test_competition_logo_contract backend.tests.test_deploy_grants \
  backend.tests.test_schema backend.tests.test_profiles \
  backend.tests.test_phase2_rds_models backend.tests.test_audit_club_aggregates \
  backend.tests.test_deploy_migrations backend.tests.test_models
# Résultat : Ran 188 tests in 67.179s — OK

# 2. Modèles statistiques & fenêtre open-matchday (7 suites)
PYTHONPATH=backend:backend/tests python3 -m unittest \
  backend.tests.test_forecast backend.tests.test_forecast_evaluation \
  backend.tests.test_inplay backend.tests.test_xg \
  backend.tests.test_audit_xg_evaluation backend.tests.test_embedding \
  backend.tests.test_open_matchday_window
# Résultat : Ran 104 tests in 90.357s — OK

# 3. Worker & PannaData xG E2E (3 suites)
PYTHONPATH=backend:backend/tests python3 -m unittest \
  backend.tests.test_worker backend.tests.test_panna_hotfix_pn84_pn85_e2e
PYTHONPATH=backend:backend/tests python3 -m unittest \
  backend.tests.test_panna_phase3_and_track3_e2e -k xg
# Résultat : test_worker 59/59 OK, test_panna_hotfix_pn84_pn85_e2e 4/4 OK, test_panna_phase3_and_track3_e2e -k xg 2/2 OK

# 4. Read API Node PG18 (16 suites)
cd backend/api && node --test --test-concurrency=1 \
  test/phase2-rds-models.test.mjs test/players.test.mjs test/rankings.test.mjs \
  test/data-versions.test.mjs test/wave2-api-batching.test.mjs \
  test/public-cold-reads.test.mjs test/match-grade-precision.test.mjs \
  test/club-indicators.test.mjs test/inplay.test.mjs
# Résultat : 120/120 PASS (0 fail)

cd backend/api && node --test --test-concurrency=1 \
  test/club-similar.test.mjs test/gh399-live-probs.test.mjs \
  test/player-profiles.test.mjs test/player-replacements.test.mjs \
  test/profile-blocks.test.mjs test/read-api.test.mjs test/outfield-keeper-layout.test.mjs
# Résultat : 48/48 PASS (0 fail)

# 5. Contrats site / logos / gardiens
node --test tests/competition-logos-guard.test.mjs tests/match-live.test.mjs tests/player-faced.test.mjs
# Résultat : 12/12 PASS (0 fail)
```

## 4. Résumé

- **Total local PG18 exécuté et vert** : **537/537 tests PASS** (`357` Python + `168` Read API Node + `12` Site Node), `0` échec.
- **Limites connues** : Le refit sur la base de production RDS (table `agg.xg_models` en `xg-v3`, `agg.player_opta_xmetrics`, `agg.player_embeddings` en `profile-embedding-v3`) sera exécuté par le worker après merge et déploiement de la migration `207`.
