# Modes de défaillance — GH #411 / VI-215 (Phase 2 : Modèles RDS unifiés)

Document rédigé **avant** l'écriture des tests et du code (règle TDD stricte `AGENTS.md`). Inventorie les modes de défaillance, cas limites et propriétés mathématiques attendues pour les 6 chantiers de Phase 2 issus de l'audit des calculs du 2026-12-05.

---

## 1. Forecast Attaque/Défense + Sélections + Lineups pré-coup d'envoi (`backend/vega/forecast.py`)

| ID | Mode de défaillance | Cas limite | Résultat attendu |
|---|---|---|---|
| **P2-1a** | Le modèle 1D Elo ne distingue pas une équipe offensive/perméable d'une équipe défensive/stérile et ne pondère pas l'ancienneté des matchs ni le niveau de buts propre à chaque ligue. | Deux équipes de même Elo, l'une marquant/encaissant beaucoup et l'autre très peu ; matchs récents vs vieux de 2 ans. | `fit_attack_defense()` ajuste un modèle Poisson attaque/défense décru exponentiellement (`w = exp(-ξ Δt)`), avec intercept par ligue (`μ_league`), régularisation L2 (`sum(α)=sum(δ)=0`), et avantage domicile symétrique (`is_neutral=True` ⇒ échange exact `(home, away)`). |
| **P2-1b** | La grille Dixon-Coles ne vérifiait `τ > 0` que sur les matchs `≤ 1-1`, permettant des `ρ` invalides (`1 - λ_h λ_a ρ < 0`) sur les matchs à fort `λ` (rupture de normalisation). | Match déséquilibré avec `λ_h = 3.5, λ_a = 2.0`. | `fit_dixon_coles_rho()` vérifie `τ(i, j, λ_h, λ_a, ρ) > 0` sur **tous** les matchs du corpus pour les 4 scores bas `(0,0),(0,1),(1,0),(1,1)` ; somme de la grille exacte à `1.0`. |
| **P2-1c** | Aucun modèle dédié aux sélections nationales (`is_national = true`) et aucun pont pré-coup d'envoi entre `probable.py` et `lineup.py`. | Match international neutre ; match club avec XI probable connu (star blessée) avant XI officiel. | `fit_national_model()` (demi-vie 730 j, neutre symétrique) et `prematch_lineup_shift()` appliquant un décalage régularisé (`shrinkage = 0.65`) du XI probable par rapport au XI usuel (puis `1.0` à la confirmation officielle). |

## 2. In-Play CTMC v3 à pas 1 minute (`backend/vega/inplay.py`, `dashboard/shared/inplay.js`)

| ID | Mode de défaillance | Cas limite | Résultat attendu |
|---|---|---|---|
| **P2-2a** | `inplay-v2` applique le facteur de score (`ahead`/`behind`) statiquement sur tout le temps restant même si l'adversaire égalise à la minute suivante (non-markovien). | Match 1-0 à la 60e minute avec `ahead < 1, behind > 1` ; carton rouge ; temps additionnel aléatoire. | `ctmc_outcome()` / `ctmc_timeline()` (`inplay-v3`) propagent la distribution sur l'écart au score `d ∈ [-8, +8]` pas à pas (1 minute) avec intensités dépendantes de l'état courant `d` et mélange stochastique de temps additionnel `{2, 4, 6, 8}` min ; probabilités `≥ 0`, somme exacte `1.0`, parité Python–JS `< 1e-9`. |

## 3. xPts Poisson-Binomial tir par tir avec fusion des rebonds (`backend/vega/xpts.py`, `backend/vega/calculator.py`, migration `207`)

| ID | Mode de défaillance | Cas limite | Résultat attendu |
|---|---|---|---|
| **P2-3a** | `agg.xpts_v2` impose un plancher `0.01` sur `xG` (`0` tir vs `0` tir donne `xPts = 1.01` au lieu de `1.00` ; `0` tir vs `0.5` xG donne une probabilité de victoire non nulle !). | `0` tir vs `0` tir ; `0` tir vs 1 tir à `0.50` ; 1 penalty à `0.78` vs Poisson(0.78). | `match_xpts_from_shots()` retourne exactement `(0.0, 1.0, 0.0, 1.0)` sur `0 vs 0`, `(0.0, 0.5, 0.5, 0.5)` sur `0 vs [0.5]`, et `P(>=2 buts) == 0` sur 1 seul tir. |
| **P2-3b** | Deux tirs successifs en rebond (`≤ 6 s`) d'une même équipe sont mutuellement exclusifs : les traiter comme indépendants surestime `P(>=2 buts)` et l'espérance. | Deux tirs de la même équipe à `t=1200s (0.40)` et `t=1203s (0.50)`. | Fusion en une seule occasion de probabilité `1 - (1 - 0.40)(1 - 0.50) = 0.70`, avec `P(2 buts) = 0.0` ; persistance de `xw_total, xd_total, xl_total`. |

