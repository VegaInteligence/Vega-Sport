# Blocs du profil lus dans la base (16 novembre 2026)

Ces cinq blocs montraient des valeurs de maquette. Ils sont maintenant calculés sur les données collectées ; aucune étiquette n'est inventée : une zone, un pied ou un style n'est nommé que si les chiffres le disent nettement.

## 1 L'effectif d'un club

- La fiche du club donne la valeur de l'effectif, celle de ses 18 joueurs les mieux cotés, l'âge moyen et le nombre de joueurs, le jour où elle est lue. Elle est relue chaque mois pour les deux dernières saisons (migration 117).
- La valeur n'existe qu'au présent : elle n'est montrée que pour la saison en cours, avec sa date.
- Le rang se calcule parmi les clubs du championnat qui ont une valeur, dès que les trois quarts en ont une. La page dit combien : « 2ᵉ des 19 clubs estimés du championnat (sur 20) », ou « 2ᵉ du championnat sur 20 » quand tous en ont une.
- Un club de la base est relié à sa fiche quand au moins 3 de nos joueurs reliés y sont vus pendant qu'ils jouent pour lui (à 30 jours près), avec 60 % des voix dans les deux sens. Un joueur est vu à un club par chacune de ses valeurs (le club du jour de l'estimation) et, depuis le 16 novembre, par sa fiche (son club le jour où elle est lue). Un joueur mis en doute ne vote pas. Le rattachement passe une fois par jour.
- Âge pondéré par les minutes : Σ (âge + 0,5) × minutes / Σ minutes, sur les minutes dont l'âge est connu. Un joueur sans date de naissance chez nous prend celle de sa fiche quand il y est relié (jamais pour un lien mis en doute) ; la base garde la sienne seule. L'âge est en années révolues au jour du match ; + 0,5 corrige ce demi-an manquant en moyenne. Montré seulement si les âges connus couvrent au moins 90 % des minutes et au moins 4 950 minutes (cinq matchs complets).

## 2 Le physique

- Données : distance, distance en course, distance en sprint, nombre de sprints et vitesse de pointe de chaque match suivi. Seules certaines compétitions sont suivies (au 16 novembre : Ligue des champions 2024/25 et 2025/26, Premier League 2026/27 sur 93 des 100 matchs).
- Chaque valeur est ramenée à 90 minutes : 90 × Σ valeur / Σ minutes, sur les matchs qui la donnent.
- Vitesse de pointe : une valeur au-dessus de 38 km/h est écartée (aucun joueur suivi n'y arrive ; 24 valeurs au-dessus de 100 dans la base), comme une valeur sur moins de 20 minutes. Le centile porte sur la **médiane** des pointes de match, pas sur le maximum de la saison : le maximum grandit avec le nombre de matchs. Le maximum est affiché à part.
- Comparaison : les joueurs du même rôle du classement Vega suivis au moins 450 minutes dans la même compétition et la même saison. Si le rôle en compte moins de 30, sa ligne (défenseurs, milieux, attaquants) ; un gardien n'est comparé qu'aux gardiens. Moins de 10 joueurs : pas de centile.
- Centile : part des joueurs en dessous, les égalités comptées pour moitié.
- « Reste de la distance » : distance − course − sprint, sans seuil de vitesse connu.
- Accélérations, décélérations et baisse en deuxième mi-temps : pas de donnée, rien n'est affiché.
- **Charge de matchs** (tous les joueurs, sans suivi) : sur les matchs joués de la sélection (minutes > 0), le nombre de matchs, de titularisations, de matchs complets (90 minutes ou plus), les minutes et leur moyenne par match ; le repos médian en jours entre deux matchs joués ; les enchaînements courts, un match 3 jours ou moins après le précédent (samedi-mardi) ; les minutes des 28 jours qui finissent à son dernier match. Les matchs où il n'est pas entré ne comptent pas : le repos se mesure entre ses matchs joués.

## 3 Le profil de jeu

- **Zone** : les cartes d'activité de la saison additionnées (16 cases dans la longueur, attaque vers la droite ; 12 dans la largeur). Tiers : cases 0 à 4, 5 à 10, 11 à 15. Côtés : cases 0 à 3 de la largeur pour sa droite, 8 à 11 pour sa gauche (vérifié sur des ailiers et latéraux connus des deux côtés). Une carte dont les cases ne font pas le total de ses actions est écartée. Une zone est nommée si elle a au moins 45 % des actions et 10 points de plus que la suivante ; sinon « répartie ». Les tiers n'ont pas la même surface (5, 6 et 5 cases) : la part de chaque tiers est d'abord rapportée à son nombre de cases, sinon le tiers central passerait devant par sa seule taille (un avant-centre y a souvent le plus d'actions). Le texte affiche les parts brutes. Il faut 5 matchs.
- **Pied** : les tirs de la saison hors penalties et contre son camp. « Surtout du pied droit » (ou gauche) à 70 % des tirs du pied ou plus ; la part de la tête à part. C'est le pied avec lequel il frappe, pas son pied fort déclaré. La répartition entre les pieds ne compte que les tirs du pied ; la part de la tête est donnée sur tous ses tirs. Il faut 10 tirs.
- **Surface** : part de ces tirs pris dans la surface ; « de près » à 80 % ou plus, « souvent de loin » à 50 % ou moins.
- Pas d'étiquette tirée des centiles (« dribbleur » au-dessus d'un seuil) : elle répéterait « Points forts » avec un seuil arbitraire.

## 4 Le contexte d'équipe

- Le style du club est celui de la page club : mêmes valeurs, mêmes centiles dans son championnat, mêmes étiquettes (seuils 75 et 25 des centiles).
- Part des passes reçues : Σ passes reçues / Σ passes de son équipe, sur les réseaux de passes où il figure. Un réseau couvre un match jusqu'au premier changement. Il faut 5 réseaux. Son centile se calcule parmi les joueurs de son rôle dans le même championnat, avec la même règle de repli qu'au § 8.2. Au-dessus de 50, il se lit « plus que X % des … » ; en dessous, « moins que (100 − X) % des … ».

## 5 La saison précédente dans les comparaisons

- Ses centiles de la saison précédente, face aux joueurs de son groupe de poste de cette saison-là, dans les mêmes compétitions, avec les mêmes indicateurs et le même seuil de minutes. La lecture ne part que si la comparaison est demandée.
- Sous le seuil de minutes, ou absent de ces compétitions à ce poste : rien n'est tracé, la raison est dite.

| Réglage | Valeur | Statut |
| --- | --- | --- |
| Vitesse de pointe retenue | ≤ 38 km/h, 20 minutes ou plus | choisi |
| Minutes pour être comparé (physique) | 450 | choisi |
| Taille d'un rôle avant repli sur la ligne | 30 joueurs | choisi |
| Zone nommée | 45 % et 10 points d'avance | choisi |
| Pied nommé | 70 %, 10 tirs | choisi |
| Couverture de l'âge pondéré | 90 %, 4 950 minutes | choisi |
| Réseaux de passes | 5 | choisi |
