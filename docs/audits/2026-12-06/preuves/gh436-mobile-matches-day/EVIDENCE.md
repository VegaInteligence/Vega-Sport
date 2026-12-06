# Preuves E2E — GH #436 / VI-224 : onglet Matchs par jour (phase 2)

- **Date** : 2026-12-06
- **Issue** : `VegaInteligence/Vega-Sport#436` / Linear `VI-224`
- **Branche** : `feat/gh436-mobile-matches-day`, rebasée sur `feat/gh422-mobile-app-shell@4cf33890` (PR #435, phase 1 + correctifs Codex + PR #448).
- **Design approuvé** : maquette v2 [`docs/maquettes/mobile-matchs-avant-apres.png`](../../../../maquettes/mobile-matchs-avant-apres.png), **variante A**, validée le 2026-12-06 (« Variant A »). La v1 (lignes de 64 px sans barre) a été refusée : « je trouve ça trop compact ta version et aussi j'aimais bien avant avec les couleurs des % de victoire défaite et nul ».
- **Périmètre** : ≤ 640 px seulement ; bureau inchangé.
  - titre « Matchs » ;
  - bandeau des jours et filtres Tous · En direct · Mes matchs collés sous la barre du haut ;
  - point rouge (4×4 px) sur les jours du bandeau ayant au moins un match en direct, masqué sur bureau ;
  - écussons `.calendar-crest` alignés sur l'échelle média `AGENTS.md` (`var(--media-24)`, 24×24 px) ;
  - groupes par compétition repliables, avec leur nombre de matchs et un chevron vers la compétition ;
  - lignes comme avant, avec la barre et ses % colorés comme elle ;
  - jours du bandeau sans leur nombre de matchs (demande du propriétaire sur la build verte, 2026-12-06 : « enlève ces nombres du calendrier »).

## 1. Mise en place

```bash
cd dashboard && bun install --frozen-lockfile
NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net ORION_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net NEXT_TELEMETRY_DISABLED=1 npm run build
cd .. && node dashboard/node_modules/next/dist/bin/next start dashboard/frontend -H 127.0.0.1 -p 3099
```

- **Données** : l'API de production (CloudFront ci-dessus).
- **Comparaison** : la build de la phase 1 (`feat/gh422-mobile-app-shell@41087bf7`), construite de la même façon, est servie sur `:3098`.
- **Navigateurs** : `playwright-core` 1.66.0-alpha-2026-11-18, avec Chromium et WebKit 27.2.

## 2. E2E — `tests/e2e/mobile-matches-day.e2e.mjs`

### Commande exacte

```bash
PLAYWRIGHT_CORE=<chemin vers playwright-core> node tests/e2e/mobile-matches-day.e2e.mjs http://127.0.0.1:3099 <dossier de sortie>
```

**Contexte** : 375×812 (`isMobile`, tactile, `fr-FR`, thème sombre ; M9 ajoute le thème clair) et 1280×900 pour le bureau. Le consentement `vega.consent.v1` est stocké, mesure désactivée.

**Jours utilisés** :
- samedi 5 décembre 2026, jour passé : 34 résultats, 8 compétitions ;
- le premier jour avec des matchs à venir, trouvé à l'exécution : ici le 6 décembre.

**Matchs en cours (M4)** : l'horloge de la page est fixée 20 min après le premier coup d'envoi encore à venir. `GET /live/config` répond `{ enabled: false }`, si bien que les heures de coup d'envoi décident seules de ce qui est en direct.

### Rouge d'abord (build de la phase 1, `:3098`)

- [`red-v1/evidence.json`](red-v1/evidence.json) : première version du test, écrite avant le code, **3/10**. M1 à M6 et M4 échouent ; M7, M8 et X1 passent (le comportement à préserver).
- [`red/evidence.json`](red/evidence.json) : version finale du test sur la même build, **3/11**. X2 échoue aussi : pas de filtres ni de boutons de repli à hydrater.

**Ajustements du test après le premier vert** (aucun ne change ce qui est attendu) :
- **M5a** : le tap vise l'en-tête du groupe, comme le dit M5, et non son nom. Le bouton de repli couvre l'en-tête : Playwright refuse un tap sur un élément recouvert.
- **M5b** : les adresses du site n'ont pas de `/` final (`/competitions?…id=…`).
- **X1 / X2** : React #418 est un défaut antérieur à ce changement (§ 5). X1 le liste à part. X2 vérifie, sur le jour que la page du serveur affiche, qu'il n'y a aucune erreur.

**M9, écrit après la revue des captures en thème clair, avant la correction** : le « 28 % » orange sur blanc était peu lisible. [`m9-red/evidence.json`](m9-red/evidence.json) : **11/12**, % extérieur à **2,43:1** en thème clair. Après la correction (orange plus foncé `#a35f0c` pour le texte en thème clair, la barre ne change pas) : **5:1**.

**M10, écrit à la demande du propriétaire sur la build verte, avant le changement** : « enlève ces nombres du calendrier », capture du bandeau à l'appui. [`m10-red/evidence.json`](m10-red/evidence.json) : **12/13**, seul M10 échoue (nombres affichés, jours de 56 px). Après le changement (nombre masqué sur téléphone, jours de 44 px) : vert.

**M11, M11b, M11c et M12 (revue finale & constats Codex rev 1 + rev 2 sur PR #453)** :
- [`m11-m12-red/evidence.json`](m11-m12-red/evidence.json) **13/15** (M11 FAIL : `liveDayDot: null` ; M12 FAIL : `.calendar-crest` `22×22 px`).
- [`codex-red/evidence.json`](codex-red/evidence.json) **14/16** avant les 2 correctifs Codex rev 1 PR #453 : M12 FAIL (`.calendar-group-logo` `22×22 px`, P1) et M11b FAIL (`dotBefore: null, dotAfter: null` sur jour résultats seuls lors du coup d'envoi d'un autre jour de la semaine, P2).
- [`m11c-red/evidence.json`](m11c-red/evidence.json) **16/17** avant le correctif Codex rev 2 PR #453 (`4817201170`, P2) : `liveCandidateIds` ne couvrait que `entries` (jour sélectionné), laissant le point rouge actif sur un jour non sélectionné quand `/live/scores` rapporte ses matchs `finished` (`scoresReads: 0, dotWhenFinished: {w:4, h:4}`).
- Après calcul de `weekEntries` sur toute la semaine visible pour alimenter à la fois `liveCandidateIds` et `useClock` : **17/17 PASS** (`scoresReads: 1, dotWhenFinished: null`).

### Résultat final — [`evidence.json`](evidence.json) : **17/17 PASS**

| Id | Attendu | Observé |
| --- | --- | --- |
| M1 | Le `h1` se lit « Matchs », tel que dessiné et comme nom accessible ; la barre du haut aussi une fois défilé | `Matchs` / nom accessible `Matchs` / barre `Matchs` |
| M2 | Après 1 500 px, le bandeau est au bas de la barre (−2 … +16 px) et les filtres sont à l'écran | barre 0–52, bandeau 58–108, filtres 118–148 |
| M3 | Jour de résultats : « Tous » pressé, « En direct » désactivé, « Mes matchs » lien `tab=saved` ; pas de pastille direct dans l'en-tête du jour | OK, `role="group"` |
| M4 | Matchs en cours : « En direct (n) » actif ; pressé, seulement les n lignes en direct ; « Tous » rend tout | horloge simulée : « En direct (n) », n lignes `live`, puis total |
| M5a | Nombre de matchs = lignes ; un tap replie (`aria-expanded=false`, lignes masquées, ≤ 64 px) ; le repli tient au rechargement ; un second tap déplie | 8 groupes comptés juste ; replié 50 px ; gardé ; rouvert 7/7 |
| M5b | Le chevron est un lien vers la compétition et l'ouvre | `/competitions?…&id=l_0ErfuF`, page ouverte |
| M6 | Lignes à venir : 90–140 px, noms 13–15 px, dans leur groupe, barre de 3 et 3 %, % domicile et extérieur aux couleurs de la barre | 121 px, 14 px, 12/12 lignes OK |
| M7 | 1280 px : `h1` « Calendrier », pas de filtres, ni point rouge, ni nombre, ni repli, ni chevron ; journée affichée ; le bandeau défile avec la page et ses jours gardent leur nombre de matchs ; un groupe replié sur téléphone montre ses lignes | OK, 7/7 jours avec leur nombre, `liveDots: 0` |
| M8 | Aucun défilement latéral à 375 px | 375 / 375 / 375 |
| M9 | % domicile et extérieur ≥ 4,5:1 sur leur fond, thèmes sombre et clair | sombre 8,99 / 7,4 ; clair 6,49 / 5,0 |
| M10 | Téléphone : aucun nombre de matchs sous les jours du bandeau, jours ≤ 44 px, nombre gardé dans le nom accessible | 7/7 jours sans nombre, 44 px ; « Samedi 5 décembre, 34 matchs » |
| M11 | Téléphone : point rouge visible (4–8 px) sur un jour avec du direct, absent d'un jour résultats uniquement (`2026-12-05`) et masqué sur bureau | `liveDayDot: 4×4`, `2026-12-05` sans point, label « …, En direct » |
| M11b | Téléphone (Codex P2) : sur un jour résultats seuls, le point rouge d'un autre jour de la semaine apparaît dès son coup d'envoi sans rechargement | `dotBefore: null` → `dotAfter: 4×4` après `+65 s` d'horloge |
| M11c | Téléphone (Codex rev 2 P2) : sur un jour résultats seuls, l'abonnement `/live/scores` couvre tous les jours de la semaine visible afin d'éteindre le point rouge quand leurs matchs passent `finished` | `ids: 23`, `scoresReads: 1`, `dotWhenFinished: null` |
| M12 | Téléphone (Codex P1) : `.calendar-crest` et `.calendar-group-logo` sur l'échelle média `AGENTS.md` (`16·20·24·28·32·40·48·64·96 px`) | `24×24 px` (`var(--media-24)`) sur les deux |
| X1 | Aucune erreur de page ni de console, hors React #418 listé à part | `errors: []` ; #418 sur les adresses `?day=` d'un autre jour (§ 5) |
| X2 | Sur le jour rendu par le serveur, aucune erreur d'hydratation | jour 2026-12-06, `errors: []`, titre, 2 filtres, 8 replis |

**Captures (`run/`)** :
- `today-375.png` et `today-375-scrolled.png` : aujourd'hui, en haut puis après 1 500 px ;
- `past-375-folded.png` : samedi, Premier League repliée ;
- `upcoming-375.png` et `upcoming-375-light.png` : jour à venir, thèmes sombre et clair ;
- `live-375-filtered.png` : filtre « En direct » pressé ;
- `past-1280.png` : bureau ;
- `strip-375-crop.png` : haut de `today-375-scrolled.png`, le bandeau sans nombres.

**Revue visuelle du premier vert** : à 50 px de haut, comme dans la maquette, les jours du bandeau coupaient leur nombre de matchs. Ils avaient donc gardé leur hauteur de 56 px. Depuis que les nombres sont retirés (M10), ils font 44 px.

### WebKit — [`webkit-probe.mjs`](webkit-probe.mjs), [`webkit-probe.txt`](webkit-probe.txt)

Contexte : 390×844, tactile, sur le jour que la page du serveur affiche.

| Point vérifié | Observé |
| --- | --- |
| Titre dessiné | `"Matchs"`, « Calendrier » masqué |
| Filtres | Tous, En direct et Mes matchs, 30 px chacun |
| Repli | un tap replie le groupe à 50 px |
| Après 1 500 px | barre 52, bandeau 58, titre de la barre `Matchs` |
| Largeur et erreurs | 390 px, aucune erreur |

Captures : `webkit-390-top.png`, `webkit-390-scrolled.png`.

## 3. Bureau inchangé — `bureau/`

Captures de `/matchs/?day=2026-12-05` (jour passé, mêmes données) en 1280×900, page entière, sur la phase 1 (`bureau-1280-avant.png`) et sur la phase 2 (`bureau-1280-apres.png`). Elles font toutes deux 1280×2746 et ont **0 pixel différent**.

## 4. Suites existantes, tests unitaires et budgets

| Suite | Phase 2 (rebasée `4cf33890`) | Phase 1 (`4cf33890`) |
| --- | --- | --- |
| `mobile-app-shell` | **19/19 PASS** | 19/19 (preuves de #435) |
| `mobile-density` | **25/25 PASS** | 25/25 (preuves de #435) |
| `navbar` | **19/19 PASS** | 19/19 (preuves de #435) |
| `calendar.e2e` (doublure `support/calendar-api.mjs`, build contre `127.0.0.1:8791`) | 22/24 : K3, K7 FAIL | **22/24 : K3, K7 FAIL, mêmes valeurs observées** |
| `gh409-live-schedule-brackets` | FAIL : attente de `m_prov5h` `data-state=over` | FAIL, même attente |
| `gh399-live-probs-ux` | FAIL : `waitForFunction` 10 s | FAIL, même délai |
| `gh417-live-suspended-shootout` | FAIL à la fiche match (« Chargement du match… ») ; les vérifications du calendrier passent | FAIL plus tôt : React #418 |

**Après M10** (jours du bandeau sans nombres) : coque 16/16, densité 24/24 et `navbar` relancées sur la nouvelle build, toutes vertes. Journaux : [`regressions/apres-m10/`](regressions/apres-m10/).

**`calendar.e2e`** : K1 (« Calendrier » sur bureau), K11 (Mes matchs), K15 (téléphone) et les autres passent. Ses deux échecs ont des attentes plus anciennes que des changements déjà sur `main` :
- **K3** attend l'ordre PL, LaLiga… alors que les groupes avec du direct passent devant ;
- **K7** ne prévoit pas la lecture rapide du jour choisi (`from=2026-11-26&to=2026-11-27`).

Fichiers : [`regressions/calendar-double/`](regressions/calendar-double/).

**Les trois suites live** échouent de la même façon sur la build de la phase 1 dans cet environnement local. Journaux : [`regressions/live-suites/`](regressions/live-suites/), `*.phase1.log` et `*.phase2.log`.

**Tests unitaires** (`node --test tests/*.test.mjs`) : **1 399/1 401**. Les deux échecs (`the key stays on the server`, `F10 …`) viennent de l'espace dans le chemin local (`Coding Project`), comme sur `main`.

**Budgets** (même calcul que `.github/workflows/ci.yml`, après rebase sur `4cf33890`) :

| Mesure | Phase 1 (`4cf33890`) | Phase 2 (final) | Budget |
| --- | --- | --- | --- |
| CSS total gz | 136 457 o | 137 232 o | 163 840 o |
| Plus gros CSS gz | 21 815 o | 21 815 o | 32 768 o |
| Plus gros JS gz | 101 274 o | 101 289 o | 112 640 o |
| JS total gz | 1 281 665 o | 1 282 393 o | 1 310 720 o |

## 5. Défaut antérieur relevé : React #418 sur `/matchs/` — [`hydration-probe.mjs`](hydration-probe.mjs), [`hydration-probe.txt`](hydration-probe.txt)

La page `/matchs/` est statique (ISR, revalidée toutes les 300 s). Son HTML montre le jour pour lequel elle a été rendue. Quand le jour demandé par l'adresse (ou celui qu'affiche le client sans `?day=`) diffère du jour rendu par le serveur, l'hydratation échoue avec React #418. React rend alors l'arbre à nouveau côté client.

Ce défaut existe déjà sur la build de la phase 1 : `:3098/matchs/?day=2026-12-04` alors que le serveur a rendu le 2026-12-05. Il touche aussi `/matchs/` sans `?day=` quand la page statique date d'un autre jour. Il sort du périmètre de GH #436 et doit faire l'objet d'un suivi à part.

Ce changement n'en ajoute pas d'autre : sur le jour rendu par le serveur, l'hydratation est propre sous Chromium (X2) comme sous WebKit.

## 6. Limites

- **Direct (M4)** : vérifié avec une horloge simulée, les réglages live désactivés. Le filtre n'a pas été exercé sur de vrais scores en direct (WebSocket).
- **Appareil** : pas de test sur un iPhone réel. WebKit headless seulement.
- **Repli des groupes** : il dure le temps de l'onglet (`sessionStorage`). Il n'est pas gardé d'une visite à l'autre.
