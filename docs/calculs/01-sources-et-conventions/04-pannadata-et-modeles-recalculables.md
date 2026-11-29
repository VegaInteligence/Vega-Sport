# PannaData : données ingérées et modèles dérivés recalculables

Ce document décrit ce que Vega ingère depuis le dépôt GitHub `peteowen1/pannadata` (fenêtre **2021/2022 → aujourd’hui**) et inventorie les **modèles dérivés du bloc E** délibérément exclus de RDS, avec leurs entrées exactes et la manière de les recalculer ultérieurement dans `Vega-Prediction` ou `Vega-Sport`.

## 1. Ce que Vega ingère (blocs A, B, C, D)

Seules les **observations de matchs, clubs et joueurs** sont stockées dans RDS (schéma `core.*`, réconciliées sur un identifiant Vega unique via `core.provider_ids`, avec priorité Opta sur PitchAPI) :

| Bloc | Release GitHub (`peteowen1/pannadata`) | Fichiers | Fréquence | Tables cibles (`core.*`) |
| --- | --- | --- | --- | --- |
| **A. Référentiel & calendrier Opta** | `opta-latest` | `opta_fixtures.parquet`, `opta_players.parquet`, `squads.parquet` | Quotidien | `core.competitions`, `core.competition_seasons`, `core.teams`, `core.players` (avec date de naissance, nationalité, taille), `core.venues`, `core.referees`, `core.matches`, `core.team_seasons`, `core.provider_ids`, `core.entity_names` |
| **B. Détails de match & statistiques Opta** | `opta-latest` | `opta_lineups.parquet`, `opta_events.parquet`, `opta_shot_events.parquet`, `opta_shots.parquet`, `opta_player_stats.parquet` (293 colonnes), `opta_match_stats.parquet`, `opta_xmetrics_bymatch.parquet`, `opta_match_xg.parquet` | Quotidien | Tables Vega natives (`core.lineups`, `core.lineup_players`, `core.match_events`, `core.shots`, `core.player_match_stats`, `core.team_match_stats`, `core.player_match_advanced`, `core.team_match_advanced`, `core.match_coverage`) + tables dédiées partitionnées par `season_id` pour les colonnes Opta supplémentaires (`core.opta_player_match_extra`, `core.opta_player_xmetrics`, `core.opta_shot_aggregates`) |
| **C. Flux d’actions Opta** | `opta-latest` | 116 fichiers `events_<competition>.parquet` (~120 M lignes depuis 2021/22, 17 colonnes) | Quotidien | `core.match_actions` (partitionnée par `season_id`, avec `match_id`, `team_id`, `player_id` résolus en IDs Vega + clés Opta natives) |
| **D. Sources historiques figées (2021 → 18 avril 2026)** | `fbref-latest` & `understat-latest` | FBref : `metadata`, `summary`, `passing`, `passing_types`, `defense`, `possession`, `misc`, `keeper`, `shots`, `events`<br>Understat : `understat_metadata`, `understat_roster`, `understat_shots` | Figé (import historique unique) | Tables dédiées partitionnées par `season_id` (`core.fbref_player_match_stats`, `core.fbref_shots`, `core.understat_match_stats`, `core.understat_player_match_stats`, `core.understat_shots`) reliées aux mêmes `match_id`, `team_id`, `player_id` Vega (`provider = 'fbref'` / `'understat'`) |

Les fichiers Parquet sont lus en éphémère par la tâche ECS Fargate (`vega-v2-panna-sync`) et jamais conservés sur S3 ni dans RDS.

---

## 2. Modèles dérivés exclus de RDS (bloc E) : comment les recalculer plus tard

Le dépôt `peteowen1/pannadata` publie aussi les sorties des **modèles statistiques R** de l’écosystème Panna (`panna` / blog `inthegame.blog`). **Aucune de ces tables n’apporte d’observation terrain absente des blocs A + B + C + D** : toutes sont des sorties calculées à partir des événements, tirs, compositions, résultats et statistiques déjà ingérés dans `core.*`.

Elles sont exclues de RDS pour éviter de stocker ~15–25 Go de sorties de modèles tiers alors que Vega maintient ses propres modèles (xG Vega, Elo/niveaux, Indice Vega, pronostics). Voici le détail exact de chaque famille du bloc E afin de pouvoir les reproduire ou les améliorer dans `Vega-Prediction` / `Vega-Sport`.

### E1. Valorisation des actions et feuilles de match modélisées (EPV, WPA, Net Goals)

