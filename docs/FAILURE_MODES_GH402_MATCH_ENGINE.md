# Failure Modes — GH #402 / VI-210 (P0-2 : Moteur de match, horloge Opta & vues SQL/API)

Document rédigé **avant** l'écriture des tests et de l'implémentation (règle TDD stricte `AGENTS.md`).

---

## ME-1 : Symétrie terrain neutre (`forecast.py`, `dashboard/shared/inplay.js`) et vraisemblance Dixon-Coles

| ID | Mode de défaillance / cas limite | Résultat attendu |
| --- | --- | --- |
| ME-1a | `forecast.rates(model, e, e, neutral=True)` et `dashboard/shared/inplay.js:rates(model, e, e, true)` utilisent les coefficients `(a_home, b_home)` vs `(a_away, b_away)` sur terrain neutre, produisant `λ_home != λ_away` (+27 % en prod) pour deux équipes de même Elo. | Sur terrain neutre (`neutral=True`), les deux côtés utilisent `a_n = (a_home + a_away) / 2` et `b_n = (b_home + b_away) / 2` avec `Δ = (Elo_1 - Elo_2) / 400`. Pour `e1 == e2`, `λ_1 == λ_2` et `P(home) == P(away)`. Pour tous `(e1, e2)`, `rates(model, e1, e2, True) == rates(model, e2, e1, True)[::-1]` en Python ET en JS (parité exacte `1e-12`). En non-neutre (`neutral=False`), rien ne change. |
| ME-1b | `_knockout_play:final(a, b, legs, now)` appelle `tie(a, b, legs[:1], now)` sans `neutral=True` lorsqu'une finale tirée au sort est encore non jouée (`legs = [(a, b, None, None, None, None)]`), donnant l'avantage du terrain à `a`. | Une finale non jouée (`legs` présent avec score `None`) est jouée avec `neutral=True` (temps réglementaire et prolongation), produisant une probabilité de victoire symétrique (`≈ 0.50`) pour deux clubs de même Elo. |
| ME-1c | `simulate()`, `_replays()` et `_league_replays()` imposent `ELO_HOME` et les coefficients domicile/extérieur même pour une rencontre de ligue/phase neutre. | `fixtures` accepte des 2-uples `(h, a)` (non neutres, rétrocompatible) ET des 3-uples `(h, a, neutral)`. Pour un match neutre (`neutral=True`), `_replays` et `_league_replays` utilisent tous deux `(a_n, b_n)` sans `ELO_HOME` et produisent exactement le même résultat. |
| ME-1d | `forecast.fit()` maximise `∑ log τ(hs, as_)` uniquement sur les matchs `hs <= 1, as_ <= 1` sans vérifier la faisabilité des 4 cellules basses ni soustraire `log Z(λ_h, λ_a, ρ)` sur tous les matchs. | `forecast.fit()` évalue la log-vraisemblance normalisée exacte sur **tous** les matchs (cohérente avec `score_grid`), incluant `-log Z(λ_h, λ_a, ρ)` lorsque `max(0, τ)` tronque une cellule négative sur les grands écarts d'Elo, et récupère un `ρ` exact sous tirages Dixon-Coles et proche de `0` sous Poisson indépendant. |

---

## ME-2 : In-Play, horloge Opta, 2e jaune dédupliqué et alignement minute 0

