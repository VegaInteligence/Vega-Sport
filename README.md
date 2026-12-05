<picture>
  <source media="(prefers-color-scheme: dark)" srcset=".github/branding/vega-banner-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset=".github/branding/vega-banner-light.svg">
  <img src=".github/branding/vega-banner-dark.svg" alt="Vega Intelligence" width="100%">
</picture>

# Vega Sport — Application et backend

Vega Sport est **l'application d'analyse sportive de Vega Intelligence**, actuellement centrée sur le football : matchs, compétitions, clubs et joueurs, avec ses propres calculs (centiles, rôles, classements de puissance).

Ce dépôt contient **le frontend du dashboard et le backend qui l'alimente** : interface Next.js dans `dashboard/frontend`, API de lecture, worker et migrations PostgreSQL dans `backend`, infrastructure AWS dans `infra/aws`. Le site est hébergé sur Vercel ; il lit l'API via CloudFront et Lambda, sur une base RDS que le worker remplit et recalcule en continu.

## Place dans les projets Vega

| Dépôt | Rôle |
| --- | --- |
| [Vega-Sport](https://github.com/VegaInteligence/Vega-Sport) — ce dépôt | Application : frontend du dashboard, collecte, calculs, base, API et infrastructure |
| [Vega-Prediction](https://github.com/VegaInteligence/Vega-Prediction) | Recherche : articles, méthodes, algorithmes, jeux de données et expériences reproductibles |
| [Vega-Business](https://github.com/VegaInteligence/Vega-Business) | Site de présentation de Vega Intelligence, de ses activités et de ses méthodes ; liens vers l'application |
| [Vega-Status](https://github.com/VegaInteligence/Vega-Status) | Dashboard opérationnel : collecte, file de tâches, calculs et qualité des données du backend de Sport |

Les pages et interactions de l'application se développent ici, avec les données et les contrats API dont elles dépendent. Une méthode étudiée dans Vega-Prediction est intégrée explicitement dans Sport, avec sa validation, lorsqu'elle doit alimenter l'application.

Vega-Status lit `GET /api/ops/status`, dont la route et les vues SQL sont maintenues dans ce dépôt. Les changements de ce contrat se coordonnent entre Sport et Status. Vega-Business présente le projet et renvoie vers les rubriques de l'application ; ses pages et son déploiement sont maintenus dans son propre dépôt.

## Contribuer

Lire [AGENTS.md](AGENTS.md) avant de commencer : coordination dans Linear, vérification des tâches en cours, propriété du travail et preuves de validation. Pour tout travail frontend, présenter une maquette ou un prototype et obtenir la validation explicite de l'utilisateur avant l'implémentation. Une direction déjà approuvée reste valable à périmètre inchangé ; les changements importants doivent être validés.

## Ce que montre le site

| Page | Contenu |
| --- | --- |
| Accueil (`/`) | matchs de la semaine, joueur de la semaine, meneurs de la saison, course au Ballon d'Or |
| Matchs (`/matchs`, `/calendrier`) | résultats et calendrier ; fiche de match : statistiques, chronologie des xG, carte des tirs, compositions, réseau de passes, zones de chaleur, momentum, face-à-face, suivi en direct ; avant un match, ses probabilités (victoire, nul, défaite, score le plus probable) |
| Compétitions (`/competitions`) | classement, journées et tableaux des championnats et des coupes d'Europe, coupes nationales et tournois des sources complémentaires, niveau du championnat sur l'échelle commune, projection de fin de saison (points, titre, places) |
| Clubs (`/clubs`) | fiche club : résultats, style, effectif, niveau européen |
| Joueurs (`/joueurs`) | annuaire filtrable (Explorer, Indices), fiche joueur : statistiques par 90 minutes, centiles et rangs dans sa cohorte, rôles, Indice Vega (son score au classement de puissance), valeur des actions, comparaison (avec l'estimation « et s'il jouait à sa place ? »), profils similaires, matchs |
| Classement des joueurs (`/classement-joueurs`) | la course au Ballon d'Or de chaque saison, les révélations de la saison et la méthode |
| Archives (`/archives`) | saisons de 1850 à 2020 |
| Méthode (`/methode`) | comment les chiffres sont calculés |

Sur téléphone, le site se présente comme une application (barre d'onglets, recherche flottante). Quelques rubriques des fiches joueur affichent encore des valeurs fictives, signalées par un badge (potentiel, disponibilité, pied fort, et l'âge ou la taille des joueurs que Wikidata ne permet pas de relier) : la source ne fournit pas ces données.

## Architecture

```
PitchAPI + sources complémentaires
            │  collecte planifiée (file de jobs), normalisation en tables typées
            ▼
   worker Python (ECS Fargate) ──► PostgreSQL 18 (RDS)
     collecte · calculs · modèles      core  faits (matchs, statistiques, événements, tirs…)
                                       agg   calculs (saisons, cohortes, classements, Elo)
                                       ops   file, versions, journal de collecte
                                       api   vues de lecture, seules lues par l'API
            ▼
   API de lecture Node (Lambda) derrière CloudFront, réponses versionnées et mises en cache
            ▼
   dashboard Vega Sport (Next.js/Vercel)     Vega Status (dépôt séparé, lit /api/ops/status)
```

Principes tenus par le code et ses tests :

- **Tables typées seulement** : aucune réponse brute ni colonne JSON n'est stockée ; un champ inconnu de la source est noté (`ops.unknown_fields`), pas gardé.
- **Une identité par entité réelle** : les équipes et joueurs des différentes sources sont reliés par règles relues (`backend/vega/sources/identity.py`), jamais par leur seul nom ; gestion manuelle des cas limites, anciens noms et `old_id` via [docs/IDENTITY_CLI.md](docs/IDENTITY_CLI.md).
- **Migrations immuables**, numérotées, vérifiées par somme de contrôle ; une vue lit des tables, jamais une autre vue.
- **L'API ne connaît que le schéma `api`** et aucune route ne nomme une source ; les identifiants publics sont ceux de Vega.
- **Absent n'est pas zéro**, sauf là où la base sait que la source publie la mesure pour le match (`agg.match_zeros`).

## Données

- **PitchAPI** : 77 compétitions (73 championnats nationaux, les trois coupes d'Europe de clubs, la Coupe du monde) ; par match : résumé, événements, tirs avec coordonnées et xG, compositions, statistiques d'équipe et de joueur (match et mi-temps), statistiques avancées (passes et conduites progressives, valeurs d'action), réseau de passes, zones de chaleur, momentum, face-à-face.
- **Sources complémentaires** (`backend/vega/sources`) : OpenFootball (coupes nationales, Euros, Coupes du monde, Coupes du monde des clubs, Copa Libertadores et Sudamericana, coupes des champions de la CONCACAF et de la CAF), OpenLigaDB, International Results (dont les Coupes d'Afrique et d'Asie, la Copa América et la Gold Cup), open-matchday, classements UEFA et FIFA, Wikidata et Wikimedia (clubs, entraîneurs, palmarès, stades, date de naissance et taille des joueurs). Sources et licences : [docs/CUP_COMPETITIONS.md](docs/CUP_COMPETITIONS.md), [docs/OPENFOOTBALL_HISTORY.md](docs/OPENFOOTBALL_HISTORY.md).
- **Archives** 1850–2020, importées une fois.

## Calculs

Les formules sont documentées telles que le code les applique dans [docs/calculs](docs/calculs/README.md).

- **Saisons** de joueur et de club, états de jeu, classements, xPts, cohortes, centiles et rangs, rôles et indices.
- **Classements de puissance** ([méthode](docs/METHODE_CLASSEMENT_BALLON_D_OR.md), [audit et versions](docs/calculs/05-joueurs/08-audit-classement-puissance.md)), version 3 depuis le 12 novembre 2026 :
  - clubs et sélections : un Elo sur tous les matchs, les clubs entrant au niveau de leur championnat ; depuis le 15 novembre 2026, chaque championnat a un niveau et son erreur-type (matchs entre championnats, transferts, division et confédération), 48 championnats d'hommes sur 71 mesurés à 45 points près (52 pour en rester), les autres provisoires ;
  - joueurs : contribution par match relative au rôle et à l'adversaire, niveau du club, année du trophée du 1ᵉʳ août au 31 juillet, Coupe du monde comprise ;
  - enjeu : un match compte pour le prestige de sa compétition × son tour (championnat 1, Ligue des champions 1,15, sa finale 1,32, finale de Coupe du monde 1,50).
- **Niveau des championnats** : la force moyenne des clubs de chaque championnat, saison par saison.
- **xG de Vega** ([méthode et vérification](docs/calculs/02-metriques-attendues/05-xg-vega.md)) : un second calcul des buts attendus, d'après la distance, l'angle, la partie du corps et la situation du tir, jugé sur une saison non vue ; il double le xG de la source sans le remplacer.
- **Profils proches** ([méthode](docs/calculs/05-joueurs/04-similarite-radar-et-traits.md)) : chaque joueur placé sur les axes appris de toutes les statistiques de la saison ; ses voisins sont les joueurs au même genre de saison, sans que le poste entre dans le calcul.
- **Révélations** ([règle et vérification](docs/calculs/05-joueurs/10-revelations.md)) : les joueurs sous le seuil de minutes du classement de moins de 23 ans (âge connu) dont le rendement par 90 minutes est déjà celui du meilleur cinquième des titulaires de leur rôle ; ceux de 2025/2026 rejouent plus et gardent un rendement supérieur un an après.
- **Retour d'absence** ([ce que montrent les données](docs/calculs/05-joueurs/09-retour-d-absence.md)) : après une absence lue dans les feuilles de match, le temps de jeu revient en trois ou quatre matchs et le niveau par 90 minutes ne baisse pas ; la forme récente n'annonce rien de plus que la saison, le site n'en tire donc pas de prévision.
- **Valeur des actions** ([lecture et mesures](docs/calculs/05-joueurs/11-valeur-des-actions.md)) : les VAEP, PV et xT de la source, par 90 minutes du championnat du joueur et situées parmi son poste dans ce championnat ; le classement ne s'appuie pas dessus : la VAEP d'un joueur se retrouve bien moins d'une saison à l'autre que son rendement au classement (corrélation 0,29 contre 0,70).
- **Et si un joueur en remplaçait un autre ?** ([mesures et limites](docs/calculs/05-joueurs/12-et-si-un-joueur-en-remplacait-un-autre.md)) : une estimation, en points de championnat, de ce qu'un joueur apporterait à la place d'un autre ; elle vient de ce que les compositions de départ changent aux résultats au-delà de l'Elo (environ 45 points Elo par unité de rendement, vérifié sur une saison non vue), pour deux joueurs de champ du même rôle.
- **Pronostics et projections** ([méthode et vérifications](docs/calculs/06-accueil-et-matchs/03-pronostics-et-projections.md)) : un modèle de buts ajusté sur la force des deux équipes et, pour les matchs des quatorze prochains jours, sur leurs dix derniers matchs (xG), jugé sur des matchs non vus ; chaque championnat en cours est rejoué 10 000 fois jusqu'à son terme ; quand les deux clubs ont confirmé leur onze, le pronostic est relu avec ces compositions ; une fois le match joué, les mêmes probabilités minute par minute, d'après le score, l'heure et les expulsions, une équipe qui mène marquant moins après l'heure de jeu (pas en direct : la base ne reçoit rien d'un match avant sa fin, faute de fournisseur de direct).
- **Tirs cadrés subis d'un gardien** ([calcul](docs/calculs/02-metriques-attendues/03-buts-evites.md)) : les buts évités refaits tir par tir (xGOT des tirs cadrés subis moins les buts encaissés), et le rang du gardien parmi ceux à 30 tirs subis ou plus.

## Infrastructure

| Élément | Où | Détail |
| --- | --- | --- |
| Site | Vercel | déployé à chaque poussée sur `main` |
| Base | AWS RDS, `us-east-2` | PostgreSQL 18, `db.t4g.medium`, privée, sauvegardes 7 jours |
| Worker | AWS ECS Fargate | un service toujours actif (collecte, calculs, modèles), un service de rattrapage de l'historique, une tâche de migration à la demande |
| API de lecture | AWS Lambda (Node 24) + CloudFront | lit le schéma `api` avec un rôle en lecture seule ; sert aussi les copies d'images |
| Direct | AWS AppSync Events + ingestion planifiée | scores et événements des matchs en cours |
| Secrets | AWS SSM (SecureString) | clé de la source, mots de passe de base, clé de la page d'état |
| Déploiement | GitHub Actions, workflow **Deploy** (manuel) | `infra/aws/deploy.sh` : migrations, image du worker, API ; piles CloudFormation `vega-v2-*` |
| Intégration continue | GitHub Actions, `ci.yml` | suites backend, API et site, modèles d'infrastructure, image et paquet |

Les ressources AWS gardent leurs noms d'origine (`vega-v2-…`). Procédure, rôles et coûts : [infra/aws/README.md](infra/aws/README.md).

## État du projet (12 novembre 2026)

- Le backend actuel sert le site depuis le 10 novembre 2026 ; le précédent a été retiré ce jour-là.
- Le rattrapage de l'historique (saisons depuis 2021/2022) est en cours.
- En service depuis le 12 novembre : classements de puissance version 3 (enjeu des matchs, Coupe du monde), championnats brésiliens sur l'échelle commune, zéros omis par la source rendus aux fiches et aux listes, niveau des championnats, pronostics de match et projections de fin de saison, équipes des Coupes du monde des clubs et sélections de la Ligue des nations reliées à leurs équipes, date de naissance et taille des joueurs lues de Wikidata, xG de Vega sur les tirs, partenaires de passe des joueurs, lecture des deux mi-temps des clubs et des joueurs, profils les plus proches d'un joueur, impact des changements et circuits de passes des clubs, probabilité de victoire minute par minute.
- Limites connues : les championnats sans assez de matchs contre les autres (MLS, Arabie saoudite, Mexique, Argentine…) donnent un score à leurs joueurs, pas de rang ; la date de naissance et la taille viennent de Wikidata, club par club, pour les seuls joueurs reliés sans doute possible (environ quatre sur dix dans les grands clubs, moins ailleurs), aucun pied fort ; hors Coupe du monde, le football de sélections n'a que des résultats.
- En service depuis le 14 novembre : forme récente dans le pronostic d'un match (version 2), équipe qui mène dans les probabilités minute par minute d'un match (version 2), tirs cadrés subis sur la page d'un gardien, chiffres de pressing et de territoire sur la fiche d'un match quand la source les envoie, Coupes du monde des clubs 2021 à 2023 dans le sélecteur, sélections des sources de coupes marquées comme telles.
- Mesuré et laissé de côté ([détail](docs/calculs/07-limites/02-points-d-attention.md)) : courbe d'âge, jours de repos dans le pronostic, règle unique des zéros omis.
- Ajouté le 14 novembre au soir : les coupes continentales et les tournois de sélections des autres confédérations sur la page « Coupes » (les coupes de clubs restent hors des forces, [pourquoi](docs/calculs/05-joueurs/08-audit-classement-puissance.md)), la courbe de probabilités d'un match en cours prête à lire un fournisseur de direct, le flux de l'UEFA écarté (ses conditions interdisent la collecte).
- Ajouté le 16 novembre : le lecteur Transfermarkt dans le worker (valeurs, transferts, blessures, contrats ; voir backend/README) et les **rapports** (`/rapport/?id=`, lien sur la fiche d'un joueur, d'un club ou d'un match). Un rapport a deux versions :
  - **pour X** : six images de 1080 × 1350 dessinées par le site (`/api/rapport/image`), à télécharger, avec un texte de fil ;
  - **technique** : tous les chiffres en tableaux, à imprimer ou enregistrer en PDF.
- Suites de tests au 16 novembre : 308 tests Python, 147 tests de l'API, 576 tests du site, toutes vertes.

## Organisation du dépôt

| Répertoire | Responsabilité |
| --- | --- |
| `dashboard/frontend` | le site et son transport HTTP vers l'API |
| `dashboard/shared` | modules partagés entre le site et le backend (profil joueur, périmètres, archives) |
| `backend/vega` | worker Python : planification, collecte, normalisation, calculs, modèles, sources |
| `backend/sql` | migrations de la base |
| `backend/api` | API de lecture Node : routes, tests de contrat |
| `backend/sources`, `backend/archives` | lecteurs Node des sources complémentaires et constructeurs des archives |
| `backend/tests` | tests Python du backend |
| `infra/aws` | modèles CloudFormation, script de déploiement, paquets Lambda |
| `tests` | tests du site |
| `docs` | méthode du classement, formules (`docs/calculs`), sources et crédits |

Le détail du backend est dans [backend/README.md](backend/README.md).

## Développement

Prérequis : Node.js 24 ou plus (26 pour le site, comme Vercel ; 24 pour l'API, comme ses Lambdas), Bun 1.4.4, Python 3.14 et PostgreSQL 18 (un conteneur suffit) pour les tests du backend.

```sh
cd dashboard
bun install --frozen-lockfile
cp .env.example .env
bun run dev
```

Le site lit l'API nommée par `NEXT_PUBLIC_API_ORIGIN` ; aucun identifiant de base n'est nécessaire côté site.

## Vérification

```sh
# Backend : les bases de test jetables, puis les deux suites
eval "$(python3 backend/ci/test_databases.py postgresql://postgres:<mot de passe>@127.0.0.1:5432)"
PYTHONPATH=backend python3 -m unittest discover -s backend/tests
npm ci --prefix backend/api && npm test --prefix backend/api

# Site : tests et construction
node --test tests/*.test.mjs
(cd dashboard && bun run build)
```

## Déploiement

Le site se déploie seul à chaque poussée sur `main`. Le backend se déploie par le workflow **Deploy** (GitHub Actions) ou depuis un poste :

```sh
aws login --profile statarena
AWS_PROFILE=statarena bash infra/aws/deploy.sh
```

Le script déploie le commit courant : migrations, worker, rattrapage, API de lecture. La collecte s'interrompt une dizaine de minutes pendant un déploiement.
