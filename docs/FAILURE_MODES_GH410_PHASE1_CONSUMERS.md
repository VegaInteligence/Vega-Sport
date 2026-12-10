# Modes de défaillance — GH #410 / VI-214 (Phase 1.2 : Unification consommateurs backend/API sur v10 + RDS et reformulation substitutions)

Ce document est rédigé **avant** l'écriture des tests et du code (règle TDD stricte `AGENTS.md`). Il inventorie les modes de défaillance, cas limites et résultats attendus pour les 6 chantiers de Phase 1.2 issus de l'audit des calculs du 2026-12-05.

---

## 1. Lineup & `/api/forecasts/swap` (`backend/vega/lineup.py`, `backend/api/src/lineup.mjs`, `backend/api/src/routes/rankings.mjs`)

| ID | Mode de défaillance | Cas limite | Résultat attendu |
|---|---|---|---|
| **P12-1a** | `lineup.py` lit `agg.player_power_matches` (taux intra-ligue biaisé par l'Elo club) et moyenne uniformément les compositions passées avec des taux figés au passé (dérive fit/inférence vs `refresh_usuals()`). | Joueur transféré ou progression intra-saison ; club dont le XI évolue. | `lineup-v2` utilise les taux inter-ligues Score Vega v10 (`own`, sans double comptage `club`) et calcule `usual` en **EWMA** (demi-vie récente) avec les taux courants des titulaires (alignement fit/inférence). |
| **P12-1b** | Les gardiens sont exclus de `lineup.py` et refusés par `swapReason()` même lorsqu'ils disposent d'un `goals_prevented` / `gsaa` mesuré. | Gardien `measured = true` vs gardien non mesuré (`measured = false` ou `keeper_minutes = 0`). | Un gardien mesuré est pris en compte dans la valeur du XI et autorisé dans `/api/forecasts/swap` (avec un poids dédié) ; un gardien non mesuré retourne `reason = "goalkeeper_unmeasured"` / `"goalkeeper"`. |
| **P12-1c** | Inégalité de Jensen dans `replace()` et `/api/forecasts/swap` : l'espérance de points est évaluée contre un adversaire moyen unique `opponents = (L*N - E)/(N-1)` au lieu de la moyenne exacte sur les `N-1` adversaires réels de la ligue. | Ligue très hétérogène (ex. club fort à 1850 face à des adversaires entre 1350 et 1800). | `points_against_league(model, club_elo, opponent_elos, shift)` et `replace(..., opponent_elos=...)` calculent la moyenne exacte sur les `N-1` adversaires réels (rétrocompatible si un scalaire est fourni). |

## 2. Révélations (`backend/vega/breakout.py`)

| ID | Mode de défaillance | Cas limite | Résultat attendu |
|---|---|---|---|
| **P12-2a** | `breakout.py` classe les jeunes sur `agg.player_power.rate` (confondu par l'Elo du club : un jeune en club fort est sur-détecté). | Jeune joueur dans un club faible mais excellent `own` v10 vs jeune moyen dans un club fort. | `breakout-v3` utilise Score Vega v10 `agg.player_level.own` (repli explicite sur `agg.player_power.rate` uniquement en l'absence d'un run v10 publié). |
| **P12-2b** | `core.players.birth_date` (Wikidata seul) exclut de nombreux jeunes dont la date de naissance est connue dans Transfermarkt ou Opta. | Joueur avec `core.players.birth_date IS NULL` mais `birth_date` renseignée dans `core.player_profiles` (`transfermarkt`/`opta`). | Résolution unifiée `coalesce(p.birth_date, linked_birth_date)` (Transfermarkt puis Opta). |
| **P12-2c** | Les joueuses (`universe = 'women'`) sont absentes ou mélangées avec les hommes. | Saison avec réguliers H et F. | Seuils et centiles calculés séparément par `universe` (`men`, `women`). |
| **P12-2d** | Le seuil ponctuel ignore l'incertitude d'échantillon entre 270 et 600 min. | Deux candidats au même `own` observé, l'un à 280 min et l'autre à 750 min. | Calcul et persistance de `exceedance_prob = P(true_own >= threshold | own, minutes, prior_sd)` via distribution a posteriori normale conjuguée ; plus de minutes au-dessus du seuil → probabilité strictement plus élevée. |

## 3. Retours d'absence & Forme (`backend/vega/returns.py`, `backend/api/src/routes/player-form.mjs`)

| ID | Mode de défaillance | Cas limite | Résultat attendu |
|---|---|---|---|
| **P12-3a** | `returns.py` infère toute absence par un trou de 30 j / 4 matchs dans les apparitions (mélangeant blessure, suspension et choix tactique), indexe la courbe par rang d'apparition (masquant les matchs non joués / banc) et mélange gardiens et joueurs de champ. | Joueur revenu sur le banc au match 1 (0 min), puis titulaire 60 min au match 2 ; absence confirmée dans `core.player_injuries` / `core.player_suspensions` ; gardien vs joueur de champ. | `returns-v3` ancre les absences vérifiées sur `core.player_injuries` / `core.player_suspensions` (strictement as-of : `start_date <= back`), indexe la courbe sur les **matchs du club** (`0` min si DNP), sépare les courbes `outfield` et `goalkeeper`, et expose `absence_source` (`injury`, `suspension`, `lineup_gap`). |
| **P12-3b** | `player-form.mjs` classe par différence logistique `grade(z_last) - grade(z_before)` (compressant les hausses/baisses aux extrêmes : un saut de `+0.5σ` à `z=2.5` pèse ~3x moins qu'à `z=0`), autorise un changement de club dans la fenêtre de 10 matchs et ne signale pas les retours de blessure. | Joueur élite passant de `z=2.0` à `z=2.6` vs joueur moyen de `z=0.0` à `z=0.5` ; joueur transféré ; joueur en retour d'absence. | Classement par écart linéaire en espace `z` (`z_delta = z_last - z_before`), exclusion des transferts multi-clubs et sélections nationales dans la fenêtre des 10 matchs, et drapeau booléen `injury_return` exposé (champs existants préservés). |

## 4. Compatibilité d'équipe (`backend/vega/team_fit.py`, `backend/api/src/routes/profiles.mjs`)

| ID | Mode de défaillance | Cas limite | Résultat attendu |
|---|---|---|---|
| **P12-4a** | `team_fit.py` mélange H/F dans le même cohortage rôle/ligne ; impute silencieusement `running_m` et `sprints` à `0.0` quand `distance_m` est connu ; compte les cartons sans déduplication `second_yellow + red_card` ni filtre de couverture événements. | Match avec `distance_m = 10500`, `running_m = None`, `sprints = None` ; match avec `yellow_card` + `second_yellow` + `red_card` ; univers `women` vs `men`. | `team-fit-v2` sépare `men` et `women` dans `cohort_centiles`, suit des dénominateurs minutes séparés pour `distance`, `running` et `sprints` (`None` si non mesuré), applique le barème unifié `bool_or` FIFA (`yellow=1, second_yellow=3, red=4, yellow+red=5`) uniquement sur les matchs à événements couverts. |
| **P12-4b** | `compatibility()` dans `profiles.mjs` renormalise les poids quand `effort` est `null` (hors Premier League), donnant un bonus artificiel de `+2..+5` pts aux paires PL ; un gros `levelGap` peut produire un `score < 0`. | Paire identique avec `effort = 100` (PL) vs `effort = null` (Ligue 1) ; candidat avec `levelGap = 60`. | Neutralisation du biais de renormalisation sur les axes `notBelow` manquants (pénalité additive ou baseline neutre sans inflation PL) et borne inférieure `fit.score >= 0`. |

## 5. Reformulation `/api/teams/{id}/substitutions` (Décision #4 validée)

| ID | Mode de défaillance | Cas limite | Résultat attendu |
|---|---|---|---|
| **P12-5a** | `api.team_change_matches` (`085_change_scores_by_team.sql`) compte les buts de tirs au but (`period = 'penalties'`) dans `goals_for_then` et `z.scored`, corrompant `complete` et le score au 1er changement. | Match de coupe décidé aux tirs au but (`period = 'penalties'`). | Migration `206` filtre `e.period IS DISTINCT FROM 'penalties'` dans `api.team_change_matches`. |
| **P12-5b** | Framing causal trompeur sur `/api/teams/{id}/substitutions` (confond sélection du score au moment du changement et effet causal du banc). | Réponse API `/api/teams/{id}/substitutions`. | Contrat explicitement descriptif (`framing: "descriptive_non_causal"`, évolution du score après le 1er changement, sans allégation causale), tout en préservant les champs attendus par le frontend actuel. |

## 6. Cohérence Read API (`backend/api/src/routes/rankings.mjs`)

| ID | Mode de défaillance | Cas limite | Résultat attendu |
|---|---|---|---|
| **P12-6a** | `outOf100(elo, reference)` ancre le `/100` sur une référence mouvante de cohorte au lieu d'une ancre fixe (`1500.0`). | Club à 1700 Elo dans deux saisons dont la moyenne change. | Ancre fixe `FIXED_ELO_ANCHOR = 1500.0` (acceptant un second argument explicite si passé pour rétrocompatibilité des tests unitaires, mais défaut et routes clubs/ligues sur ancre fixe `1500.0`). |
| **P12-6b** | `matchOdds()` moyenne arithmétiquement des probabilités dé-viggées proportionnellement (biais favori-outsider + même poids pour un bookmaker à 9% de marge et un bookmaker sharp à 2%). | 2 bookmakers : sharp (marge 2%) et soft (marge 9%). | Dé-vigging exact de **Shin** par bookmaker + pondération par inverse de la marge `1 / (overround - 1 + 0.01)` ; somme exacte à `1.0`. |
| **P12-6c** | `comingMatches()` classe la difficulté du calendrier sur l'Elo brut des adversaires sans tenir compte du domicile/extérieur. | 5 matchs à domicile vs 5 matchs à l'extérieur contre les mêmes adversaires à 1600 Elo. | Ajustement lieu `± ELO_HOME` (65 pts : adversaire plus dur à l'extérieur `+65`, plus abordable à domicile `-65`) dans le calcul de `difficulty` et `rank` (tout en conservant `opponentLevel` lisible). |
| **P12-6d** | `matchGrades()` incrémente `++rank` séquentiellement même en cas d'ex-æquo exact sur `match_index` / `grade`. | Deux joueurs à égalité exacte (`match_index = 1.5`, `grade = 70.3`) suivis d'un troisième (`1.0`). | Classement ex-æquo standard (`1, 1, 3`). |
