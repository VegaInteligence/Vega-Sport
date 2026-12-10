# PitchAPI : couverture complète, métriques physiques et écarts par rapport au contrat publié

Ce document vérifie l'intégralité du contrat publié sur **`https://pitchapi.dev`** (`llms-full.txt` et `openapi.json`, vérifiés le **7 décembre 2026** : **45 opérations**, **88 définitions de métriques**, **22 champs de tir**, **9 types de valeurs joueur**) face au collecteur réel de Vega-Sport (`backend/vega/pitchapi.py`, `normalize.py`, `schema_contract.py`, `live/pitchapi_adapter.py`, `live/model.py`).

---

## 1. Synthèse : récupérons-nous toutes les données PitchAPI ?

| Périmètre PitchAPI | Contrat `pitchapi.dev` | Collecte Vega-Sport | Verdict |
| --- | --- | --- | --- |
| **Tirs (`/matches/{id}/shots`)** | 22 champs (`x`, `y`, `expected_goals`, `expected_goals_on_target`, `goal_crossed_y/z`, `blocked_x/y`, `is_on_target`, `is_inside_box`, `is_blocked`, `is_own_goal`, `is_saved_off_line`, `keeper`, `situation`, `shot_type`, `event_type`, `minute`, `minute_added`) | **22 / 22 champs ingérés** dans `core.shots` ([normalize.py](../../../backend/vega/normalize.py#L646-L771)) | **100 % collecté.** L'écart est uniquement côté affichage : `GoalMouth` (`goal_crossed_y/z`) n'est rendu que pour les tirs au but dans `MatchShotMap.jsx`. |
| **Stats joueur & physiques (`/players`, `/players/halves`)** | 9 formats `stat.type` (`integer`, `double`, `fraction`, `fractionWithPercentage`, `percentage`, `distanceWithPercentage`, `distance`, `speed`, `fantasyPoints` + `boolean` ignoré), dont le groupe `physical_metrics` | **9 / 9 formats gérés** ([normalize.py](../../../backend/vega/normalize.py#L352-L374)) et **6 / 6 clés physiques ingérées** ([schema_contract.py](../../../backend/vega/schema_contract.py#L112-L154), [074_source_fields.sql](../../../backend/sql/074_source_fields.sql)) | **100 % collecté** (`.total` de `physical_metrics_walking` mappé vers `distance_m` dans `PLAYER_TOTAL_KEYS`). |
| **Stats équipe (`/stats`)** | `All`, `FirstHalf`, `SecondHalf` + physiques équipe + `poss_won_*_3rd`, `recoveries`, `final_third_entries`, `penalty_area_entries`, `ppda` | **100 % ingéré** dans `core.team_match_stats` | **Complet.** |
| **Analytique avancée, Réseaux & Heatmaps (`/advanced`, `/advanced/players`, `/advanced/network`, `/heatmaps`)** | **88 métriques documentées** (possession value, passing, carrying, creation, defending, territory, tempo, goalkeeping, pass network, shooting) + grille `16×12` | **88 / 88 couvertes** (seul `creation.chances_created`, doublon exact documenté de `passing.key_passes`, est ignoré ; les 4 ratios `Shooting` sont calculés) | **100 % collecté.** |
| **Match, Compos, Événements, Momentum, H2H, Référentiel** | 20 routes REST collectées par `pitchapi.py` (les 5 autres routes `/players/{pid}*` et `/shots/{sid}` sont des sous-vues unitaires des mêmes données) | **20 / 20 routes collectées** ([pitchapi.py](../../../backend/vega/pitchapi.py#L28-L55)) | **100 % collecté.** |
| **Live (`/matches/{id}/live` & `/live/stream`)** | Score, horloge, `events` (avec `assist` + `detail`), `stats` complets, **`stats_halves` (`first`/`second`)**, **`lineups` & `on_pitch`** (statut terrain/banc/sorti/rouge + **`stats[]` live par joueur**) | Score, horloge, événements (sans `detail`) et **16 stats équipe** (`model.TEAM_STATS`) uniquement ; `lineups` lu en mémoire pour le c.s.c. puis écarté | **Partiel — principal gisement PitchAPI non exploité.** |
| **Webhooks (`/v1/webhook-endpoints*`)** | Push signé HMAC-SHA256 (`match.finished`, `match.lineups`, `match.status`, `export.completed`) | **Branché en réveil ciblé** : Lambda publique `vega-v2-live-webhook` ([webhooks.mjs](../../../backend/api/src/webhooks.mjs)) → DynamoDB `vega-v2-live-webhooks` → worker ECS ([webhooks.py](../../../backend/vega/webhooks.py)) accélérant `ops.match_watch`, `score/summary` et `details/lineups` | **Opérationnel** (réduction de latence compos & fin de match sans stocker de payload brut). |
| **Bulk Exports (plan Data, 10 routes)** | 16 datasets en Parquet/NDJSON, mode incrémental & planifié | Non branchés | **Non utilisé** (utile pour backfills rapides sans appels REST unitaires). |

---

## 2. Vitesse et distance des joueurs : ce que nous avons réellement

Oui : **Vega-Sport collecte, stocke et affiche déjà la vitesse et la distance des joueurs** issues de PitchAPI lorsqu'elles sont présentes dans le flux.

### Correspondance exacte (`schema_contract.py` + `normalize.py`)

| Clé PitchAPI | `stat.type` | Colonne RDS (`core.player_match_stats`, `player_match_half_stats`, `team_match_stats`) | Affiché en UI ? |
| --- | --- | --- | --- |
| `physical_metrics_distance_covered` | `distance` | `distance_m` | Oui — onglet **Physique** du profil joueur ([PlayerPhysical.jsx](../../../dashboard/frontend/src/components/PlayerPhysical.jsx)) |
| `physical_metrics_topspeed` | `speed` | `top_speed_kmh` *(joueur uniquement)* | Oui — courbe **Vitesse de pointe par match** + médiane |
| `physical_metrics_number_of_sprints` | `integer` | `sprints` | Oui — sprints / 90 min |
| `physical_metrics_running` | `distanceWithPercentage` | `running_m` (+ `total` → `distance_m`) | Oui — distance en course / 90 min + barre d'allures |
| `physical_metrics_sprinting` | `distanceWithPercentage` | `sprinting_m` (+ `total` → `distance_m`) | Oui — distance en sprint / 90 min + barre d'allures |
| `physical_metrics_walking` | `distanceWithPercentage` / `distance` | `walking_m` (ajouté par [074_source_fields.sql](../../../backend/sql/074_source_fields.sql)) | Oui — ligne **Distance en marche** + segment **Marche** dans la barre d'allures ([220_physical_walking_read.sql](../../../backend/sql/220_physical_walking_read.sql), [PlayerPhysical.jsx](../../../dashboard/frontend/src/components/PlayerPhysical.jsx)) |

### Limites et points d'attention vérifiés
1. **Couverture fournisseur limitée :** la documentation officielle PitchAPI classe explicitement `physical_metrics` comme **« Rarely available — Distance covered, sprints, and top speed. From tracking data. »** Ces valeurs n'existent donc que sur les compétitions/matchs suivis en tracking par la source amont (ex. Ligue des Champions et certains grands championnats), jamais sur les 77 ligues.
2. **Physique équipe affiché sur match et club :** `core.team_match_stats` (`distance_m`, `walking_m`, `running_m`, `sprinting_m`, `sprints`) est exposé par `/api/matches/{id}/stats` (groupe `Physical` → section **Physique** de l'onglet Statistiques de la fiche match) et par `team-stats.mjs` / `club-scout.js` (famille **Physique** de l'onglet Statistiques du profil club, masquée automatiquement pour les compétitions non suivies).
3. **Table `core.player_physical_match` inutilisée par la Read API :** `/api/players/{id}/physical` lit `core.player_match_stats` via `api.player_physical_matches` ; la table `core.player_physical_match` (qui prévoyait `hsr_m`, accélérations/décélérations et 5 zones d'allure) n'est alimentée par aucun flux PitchAPI.

---

## 3. Ce que PitchAPI propose encore et que Vega-Sport ne capte pas (Live, Exports)

### A. Données Live écartées par `live/pitchapi_adapter.py`
Sur `GET /v1/matches/{id}/live` et `GET /v1/matches/{id}/live/stream`, PitchAPI envoie déjà dans chaque `LiveSnapshot` :
- **`lineups` & `on_pitch`** : compositions live complètes (`formation`, `confirmed`, `coach`, `starters`, `subs`), statut exact de chaque joueur (`on_pitch`, `bench`, `subbed_off`), `subbed_on_minute`, `subbed_off_minute`, `red_card_minute`.
- **`lineups.*.starters[].stats`** : ligne statistique **live par joueur** pendant le match (buts, tirs, passes, etc. — hors note fournisseur qui reste exclue chez Vega).
- **`stats_halves`** : statistiques d'équipe live découpées par mi-temps (`first` / `second`).
- **Stats équipe live hors allowlist** : [live/model.py](../../../backend/vega/live/model.py#L19-L36) filtre uniquement 16 clés dans `TEAM_STATS`, alors que le snapshot live PitchAPI transporte aussi les stats de pressing, duels et passes par zone.
- **`events[].detail`** : précision factuelle d'événement (ex. `header`, `Tactical`).

### B. Bulk Exports (Plan Data — 10 routes `/v1/exports*`)
- 16 datasets complets exportables en **Parquet** ou **NDJSON** (mode incrémental `since` et planifié) couvrant l'ensemble des tables PitchAPI y compris `/advanced`, mi-temps et réseaux de passes.

---

## 4. Champs volontairement écartés côté post-match (normal)
- `rating_title` (supprimé par la migration `108` : remplacé par la Note du match Vega).
- `creation.chances_created` dans `/advanced` (doublon exact de `passing.key_passes` selon la doc PitchAPI).
- `xg_and_xa` et `shot_accuracy` dans `/players` (dérivés directement de `xg`, `xa`, `shots_on_target` et `total_shots`).
- Statuts `boolean` (ex. indicateur `shotmap`, explicitement à ignorer selon la doc PitchAPI).
