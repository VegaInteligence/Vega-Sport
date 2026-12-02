# Délai de réception du direct PitchAPI

Le collecteur de Vega Sport a été mesuré le 2 décembre 2026 avec Python 3.14.10, PostgreSQL 18.6 et urllib3 2.7.0. Le serveur HTTP local fournit le même scénario aux deux versions. PostgreSQL sert à découvrir la rencontre. Les écritures et les diffusions utilisent les implémentations en mémoire du dépôt. [VI-192](https://linear.app/vegainteligence/issue/VI-192/reduire-le-delai-de-reception-du-direct-pitchapi-dans-vega-sport)

## Mesure avant et après

Quatre buts deviennent disponibles à 1, 4, 9 et 13 secondes après la première requête du transport mesuré. Les délais ci-dessous vont de la disponibilité de chaque but sur le serveur local à la fin de son écriture par le collecteur. Le score final est 4–0 et les quatre buts figurent dans chaque résultat. [Mesures](measurements.json)

| Transport | But à +1 s | But à +4 s | But à +9 s | But à +13 s | Médiane |
| --- | ---: | ---: | ---: | ---: | ---: |
| HTTP avant modification, intervalle de 15 s | 14,003 s | 11,002 s | 6,003 s | 2,003 s | 8,502 s |
| SSE après modification | 0,675 ms | 0,775 ms | 0,640 ms | 0,636 ms | 0,657 ms |
| HTTP de repli après modification, intervalle de 10 s | 9,003 s | 6,003 s | 1,003 s | 7,005 s | 6,504 s |

Dans un essai indépendant à deux matchs, le second a mis 750 ms à répondre. Sur douze passages, le premier a attendu 750,84 ms en médiane entre la réception de sa réponse HTTP et l’écriture du score sur la version de référence. Sur la version modifiée, ce délai est de 0,32 ms (95e centile 0,65 ms).

Un essai à dix rencontres simultanées a enregistré le nouveau score des dix matchs, avec huit connexions SSE ouvertes et deux rencontres mises à jour en HTTP. À la fin d’un match, une rencontre servie en HTTP a pris la place libérée et a reçu son score suivant par SSE. Le maximum est resté de huit connexions. La documentation fournisseur prévoit huit flux par compte sur Pro et Data. [Documentation Live](https://pitchapi.dev/docs/live) · [Spécification OpenAPI](https://pitchapi.dev/openapi.json)

## Reproduire les mesures

Le script utilise le point d’entrée `vega.live.ingestor.main`, une clé factice et un serveur sur l’interface de boucle locale. Il crée sa propre base `vega_v2_wire_benchmark` sur l’instance PostgreSQL locale désignée par `VEGA_V2_LIVE_TEST_DSN`. Il faut un rôle local doté de `CREATEDB` et les paquets de `backend/requirements.txt`.

Depuis la racine du checkout qui contient le correctif, conserver le chemin absolu du script. Exécuter la première mesure depuis un checkout de référence à `ed32663b59` dont le chemin est stocké dans `reference`, puis les deux autres depuis le checkout modifié. Fournir l’URL d’une instance PostgreSQL locale de test.

```bash
candidate="$PWD"
replay="$candidate/docs/audits/2026-12-02/preuves/gh360-pitchapi-live-latency/replay_wire.py"
export PYTHONPATH=backend:backend/tests
export VEGA_V2_LIVE_TEST_DSN=postgresql://localhost/vega_v2_live_test

(cd "$reference" && python "$replay" poll /tmp/vega-before.json)
(cd "$candidate" && python "$replay" stream /tmp/vega-stream.json)
(cd "$candidate" && python "$replay" poll /tmp/vega-fallback.json)
```

Le test `test_PL31_measured_fast_score_not_blocked_by_slow_sibling` du dépôt reproduit aussi le cas du voisin lent avec une réponse retardée de trois secondes. La suite couvre les limites de l’abonnement, la reprise, l’ordre but/VAR, les connexions retirées, la persistance du délai de reprise et les horodatages avant diffusion. Cinq scénarios supplémentaires vérifient la reprise en HTTP après un 429 générique, la confirmation du score pendant une interruption prolongée, une fin de match simultanée, le réveil après un lot occupé et la collecte ponctuelle. Le test du flux bloqué vérifie qu’un but découvert en HTTP rend au match sa cadence de repli et qu’une trame SSE en attente conserve la priorité. Le collecteur laisse au flux jusqu’au prochain sondage pour rattraper une donnée observée en HTTP. Deux captures identiques peuvent confirmer le retrait d’un carton sans évincer la connexion. Un essai supplémentaire confirme qu’un contenu identique horodaté une seconde plus tôt garde la connexion ouverte tout en préservant la capture REST la plus récente. Les refus répétés espacent progressivement les nouvelles tentatives de connexion.

```bash
python -m unittest -v backend.tests.test_live backend.tests.test_live_pitchapi_e2e backend.tests.test_live_pitchapi_stream_e2e
```

## Validation et production

Sur la branche basée sur `f857d539ff`, 55 tests du direct, 185 tests du worker, du transport et de l’infrastructure, ainsi que 13 tests Node du direct sont passés. La validation CloudFormation du modèle `live.yaml` et la vérification de syntaxe de `deploy.sh` sont passées. Le scénario Docker complet de déploiement nécessite un démon Docker. [Suite principale](../../../../../backend/tests/test_live_pitchapi_stream_e2e.py)

Les mesures portent sur le traitement local. Le délai entre le terrain et la publication par PitchAPI, l’accès effectif de la clé Vega au SSE et la latence AWS jusqu’au navigateur restent à vérifier pendant un match. Le dernier déploiement constaté configurait le fournisseur vide et l’exposition publique sur `off`. [Journal du déploiement](https://github.com/VegaInteligence/Vega-Sport/actions/runs/46809988135) · [Configuration publique](https://dngp6kh9jx2bl.cloudfront.net/live/config)