## 4. PPDA zonal réel + Backfill club Opta + `red_pm` + `covered_matches >= 5` (`backend/vega/club_indicators.py`, `backend/vega/models.py`, migration `207`)

| ID | Mode de défaillance | Cas limite | Résultat attendu |
|---|---|---|---|
| **P2-4a** | `ppda_approx` utilise `own_half_passes / (tackles + interceptions + fouls)` sur tout le terrain au lieu des zones 60% / 40% (`x <= 60` / `x >= 40`). | Actions Opta avec passes adverses en zone défensive (`x <= 60`) et actions défensives en zone offensive (`x >= 40`) vs actions dans sa propre surface (`x = 15`). | `zonal_ppda()` ne compte que les passes adverses réussies avec `x <= 60` et les actions défensives avec `x >= 40` (retourne `None` si dénominateur `0`). |
| **P2-4b** | `red_total` pénalise les équipes ayant joué plus de matchs ; clubs avec 1–4 matchs couverts polluent les centiles ; indicateurs Opta absents de `team_match_stats` non backfillés. | Club à 3 matchs couverts vs 6 matchs ; club avec `red_pm`. | Ajout de `red_pm` dans `club_indicators.INDICATORS`, garde `MIN_COVERED_MATCHES = 5` dans `models.py`, vue `agg.team_match_stats_enriched` et `agg.match_zonal_ppda` en migration `207`. |

## 5. xG v3 bi-niveau (`backend/vega/xg.py`)

| ID | Mode de défaillance | Cas limite | Résultat attendu |
|---|---|---|---|
| **P2-5a** | Les coordonnées Opta `0..100` déforment la surface de réparation (`x=83` correspond à `16.5m`, soit `17.85m` en linéaire → erreur de `1.35m` sur chaque tir dans la surface). | Tir au point de penalty Opta `(88.5, 50.0)` et limite surface `(83.0, 21.1)`. | `opta_to_meters(88.5, 50.0) == (94.0, 34.0)` (exactement `11.0m` du but) et `opta_to_meters(83.0, 21.1) == (88.5, 13.84)` (exactement `16.5m` du but et bord de surface). |
| **P2-5b** | Base `xg-lite` sans terme `log(1 + d)` et risque de fuite post-tir si des qualifieurs Opta (`102/103` cadre, `82` contré, `100/101` arrêté, `138` poteau) entrent dans `xg-opta`. | Qualifieurs mixtes pré-tir (`214` big chance, `15` tête, `108` volée) + post-tir (`102`, `82`, `138`). | `extract_preshot_qualifiers()` extrait uniquement les qualifieurs pré-tir autorisés et rejette/ignore strictement tout qualifieur post-tir (`POSTSHOT_QUALIFIER_IDS`). Monotonie stricte en distance (`d1 < d2 ⇒ xG(d1) >= xG(d2)`) et angle (`θ1 < θ2 ⇒ xG(θ1) <= xG(θ2)`). |

## 6. Actions (`actions.py`), Embeddings (`embedding.py`) et `/faced` (`profiles.mjs`)

| ID | Mode de défaillance | Cas limite | Résultat attendu |
|---|---|---|---|
| **P2-6a** | `actions.py` classe des taux bruts à 450 min sans régularisation Bayes empirique et n'expose pas les métriques natives `core.opta_player_xmetrics`. | Joueur à 450 min vs 2700 min au même taux brut ; métriques Opta natives. | `eb_shrink()` tire les taux à faible volume vers la moyenne du rôle ; `opta_xmetrics` exposé distinctement sous étiquette `opta_xmetrics` (jamais mélangé silencieusement avec VAEP/PV/xT). |
| **P2-6b** | `embedding.py` mélange gardiens et joueurs de champ dans les mêmes axes PCA et n'orthonormalise pas les vecteurs propres après itération de puissance. | Cohorte mixte gardiens + champ ; 10 axes extraits. | `orthonormalise()` garantit `|v_i · v_j - δ_ij| < 1e-9` ; séparation explicite `goalkeeper` vs `outfield` et `men` vs `women` (`profile-embedding-v3`). |
| **P2-6c** | `/faced` ignore `core.opta_player_xmetrics` (`gsaa`, `xgot_faced`) quand `core.shots` est vide et classe les gardiens sur un taux brut non régularisé à 30 tirs. | Gardien à 30 tirs vs 150 tirs au même taux brut ; gardien Opta sans `core.shots`. | `keeperStanding()` expose `shrunkPer100` (prior `KEEPER_PRIOR_SHOTS = 60` tirs) et migration `207` backfill `api.keeper_shot_totals` depuis `core.opta_player_xmetrics`. |
