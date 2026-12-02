# Projection de saison, lot 1 — preuve (issue #217, 25 novembre 2026)

Ce dossier permet de rejouer les vérifications du lot 1 et de comparer leurs résultats. Les règles et les résultats attendus sont dans `../../FAILURE_MODES.md`, § 91.

## Ce qu'il faut

- Python 3.12 ou plus, sans dépendance : les tests de `backend/tests/test_forecast.py` et `measure.py` ne lisent aucune base.
- Pour 91r et 91s (`backend/tests/test_models.py`) : une base PostgreSQL 18 jetable nommée `vega_v2_models_test`, `psycopg`, et `VEGA_V2_MODELS_TEST_DSN` (voir `backend/README.md`). La CI les lance.

## Commandes

Depuis la racine du dépôt :

```bash
python3 -m unittest backend.tests.test_forecast -v
```

```bash
python3 -I docs/calculs/09-audit-2026-11/evidence/projection-lot-1/measure.py "$PWD/backend"
```

Pour la mesure sur main, donner à `measure.py` le dossier `backend` d'une copie de main (`git worktree add --detach <dossier> main`).

## Attendu et obtenu

| Vérification | Attendu | Obtenu | Fichier |
|---|---|---|---|
| Les 16 tests du § 91.2 sur le code de main `de4d5cd32e` | tous en échec, chacun sur le défaut qu'il vise | 16 en échec (11 échecs, 5 erreurs de fonction absente) | `red-before-the-code.txt` |
| `test_forecast.py` après le code | 41 tests verts | 41 verts | `green-after-the-code.txt` |
| Parts déplacées par +1 point Elo au dernier, 1 000 rejeux, 30 graines | au plus 0,5 point | −0,1 à +0,3 (main : −5,4 à +4,4) | `measure-branch.txt`, `measure-main.txt` |
| Parts déplacées par un match joué entre le 10ᵉ et le 11ᵉ | au plus 1 point | −0,2 à +0,3 (main : −5,0 à +6,0) | les mêmes |
| Durée d'un championnat de 190 matchs restants, 1 000 rejeux | mesurée avant et après | 0,161 s puis 0,202 s (un quart de plus) | les mêmes |
| 91r, 91s sur la base des modèles | 8 lignes justes pour l’édition 62000, aucune pour 62001 | CI verte sur le lot du 25 novembre et 78 tests verts sur PostgreSQL 18.6 lors de la reprise du 2 décembre | Run 45655753883 et validation du 2 décembre ci-dessous |

## Limites

- Aucune lecture de la base de production : le nombre de matchs reportés, attribués ou sans Elo que ces règles concernent n'est pas mesuré.
- `measure.py` lit un championnat fictif construit avec le modèle des tests, pas un championnat réel.
- La suite complète du backend (`python3 -m unittest discover -s backend/tests`) rend ici 50 erreurs d'import, les mêmes que sur main `de4d5cd32e` : `psycopg` et `botocore` ne sont pas installés dans cette session.

## Renumérotation du 1er décembre 2026

`main` a pris le § 62 de `FAILURE_MODES.md` pendant que la PR attendait. La section de la projection est devenue le § 91, et ses cas 62a–62s sont devenus 91a–91s (par exemple `test_62a_…` devient `test_91a_…`). Les sorties `red-before-the-code.txt` et `green-after-the-code.txt` sont celles du 25 novembre et gardent les anciens noms.


## Validation du 2 décembre 2026

Le candidat combinait `main` `ed32663b59` et la tête de la PR `0bd374cc72`.
La fusion locale a passé les 41 tests de `test_forecast.py` et les 78 tests
de `test_models.py` sur une base PostgreSQL 18.6 dédiée. Le banc `measure.py`
a rejoué 30 graines. Sur 1 000 rejeux et 190 matchs restants, la durée moyenne
est passée de 0,159 à 0,171 s. Le déplacement maximal observé sur les parts
de titre ou de relégation mesurées est de 0,3 point après chacun des deux
changements contrôlés. Les seuils de 0,5 et 1 point sont respectés.

Depuis la racine du candidat, utiliser un environnement Python avec
`backend/requirements.txt`, installer les dépendances de `backend/api` et
configurer une base PostgreSQL 18 locale nommée `vega_v2_models_test`.

```bash
PYTHONPATH=backend python3 -m unittest discover -s backend/tests -p test_forecast.py -v
PYTHONPATH=backend VEGA_V2_MODELS_TEST_DSN=postgresql://postgres@127.0.0.1:55474/vega_v2_models_test python3 -m unittest discover -s backend/tests -p test_models.py -v
python3 -I docs/calculs/09-audit-2026-11/evidence/projection-lot-1/measure.py "$PWD/backend"
```

Avant la première passe en production, relever par édition les clubs encore à
jouer qui n'ont aucun Elo publié. Une telle édition est écartée. Après cette
passe, vérifier la version, les éditions effectivement servies et la conservation
des projections attendues.
