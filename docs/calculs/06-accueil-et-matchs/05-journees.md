# Journées, équipe de la journée et joueur de la saison

Code : [rounds.py](../../../backend/vega/rounds.py). Routes : `/api/rankings/rounds` et `/api/rankings/round`. Le site les montre sous le classement d'un championnat (`LeagueRoundCards`).

## Ce qu'est une journée

- **Une journée** est une ligne de `core.rounds` d'une édition de championnat.
- **Quand les matchs joués n'ont pas de journée** (la MLS), le championnat est découpé en **semaines**, du mardi 12 h UTC au mardi suivant. Le week-end américain et le lundi européen finissent avant la coupure ; le mardi européen commence après.
- **Un match sans journée** dans la fenêtre d'une journée en cours (±4 jours, équipes non encore présentes dans cette journée) retient la fermeture jusqu'à ce que la source rattache sa journée (dans la limite des 72 heures et des 7 jours) ; un match futur lointain sans journée ne bloque rien.
- Seules les journées de la phase régulière comptent.

## Quand une journée se ferme

Un match est **à l'heure** s'il commence au plus tard 4 jours après le coup d'envoi médian de sa journée. Un match reporté plus loin ne bloque jamais sa journée.

La journée se ferme quand trois conditions sont réunies :

1. **Ses matchs à l'heure sont tous réglés.** Chacun est soit terminé (y compris sur tapis vert ou annulé), soit reporté ou suspendu, soit encore « à venir » ou « en cours » 72 heures après son coup d'envoi (un statut que la source n'a jamais mis à jour).
2. **Six heures ont passé depuis la fin de son dernier match**, pour laisser passer les corrections tardives des statistiques. La fin d'un match est son coup d'envoi plus 2 heures.
3. **Le classement des joueurs de l'année a tourné après cette fin**, pour que les notes de match comptent toute la journée.

**Dans tous les cas, la journée se ferme 7 jours après le coup d'envoi médian** : rien n'attend indéfiniment.

**Pourquoi ces seuils.**
- Les 4 jours séparent le match reporté du match de la journée qui se joue un lundi.
- Les 72 heures couvrent un statut jamais mis à jour.
- Les 6 heures absorbent les corrections de statistiques.
- Les 7 jours empêchent un report de bloquer le championnat.

Tous ces réglages sont **choisis** ; aucun n'est ajusté sur les données.

## Ce qui attend la fermeture, et ce qui n'attend pas

**Attendent la fin de la journée** (la photo est prise à sa fermeture) :
- la projection de fin de saison du championnat : les matchs d'une journée encore ouverte comptent comme « à jouer » ;
- l'équipe de la journée ;
- la course au joueur de la saison.

**Bougent à chaque match terminé**, dès le calcul incrémental :
- la note de chaque match et les cumuls de la saison ;
- les pronostics mis à jour avec les compositions confirmées.

**Fenêtres nocturnes régionales (`schedule.py`, `VEGA_SCHEDULE_WINDOWS=1`).** En production, les calculs lourds ne tournent plus en pleine journée européenne :
- **Passe globale quotidienne (`01 h – 05 h UTC`, soit `02 h – 06 h` Paris hiver / `03 h – 07 h` été)** : Elo des clubs, classement Score Vega des joueurs, niveaux des championnats, xG, embeddings, sources complémentaires et maintenance quotidienne.
- **Fermeture des journées et projections par région (~03 h heure locale)** : chaque championnat ferme ses journées et recalcule sa projection dans la plage nocturne de sa région, sans jamais toucher les projections des autres régions (`forecast.refresh(..., editions=...)`) :
  - **Europe, Afrique & UEFA** : `01 h – 05 h UTC`
  - **Amériques Est & Sud** (Brésil, Argentine, MLS, Colombie, Chili…) : `05 h – 08 h UTC`
  - **Amériques Ouest** (Mexique, Amérique centrale) : `08 h – 11 h UTC`
  - **Asie & Océanie** (Japon, Corée, Australie…) : `17 h – 20 h UTC`
  - **Moyen-Orient** (Arabie saoudite, Qatar, Émirats…) : `22 h – 01 h UTC`
- **Plages calmes sans aucun lot lourd planifié** : `11 h – 17 h UTC` (`12 h – 18 h` Paris hiver / `13 h – 19 h` été) et `20 h – 22 h UTC` (soirées de matchs européens).

**Pourquoi le classement global n'attend pas.** Des centaines de compétitions ont des journées qui se chevauchent : elles ne sont jamais toutes fermées en même temps, et l'attente ne ferait que le retarder. Une journée à moitié jouée ne le fausse pas plus que des matchs en retard. Faire attendre la projection d'un championnat est un choix de cohérence pour le lecteur : elle se lit « après la journée N ».

**Un match reporté joué plus tard** reste dans sa journée pour les données, et la journée passe « amendée ». La projection se recalcule aussitôt ; la course au joueur de la saison, qui cumule toute la saison, le prend à la fermeture suivante. L'équipe de la journée, une fois publiée, ne change plus.

## L'équipe de la journée

Les candidats sont les joueurs qui ont joué **au moins 60 minutes dans un même match** de la journée (`max(minutes_match) >= 60`, afin que deux entrées de 30 minutes en double journée ne se cumulent pas). Si aucun système ne peut être rempli ainsi, le seuil passe à 45 minutes. Dans une semaine où un joueur a joué deux matchs, on prend son z moyen pondéré par les minutes.

**Systèmes essayés** : 4-3-3, 4-2-3-1, 4-4-2, 3-4-3 et 3-5-2. Le 4-1-4-1 et le 5-3-2 demandent les mêmes postes que le 4-3-3 et le 3-5-2.

**Postes acceptés par case.** Le rôle retenu est celui que le joueur a tenu dans ce match.

| Case | Rôles acceptés |
| --- | --- |
| Gardien | gardien |
| Défenseur central | défenseur central |
| Latéral | latéral |
| Piston | latéral |
| Milieu défensif | milieu défensif |
| Milieu central | milieu central, milieu défensif |
| Meneur (le 10 du 4-2-3-1) | milieu central, ailier |
| Ailier | ailier |
| Avant-centre | avant-centre |

**Choix des joueurs.** Pour chaque système, on cherche l'affectation exacte (méthode hongroise) qui maximise la somme des z des onze cases, chaque case n'acceptant que ses rôles. Le système retenu est celui dont la somme est la plus haute ; à égalité, l'ordre de la liste ci-dessus départage.

**Pourquoi la somme des z, pas celle des notes.** z est la quantité additive. La note sur 100 écrase les extrémités, et une somme de notes sous-estimerait les très grands matchs.

L'équipe n'est publiée que si au moins 80 % des matchs joués de la journée ont leurs notes. Il n'y a pas de limite de joueurs par club.

## Le joueur de la saison

La spécification complète du classement **Joueur de la saison d'une compétition** (moteur unifié Score Vega v11 restreint aux seuls matchs de l'édition, priors $c_E$, padding KO et contrat d'instantanés `agg.round_season_race`) vit dans un document unique : **[Joueur de la saison](../08-modeles-vega/03-joueur-de-la-saison.md)**.

- **Le joueur de la journée** reste la meilleure note de l'équipe de la journée (une couronne sur sa photo) ; à égalité, la case la plus basse du terrain.
- Pour la distinction entre les trois indicateurs joueurs, voir **[Score Vega](../08-modeles-vega/01-score-vega.md)**, **[Joueur de la saison](../08-modeles-vega/03-joueur-de-la-saison.md)** et **[Note du match](../08-modeles-vega/04-note-du-match.md)**.
