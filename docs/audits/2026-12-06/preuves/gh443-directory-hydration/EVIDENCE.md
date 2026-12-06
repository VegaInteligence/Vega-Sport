# Preuves E2E — GH #443 / VI-228 : hydratation de `/competitions`, `/nations` et `/power-ranking` (React #418)

- **Date** : 2026-12-06
- **Issue** : `VegaInteligence/Vega-Sport#443` / Linear `VI-228`. Défaut relevé pendant GH #439 / VI-225.
- **Base** : `origin/main@5ba28871` (incluant PR #448 / VI-229) + PR #454 (`fix/matchs-hydration-418` / #439), branche `fix/directory-hydration-418`, worktree `Vega-Sport-matchs418`.
- **Pas de maquette** : correctif sans changement visuel, hors noms courts de Hong Kong, Macao et Palestine (ceux des navigateurs et de la FIFA).
- **Coordination** : VI-229 (PR #448) est fusionnée sur `main`. Ce correctif complète l'hydratation locale de `PowerRankingUI.jsx` et `PowerRankingPage.jsx` en passant `locale` issu de `useI18n()` à `number(value, digits, locale)` et en lisant l'adresse via `useStaticQuery(useSearchParams())`.

## Causes

Les trois pages sont statiques (`force-static`, ISR 300 s), rendues par `renderDirectoryRoute`.

1. **Noms de pays** : `Intl.DisplayNames` répond avec les données du moteur qui l'exécute ([`probes/intl-region-names.txt`](probes/intl-region-names.txt)).
   - Node 26.4.0 (ICU 78.3) et Chromium 159 diffèrent sur FK, HK, MO et PS, dans les 8 langues.
   - WebKit 27.2 diffère sur 18 codes, dont CN dans les 8 langues.
   - Sur `/nations`, le serveur écrivait « R.A.S. chinoise de Macao » et le navigateur « Macao ». Palestine n'avait son drapeau que dans le navigateur (alias venu du nom anglais de Chromium).
2. **Adresse lue pendant l'hydratation** : `/nations?id=`, `/competitions?id=` et `/power-ranking?tab=` / `?role=` lisaient `useSearchParams()`, alors que leur HTML est fait sans query.
3. **HTML régénéré avec la query** ([`probes/static-html-query-leak.txt`](probes/static-html-query-leak.txt)) : `next start` régénère une page périmée avec la query de la requête qui l'a trouvée périmée.
   - `/power-ranking` sans query a servi l'onglet Clubs après `?tab=clubs` ; tous les visiteurs suivants ont eu #418.
   - `/nations` a servi la fiche de l'Espagne (0 ligne d'index) après `?id=t_486gYN`.
   - Ce sont les #418 « sans query » intermittents de `/competitions` et `/power-ranking` vus pendant #439.
   - Sur la production Vercel, 4 requêtes n'ont pas montré ce cas.
   - Conséquence : le rendu serveur d'une page statique ne doit pas lire la query. `useStaticQuery` la vide sur le serveur et pendant l'hydratation.
4. **Nombres formatés en français sur le serveur** (trouvé en cours, [`probes/server-number-locale.txt`](probes/server-number-locale.txt)) :
   - `number()` (`services/format.js`) suit la langue globale du processus. `I18nProvider` ne la règle que dans le navigateur.
   - La page anglaise de `/power-ranking` est servie « 83,7 » et dessinée « 83.7 », déjà sur `main`.
   - Le fichier est à VI-229 : signalé avec le correctif attendu. Non corrigé ici.

## Correctif

| Fichier | Changement |
| --- | --- |
| `dashboard/scripts/region-names.mjs` (nouveau) | Génère la table des noms depuis l'ICU de Node : 280 régions × 8 langues. HK, MO et PS prennent leurs noms courts. `node dashboard/scripts/region-names.mjs` |
| `src/i18n/region-names.js` (généré) | `regionName(code, lang)` : le nom d'une région dans une langue du site, « » pour un code inconnu. |
| `src/i18n/engine.js` | `formatRegionName` lit la table au lieu d'`Intl.DisplayNames`. |
| `src/services/national-flags.js` | Noms anglais et français des codes depuis la table. Les anciens noms longs (« Hong Kong SAR China », « Territoires palestiniens »…) restent des alias de drapeau. |
| `src/views/CompetitionsPage.jsx` | Lit la query par `useStaticQuery(useSearchParams())`. |
| `src/views/NationsPage.jsx` | Lit `id` par `useStaticQuery(useSearchParams())` : l'index est dessiné comme servi, puis la fiche. |
| `src/components/PowerRankingUI.jsx` | Passe `locale` (`useI18n()`) à `number(value, digits, locale)` dans `RankingScore` et `NationsRankingView` (corrige N3/P5). |
| `src/views/PowerRankingPage.jsx` | Lit la query via `useStaticQuery(useSearchParams())` dans `useUrlState` et passe `locale` (`useI18n()`) aux 8 appels `number(...)` (corrige P5). |
| `tests/competition-render.test.mjs` | Résout `useStaticRender.js` vers le vrai module. Aucune assertion modifiée. |

**Coût** : +10 485 o gzip de JS (la table), budgets respectés (§ 5).

## 1. Mise en place

```bash
cd dashboard && bun install --frozen-lockfile
NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net ORION_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net NEXT_TELEMETRY_DISABLED=1 npm run build
cd .. && node dashboard/node_modules/next/dist/bin/next start dashboard/frontend -H 127.0.0.1 -p 3197
```

| Build | Contenu | Port |
| --- | --- | --- |
| Correctif | `main@25baaf89` + #439 + #443 | `:3197` |
| Référence propre | `main@25baaf89` + #439 (worktree détaché) | `:3198` |
| Combinée | correctif + `bdc71342` (VI-229), fusion à 3 voies sans conflit | `:3199` |

- **Build de production obligatoire** : un serveur de développement rend chaque requête avec sa query.
- **Navigateurs** : `playwright-core` 1.66.0-alpha-2026-11-18, Chromium 159.0.8154.6 et WebKit 27.2. Firefox n'est pas installé pour cette version.
- **API** : l'API publique, sans clé d'edge locale. Sous forte charge, l'API répond 429 et une page peut être générée sans bootstrap.

## 2. E2E — `tests/e2e/directory-hydration.e2e.mjs`

```bash
PLAYWRIGHT_CORE=<chemin vers playwright-core> node tests/e2e/directory-hydration.e2e.mjs http://127.0.0.1:3197 <dossier de sortie>
```

**Contexte** : 1280×900, `fr-FR`, `Europe/Paris`, thème sombre, consentement enregistré. « Servi » = le HTML de cette même réponse ; « dessiné » = la page une fois chargée.

**Rouge d'abord** — [`red/evidence.json`](red/evidence.json), sur la référence `:3198`, avant tout code : **2/12** (P5 n'existait pas encore).
- Seuls C2 et P4 passent.
- N1 : Palestine sans drapeau et « R.A.S. chinoise de Macao » dans le HTML servi, « Macao » une fois dessiné.
- N2, N3 : #418 en WebKit et dans les 4 autres langues.
- N4, C1, C3, P1–P3 : #418.

