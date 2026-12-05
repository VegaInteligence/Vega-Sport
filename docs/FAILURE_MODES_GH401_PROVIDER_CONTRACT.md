# Failure Modes — GH #401 / VI-209 (P0 Contrat fournisseur Opta / PitchAPI)

Ce document décrit les modes de défaillance, cas limites et résultats attendus **avant** écriture des tests et du code pour l'issue [#401](https://github.com/VegaInteligence/Vega-Sport/issues/401) (`VI-209`).

## PC-1 — Coupes Opta (`cup_key IS NULL, kind = 'cup'`) polluant `agg.league_levels`, `league_level_seasons` et `award.py`

- **Cause** : `power.ELO_MATCHES` et `power.home_leagues()` / `power.league_seasons()` testent uniquement `cs.cup_key IS NULL` et `country_code NOT LIKE 'INT%'`. Or PannaData/Opta ingère 39 coupes domestiques et continentales (`Copa del Rey`, `Coppa Italia`, `Taça da Liga`, `FA Cup`, `DFB-Pokal`, `Coupe de France`, `Serbian Cup`, `Copa Libertadores`, `CONCACAF Champions Cup`, etc.) avec `cup_key IS NULL`, `kind = 'cup'` et un `country_code` national ou continental (`ESP`, `ITA`, `POR`, `SAM`, `NAM`).
- **Symptômes en production** : Taça da Liga (#6), Coppa Italia (#7), Copa del Rey (#13) apparaissent dans `agg.league_levels`, déplacent `R_ref`, et dans `award.py` (`elif league_level is not None and top and cup_key is None:` testé avant `kind == 'cup'`), Copa del Rey / Serbian Cup / CONCACAF Champions Cup sont classées comme championnats (`kind='league'`).
- **Cas limites & exigences** :
  1. Les coupes (`c.kind IN ('cup', 'international')`) ne doivent **jamais** entrer dans `home_leagues()`, `league_seasons()`, `agg.league_levels` ni `agg.league_level_seasons`.
  2. Les matchs de coupes (domestiques et continentales) doivent **rester** dans `power.elo_matches()` et `agg.team_elo` afin de continuer à fournir des liens Elo inter-ligues (`league_links`).
  3. Les championnats PitchAPI legacy dont `core.competitions.kind IS NULL` doivent **continuer** d'entrer dans `agg.league_levels` (jamais de filtre `kind = 'league'` strict qui les exclurait !).
  4. Les tuples 12/13 colonnes des tests existants (`home_leagues`, `league_seasons`) doivent rester rétrocompatibles.
  5. Dans `award.py`, `kind == 'cup'` est évalué **avant** `league_level is not None` ; une coupe domestique Opta (`cup_key IS NULL`, `country_code` national hors codes continentaux) alimente `NATIONAL_CUP` et `held`, et les tournois majeurs Opta (`UEFA_Euros`, `Copa_America`, `AFCON`, `Club_World_Cup`, `UEFA_Champions_League`, `UEFA_Europa_League`, `UEFA_Conference_League`, `FIFA_World_Cup`, `Copa_Libertadores`) résolvent leur prestige même sans clé PitchAPI.
  6. Dans `forecast.py:SEASON`, `domestic` exclut explicitement `c.kind IN ('cup', 'international')`.

## PC-2 — Inversion des postes Opta (`defender: 32` / `wing back: 35`) et perte du côté (`position_side`)

- **Cause** : `panna/catalog.py` mappe `defender -> 32` (`32 % 10 = 2`, `wide=True` → `full_back`) et `wing back -> 35` (`wide=False` → `centre_back`), ignore `position_side` et `team_formation` pour les défenseurs, milieux, milieux offensifs et attaquants, et mappe `OPTA_SUB_POSITION_ID["attacking midfielder"] = 2` (`'M'`) alors que le titulaire `85` est dans `'O'`.
- **Cas limites & exigences** :
  1. Une fonction pure `opta_position_id(position, position_side=None, sub_position=None, formation=None)` (et son jumeau SQL immuable `core.opta_position_id`) décode :
     - `goalkeeper` → `11` (`goalkeeper`, `'G'`), sub → `0` (`'G'`).
     - `defender` en défense à 3 (`formation` commençant par `3-`) → `34`/`35`/`36` (tous `centre_back`, `centre_back_slot=True`, `35` pour l'axial `pos % 10 == 5`).
     - `defender` en défense à 4/5 ou formation absente : `Left` → `32` (`full_back`, `'D'`), `Right` → `38` (`full_back`, `'D'`), `Centre`/`Left/Centre`/`Centre/Right`/`None` → `34`/`35`/`36` (`centre_back`, `'D'`).
     - `wing back` : `Left` → `51`, `Right` → `59`, défaut → `51` (`full_back` dans toutes les formations, `core.position_group = 'D'`, `centre_back_slot = False`).
     - `defensive midfielder` → `64`/`65`/`66` (`defensive_midfielder`, `'M'`).
     - `midfielder` : `Left`/`Right` en ligne de 4+ milieux (`4-4-2`, `3-4-3`, `3-5-2`, `4-1-4-1`, `4-5-1`) → `72`/`78` (`wide_midfielder` en 4-back, `full_back` en 3-back), mais en ligne de 2–3 milieux (`4-3-3`, `4-2-3-1`, ou formation inconnue) → `74`/`76` (`central_midfielder`, `'M'`).
     - `attacking midfielder` : `Left` → `92`, `Right` → `98` (`winger` dans toutes les formations, `'O'`), `Centre`/`None` → `85` (`attacking_midfielder`, `'O'`).
     - `forward`/`striker` : `Left` → `102`, `Right` → `108` (`winger`, `'O'`) quand la dernière ligne de la formation n'est pas à 2 attaquants (`lines[-1] != 2`, ex. `4-3-3`/`3-4-3`), mais `104`/`105`/`106` (`centre_forward`, `'O'`) en attaque à 2 (`4-4-2`/`3-5-2`) ou au centre/`None`.
     - `substitute` + `sub_position = "attacking midfielder"` → `3` (`'O'`, cohérent avec titulaire `85 -> 'O'`).
  2. **Préservation PitchAPI** : dans `power.PLAYER_MATCHES`, le décodage `core.opta_position_id` s'applique uniquement lorsque les coordonnées tactiques PitchAPI sont absentes (`lp.pitch_x IS NULL`) et qu'une ligne `core.opta_lineup_details` existe ; un match PitchAPI avec `lp.pitch_x IS NOT NULL` conserve intact son `lp.position_id`.
  3. **Effet immédiat en production** : un DC Opta (ex. Pau Cubarsí) déjà stocké avec `lp.position_id = 32` et `opta_lineup_details(position='Defender', position_side='Centre')` est lu immédiatement comme `35` (`centre_back`) par `power.PLAYER_MATCHES`, `level.py`, `award.py`, `arrival_grades.py` et `rounds.py`.

## PC-3 — Zéros `progressive_carries` et `passes_into_final_third` Opta (+ parité CSC `is_own_goal`)

- **Cause** : Opta omet les `0` de `progressiveCarries` comme `NULL` dans `core.player_match_advanced`, et `power.ZERO_IN_MATCH` n'inclut pas `progressive_carries` (ni `progressive_passes`). Opta laisse aussi `core.player_match_stats.passes_into_final_third` à `NULL` alors que `successful_final_third_entries` est ingéré dans `core.opta_player_match_extra`.
- **Cas limites & exigences** :
  1. `power.ZERO_IN_MATCH` inclut `"progressive_carries"` et `"progressive_passes"` : tout joueur mesuré (`measured=True`) d'un match où au moins un joueur a `> 0` reçoit `0.0`, tandis qu'un match sans suivi des carries (tous à `NULL`) reste à `None`.
  2. Dans `panna/ingest.py:load_player_stats`, pour un joueur mesuré (`is_measured=True`), si `progressiveCarries` est `NULL` mais `carries` est connu (ou qu'un autre joueur du même match dans le lot a `progressiveCarries > 0`), écrire `0` dans `core.player_match_advanced.progressive_carries` ; mapper `successfulFinalThirdEntries` vers `passes_into_final_third` (avec `0` quand `is_measured` et la colonne est suivie dans le match).
  3. Dans `power.PLAYER_MATCHES`, coalescer `coalesce(s.passes_into_final_third, ox.successful_final_third_entries)` via `LEFT JOIN core.opta_player_match_extra ox` pour réparer immédiatement les matchs Opta déjà en RDS.
  4. Dans `panna/ingest.py:load_events`, un CSC (`is_og=True`) est auto-vérifié par rapport au score officiel `(home_score, away_score)` : si l'inversion du camp de l'OG fait concorder le décompte des buts avec le score officiel (alors que le camp brut ne concorde pas), le `team_id` est normalisé sur le camp crédité (contrat `132_match_scoring.sql`).

## PC-4 — `agg.performance_values` sans `agg.match_zeros` (faux P0 et corruption d'histogramme bi-fournisseurs)

- **Cause** : `055_performance_distribution.sql` définit `agg.performance_values` directement sur `core.player_match_stats` sans joindre `agg.match_zeros`, contrairement à `api.player_appearances` (`196`).
- **Cas limites & exigences** :
  1. Une nouvelle migration (`203_p0_provider_contract.sql`) recrée `agg.performance_values` en joignant `agg.match_zeros z` et en restaurant exactement les mêmes zéros que `api.player_appearances` (`xg`, `total_shots`, `shots_on_target`, `touches_opp_box`, `chances_created`, `dribbles_succeeded`, `passes_into_final_third`, `shot_blocks`, `duels_won`, `duels_lost`, plus `goals_prevented` pour les gardiens titulaires sans tir cadré ni but encaissé).
  2. Si `z.<metric>` est `FALSE` (métrique non publiée pour ce match), `NULL` reste `NULL` et n'entre pas dans l'histogramme.
  3. Sur un match PitchAPI (zéros omis en `NULL` + `match_zeros = TRUE`) et un match Opta identique (zéros écrits en `0`), `agg.performance_values` et `agg.performance_distribution` produisent **exactement** les mêmes valeurs, comptes et centiles (zéro faux P0).