| Fichier PannaData (`blog-latest`) | Granularité | Ce qui est calculé | Entrées brutes présentes dans Vega (`core.*`) | Comment recalculer |
| --- | --- | --- | --- | --- |
| `action_equity_<saison>.parquet` (3 cols : `match_id`, `event_id`, `epv_credit`) | 1 ligne par action (~45 M lignes depuis 2021) | **EPV par action** (`epv_credit`) : variation de la probabilité de marquer − encaisser dans la possession entre l’état avant et après chaque action (équivalent VAEP / xT). | `core.match_actions` (`type_code`, `outcome_code`, `x`, `y`, `end_x`, `end_y`, `period_code`, `minute`, `second`, `qualifiers`), `core.matches` | Découper `core.match_actions` en chaînes de possession (SPADL / séquences jusqu’au tir ou perte), entraîner un modèle `P(but pour)` et `P(but contre)` par état d’action (gradient boosting / XGBoost / LightGBM), puis prendre `ΔEPV` entre actions successives et répartir le crédit entre passeur et receveur. |
| `game_logs_<saison>.parquet` (62 cols) | 1 ligne par joueur et par match | Agrégat match par joueur : **EPV** par compartiment (`epv_passing`, `epv_shooting`, `epv_dribbling`, `epv_aerial`, `epv_keeping`, `epv_defending`, `epv_shot_stopping`, `epv_duel_blame`, ajusté adversaire `opp_adj`), **WPA** (Win Probability Added : `wpa_total`, `wpa_as_actor`, `wpa_as_receiver`, `wpa_team_*`), **PSV / OSV / DSV** (Player/Offense/Defense Skill Value), **Net Goals** (`net_goals`, `ng_offensive`, `ng_defensive`), **PIERO** (score composite), **GSAA**, **Placement Added** (`xgot - xg`), **WOE** (Weight of Evidence sur duels aériens, dribbles, tacles). | `core.match_actions`, `core.shots`, `core.lineup_players`, `core.player_match_stats`, `core.opta_player_match_extra`, `core.opta_player_xmetrics`, `core.matches` | 1. **EPV par compartiment** : sommer `epv_credit` par `(match_id, player_id)` et famille de `type_code`.<br>2. **WPA** : utiliser un modèle de probabilité de victoire en cours de match `P(résultat | score, minute, cartons rouges, Elo pré-match)` (Vega possède déjà `backend/vega/inplay.py`) et sommer `ΔWP` attribué à chaque action/événement.<br>3. **PSV/OSV/DSV & Net Goals** : régression pondérée des box-scores (`core.player_match_stats` + `core.opta_player_match_extra` + `core.opta_player_xmetrics`) calibrée sur les buts / xG ajustés.<br>4. **GSAA & Placement Added** : directement dérivés de `core.shots` (`xgot - xg`, `xgot_faced - goals_conceded`). |
| `ng_breakdown_<saison>.parquet` & `ng_player_breakdown_<saison>.parquet` | Par action/type et par joueur/saison | Décomposition des **Net Goals** par famille d’action et contexte de jeu. | `core.match_actions`, `core.shots`, `core.lineup_players` | Somme des contributions `ΔEPV` / `Net Goals` groupées par `(player_id, season_id, type_code)`. |
| `keeper-style.parquet` (7 cols : `team_id`, `season_end_year`, `stat`, `after_date`, `club_style`, `shift`, `n90_before`) | Par club, saison et date | Mesure l’effet « style du club » (passes courtes vs relances longues, sorties de surface, volume de tirs subis) sur les statistiques des gardiens avant/après changement de club. | `core.player_match_stats`, `core.opta_player_match_extra`, `core.lineup_players`, `core.matches` | Agréger les statistiques gardien par `(team_id, season_id)` en fenêtre glissante avant `after_date`, puis estimer l’écart `shift` par joueur ayant changé de club. |

### E2. Classements globaux et courbes hebdomadaires de niveau joueur (EPR, PSR, RAPM, SPM, Skills)

