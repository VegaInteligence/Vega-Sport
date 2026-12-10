# Un pronostic lu partout tel qu'il a été publié — preuve (10 décembre 2026)

Ce dossier permet de rejouer les mesures et les vérifications de `../../FAILURE_MODES.md`, § 92 : les lecteurs d'un pronostic (courbe minute par minute, compositions confirmées, grille des scores, pronostic gardé) le refaisaient avec les coefficients de l'Elo, alors que le pronostic publié est le mélange Elo × attaque/défense de `forecast-v4`.

## Ce qu'il faut

- Python 3.12 ou plus et Node 24, sans dépendance, pour les mesures et les tests sans base.
- Pour les tests sur base : PostgreSQL 18 local, `psycopg`, et les variables écrites par `python backend/ci/test_databases.py <serveur local>` (voir `backend/README.md`). La CI les lance.
- Les mesures de production ne lisent que l'API publique, en lecture seule.

## Mesures (avant la correction)

Depuis la racine du dépôt, avec la liste des matchs à venir enregistrée d'abord :

```bash
curl -s "https://dngp6kh9jx2bl.cloudfront.net/api/fixtures?status=upcoming&from=2026-12-10&to=2026-12-13&limit=60" -o /tmp/fixtures.json
```

```bash
python3 -I docs/calculs/09-audit-2026-11/evidence/forecast-terms/prod_live_check.py /tmp/fixtures.json 40
```

```bash
python3 -I docs/calculs/09-audit-2026-11/evidence/forecast-terms/prod_grid_check.py "$PWD/backend" /tmp/fixtures.json 30
```

```bash
python3 -I docs/calculs/09-audit-2026-11/evidence/forecast-terms/hybrid_checks.py "$PWD/backend"
```

```bash
node docs/calculs/09-audit-2026-11/evidence/forecast-terms/after_fix_kickoff_point.mjs /tmp/fixtures.json "$PWD/dashboard/shared/inplay.js" 40
```

| Mesure | Attendu si tout était cohérent | Obtenu le 10 décembre 2026 | Sortie |
| --- | --- | --- | --- |
| Point du coup d'envoi de `/api/forecasts/live` contre le pronostic publié, victoire à domicile, 39 matchs sans compositions | écart nul, à l'arrondi | 3,4 points en moyenne, plus de 5 points sur 10 matchs, 15,3 au plus | `prod_live_check.out` |
| Grille servie par `/api/forecasts/match` contre le 1X2 publié, 30 matchs | la grille redonne le 1X2 | oui (0,01 point en moyenne) : les deux ρ valent −0,03 ce jour-là | `prod_grid_check.out` |
| Deux onze habituels confirmés (exemple calculé) | le pronostic publié | victoire à domicile déplacée de 3,4 points | `hybrid_checks.out`, 2 |
| Terrain neutre, les deux équipes dans l'autre ordre (exemple calculé) | mêmes buts attendus | 0,20 % d'écart pour 40 points de forme | `hybrid_checks.out`, 1 |
| Grille tracée avec un autre ρ que celui du pronostic (exemple calculé) | — | 0,87 point sur le nul pour 0,05 d'écart de ρ | `hybrid_checks.out`, 3 |
| Point du coup d'envoi recalculé depuis les buts attendus publiés, avec le modèle minute par minute de production | proche du pronostic publié | 0,37 point en moyenne, 0,43 au plus | `after_fix_kickoff_point.out` |

Les trois premières mesures lisent la production du moment : après la mise en service de la correction, la première doit retomber vers la dernière.

## Tests

```bash
PYTHONPATH=backend:backend/tests python3 -m unittest -v test_forecast_terms
```

```bash
node --test backend/api/test/forecast-terms.test.mjs
```

Sur base (variables de `test_databases.py` chargées) :

```bash
PYTHONPATH=backend:backend/tests PGTZ=UTC TZ=UTC python3 -m unittest test_models
```

```bash
npm test --prefix backend/api
```

| Test | Avant le code | Après |
| --- | --- | --- |
| `test_forecast_terms.py` (92a–92d) | 4 en échec : `red-python-before-the-code.txt` | 4 réussis |
| `forecast-terms.test.mjs` sans base (92k–92q) | 6 en échec : `red-api-before-the-code.txt` | 6 réussis |
| `forecast-terms.test.mjs` sur la base de test (92k–92p, 92e′) | en échec avec la route telle qu'elle est sur main (buts attendus 1,8646–0,9654 au lieu de ceux du pronostic publié) : `red-api-base-route-as-on-main.txt` | 7 réussis sur 7 : `green-api-on-base.txt` |
| `test_models` sur base (pronostic gardé, compositions confirmées, termes d'un autre modèle) | — (cas ajoutés à deux tests existants) | 79 réussis |
| `test_codex_phase2_wiring` (câblage de `refresh`) | — | adapté : `refresh` passe par `match_terms` et `forecast_with` ; `green-python-after-the-code.txt` |
| Suite Python complète (`python backend/ci/python_suites.py all`) | — | encore en cours au moment du push (1 290 réussis) ; deux échecs : `test_codex_phase2_wiring` `test_cc_415_4`, qui lisait le texte de l'ancien `refresh` (adapté : `match_terms`, `forecast_with` ; réussi ensuite), et le nettoyage de `test_collection_wakeups.EmptyStatisticsTest`, relancé seul : 24 sur 24 ; la CI de la PR fait foi pour le reste |
| Suite complète de l'API sur base (`npm test --prefix backend/api`) | — | 587 réussis sur 589 dans un passage lancé en même temps que la suite Python ; les deux échecs : la comparaison du ρ dans le nouveau test (corrigée, 7 sur 7 ensuite) et `match-grade-precision` (« out of shared memory » du serveur local sous deux suites à la fois), relancé seul : 4 sur 4. Le journal du serveur montre les deux « out of shared memory » à la même seconde, deux `DROP SCHEMA … CASCADE` (l'un de chaque suite). Les deux relances seules ont tourné sur un second serveur local (`max_locks_per_transaction = 256`) |

## Limites

- Rien n'est mesuré après mise en service : la dernière ligne du tableau des mesures est un calcul fait avec le modèle minute par minute de production, pas une lecture de la production corrigée.
- Les pronostics relus avec des compositions confirmées avant la mise en service restent ceux de l'Elo seul ; ils sont servis tels qu'ils ont été écrits.
- La base locale est un PostgreSQL 18.6 jetable ; sans Docker, les modules de déploiement et les tests qui lisent le journal du serveur sont passés par la CI seulement.

## En production (10 décembre 2026)

Déployé par le run Deploy 48454445585 (commit `709c68d253`, migration 231 appliquée, fin à 02:24 UTC). `prod_live_check.py` sur les mêmes 60 matchs des 10 et 11 décembre :

- avant (02:12 UTC) : `prod_live_check-before-deploy-2026-12-10.out`, écart sur la victoire à domicile de 3,3 points en moyenne, 15,2 au plus ;
- après (02:26 UTC) : `prod_live_check-after-deploy-2026-12-10.out`, 0,4 point en moyenne et au plus ; les buts attendus du direct égalent ceux publiés sur les 60 matchs.

La table des termes se remplit au prochain recalcul des pronostics par le worker : la grille et le pronostic avec compositions la liront alors.