| ID | Mode de défaillance / cas limite | Résultat attendu |
| --- | --- | --- |
| ME-2a | `api.match_inplay_events`, `inplay.EVENTS` et `forecasts.js:withLive` filtrent uniquement `red_card` et ignorent `second_yellow` (Opta n'émet que `second_yellow`), ou comptent double quand PitchAPI émet `second_yellow` + `red_card` pour le même joueur. De plus, les tirs au but (`period = 'penalties'`) ne sont pas filtrés. | Les exclusions `second_yellow` et `red_card` sont toutes deux prises en compte, **dédupliquées** par joueur (ou par `(team_id, minute, minute_added)` si `player_id IS NULL`) afin qu'une expulsion par double jaune ne compte jamais deux fois. `period = 'penalties'` est exclu. `api.match_inplay_events` expose `e.period::text AS period` en colonne finale. |
| ME-2b | Opta enregistre le temps additionnel de 1re mi-temps comme `(period='first_half', minute=47, added=0)` et de 2e mi-temps comme `(period='second_half', minute=94, added=0)`. `band(47, 0)` bascule en Q4 (`46–60'`), `remaining(47, 0)` renvoie un `spent < 0` à la 46e, `remaining(94, 0)` ne décroît pas, et `rankings.mjs` (`e.minute > 90`) déclenche à tort `extraTime: true` (120 min). | La normalisation d'horloge mappe `(period='first_half', m > 45)` → `(45, added + m - 45)` (bande 2, Q3) et `(period='second_half', m > 90)` → `(90, added + m - 90)` (bande 6, `after_90`, `remaining` décroissant). Dans `inplay.fit`, `spent >= 0` toujours. Dans `rankings.mjs`, `period='second_half', minute=94` NE déclenche PAS `extraTime` (timeline 91 points), tandis que `period='extra_time'` ou un match historique sans `period` avec `minute > 90` déclenche bien `extraTime` (121 points). `body.events` conserve strictement les 4 clés `minute,added,kind,side`. |
| ME-2c | `inplay.MATCHES` lit `home_score`/`away_score` sans `coalesce(home_score_90, home_score)` ni `ORDER BY m.id` (échantillonnage `fit_state` non déterministe) et `inplay.EVENTS` inclut des événements de prolongation dans le fit 90 min. | `inplay.MATCHES` utilise `coalesce(m.home_score_90, m.home_score)` et `ORDER BY m.id`; `inplay.EVENTS` exclut `period IN ('extra_time', 'penalties')`. |
| ME-2d | `/api/forecasts/live` à minute 0 (sans compositions confirmées) ignore `home_form` / `away_form` de `agg.match_forecasts`, divergeant de `/api/forecasts/match`. | `LIVE_SQL` joint `api.match_forecasts` en `LATERAL` (0 scan pour match inconnu, toujours 2 statements total) et applique `s.home_elo + coalesce(mf.home_form, 0)` / `s.away_elo + coalesce(mf.away_form, 0)` lorsque `!lineups`. |

---

## ME-3 : `calculator.py` (états de match Opta, `awarded`, gardien remplaçant, garde `NaN`/`Infinity`)

| ID | Mode de défaillance / cas limite | Résultat attendu |
| --- | --- | --- |
| ME-3a | `refresh_game_states` lit `e.score_home, e.score_away` (toujours `NULL` sur Opta) et ignore silencieusement 100 % des matchs Opta ; de plus `minute + added/100` compresse 90+6 en 90.06 et `end = 93.0` tronque les prolongations à 93 min. | `GAME_STATE_GOALS_SQL` lit `e.team_id, e.period::text` (plus `m.home_score_et, m.home_penalty_score`) et reconstruit le score courant cumulativement depuis `e.team_id` (valide à 100 % sur Opta et PitchAPI). Les temps additionnels de 1re MT sont plafonnés à 45' (jamais de durée négative en 2e MT), 2e MT en `90 + added` réelles, et un match avec prolongation se termine à `max(120.0, last_goal + 1)`. |
| ME-3b | `STANDINGS_SQL` et `STANDINGS_STALE_SQL` filtrent `m.status = 'finished'` uniquement, excluant les matchs `'awarded'` (forfaits 3–0) pourtant comptés par `forecast.py`. | `STANDINGS_SQL` et `STANDINGS_STALE_SQL` acceptent `m.status IN ('finished', 'awarded')`. |
| ME-3c | `KEEPER_ZERO_STATS` restreint la restauration des zéros gardien à `lp.position_id = 11`, excluant les gardiens remplaçants entrés en jeu (alors que `lp.position_id = 0` sur PitchAPI désigne aussi les joueurs de champ remplaçants). | La restauration `KEEPER_ZERO_STATS` couvre le gardien titulaire (`lp.position_id = 11`) ET un gardien remplaçant avéré (`lp.is_starter IS NOT TRUE` avec `r.position_id = 11` ou présence d'une stat spécifique gardien `saves`/`goals_conceded`/`punches`/`high_claims`/`keeper_sweeper`), sans jamais affecter un joueur de champ remplaçant (`lp.position_id = 0`). |
| ME-3d | Une valeur `NaN` ou `Infinity` dans une colonne `real` de `core.player_match_stats` ou `core.team_match_stats` empoisonne toute la somme de saison. | `_metric_aggregates` et `_ratio_aggregates` excluent `'NaN'::real`, `'Infinity'::real` et `'-Infinity'::real` sur les colonnes flottantes. |

---

## ME-4 : `probable.py` (gardien remplaçant du banc, blessures jour J, Opta `spots`/`labels`)

| ID | Mode de défaillance / cas limite | Résultat attendu |
| --- | --- | --- |
| ME-4a | Lorsque le gardien titulaire est blessé/suspendu/parti et que le gardien n° 2 n'est jamais entré en jeu (`came`), mais figurait sur la feuille de match (`e.sheet`, remplaçant non entré), `guess()` et `_fitted()` sortent un onze à 10 joueurs sans gardien. | Les gardiens remplaçants non entrés présents sur `e.sheet` (identifiés par `main_role(q) == "goalkeeper"` ou poste Opta `Goalkeeper`) rejoignent le pool de remplacement pour le poste `"G"` (dans `guess` et `_fitted`, et chargés dans `compute()`), produisant un onze complet à 11 joueurs avec le n° 2 au but, tout en conservant strictement l'interdiction de mettre un joueur de champ au but lorsqu'aucun gardien n'est sur les feuilles. |
| ME-4b | `injury_absence()` utilise `e["start"] < day`, manquant les blessures/maladies signalées le matin même du match (`start == day`) avant le coup d'envoi. | `injury_absence()` accepte `e["start"] <= day` avec garde anti-fuite `last_app is None or (last_app < day and last_app <= e["start"])` : un joueur déjà en jeu le jour `day` (`last_app == day`) n'est pas exclu rétrospectivement pour ce match, mais une blessure connue le jour J avant coup d'envoi l'exclut bien (remplace l'ancienne assertion `start == day` de `test_61e`). |
| ME-4c | Les feuilles Opta-only ont `pitch_x IS NULL, pitch_y IS NULL`, empêchant `_complete()` et `labels()` de fonctionner en `probable-v3`. | `SHEETS_BY_SEASON` joint `core.opta_lineup_details` en `LEFT JOIN`; lorsque `position_id`/`pitch_x`/`pitch_y` sont `NULL` sur un titulaire Opta, `_windows` déduit `position_id` et des coordonnées synthétiques cohérentes `(pitch_x, pitch_y)` depuis `(position, position_side, sub_position, formation)`. |

---

## ME-5 : `xg.py` (exclusion des tirs au but)

| ID | Mode de défaillance / cas limite | Résultat attendu |
| --- | --- | --- |
| ME-5a | `_SHOTS` dans `xg.py` ne filtre pas `s.period IS DISTINCT FROM 'penalties'`, mêlant les tirs au but aux penalties de match dans `PENALTIES` et `agg.shot_xg`. | `_SHOTS` ajoute `AND s.period IS DISTINCT FROM 'penalties'`; les tirs au but sont exclus de l'ajustement et du scoring xG. |

---

## ME-6 : `rounds.py` (amendement des matchs reportés, fenêtre 3 saisons `ranked_at`, ordre déterministe)

| ID | Mode de défaillance / cas limite | Résultat attendu |
| --- | --- | --- |
| ME-6a | `round_state()` retourne `len(played_on_time)` pour `played` : lorsqu'un match reporté > 4 jours après la médiane est joué après la clôture, `played` n'augmente jamais et la branche `amended` (`rounds.py:339`) est du code mort. | `round_state()` évalue la clôture sur `on_time`, mais retourne `total_played` (tous les matchs `finished` de la journée, y compris les matchs reportés joués ultérieurement). Lorsqu'un match reporté se termine après clôture, `total_played > before.played` déclenche `status = 'amended'` et incrémente `revision`. |
| ME-6b | `ranked_at(conn, season)` ne lit que `(season - 1, season)`, omettant `season + 1` pour les ligues en année civile dont la fin de saison tombe après août (`award_season_of == season + 1`). | `ranked_at()` interroge `season_id IN (season - 1, season, season + 1)`. |
| ME-6c | `GRADES` n'a pas de `ORDER BY`, rendant `team` et `match` non déterministes lorsqu'un joueur dispute deux matchs dans une semaine synthétique. | `GRADES` trie par `g.match_id, g.player_id`, et `publish()` retient de façon déterministe le match le plus contributif (`(minutes, z, -match_id)`). |

---

## ME-7 : Vues/fonctions SQL & Read API (`204_p0_match_engine_and_sql.sql`, `rankings.mjs`, `models.py`)

| ID | Mode de défaillance / cas limite | Résultat attendu |
| --- | --- | --- |
| ME-7a | `api.home_weight_v2` devient négatif sous 1400 Elo : `stakes > 1` (finale, Coupe du monde) rend un match sous 1400 Elo **moins** important qu'un match ordinaire. | `level` est borné à `greatest(0.0, ((home + away) / 2 - centre) / divisor)`. Strictement non-négatif et monotone en Elo, sans inversion de signe sous 1400 Elo, et bit-à-bit identique au-dessus de `centre`. |
| ME-7b | `api.club_squad(season_key, club_key)` sert la photo courante `core.provider_clubs` même pour une saison historique (`season_key < saison courante`), créant une fuite temporelle. | Pour la saison courante (`season_key >= max(season_id)` non-archive/non-cup), conserve `core.provider_clubs` (et respecte la quarantaine). Pour une saison historique (`season_key < max(season_id)`), reconstruit la valorisation d'effectif as-of fin de saison (`make_date(season_key + 1, 6, 30)`) à partir de `core.player_market_values` et de l'effectif ayant joué cette saison (ou ne retourne rien si aucune donnée historique n'existe, sans fuiter la photo actuelle). |
| ME-7c | `rankings.mjs:powerHistory` calcule `provisional: r.eligible === false || r.linked === false`, marquant à tort tout l'historique féminin (`universe = 'women', linked = false`) comme provisoire. | `powerHistory` sélectionne `universe, team_is_national, in_league` et utilise `provisionalReason(r) !== null`. |
| ME-7d | `api.keeper_shot_totals`, `api.player_shot_profile`, `api.player_pass_share` (CTE `league`), `api.player_pass_partners`, `api.team_pass_edges`, et `models.py:refresh_squad_profiles` omettent `m.status = 'finished'`; `api.team_change_matches` et les vues de tirs omettent `period IS DISTINCT FROM 'penalties'`. | Toutes ces requêtes/vues filtrent `m.status = 'finished'` et excluent `period = 'penalties'` sur les tirs/buts. |
