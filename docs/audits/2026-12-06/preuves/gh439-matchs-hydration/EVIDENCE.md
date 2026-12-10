# Preuves E2E — GH #439 / VI-225 : hydratation de `/matchs` (React #418)

- **Date** : 2026-12-06
- **Issue** : `VegaInteligence/Vega-Sport#439` / Linear `VI-225`. Défaut relevé pendant GH #436 / VI-224.
- **Branche** : `fix/matchs-hydration-418`, rebasée sur `origin/main@5ba28871`.
- **Pas de maquette** : correctif sans changement visuel. La page montre ce que l'adresse demande, comme avant, sans l'erreur ni le second rendu complet.

## Cause

`/matchs` est une page statique (`dynamic = "force-static"`, ISR 300 s). Son HTML est rendu sans la query de l'adresse, car `useSearchParams()` est vide côté serveur, et à l'heure de sa génération.

Le navigateur hydratait avec la vraie query et sa propre horloge. Plusieurs choses changeaient alors le texte rendu :
- un autre jour (`?day=`, `?week=`) ;
- « Mes matchs » (`?tab=saved`) ;
- un filtre (`?league=`, `?focus=`, `?season=`) ;
- une page générée plus tôt (autre « Aujourd'hui », matchs passés « en cours »).

React levait alors #418 et refaisait tout l'arbre côté client.

## Correctif

| Fichier | Changement |
| --- | --- |
| `src/hooks/useStaticRender.js` (nouveau) | `StaticRenderContext` (`{ renderedAt }`) ; `useHydrated()` (`useSyncExternalStore`, instantané serveur `false`) ; `useStaticHydration()` : vrai tant qu'une page statique est dessinée comme son HTML (serveur, puis hydratation) ; `useStaticQuery(query)` : query vide pendant ce temps, puis la vraie. |
| `src/server/directory-route.jsx` | Passe `renderedAt = bootstrap.createdAt ?? Date.now()` à `Providers` pour les 8 pages d'annuaire statiques. |
| `app/providers.jsx` | Pose `StaticRenderContext` autour de la page. `DataProviders` lit la query par `useStaticQuery`. |
| `src/hooks/FootballContext.jsx` | `FootballProvider` lit la query par `useStaticQuery`. |
| `src/views/MatchesPage.jsx` | Lit la query par `useStaticQuery`. |
| `src/components/CalendarPage.jsx` | Lit la query par `useStaticQuery`. L'horloge part de `renderedAt` pendant l'hydratation, puis prend `Date.now()` au montage. Le direct (`useLiveScores`) attend la fin de l'hydratation (H9). |
| `tests/support/render-component.mjs` | Résout `useStaticRender.js` vers le vrai module. Hors page statique, il laisse passer la query et l'heure. |

**Ce qui ne change pas** :
- les routes dynamiques (`/matchs/d`, accueil dynamique) et les fiches (`/…/e/[id]`) : sans le contexte, elles se comportent comme avant ;
- le fournisseur persistant du layout ;
- l'ISR.

## 1. Mise en place

```bash
cd dashboard && bun install --frozen-lockfile
NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net ORION_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net NEXT_TELEMETRY_DISABLED=1 npm run build
cd .. && node dashboard/node_modules/next/dist/bin/next start dashboard/frontend -H 127.0.0.1 -p 3197
```

- **Référence propre** (§ 3 et § 4) : `git worktree add --detach <dossier> 25baaf89`, puis les mêmes commandes dans ce dossier, servi sur `:3198`.
- **Build de production obligatoire** : un serveur de développement rend chaque requête avec sa query, il ne montre pas le défaut. Vérifié : aucune erreur sous `next dev` pour `/matchs?day=2026-12-04`.
- **Navigateur** : `playwright-core` 1.66.0-alpha-2026-11-18, Chromium.

## 2. E2E — `tests/e2e/matchs-hydration.e2e.mjs`

```bash
PLAYWRIGHT_CORE=<chemin vers playwright-core> node tests/e2e/matchs-hydration.e2e.mjs http://127.0.0.1:3197 <dossier de sortie>
```

**Contexte** : 1280×900, `fr-FR`, `Europe/Paris`, thème sombre ; H7 en 375×812 tactile. H6 et H9 : `GET /live/config` répond `{ enabled: false }`.

Le jour et l'heure servis sont lus dans la réponse même de chaque chargement : `aria-current="date"` et `createdAt` du bootstrap.

**Rouge d'abord** — [`red/evidence.json`](red/evidence.json), sur la build de `main@25baaf89` sans le correctif : **1/9**.
- Seul le témoin H8 passe.
- Les scénarios H1 à H7 lèvent tous React #418.
- Après ce nouveau rendu, les pages montraient bien le contenu demandé. L'erreur et le rendu complet en trop étaient le seul défaut.

**H9, ajouté après le premier vert** : le rendu d'hydratation dessine le jour servi pendant un commit. Ses effets partaient donc avec ce jour. Une comparaison des lectures d'API au chargement, correctif contre référence, l'a montré ([`probes/net-probe-2.txt`](probes/net-probe-2.txt), 3 passages par build) :
- **Mêmes lectures** sur `/joueurs?…&league=`, `/clubs?…&q=` et `/matchs?…&day=` : joueurs 1, clubs 0, fixtures 5.
- **Sauf** `GET /live/config` : le correctif le lisait pour un autre jour que celui servi, quand le jour servi avait un match en direct. La référence ne le lit pas.

H9 a été écrit avant le correctif de ce point :
- **Rouge** sur le correctif d'alors ([`h9-red/`](h9-red/)) : 9/10, 1 lecture de `/live/config`.
- **Référence** ([`h9-reference/`](h9-reference/)) : 0 lecture ; elle échoue seulement par son #418.
- **Correctif** : le direct du calendrier attend la fin de l'hydratation d'une page statique.

**Vert** — [`run/evidence.json`](run/evidence.json) : **10/10 PASS** sur le code final ; H6 et H9 exécutés.

| Id | Adresse et horloge | Attendu | Observé (vert) |
| --- | --- | --- | --- |
| H1 | `?day=2026-12-05` (servi : 06) | aucune erreur ; jour courant 05, titre « Samedi 5 décembre » | OK, `errors: []` |
| H2 | `?season=…&focus=europe&day=2026-11-29` | aucune erreur ; jour 29 courant, bandeau sur sa semaine (23–29 nov.) | OK |
| H3 | `?tab=saved` | aucune erreur ; « Mes matchs » `aria-current=page`, sa liste montrée | OK |
| H4 | `?season=…&focus=europe&league=l_4H43wr&day=…` | aucune erreur ; un seul groupe, Eredivisie | OK |
| H5 | `/matchs`, horloge 2026-12-07 12:00 Paris | aucune erreur ; « Aujourd'hui » = 07 | OK |
| H6 | `/matchs?day=…`, horloge 20 min après le coup d'envoi de `m_4akXHp` (14:00 UTC, « à venir » dans le HTML), live désactivé | aucune erreur ; la ligne passe « en direct » | `state: "live"`, `errors: []` |
| H7 | téléphone, `?day=2026-12-05` | aucune erreur ; jour 05 courant | OK |
| H9 | `?season=…&focus=europe&day=2026-11-29`, horloge 20 min après le coup d'envoi de `m_4akXHp`, live désactivé | aucune lecture de `/live/config` au chargement ; aucune erreur | `liveReads: []`, `errors: []` |
| H8 | le jour servi, puis un tap sur un autre jour | aucune erreur ; le jour change sans recharger la page | 30 nov. affiché, même document |
| X1 | toute la session | aucune erreur de page ni de console | `[]` |

**Note sur le premier passage vert** : la page prérendue au build n'avait pas pu lire sa semaine dans le budget de 2 s du bootstrap. Elle montrait donc des squelettes, et H6 a été sauté faute de match « à venir » dans le HTML. Après la régénération ISR (page avec ses 50 lignes), H6 a été exécuté et passe. Depuis, chaque passage retenu a exécuté H6 et H9.

## 3. Autres pages d'annuaire

Ces pages partagent le même fournisseur.

**Référence propre** : `main@25baaf89` sans le correctif, construit de la même façon (worktree détaché, même API publique), servi sur `:3198`. Les deux builds sont sondés au même moment. Les premières sondes ([`probes/probes.txt`](probes/probes.txt)) comparaient à des builds des branches de la phase 1 et 2 ; elles sont gardées pour mémoire.

Erreurs de page au premier chargement — [`probes/scope-fix-vs-reference.txt`](probes/scope-fix-vs-reference.txt), [`probes/nations-pr-repeat.txt`](probes/nations-pr-repeat.txt) :

| Adresse | Correctif | Référence |
| --- | --- | --- |
| `/matchs` : sans query, `?day=`, `?tab=saved`, `?season=…&focus=all&day=` | aucune | #418 sur les 4 |
| `/clubs?…&q=paris` | aucune | #418 |
| `/joueurs`, `/joueurs?…&league=…` | aucune | #418 sur les 2 |
| `/power-ranking?tab=clubs` | aucune | #418 |
| `/power-ranking` | #418 sur 1 chargement de 5 | #418 sur 2 de 5 |
| `/nations` | #418 sur 5 de 5 | #418 sur 4 de 5 |
| `/competitions?id=<ligue>` | #418 | #418 |
| `/competitions`, `/clubs`, fiches club et joueur, `/classement-joueurs`, `/archives`, `/` | aucune | aucune |

- **Plus de #418** : `/joueurs`, `/clubs` et `/power-ranking?tab=clubs` en levaient aussi, à cause du fournisseur. Leur contenu après chargement est le même qu'avant ([`probes/probes.txt`](probes/probes.txt), sonde de contenu).
- **Hors périmètre, #418 persiste** sur `/competitions?id=<ligue>`, `/nations` et, par moments, `/power-ranking`. La même erreur existe sur la référence. Ces pages lisent l'adresse dans leurs propres composants (`useUrlState` de `PowerRankingPage`, `params.get("id")` de `CompetitionsPage` et `NationsPage`). La cause exacte de `/nations` sans query n'a pas été analysée. Suivi à part.

## 4. Non-régression

Logs : [`regressions/fix-3197/`](regressions/fix-3197/) et [`regressions/reference-3198/`](regressions/reference-3198/). Lanceur : [`regressions/reg-run.sh`](regressions/reg-run.sh).

| Suite | Correctif (`:3197`) | Référence propre (`:3198`) |
| --- | --- | --- |
| Unitaires `node --test tests/*.test.mjs` | **1373/1375** sur le code final, [`regressions/unit-summary.txt`](regressions/unit-summary.txt) (2 échecs dus à l'espace dans le chemin local : `the key stays on the server`, `F10`) | `main` : mêmes 2 échecs |
| `navbar.e2e` | **21/21** | **21/21** |
| `preferences.e2e` | 13/14, deux passages. Seul X échoue : un #418 par passage, `[P12]` (`/power-ranking?tab=clubs`) puis `[P4]` (`/competitions`) | 13/14. Seul X échoue : #418 sur `[P9]` et `[P9-url]` (`/matchs`) |
| `skeletons-and-tabs.e2e` | 11/32 | 11/32, **les mêmes checks** |
| `calendar.e2e` (doublure d'API) | 22/24 sur le code final, X1 sans erreur | 22/24, **lignes identiques** (mêmes valeurs observées) |

**`preferences.e2e`, le X** : les #418 de P4 et P12 sont intermittents et existent sans le correctif. Les mêmes visites (même contexte, même stockage), répétées 5 fois en alternant les deux builds ([`probes/flake-probe.txt`](probes/flake-probe.txt)) :
- **Correctif** : 0 erreur sur 20 chargements (P4, P9, P12, accueil).
- **Référence** : #418 sur P4 1 fois sur 5 et sur P12 1 fois sur 5.

`/competitions` et `/power-ranking` restent hors du périmètre (§ 3). Les checks P4 à P12 eux-mêmes passent sur les deux builds.

**`calendar.e2e`** : chaque build est reconstruit contre la doublure `tests/e2e/support/calendar-api.mjs` (`:8791`) avec [`regressions/calendar-double/calendar-double.sh`](regressions/calendar-double/calendar-double.sh) `<worktree> <port> <sortie>`. Les échecs K3 (« Aujourd'hui ») et K7 (lectures de la semaine) sont des attentes périmées de la suite. Ils sont identiques sur la référence, valeurs comprises, et l'étaient déjà sur les builds précédents. Logs : [`regressions/calendar-double/`](regressions/calendar-double/).

**`skeletons-and-tabs.e2e`** : ses 21 échecs sont les mêmes sur les deux builds. La suite attend des lectures d'API retenues et la doublure de la phase « tabs » (LaLiga sans projection), absentes contre l'API publique. Son X1 compte 3 #418 sur le correctif (pages compétition, hors périmètre) contre 7 sur la référence.

**Tests unitaires rouges au premier passage** : 4 tests (`BH-01 & BH-09`, `GH409-R2-5`, et deux tests de `browser-state-react`) échouaient. Ils n'avaient pas le nouveau module :
- le harnais `render-component` refuse tout import non déclaré ;
- l'import natif de `next/navigation` n'est pas résoluble depuis Node.

**Correction** :
- le module ne dépend plus que de React ; les appelants lui passent `useSearchParams()` ;
- le harnais le résout vers le vrai module.

Aucune assertion n'a été modifiée.

**Rebase final (`origin/main@5ba28871`)** : **10/10 PASS** (`matchs-hydration.e2e.mjs`, `X1: []`), unitaires **1 399/1 401** (2 échecs locaux préexistants liés à l'espace dans `Coding Project`), budgets **4/4 PASS** (CSS total gz `134 729 / 163 840 o`, plus gros CSS gz `21 687 / 32 768 o`, plus gros JS gz `97 280 / 112 640 o`, JS total gz `1 277 386 / 1 310 720 o`).

**Budgets** (même calcul que `.github/workflows/ci.yml`), [`budgets.txt`](budgets.txt) :

| Mesure | Correctif (`origin/main@5ba28871`) | Budget |
| --- | --- | --- |
| CSS total gz | 134 729 o | 163 840 o |
| Plus gros CSS gz | 21 687 o | 32 768 o |
| Plus gros JS gz | 97 280 o | 112 640 o |
| JS total gz | 1 277 386 o | 1 310 720 o |

## 5. Limites

- **Sans bootstrap** (API indisponible au moment de la génération) : `renderedAt` vaut l'heure du rendu serveur, et l'hydratation reste juste. Le cas n'a pas été rejoué en E2E.
- **Fiches statiques** (`/matchs/e/[id]`, `/clubs/e/[id]`, `/joueurs/e/[id]`) : non traitées, elles sont elles aussi `force-static`. Une fiche match ouverte depuis le calendrier (`?…&id=m_4akXHp&competition=…&from=calendar&day=…`) a été sondée : pas de #418, ni avant ni après. Seule une ressource en 404 apparaît en console, la même sur la build de référence.
- **Navigateurs** : Chromium seulement.
