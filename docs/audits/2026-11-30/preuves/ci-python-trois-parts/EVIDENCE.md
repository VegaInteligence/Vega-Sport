# Les suites Python en trois parts — preuves (30 nov. 2026)

Worktree `~/Agents/worktrees/Vega-python-trois-parts-20261130`, branche `ci/python-trois-parts`, départ `046b5c143d`
(main du 30 nov.). Modes d'échec : en-tête de `backend/tests/test_ci_zones.py` ; tests g et i2 modifiés d'abord
(2 échecs avant le changement), 27 sur 27 ensuite.

## Constat de départ

- Les six derniers runs complets de main (`runs-github.txt`) : le job le plus lent est chaque fois une part Python,
  293 à 410 s ; les parts du Deploy durent 161 à 261 s et la part API 206 à 242 s.
- Run 46433496304 (main `046b5c143d`) : 688 tests en 339 s et 680 tests en 333 s, soit 672 s de tests Python à deux
  parts, pour des jobs de 381 et 380 s. Le 28 nov. (run 46101676263) les suites Python duraient 362 s.
- `durations.json` ne connaît plus huit unités Python ni une du Deploy, et compte 517 s de Python pour 672 mesurés.
- Le second run de la PR 286, fermée sans fusion (46166293087, 28 nov.) : Python en trois parts à 225, 233 et 239 s
  par job, contre 319 et 369 s en deux parts au run précédent de la même PR.

## Ce qui change

- `backend/ci/changed_suites.py` : `PARTS` passe le Python de 2 à 3 parts. La matrice de `ci.yml` vient de là ; le
  workflow n'a pas à changer (ses étapes propres au Python testent `startsWith(matrix.part, 'python-')`, et la part
  qui redémarre PostgreSQL est trouvée par `python_suites.py --list`).
- `backend/ci/durations.json` : refait par `durations.py` sur les six journaux du run 46433496304 ; 224 s par part
  Python et 166 s par part du Deploy, aucune unité inconnue.

## Préparation et entrées

- PostgreSQL 18.6 (`~/Agents/scratch/passation-audit-20261119/pg18/…/native/bin`), une grappe créée vide par part
  (`initdb`), démarrée avec `shared_preload_libraries=pg_stat_statements` et `timezone=UTC` ; Node 24.18.0 ; venv
  Python 3.12 avec `backend/requirements.txt` et `backend/panna/requirements.txt` ; `npm ci` dans `backend/api`.
- Bases créées par `python backend/ci/test_databases.py --suite python postgresql://postgres@127.0.0.1:<port>`.

## Rejeu

```
cd <worktree>
export PGTZ=UTC PATH=<venv>/bin:$HOME/.nvm/versions/node/v24.18.0/bin:$PATH PYTHONPATH=backend
set -a; eval "$(python backend/ci/test_databases.py --suite python postgresql://postgres@127.0.0.1:<port>)"; set +a
python backend/ci/python_suites.py python-1        # puis python-2 et python-3, chacune sur sa grappe
python backend/ci/python_suites.py python --list | sort > groupe
for n in 1 2 3; do python backend/ci/python_suites.py python-$n --list; done | sort > parts; diff groupe parts
(cd backend && PYTHONPATH=. python -m unittest tests.test_ci_zones)
```

## Attendu

- Les trois parts passent et jouent le groupe Python entier, chaque test une fois.
- Les parts sont proches les unes des autres par leur poids.

## Obtenu

| Part | Tests | Durée locale |
| --- | --- | --- |
| python-1 | 412 | 292 s |
| python-2 | 476 | 242 s |
| python-3 | 480 | 228 s |

- 1 368 tests dans le groupe, 1 368 dans les trois parts, aucun en double (`trois-parts-local.txt`).
- Neuf tests sautés en local, par les limites de ce poste : Docker absent ce jour-là, pas de pgvector, pas de
  conteneur PostgreSQL dont lire le journal. La CI les joue.
- `test_ci_zones` : 27 sur 27.

## Mesuré dans GitHub Actions

Run 46458547678 de la PR 320 (commit `a38d109d05`, vert), à côté du dernier run de main (46433496304) ; durées de
chaque job du début à la fin (`runs-github.txt`) :

| Job | PR 320, trois parts Python | main, deux parts Python |
| --- | --- | --- |
| Parts Python | 288, 259 et 297 s | 381 et 380 s |
| Parts du Deploy | 209 à 254 s | 188 à 219 s |
| Part API | 249 s | 206 s |
| Run complet | 311 s | 392 s |

- Les tests Python durent 245, 221 et 242 s dans leurs parts (708 s en tout, 672 s au run de main), plus 38 à 55 s
  de préparation par job.
- Un seul run mesuré. L'attente était d'environ 270 s par part Python ; la plus lente en prend 297. Le run le plus
  rapide de main ce jour-là (46393933328) avait ses parts Python à 292 et 293 s ; les cinq autres, à 339 à 410 s.
- Coût : 2 006 s de jobs de suites sur ce run, contre 1 735 à 1 861 s sur les six derniers runs de main.

## Non vérifié

- Le gain sur plusieurs runs : une seule mesure à trois parts.
- Les quatre parts du Deploy ne sont pas rejouées en local (Docker absent) ; la CI de la PR les a jouées, vertes.