**Correctif** — [`fix/evidence.json`](fix/evidence.json), build `:3197` : **8/13**.
- **Passent** : N1–N4 et C1–C3, la partie de VI-228. P1 passe aussi sur ce passage, mais il est intermittent sur l'ancien code de `PowerRankingPage.jsx`.
- **Rouges** : P2–P5, et X1 à cause d'eux seuls.
  - P2–P4 dépendent du `useUrlState` de VI-229.
  - P5 : la page anglaise est servie « 83,7 » et dessinée « 83.7 » (cause 4).

**Combinée** — [`combined/evidence.json`](combined/evidence.json), build `:3199` (correctif + `bdc71342` de VI-229) : **10/13**.
- **Passent** : N1, N2, N4, C1–C3, P1–P4. Le `useUrlState` de VI-229 règle l'adresse de `/power-ranking`.
- **Rouges** :
  - N3 : le nouveau `NationIndex` de VI-229 formate l'Elo avec `number()`. Le HTML anglais est servi « 2 069 » et dessiné « 2,069 » ; N3 passe sans ce commit.
  - P5 : servi « 1 984 », dessiné « 1,984 » (en) et « 1.984 » (de).
  - X1, par ces deux seuls contrôles.

**Final (rebasé sur `origin/main@5ba28871` + PR #454 + correctif `locale` sur `PowerRankingUI.jsx` & `PowerRankingPage.jsx`)** — [`run/evidence.json`](run/evidence.json) : **13/13 PASS** (`X1: []`, 0 erreur page/console sur Chromium + WebKit + 6 langues).
- **N1, N2, N3 (en/it/pt/ru × Chromium/WebKit = 8/8), N4** : **PASS** (`differences: []`, `errors: []`).
- **C1, C2, C3** : **PASS**.
- **P1, P2, P3, P4, P5 (en & de, 46 chiffres chacun, `differences: []`)** : **PASS**.
- **Régressions rejouées sur la build finale** : `matchs-hydration.e2e.mjs` **10/10 PASS**, `power-ranking-nations-nav.e2e.mjs` **8/8 PASS** (`preExistingVi228Count: 0`), unitaires `node --test tests/*.test.mjs` **1 399/1 401** (2 échecs locaux préexistants liés à l'espace dans `Coding Project`).

| Id | Adresse | Attendu | Correctif initial | Final (`origin/main@5ba28871`) |
| --- | --- | --- | --- | --- |
| N1 | `/nations` | aucune erreur ; lignes servies = dessinées ; Palestine avec drapeau, « Macao » | PASS | **PASS** |
| N2 | `/nations`, WebKit | aucune erreur ; lignes servies = dessinées | PASS | **PASS** |
| N3 | `/nations` en, it, pt, ru × Chromium, WebKit | idem | PASS (8/8) | **PASS (8/8)** |
| N4 | `/nations?id=t_2ysHaw` | aucune erreur ; la fiche nation ; `id` gardé | PASS | **PASS** |
| C1 | `/competitions?id=l_0ErfuF` | aucune erreur ; LaLiga ; `id` gardé | PASS | **PASS** |
| C2 | idem `&view=classement`, WebKit | aucune erreur ; « Classement » pressé | PASS | **PASS** |
| C3 | `/competitions` | aucune erreur ; une compétition s'ouvre | PASS | **PASS** |
| P1 | `/power-ranking?tab=clubs` ×3 + WebKit | aucune erreur ; « Clubs » | PASS (intermittent) | **PASS** |
| P2 | `?role=goalkeeper` | aucune erreur ; « Gardiens » | FAIL (avant VI-229) | **PASS** |
| P3 | `/power-ranking` ×3 | aucune erreur ; l'onglet dessiné est celui servi | FAIL (avant VI-229) | **PASS** |
| P4 | onglets sans rechargement | l'adresse suit l'onglet, rien pour le défaut | FAIL (avant VI-229) | **PASS** |
| P5 | `/power-ranking` en, de | aucune erreur ; chiffres servis = dessinés | FAIL (cause 4) | **PASS** |
| X1 | toute la session | aucune erreur | FAIL (P2–P5) | **PASS (`[]`)** |

**Assertions changées après le rouge**, sans toucher au code vérifié :
- **N1** : `/\bMacao\b/` devient `/Macao/`. Le texte d'une ligne colle ses cellules (« 204Macao1 074 »), il n'y a donc pas de frontière de mot. L'assertion était fausse ; le correctif ne l'est pas.
- **P3/P4** : ils suivent l'onglet par défaut que dessine le serveur, au lieu de supposer « Joueurs ». VI-229 fait de « Clubs » le défaut, selon sa maquette validée.
- **P5** : ajouté avant tout correctif des nombres. Il est rouge partout et sert de critère d'acceptation à VI-229.

## 3. Constat hors E2E

- **Production** (`https://vegasport.vercel.app`, `main`) : `/nations?id=t_2ysHaw` sert l'index (216 lignes, h1 « Nations »), comme le correctif. Le HTML statique d'une page à query reste celui de la page sans query.
- **Entrée directe sur `/nations?id=`** : l'index servi s'affiche jusqu'à la fin de l'hydratation, puis la fiche prend sa place. C'était déjà le cas en production : l'index s'affichait, React levait #418, puis tout l'arbre était refait. Le correctif retire l'erreur et ce second rendu complet, sans changer ce qui s'affiche. Même choix que `/matchs?id=` dans #439.

## 4. Non-régression

Logs et `evidence.json` : [`regressions/fix-3197/`](regressions/fix-3197/), [`regressions/reference-3198/`](regressions/reference-3198/), [`regressions/production/`](regressions/production/). Lanceur : [`regressions/reg-run.sh`](regressions/reg-run.sh). Les deux builds ont été lancés à la suite, pour chaque suite.

| Suite | Correctif `:3197` | Référence `:3198` |
| --- | --- | --- |
| Unitaires `node --test tests/*.test.mjs` | **1373/1375** ([`regressions/unit-summary.txt`](regressions/unit-summary.txt)) ; 2 échecs dus à l'espace du chemin local | `main` : les mêmes 2 |
| `navbar.e2e` | **21/21** | **21/21** |
| `preferences.e2e` | **14/14** | 13/14 (X : #418) |
| `matchs-hydration.e2e` | **10/10** | **10/10** |
| `competition-page.e2e` | 19/22 : F1–F3 | 18/22 : F1–F3 et X1 (#418) |
| `competition-views.e2e` | 6/7 : V3 | 6/7 : V3 |
| `team-pages.e2e` | 14/15 : H1 | 14/15 : H1 |
| `nation-page.e2e` | 27/32 : O2, L1 ×2, L2, P1 | 30/32 : K4 et X1 (#418) ; production : 16/32 |
| `skeletons-and-tabs.e2e` | 12/32, deux passages ; X1 sans erreur | 21/32 ; X1 : #418 |
| `i18n.e2e` | s'arrête après 2 PASS (`waitForFunction`, ligne 166) | s'arrête au même endroit |
| `home-country.e2e` | s'arrête : `.home-next` désigne 2 éléments (mode strict) | s'arrête au même endroit (2e passage ; le 1er sur un 503 de l'API) |

**`nation-page.e2e`, O2, L1, L2, P1** : la référence les passe seulement grâce à la cause 3.
- Pour `/nations?id=…`, `next start` lui sert le HTML d'une fiche, régénéré après une requête `?id=` : 0 ligne et le squelette de la sélection.
- Le correctif sert l'index, comme la production.
- La suite attend `data-page-ready="true"`, déjà présent dans l'index servi. Elle lit donc la page avant que la fiche remplace l'index.
- **Production `main`** : 16/32 ([`regressions/production/`](regressions/production/)), et ces mêmes 5 contrôles y échouent.

**`skeletons-and-tabs.e2e`** ([`probes/t6-and-matchs-state.txt`](probes/t6-and-matchs-state.txt)) :
- **T6** : échec au premier passage du correctif seulement. La sonde [`probes/t6-probe.mjs`](probes/t6-probe.mjs) montre « Projection » pressé de 0,5 à 10 s sur les deux builds, et un #418 sur la référence seule. Le second passage le passe.
- **M1–M5** (`/matchs?id=` avec l'API retenue) : même code `/matchs` sur les deux builds. Leur page servie diffère :
  - la référence sert la page de chargement, générée pendant un échec de l'API ; son squelette « match » s'affiche ;
  - le correctif sert le calendrier, généré avec son bootstrap.
  - Le rapport #439 relevait déjà ces échecs sur les deux builds.
- **Autres contrôles** : identiques, sauf X1 (correctif sans erreur, référence avec #418).

**Non lancé** : `calendar.e2e`. Il demande deux builds de plus contre la doublure d'API. Le calendrier affiche les noms de pays par `formatRegionName`. La table donne les mêmes noms que l'ICU de Node, donc que le serveur, sauf HK, MO et PS, absents des données de la doublure. Ce point n'est pas vérifié par un passage.

## 5. Budgets

Même calcul que `.github/workflows/ci.yml` ([`budgets.txt`](budgets.txt)) :

| Mesure | Base (`#439` sur `5ba28871`) | Final (`#439` + `#443`) | Budget |
| --- | --- | --- | --- |
| CSS total gz | 134 729 o | 134 729 o | 163 840 o |
| Plus gros CSS gz | 21 687 o | 21 687 o | 32 768 o |
| Plus gros JS gz | 97 280 o | 97 321 o | 112 640 o |
| JS total gz | 1 277 386 o | 1 288 630 o | 1 310 720 o |

La table des noms coûte +11 244 o gzip de JS (incluant les ajouts `locale`). Il reste 22 090 o de marge sur le JS total ; 4/4 budgets CI verts.

## 6. Limites et suites

- **`number()` sans locale** : hors `/power-ranking` et `/nations` (corrigés ici), d'autres appels dans `views/` et `components/` utilisent encore la locale globale. À traiter progressivement à part.
- **Entrée directe sur `/nations?id=`** : l'index s'affiche avant la fiche, comme avant. Une page statique propre aux sélections (`/nations/e/[id]`, comme clubs, joueurs et matchs) l'éviterait.
- **Autres pages d'annuaire** (`/clubs`, `/joueurs`, `/archives`, `/classement-joueurs`) : elles lisent encore `useSearchParams()` directement. Non sondées ici.
- **Firefox** : non testé (pas installé pour cette version de Playwright).
