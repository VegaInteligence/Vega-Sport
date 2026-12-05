# Guide opérateur — CLI d'identité (clubs, joueurs, anciens noms, `old_id`, tampon de revue)

Point d'entrée unique : `python -m vega.panna --mode <mode> ...` ([`backend/vega/panna/__main__.py`](../backend/vega/panna/__main__.py), implémentation dans [`backend/vega/panna/identity_cli.py`](../backend/vega/panna/identity_cli.py)).

Toutes les commandes de mutation :
- supportent **`--dry-run`** (zéro écriture en base — **toujours lancer un `--dry-run` avant d'appliquer**) ;
- fonctionnent avec le rôle de collecte **`vega_collect`** (et `V2_CALC_DATABASE_URL` / `--calc-database-url` sous `vega_calc` pour les purges `agg.*` de `--mode unhijack-team`) ;
- enregistrent les noms/alias manuels dans `core.entity_names` avec `source = 'other'` (jamais écrasés par les syncs quotidiens `curated.py`, qui ne touchent qu'à `source = 'vega'`) ;
- ne nécessitent **aucun SQL ad-hoc** et **aucun ajout d'alias en dur dans Python** (les graines historiques vivent dans [`backend/vega/sources/data/team_aliases_seed.json`](../backend/vega/sources/data/team_aliases_seed.json) ; toute nouvelle correspondance se fait en base via ce CLI).

---

## Vue rapide des commandes

| Mode | Rôle | Écriture en base |
| --- | --- | --- |
| `--mode review` | Lister et filtrer la table tampon `ops.identity_review` (avec métadonnées enrichies des candidats) | Non (lecture seule) |
| `--mode resolve-item` | Arbitrer manuellement une ligne tampon (`link`, `create`, `ignore`) | Oui (`--dry-run` dispo) |
| `--mode entity-alias` | Renommer un club/joueur, ajouter des noms historiques/alias datés, attacher un `old_id`, remplacer une ancre erronée (Wikidata/TM/Opta), réinitialiser Wikidata ou mettre un lien en quarantaine | Oui (`--dry-run` dispo) |
| `--mode unhijack-team` | Réparer un club pro détourné par un club amateur homonyme (détache les matchs amateurs + clés Opta/FBref, restaure le nom et fusionne le doublon Opta + purge `agg.*`) | Oui (`--dry-run` dispo) |
| `--mode repair-match-pairs` | Fusionner chirurgicalement une liste explicite de doublons de matchs audités `--pair <dup_mid>:<canon_mid>` (préserve mi-temps, alias `is_current=false`, redirections et prévisions) | Oui (`--dry-run` dispo) |
| `--mode rotate-team-key` | Réparer une rotation d'identifiant club en cours de saison chez le même fournisseur (fusionne le doublon club, consolide les matchs 1-à-1 en doublon, promeut la clé active tout en gardant l'ancienne en alias + purge `agg.*`) | Oui (`--dry-run` dispo) |
| `--mode reep-audit` | Auditer en lecture seule la précision Reep v1 (4 seuils `>= 99,5 %`) et la RAM ARM64 | Non (lecture seule) |
| `--mode sync --with-reep` | Lancer une synchronisation complète PannaData + pont Reep v1 (commande par défaut quotidienne sur Fargate) | Oui (`--dry-run` dispo) |

---

## 1. Lister la table tampon (`--mode review`)

Lorsque l'import ne parvient pas à relier automatiquement un club, un joueur ou un match (ou détecte une ambiguïté), il place une ligne `status = 'pending'` dans `ops.identity_review`.

```bash
# Lister les clubs ambigus ou non reliés en attente (avec détails des candidats : matchs, pays, clés actives)
python -m vega.panna --mode review --entity-type team --reason "AMBIGUOUS_*" --limit 50

# Filtrer par type d'entité, fournisseur, motif (préfixe '*' accepté) ou statut
python -m vega.panna --mode review --entity-type player --provider opta --review-status pending --limit 50
python -m vega.panna --mode review --reason "REEP_*" --limit 100
```

Options disponibles :
- `--entity-type {team,player,match,competition}`
- `--provider <fournisseur>` (`opta`, `transfermarkt`, `wikidata`, `pitchapi`, …)
- `--reason <motif>` (correspondance exacte ou préfixe terminé par `*`, ex. `"AMBIGUOUS_*"`, `"REEP_*"`)
- `--review-status {pending,linked,created,ignored,all}` (défaut : `pending`)
- `--limit <1..1000>` (défaut : `200`)

---

## 2. Traiter manuellement une ligne tampon (`--mode resolve-item`)

Chaque ligne peut être résolue soit par son `--review-id <id>`, soit par sa clé naturelle (`--entity-type`, `--provider`, `--provider-key`).

### Lier à un club ou joueur existant (`--action link`)

```bash
# Simulation d'abord (--dry-run)
python -m vega.panna --mode resolve-item \
  --review-id 123 --action link --target-id 739 \
  --record-historical-name --valid-to 2025-06-30 --retire-old-key \
  --resolved-by hugo --dry-run

# Application réelle (sans --dry-run)
python -m vega.panna --mode resolve-item \
  --review-id 123 --action link --target-id 739 \
  --record-historical-name --valid-to 2025-06-30 --retire-old-key \
  --resolved-by hugo
```

Comportement automatique :
- suit transitivement `merged_into` si `--target-id` pointe vers un ancien doublon fusionné ;
- si la cible possède déjà une clé active pour ce fournisseur : sans `--retire-old-key`, attache la nouvelle clé comme `old_id` (`is_current = false`) ; avec `--retire-old-key`, bascule l'ancienne clé en `is_current = false` (et marque son éventuelle ligne `ops.reep_links` en `superseded`) puis promeut la nouvelle clé en `is_current = true` ;
- avec `--record-historical-name`, enregistre `provider_name` dans `core.entity_names(kind='historical', source='other')` (avec `--valid-from` / `--valid-to` optionnels) ;
- préserve automatiquement `core.player_native_aliases` (`p_v*`) si un joueur natif reçoit une clé PitchAPI.

### Créer une nouvelle entité (`--action create`) ou ignorer définitivement (`--action ignore`)

```bash
# Créer un nouveau club/joueur et lier immédiatement sa clé fournisseur
python -m vega.panna --mode resolve-item --review-id 456 --action create --resolved-by hugo --dry-run

# Ignorer définitivement un petit club hors périmètre (ne reviendra plus en pending)
python -m vega.panna --mode resolve-item --review-id 789 --action ignore --resolved-by hugo --dry-run

# Forcer le ré-arbitrage d'une ligne déjà résolue
python -m vega.panna --mode resolve-item --review-id 789 --action link --target-id 739 --force --dry-run
```

---

## 3. Gérer les noms historiques, renommages, `old_id` et ancres (`--mode entity-alias`)

### Renommer un club (archive automatiquement l'ancien nom en `kind='historical'`) et attacher un `old_id`

```bash
python -m vega.panna --mode entity-alias \
  --entity-type team --target-id 739 \
  --rename-to "KSC Lokeren" --valid-from 2020-04-22 --valid-to 2025-06-30 \
  --add-old-id opta:ANCIEN_OPTA_ID \
  --dry-run
```

> Les `old_id` Opta (`is_current = false` non quarantainés) sont automatiquement reconnus par `reconcile_teams()` lors des imports futurs : ils rattachent directement le club existant sans créer de doublon.

### Ajouter un ou plusieurs noms historiques / alias (sans changer le nom actuel)

`--add-name` et `--name-kind` (`official`, `short`, `alias`, `historical`, `source_spelling`) sont répétables 1-pour-1 :

```bash
# Un seul nom historique daté + un alias de recherche dans le même appel
python -m vega.panna --mode entity-alias \
  --entity-type team --target-id 4793 \
  --add-name "Van Büyükşehir Belediyespor" --name-kind historical --valid-from 2014-07-01 --valid-to 2019-06-30 \
  --add-name "Vanspor FK" --name-kind alias \
  --dry-run
```

*(Si vous ajoutez plusieurs noms `historical` avec des dates différentes, exécutez un appel par plage de dates.)*

### Remplacer une mauvaise ancre externe (Wikidata / Transfermarkt / Opta) et réinitialiser Wikidata

```bash
# Exemple réel exécuté en prod sur KSC Lokeren (739) :
python -m vega.panna --mode entity-alias \
  --entity-type team --target-id 739 \
  --replace-wrong-key wikidata:Q221940 \
  --set-provider-id wikidata:Q95183770 \
  --reset-wikidata \
  --add-name "KSC Lokeren-Temse" --name-kind historical --valid-from 2020-04-22 --valid-to 2025-06-30 \
  --dry-run
```

### Mettre un lien erroné en quarantaine (`ops.provider_links` + miroir `ops.reep_links`)

```bash
# --quarantine-reason doit être en snake_case minuscule (^[a-z_]{1,40}$)
python -m vega.panna --mode entity-alias \
  --entity-type team --target-id 739 \
  --quarantine-link transfermarkt:999999 \
  --quarantine-reason wrong_homonym_club \
  --dry-run
```

---

## 4. Réparer un club pro détourné par un homonyme (`--mode unhijack-team`)

À utiliser lorsqu'un club pro (`--canon-id`) a reçu par erreur la clé Opta (et éventuellement FBref) ainsi que les matchs de coupe d'un homonyme amateur, tandis que ses vrais matchs Opta ont créé un doublon (`--dup-id`) — par exemple `Amiens SC` (`5412`) détourné par `Amiens AC` (`dup=15387`), ou `FC Schaffhausen` (`5527`) détourné par `SV Schaffhausen` (`dup=18826`).

```bash
# 1) Simulation (--dry-run n'ouvre pas calc_conn et n'écrit rien)
python -m vega.panna --mode unhijack-team \
  --canon-id 5412 --dup-id 15387 --dry-run

# 2) Application réelle (nécessite V2_CALC_DATABASE_URL ou --calc-database-url pour purger agg.*)
python -m vega.panna --mode unhijack-team \
  --canon-id 5412 --dup-id 15387
```

Ce que fait la commande de manière atomique :
1. Vérifie en mode *fail-closed* que les deux IDs existent, sont actifs (`merged_into IS NULL`), n'ont jamais joué l'un contre l'autre, que `--dup-id` ne porte pas de clé `pitchapi` active, et que chacun porte une clé `opta` distincte.
2. Crée une fiche club propre pour le club amateur (`--detached-name`, sinon l'ancien nom usurpé de `--canon-id`), y déplace la clé `opta` amateur (et la clé `fbref` amateur si les deux clubs possèdent deux clés `fbref` distinctes) ainsi que les matchs Opta amateurs (`season_id >= 2021`, `source = 'opta'`, hors PitchAPI) et leurs 25 tables filles.
3. Supprime l'ancien nom usurpé de `core.entity_names` sur `--canon-id`, restaure le vrai nom (`--canon-name`, sinon le nom de `--dup-id`), fusionne `--dup-id` dans `--canon-id` (`merged_into = canon_id`), transfère toutes les clés, matchs et tables d'équipe, et met à jour `ops.provider_links` puis `ops.reep_links` (`team_unhijacked` / `team_merged`).
4. Purge les lignes `agg.*` obsolètes du doublon et de l'Elo amateur isolé via `calc_conn`, puis marque les éditions touchées dans `ops.dirty_scopes` et `ops.resource_versions`.

---

## 5. Exécuter en production sur AWS Fargate (`vega-v2-panna-sync`)

En production, la base RDS est dans un VPC privé. Toutes les commandes ci-dessus se lancent directement sur la tâche déployée **`vega-v2-panna-sync`** (cluster `vega-v2`, région `us-east-2`, conteneur `panna-sync`, point d'entrée déjà configuré sur `python -m vega.panna`, variables `V2_DATABASE_URL` et `V2_CALC_DATABASE_URL` déjà injectées via SSM).

### Prérequis

```bash
aws login --profile statarena
```

### Lancer n'importe quelle commande en surchargant uniquement `command`

```bash
# Exemple : lister les 20 premiers clubs pending en prod
TASK_ARN=$(AWS_PROFILE=statarena aws ecs run-task \
  --region us-east-2 --cluster vega-v2 --launch-type FARGATE \
  --task-definition vega-v2-panna-sync \
  --network-configuration 'awsvpcConfiguration={subnets=[subnet-0233a9567335f56ce,subnet-0e72516f361932c15,subnet-04c9af303f55d9718],securityGroups=[sg-08098dc85ca063e42],assignPublicIp=ENABLED}' \
  --overrides '{"containerOverrides":[{"name":"panna-sync","command":["--mode","review","--entity-type","team","--limit","20"]}]}' \
  --query 'tasks[0].taskArn' --output text)

# Attendre la fin de la tâche
AWS_PROFILE=statarena aws ecs wait tasks-stopped --region us-east-2 --cluster vega-v2 --tasks "$TASK_ARN"

# Lire la sortie JSON dans CloudWatch Logs
TASK_ID="${TASK_ARN##*/}"
AWS_PROFILE=statarena aws logs get-log-events \
  --region us-east-2 --log-group-name /ecs/vega-v2-worker \
  --log-stream-name "panna-sync/panna-sync/${TASK_ID}" \
  --query 'events[].message' --output text
```

### Autres commandes Fargate fréquentes (remplacer uniquement le tableau `"command"`)

- **Audit Reep lecture seule (4 seuils `>= 99,5 %` + pic RAM)** :
  `["--mode","reep-audit","--scratch","/tmp/panna-scratch"]`
- **Réparation d'alias/ancre (`--dry-run` d'abord, puis retirer `"--dry-run"`)** :
  `["--mode","entity-alias","--entity-type","team","--target-id","739","--rename-to","Nouveau Nom","--valid-to","2026-06-30","--dry-run"]`
- **Réparation de club détourné (`--dry-run` d'abord, puis retirer `"--dry-run"`)** :
  `["--mode","unhijack-team","--canon-id","5412","--dup-id","15387","--dry-run"]`
- **Fusion chirurgicale de paires de matchs doublons (`--dry-run` d'abord ; ajouter `"--allow-loser-forecasts"` seulement après inspection si un doublon porte une prévision archivée)** :
  `["--mode","repair-match-pairs","--pair","806003:804730","--pair","804754:38846","--dry-run"]`
- **Rotation de clé club en cours de saison (`--dry-run` d'abord, ex. Serie B Italia `LR Vicenza` 813 / `Vicenza` 13539)** :
  `["--mode","rotate-team-key","--canon-id","813","--dup-id","13539","--provider","pitchapi","--dry-run"]`
- **Synchronisation PannaData + Reep complète (commande par défaut, aucun `--overrides` nécessaire)** :
  omettre `--overrides` sur `aws ecs run-task`.