| Fichier PannaData | Release | Ce qui est calculé | Entrées brutes dans Vega (`core.*`) | Comment recalculer |
| --- | --- | --- | --- | --- |
| `seasonal_xrapm.parquet` & `seasonal_rapm_raw.parquet` / `pooled_rapm_raw.parquet` | `ratings-data` | **RAPM / xRAPM** (Regularized Adjusted Plus-Minus) : impact offensif et défensif de chaque joueur sur les buts / xG de son équipe pendant qu’il est sur le terrain, en contrôlant simultanément les 21 autres joueurs présents. | `core.lineup_players` (titulaires), `core.match_events` (remplacements avec minutes et cartons rouges → découpage en *splints*), `core.shots` (xG par minute), `core.matches` (score final et ligue) | Découper chaque match en segments (*splints*) à temps de jeu constant (chaque changement ou carton rouge ouvre un nouveau segment), construire la matrice creuse `(+1 équipe pour, -1 équipe contre)` pondérée par durée, et ajuster une régression Ridge (`offense`, `defense`) avec prior SPM pour `xRAPM`. |
| `seasonal_spm.parquet`, `career_spm.parquet`, `career_panna.parquet`, `panna_ratings.parquet` | `ratings-data` & `blog-latest` | **SPM** (Statistical Plus-Minus : prédiction du RAPM à partir des statistiques individuelles par 90 min) et **Panna rating** (combinaison SPM + RAPM). | `core.player_match_stats`, `core.opta_player_match_extra`, `core.opta_player_xmetrics`, `core.lineup_players` + sorties xRAPM | Régression pénalisée (ElasticNet / Ridge) des box-scores par 90 min (ajustés par niveau de championnat) sur la cible `xRAPM`, puis combinaison bayésienne `prior = SPM` + vraisemblance `RAPM` pondérée par les minutes jouées. |
| `opta_skills.parquet` (159 cols, 107k lignes) | `opta-latest` | **Profil de compétences lissé** par joueur à date (159 stats par 90 min avec décroissance temporelle exponentielle et régression bayésienne vers la moyenne du poste). | `core.player_match_stats`, `core.opta_player_match_extra`, `core.lineup_players`, `core.matches` (`match_date`) | Pour chaque joueur et chaque métrique, calculer la moyenne pondérée par décroissance exponentielle `w = exp(-λ · Δjours)` et appliquer un shrinkage bayésien `(Σ w·x + k·μ_poste) / (Σ w·m + k)` vers la moyenne du poste (`primary_position`). |
| `opta_epr_weekly.parquet` (19,7 M lignes) & `opta_psr_weekly.parquet` (8,3 M lignes) | `opta-latest` | **Séries hebdomadaires** `EPR` (Estimated Player Rating, off/def) et `PSR` (Player Skill Rating, `osr`/`dsr`) calculées à chaque `snapshot_date` avec décroissance temporelle. | Mêmes entrées que `opta_skills` + `xRAPM` / `EPV` | Réévaluer les modèles SPM/EPV/skills à date glissante (hebdomadaire) en ne gardant que les matchs `match_date <= snapshot_date` avec décroissance temporelle. *Note :* pour des valeurs carrière antérieures à 2021, l’amorçage historique 2013–2020 ne serait pas dans la fenêtre 2021+. |

### E3. Prédictions de matchs, force des équipes et simulations

| Fichier PannaData | Release | Ce qui est calculé | Entrées brutes dans Vega (`core.*`) | Comment recalculer |
| --- | --- | --- | --- | --- |
| `predictions.parquet`, `match_features.parquet`, `predictions_YYYY-MM-DD.parquet` | `predictions-latest` & `predictions-history` | Pronostics 1N2 / buts attendus par match et variables explicatives (`match_features`), plus archive quotidienne. | `core.matches`, `core.lineup_players`, `core.shots`, `core.team_match_stats` | Vega possède déjà son propre moteur de pronostics et de projections ([03-pronostics-et-projections.md](../06-accueil-et-matchs/03-pronostics-et-projections.md), `backend/vega/forecast.py`), qui bénéficiera automatiquement de tous les matchs et xG Opta ingérés dans `core.*`. |
| `team_strength.parquet`, `league_strength.parquet`, `cup_pairwise.parquet`, `wc2026_*` | `blog-latest`, `opta-latest`, `wc2026-*` | Force des équipes (Elo / Panna / Tiento), force des ligues et simulations Monte Carlo de la Coupe du monde 2026. | `core.matches`, `core.competition_seasons`, `core.teams`, `core.lineup_players` | Vega calcule déjà son propre Elo clubs/nations, l’échelle commune des championnats (`backend/vega/power.py`) et les simulations Monte Carlo (`backend/vega/forecast.py`). |

### E4. Objets binaires R (non tabulaires, toujours exclus)

- `models/*.rds` (`epv_model.rds`, `wp_model.rds`, `xg_model*.rds`, `xgot_model*.rds`, `xpass_model.rds`) : modèles R sérialisés (XGBoost / GLM).
- `predictions-cache/*.rds` (`01_raw_data.rds` … `08_panna.rds`, `spm_panel.rds`) : caches intermédiaires R du pipeline de l’auteur.

---

## 3. Ce qui est déjà prêt dans RDS pour démarrer un recalcul

Une fois le backfill A + B + C + D terminé, toute étude ou nouveau modèle dans `Vega-Prediction` peut lire directement :

- **Séquences d’actions spatialisées (EPV, VAEP, xT, chaînes)** : `core.match_actions` joint à `core.matches` (`season_id`, `competition_season_id`, `match_date`).
- **Tirs & qualité de frappe (xG, xGOT, GSAA)** : `core.shots` + `core.opta_shot_aggregates`.
- **Splints & temps de jeu exact (RAPM / xRAPM / WPA)** : `core.lineup_players` + `core.match_events` (remplacements, cartons rouges, buts).
- **Box-scores complets (SPM, skills, rôles)** : `core.player_match_stats` + `core.opta_player_match_extra` (les ~220 métriques Opta additionnelles) + `core.opta_player_xmetrics` (+ `core.fbref_player_match_stats` et `core.understat_player_match_stats` pour 2021–avril 2026).
