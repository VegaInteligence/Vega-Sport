# Niveau d'un championnat au début de sa saison (L0-8, 10 décembre 2026)

Cas d'échec : `docs/FAILURE_MODES_LOT0_SCHEMA_AND_LEAGUE_V41.md`, ligne **L0-8** (a à g), écrite avant les tests.
Méthode : `docs/calculs/08-modeles-vega/06-elo-championnats.md`, « Une saison qui vient de commencer ».

## Ce qui était faux

`power.current_league_means` lisait un championnat sur les clubs vus dans sa dernière saison. Au premier match d'une saison, ce sont deux clubs : le niveau du championnat (`agg.league_levels.level`) et la ligne de la saison (`agg.league_level_seasons`, lue en premier par le Score Vega et le Ballon d'Or) devenaient la moyenne de ces deux clubs.

## Mesures

| Fichier | Ce qu'il montre |
| --- | --- |
| `prod_league_cohorts.py` → `.out` | `/api/rankings/leagues`, lu le 10 décembre 2026 (77 championnats servis) : NB I 2026/2027 lu sur 2 clubs (12 en 2025/2026), Irish Premier 2025/2026 lu sur 2 clubs (10 en 2023/2024). |
| `season_start.py` → `season_start-on-main.out`, `season_start-with-the-fix.out` | Un championnat inventé de 20 clubs, le code de main puis celui du correctif : après le premier match, +33,3 Elo sur main, 0 avec le correctif ; jusqu'à 14 clubs vus, 0. Reste à l'ouverture (16 clubs sur 20, les plus forts ayant joué d'abord) : +16,8 Elo tant que les 4 derniers clubs n'ont pas joué, pareil sur main et avec le correctif. |

L'exemple du relecteur (20 clubs, le premier match oppose les deux plus forts) donnait +135 Elo sur main.

## Tests

| Test | Avant le code | Après |
| --- | --- | --- |
| `test_l0_8_…` (a, b, c, e) | en échec : `red-a-b-c-e-before-the-code.txt` (1 895 sur 2 clubs au lieu de 1 805 sur 20) | réussi |
| `test_l0_8d_…` (d, g), `test_l0_8f_…` (f) | en échec : `red-d-f-g-before-the-code.txt` | réussis |
| `test_l0_8_e2e_…` (base PostgreSQL 18.6, `refresh_elo` puis `api.league_level_seasons`) | écrit après le code ; en échec sur le code de main : `red-e2e-on-main.txt` (2 clubs au lieu de 4) | réussi ; le module entier, 11 réussis sur base : `green-after-the-code.txt` |
| Suites voisines sans base (`test_power`, `test_level`, `test_rounds`, `test_p0_provider_contract`, `test_lot1`…`test_lot7`, `test_award_v22_trophy_weighting`) | — | 148 réussis, 6 sautés |
| Suites qui lisent les niveaux sur base (`test_models`, `test_p0_provider_contract`, `test_award*`, `test_audit_models`, `test_audit_club_aggregates`, `test_ranking_calibration`, `test_calculator`, `test_codex_*`, `test_lot0/1/3`, `test_power`, `test_level`, `test_rounds`) | — | 370 réussis, 1 sauté (`VEGA_V2_LOT0_TEST_DSN`, une ancienne variable que la CI ne pose pas) |

## Relancer

```bash
PYTHONPATH=backend:backend/tests PGTZ=UTC TZ=UTC python -m unittest -v test_lot0_schema_and_league_v41
python docs/calculs/09-audit-2026-11/evidence/league-level-season-start/season_start.py backend
curl -s https://dngp6kh9jx2bl.cloudfront.net/api/rankings/leagues > leagues.json
python docs/calculs/09-audit-2026-11/evidence/league-level-season-start/prod_league_cohorts.py leagues.json
```

Le test sur base lit `VEGA_V2_MODELS_TEST_DSN` (créé par `backend/ci/test_databases.py`).

## Limites

- Rien n'est mesuré après mise en service.
- Le seuil (75 % des clubs, ou 4 matchs chacun en moyenne) est un choix, pas un ajustement sur données.
- Le reste à l'ouverture (+16,8 Elo dans l'exemple inventé) dure jusqu'à ce que les derniers clubs de la journée aient joué.
