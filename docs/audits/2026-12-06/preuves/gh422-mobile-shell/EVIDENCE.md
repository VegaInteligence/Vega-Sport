# Preuves E2E — GH #422 / VI-219 : coque « app » téléphone (phase 1) et densité téléphone

- **Date** : 2026-12-06
- **Issue** : `VegaInteligence/Vega-Sport#422` / Linear `VI-219`
- **Branche** : `feat/gh422-mobile-app-shell`, écrite sur `main@36761f55`, rebasée sur `origin/main@ca710a7b` puis sur `origin/main@235ebcef` (incluant PR #448 / Power Ranking navbar). Les résultats ci-dessous incluent les 4 correctifs de revue Codex sur PR #435 et la compatibilité Power Ranking bureau/téléphone.
- **Design approuvé** : prototype [`docs/maquettes/mobile-app-a-b.html`](../../../../maquettes/mobile-app-a-b.html) (« A + idées de B »), barre en verre liquide validée par l'utilisateur le 2026-12-06 (« Oui, le verre »). Densité téléphone : maquette [`docs/maquettes/mobile-densite-avant-apres.png`](../../../../maquettes/mobile-densite-avant-apres.png) validée le 2026-12-06 (« Valide, applique »).
- **Périmètre** : ≤ 640 px seulement ; bureau inchangé. Phases 2 (onglet Matchs par jour) et 3 (fiches à grand en-tête) hors périmètre.

## 1. Mise en place

```bash
cd dashboard && bun install --frozen-lockfile
NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net ORION_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net NEXT_TELEMETRY_DISABLED=1 npm run build
cd .. && node dashboard/node_modules/next/dist/bin/next start dashboard/frontend -H 127.0.0.1 -p 3098
```

Données : API de production (CloudFront ci-dessus). Pas de `NEON_AUTH_*` en local : le bouton compte n'est pas rendu (comportement attendu quand les comptes sont désactivés).

Navigateurs : `playwright-core` 1.66.0-alpha-2026-11-18 avec Chromium headless shell et WebKit installés (`PLAYWRIGHT_CORE` pointe vers le dossier du paquet).

## 2. E2E de la coque — `tests/e2e/mobile-app-shell.e2e.mjs`

### Commande exacte

```bash
PLAYWRIGHT_CORE=<chemin vers playwright-core> node tests/e2e/mobile-app-shell.e2e.mjs http://127.0.0.1:3098 <dossier de sortie>
```

Contexte : 375×812 (`isMobile`, tactile, `fr-FR`, thème sombre), plus 320×640, 1280×900 et WebKit 390×844 ; consentement `vega.consent.v1` stocké (mesure désactivée).

### Rouge d'abord (avant implémentation) — [`before/evidence.json`](before/evidence.json)

Écrit avant le code. Sur la build de `main` : **M1 FAIL** (un seul libellé, 4 boutons dans la barre), **M2 FAIL** (pas de lentille, rayon 999, flou 20 px), puis arrêt sur `header.topbar .topbar-search` introuvable. X1 (console) PASS.

### Résultat après implémentation — [`run/evidence.json`](run/evidence.json) : **16/16 PASS**

Relancé après la densité et le rebase (même build que la section 2 bis). Deux ajustements du test, aucun du code :

- **M7** : le test remonte en haut avant de toucher Accueil. L'en-tête du joueur, plus court, fait passer le défilement de M9a au-delà du seuil de réduction (140 px), si bien que la barre réduite (M6) ne montre plus que l'onglet courant.
- **M10** : segments ≥ 30 px au lieu de 36, la hauteur des pastilles validée.

| Id | Attendu | Observé |
| --- | --- | --- |
| M1 | 5 liens libellés dans l'ordre, libellés entiers, aucun bouton dans la barre, Accueil courant | `Accueil · Matchs · Compétitions · Équipes · Joueurs`, 0 bouton, Accueil `aria-current` |
| M2 | Capsule de verre fixe, ≥ 10 px des bords, rayon ≥ 24, floutée, lentille sous Accueil | fixe, 12/12/14 px, rayon 31, `url(#tabbar-refract) blur(2.5px) saturate(1.9)`, lentille présente |
| M3 | 320 px : 5 libellés entiers ; aucun défilement latéral à 320 et 375 px | entiers ; débordement 0 / 0 |
| M4 | Un tap sur Compétitions ouvre `/competitions/`, onglet courant, lentille dessous | OK |
| M5 | Un glissé de Compétitions à Joueurs ouvre `/joueurs/`, la lentille suit le doigt | lentille à x≈324 pendant le glissé ; URL `/joueurs` |
| M6 | Défilement bas : 1 onglet, ≤ 90 px ; haut : 5 onglets ; un tap sur la barre réduite la rouvre sur place | réduite 68 px (Joueurs) ; 5 au retour ; tap → rouverte, même URL |
| M7 | Joueurs → fiche → Accueil → Joueurs rouvre la fiche ; Joueurs encore → `/joueurs/` ; un match ouvert depuis l'accueil garde Accueil | OK |
| M8 | Barre du haut racine : logo, pas de retour, pas de calendrier ; recherche ≥ 44 px nommée ouvre un dialogue focalisé ; Échap ferme | OK |
| M9a | Fiche : retour ≥ 44 px nommé « Retour : … », pas de logo ni de segments ; le titre `h1` passe dans la barre au défilement | « Retour : Joueurs », titre « Lamine Yamal » condensé |
| M9b | Le retour revient à `/joueurs/` | `/joueurs` |
| M10 | Segments Clubs · Nations (Clubs courant, ≥ 30 px), Nations ouvre `/nations/` avec Équipes courant ; 3 sur `/joueurs/`, 2 sur `/competitions/` | OK |
| M11 | En fin de page, le dernier contenu finit au-dessus de la barre | pied de page à 681 px, barre à 742 px |
| M12 | Mouvement réduit : aucune transition sur la lentille ni la barre | `0s` / `0s` |
| M13 | 1280 px : ni barre d'onglets, ni segments, ni retour, ni recherche téléphone ; menus du haut affichés | OK |
| M14 | WebKit 390 px : 5 libellés entiers, barre floutée | `blur(12px) saturate(1.9)` |
| X1 | Aucune erreur de page ni de console | `[]` |

Captures : `run/m1-home-375.png`, `run/light-home-375.png`, `run/m3-home-320.png`, `run/m6-minimised.png`, `run/m8-search-open.png`, `run/m9-player-top.png`, `run/m9-player-condensed.png`, `run/m10-clubs-segments.png`, `run/m11-home-end.png`, `run/m13-desktop-clubs.png`, `run/m14-webkit-390.png`, `run/contact1.png`.

## 2 bis. Densité téléphone — `tests/e2e/mobile-density.e2e.mjs`

Retour du propriétaire sur la première build téléphone (2026-12-06) : « c'est beaucoup trop gros [...] on est sur mobile, le fonctionnement change et l'écran aussi, on ne peut pas garder les mêmes tailles et mêmes boutons ». Maquette avant/après [`docs/maquettes/mobile-densite-avant-apres.png`](../../../../maquettes/mobile-densite-avant-apres.png), validée le 2026-12-06 (« Valide, applique »).

### Commande exacte

```bash
PLAYWRIGHT_CORE=<chemin vers playwright-core> node tests/e2e/mobile-density.e2e.mjs http://127.0.0.1:3098 <dossier de sortie>
```

Contexte : 375×812 (`isMobile`, tactile, `fr-FR`, thème sombre) et 1280×900 pour le bureau ; consentement stocké. Pages : `/`, `/joueurs/`, `/clubs/?id=t_41iFW3` (PSG), `/joueurs/?id=p_2e0FPo` (Lamine Yamal), `/matchs/?id=m_4fVjJA` (Deportivo – Barcelone).

### Rouge d'abord (sur la build de la phase 1, avant le code) — [`density/before/evidence.json`](density/before/evidence.json) : **3/23 PASS**

Seuls D11 (bureau), D12 (racine) et X1 (console) passaient. Mesures de départ : texte téléphone 12/13/14/15/17 px, carte du bandeau d'accueil 182×171, pastilles 36–40 px, `h1` 24–26 px, chiffres clés 26–28 px, onglets remplis, tableau des joueurs à 10 colonnes (812 px à faire défiler), actions dans la page, « ← » encore visible sur la fiche joueur et le match, noms du tableau de score à 15 px sur 4 lignes.

### Résultat — [`density/run/evidence.json`](density/run/evidence.json) : **24/24 PASS**

| Id | Attendu | Observé |
| --- | --- | --- |
| D1 | Échelle de texte du téléphone 11/12/13/14/16 px ; bureau inchangé 10/11/12/13/15 | 11/12/13/14/16 ; bureau 10/11/12/13/15 |
| D2 | `h1` ≤ 22 px sur `/joueurs/`, le club et le joueur | 22 / 22 / 22 |
| D3, D3-home | Pastilles, segments et recherche ≤ 32 px | 30 px (recherche 32) |
| D4 | Carte du bandeau d'accueil ≤ 160 × 100, noms ≤ 13 px | 148 × 99, noms 13 px |
| D5 (club, joueur, match) | Onglet choisi sans fond, souligné ; onglets ≤ 38 px | fond 0, trait `inset 0 -2px` ; 36 px |
| D6 | Liste des joueurs : rien à faire défiler, 2 colonnes, lignes ≤ 64 px, colonne du joueur ≥ 60 %, aucun écusson dans « poste · club » | 0 px, 2 colonnes, 59 px, 74 %, 0 image |
| D7 (club, joueur, match) | Actions dans la barre du haut (favori, comparer pour un joueur, rapport) ; pas de recherche ; copies de la page masquées | club : favori + rapport ; joueur : favori + comparer + rapport ; match : favori + rapport ; boutons 40×44 |
| D7-toggle | Un tap sur le favori du haut l'active, un second le retire | `false` → `true` → `false` |
| D8 (joueur, match) | Aucun lien « ← » dans la page | aucun |
| D9 (club, joueur) | Chiffres clés ≤ 20 px | 20 px |
| D10 | Noms du tableau de score ≤ 13 px, 2 lignes au plus | 13 px, 2 lignes |
| D11 | 1280 px : rien dans la barre du haut, actions et 10 colonnes dans la page, onglet rempli | inchangé |
| D12 | Racine d'onglet : recherche présente, aucune action de page | OK |
| D13 | Accueil, choc de la semaine : verdict et « Détail du match » dans les marges de la carte (≥ 12 px), verdict arrondi (≥ 10 px), ≥ 8 px entre eux, bouton ≤ 38 px | 14 / 14 px, rayon 12, écart 10 px, bouton 36 px |
| X1 | Aucune erreur de page ni de console | `[]` |

Captures : `density/run/home-375.png`, `density/run/players-375.png`, `density/run/club-375.png`, `density/run/player-375.png`, `density/run/match-375.png`, `density/run/players-1280.png`, `density/run/home-motw-375.png` ; planche `density/run/contact.png` ; avant/après `density/avant-apres.png` (captures de `density/before/` et d'une version antérieure de `density/run/`).

### Revue des captures du premier vert

La revue visuelle du premier passage vert (23/23) a trouvé, dans la liste des joueurs, un écusson resté dans la ligne « poste · club » (classe `.performance-context-logo`) et la colonne de la mesure à 44 % de la ligne, qui coupait « FC Barcelona » en « FC … ». D6 a d'abord été étendu (colonne du joueur ≥ 60 %, aucune image dans la ligne) et a échoué (0,56 ; 1 à 2 images par ligne, [`density/d6-red/evidence.json`](density/d6-red/evidence.json)), puis la colonne de la mesure a été réduite à la largeur de son en-tête et l'écusson masqué.

### Retour du propriétaire sur la build verte : le choc de la semaine (D13)

Capture du propriétaire (« wtf is this ») : sur l'accueil, le verdict « FC Barcelona a dominé les occasions… » formait un pavé gris à angles droits, d'un bord à l'autre de la carte, et le bouton « Détail du match », lui aussi d'un bord à l'autre, commençait juste en dessous, collé au pavé. Le reste de la carte est en retrait de 14 px. D13 a été ajouté, puis a échoué ([`density/d13-red/evidence.json`](density/d13-red/evidence.json), capture `density/d13-red/home-motw-375.png`) : marges 0 / 0, rayon 0, écart 0, bouton 40 px. Correction : le verdict et le bouton ont la même marge de 14 px que le reste de la carte, le verdict a un rayon de 12 px, 10 px séparent les deux et le bouton fait 36 px. Les autres boutons « Détail » de l'accueil (joueur de la semaine, le mur, la liste de la semaine) sont dans des cartes sans retrait : ils restent alignés sur leur contenu.

### Revue Codex sur PR #435 (4 constats : 1 P1 + 3 P2) et rebase `origin/main@235ebcef`

Les 4 constats Codex ont été vérifiés indépendamment puis couverts en E2E **rouge d'abord** (`codex-red/density/evidence.json` 24/25, `codex-red/shell/evidence.json` 15/19), corrigés, et revalidés **vert** sur la build rebasée :

| Id | Constat Codex | Avant (rouge) | Après (vert) |
| --- | --- | --- | --- |
| D14 | P1 (`phone-density.css`) : blasons 36 px hors échelle `dashboard/frontend/AGENTS.md` | `homeCrests` 36×36, `matchCrests` 36×48 | `var(--media-40)` : 40×40 partout |
| M6b | P2 (`TabBar.jsx` / `app-shell.css`) : onglets masqués de la barre réduite restaient tabulables | `inactiveTabIndexes: [0,0,0,0]` | `tabIndex=-1` / `aria-hidden="true"` réduits ; `onFocus` rouvre la barre (5 onglets visibles et tabulables) |
| M7b | P2 (`tab-memory.js` / `usePhoneTab.js`) : entrée externe sur une fiche héritait `state.active` (ex. Accueil) et écrasait la mémoire d'Accueil | `extCurrent: ["Accueil"]` | `external` détecté sur chargement initial (`pageIdentity`) → `extCurrent: ["Joueurs"]`, mémoire d'Accueil intacte (`/`) |
| M9c | P2 (`SiteHeader.jsx`) : sans Navigation API, `replaceState` (onglet joueur) créait une entrée dans `trail` → `history.back()` quittait le site | `afterBackPath: "about:blank"` | `stepTrail` indexé par `pageIdentity(url)` → retour ouvre le repli `/joueurs` |

Suites relancées après rebase `origin/main@235ebcef` (incluant PR #448 Power Ranking navbar) :
- `mobile-density.e2e.mjs` : **25/25 PASS** (`density/run/evidence.json`)
- `mobile-app-shell.e2e.mjs` : **19/19 PASS** (`run/evidence.json`)
- `power-ranking-nations-nav.e2e.mjs` : **8/8 PASS** (`regressions/power-ranking/evidence.json`, `P7` aligné sur la barre en verre à 5 onglets + segment Power Ranking sous Joueurs)
- `navbar.e2e.mjs` : **19/19 PASS** sur la build rebasée (`regressions/navbar/`)
- Tests unitaires `node --test tests/*.test.mjs` : **1399/1401 PASS** (2 échecs préexistants liés à l'espace dans le chemin macOS `Coding Project`)
- Budgets bundle (build rebasée `origin/main@235ebcef`) : CSS gz `136 457 / 163 840 o`, CSS max `21 815 / 32 768 o`, chunk JS max `101 274 / 112 640 o`, total JS gz `1 281 665 / 1 310 720 o`.

### Choix assumés

- **Pastilles à 30 px**, sous la cible tactile de 44 px : demandé par le propriétaire et validé sur la maquette. Les onglets de page font 36 px, les boutons d'action du haut 40×44.
- **Liste des joueurs** : le téléphone ne montre que le joueur et la mesure choisie. Comparer et ajouter aux favoris se font depuis la fiche du joueur (barre du haut), plus depuis la liste.
- **Fiches** : la recherche et le compte disparaissent de la barre du haut quand la page y met ses actions (favori, comparer, rapport). Ils restent sur les racines des onglets.
- **Bureau inchangé** : D11 et M13 le vérifient à 1280 px.

## 3. Suites existantes, tests unitaires, build et budgets

### Suites E2E existantes : branche contre `main` non modifié

Mesuré avant le rebase : même build et même serveur (branche sur `:3098`, `main@36761f55` sur `:3097`), suites lancées l'une après l'autre. `navbar` a été relancée sur la build rebasée.

```bash
PLAYWRIGHT_CORE=<chemin vers playwright-core> node tests/e2e/<suite>.e2e.mjs http://127.0.0.1:<port> <dossier de sortie>
```

| Suite | `main` | Branche | Écart |
| --- | --- | --- | --- |
| `navbar` (N11a/N11b remplacés par `mobile-app-shell`, N12b gardé) | — | **19/19 PASS** (aussi après la densité et le rebase) | — |
| `header` | 25/37 | 25/37 | aucun (mêmes ids) |
| `consent` | 15/21 | 15/21 | aucun (mêmes ids) |
| `legal-pages` | 70/75 | 70/75 | aucun (mêmes ids) |
| `i18n` | arrêt sur E2b après 2 PASS | arrêt sur E2b après 2 PASS | aucun |

Ces échecs existaient déjà sur `main` ; aucun ne vient de ce changement :

- `header` H0/H2b/H3a/H3f/H5a : le bouton compte n'existe pas sans `NEON_AUTH_*` en local.
- `header` H1 : débordement latéral de 26 px à 641 px et de 7 px à 660 px, causé par le bandeau `.home-tick` de l'accueil (tablette, hors périmètre téléphone).
- `consent` RUN et `legal-pages` L5 : le pied de page contient aussi le sélecteur de langue (`LanguagePicker`, #325) ; les tests attendent un seul bouton.
- `consent` E8/E9/E17b, `i18n` E2b : mêmes échecs, aux mêmes endroits, sur les deux builds.

Journaux : `regressions/main/*.log`, `regressions/branche/*.log`.

### Tests unitaires et de contrat

```bash
node --test tests/*.test.mjs
```

**1366/1368 PASS** sur la build rebasée. `club-missing-render` et `codex-frontend-fixes` (CF-5, arrivé avec le rebase) reçoivent un bouchon pour le nouvel import `TopBarDetailActions.jsx` ; aucune assertion n'a changé. Les 2 échecs (`api-edge-key`, `publication-changed` F10) viennent de l'espace dans le chemin local (`Coding%20Project` → `ENOENT`). Ils viennent du chemin local, pas du code : `dashboard/frontend/src` y est lu sous forme d'URL encodée. Voir `regressions/unit-summary.txt`.

### Build et budgets (même calcul que `.github/workflows/ci.yml`)

Build Next.js 16.4.6 : OK (build rebasée, densité comprise).

| Mesure | Valeur | Budget |
| --- | --- | --- |
| total CSS gz | 136 999 o | 163 840 o |
| CSS max gz | 21 972 o | 32 768 o |
| chunk JS max gz | 102 320 o | 112 640 o |
| total JS gz | 1 298 340 o | 1 310 720 o |

### Correctifs revue Codex rev 2 (PR #435)

- **M7c (Codex P2 `4817234867`, `tab-memory.js` / `usePhoneTab.js`)** : clé de propriété des fiches par entrée d'historique (`window.navigation.currentEntry.key`, repli `history.state.__vegaTabKey` via `History.prototype.replaceState`) afin qu'ouvrir la même fiche joueur depuis `Accueil` puis depuis `Joueurs` restaure `Accueil` après deux Retours navigateur et `Joueurs` après deux Avances. Rouge avant code : **19/20** (seul `M7c` échoue : `backTwiceTab: ["Joueurs"]`) → Vert après code : **20/20 PASS** (`backTwiceTab: ["Accueil"]`, `fwdTwiceTab: ["Joueurs"]`).
- **D6b (Codex P2 `4817234876`, `PlayerDirectory.jsx` / `phone-density.css`)** : marquage explicite `data-phone-col="player" | "metric"` sur la colonne du joueur et la métrique activement triée (`sort.key`), en l'incluant dans les colonnes rendues si absente des colonnes par défaut. Rouge avant code : **25/26** (seul `D6b` échoue : `afterReverse.label: "Score Vega"`, `ariaSort: "none"`) → Vert après code : **26/26 PASS** (`beforeReverse: Buts/descending`, `afterReverse: Buts/ascending`, 2 colonnes).
- **M9d (Codex rev 3 P2 `4817348530`, `tab-memory.js` / `back-navigation.js` / `ClubsPage.jsx`)** : reconnaissance des fiches club issues du classement sans ID canonique (`/clubs/?clubLeague=…&clubSeason=…&clubTeam=…`) comme pages de détail dans `isRootPage` et `ITEM_PARAMS`, afin d'afficher le bouton retour `TopBarBack`, masquer le logo et les segments, et permettre le retour vers `/clubs/` par tap sur l'onglet actif `Équipes`. `ClubsPage.jsx` lit désormais les paramètres d'URL via `useStaticQuery(useSearchParams())` afin d'éviter la désynchronisation d'hydratation React `#418` et la pollution du cache ISR de `/clubs/` sur ces URLs. Rouge avant code : **20/21** (`M9d` FAIL) → Vert après code : **21/21 PASS** (`X1: []`), **26/26 PASS** sur `mobile-density.e2e.mjs`.
- **M7d & M9e (Codex rev 4 P2 `4817475620` & `4817475615`, `tab-memory.js` / `usePhoneTab.js` / `TabBar.jsx` / `SiteHeader.jsx`)** :
  - `subscribeTab` dans `tab-memory.js` notifie tous les lecteurs `usePhoneTab` (`TabBar`, `SiteHeader`, `SectionSegments`) dès qu'un onglet est choisi, y compris lors d'un basculement sur la même URL mémorisée par deux onglets (sans navigation), avec mise à jour du propriétaire de l'entrée courante (`entryKey`). Rouge : `M7d` FAIL (`homeCurrent: ["Joueurs"]`, `homeLens: false`) → Vert : **PASS**.
  - `SiteHeader.jsx#stepTrail` maintient un curseur `trailIndex` indexé par `{ key: entryKey, page }` et ne recule dans la piste qu'en cas de vraie traversée historique (`traversed === true`), préservant `Club` sur `Joueur A → Club → Joueur A` sans Navigation API. Rouge : `M9e` FAIL (`afterLoopBack: "/joueurs?…"`) → Vert : **23/23 PASS** (`afterLoopBack: "/clubs?…&id=t_32jSEF&clubView=squad"`, `X1: []`).

## 4. Limites connues (non vérifiées ou hors périmètre)

- Densité mesurée sur 5 pages (accueil, liste des joueurs, club, joueur, match) à 375 px. Les autres pages (compétitions, nations, rapport, recherche) héritent de l'échelle sans mesure dédiée.
- Les suites `header`, `consent`, `legal-pages` et `i18n` n'ont été relancées ni après la densité ni après le rebase. Leurs écarts avec `main` sont ceux de la section 3, mesurés sur la build de la phase 1 contre `main@36761f55`.

- Réfraction des bords seulement sur Chromium (`navigator.userAgentData` + `deviceMemory ≥ 4`) ; Safari/iPhone : flou et reflets seulement. Non testé sur un iPhone réel (WebKit headless seulement).
- Les fiches à `?id=` seul (ex. `/competitions/?id=…`) sont rendues côté serveur comme une racine jusqu'à l'hydratation (la query n'est lue que dans le navigateur).
- Libellé espagnol « Competiciones » non mesuré à 320 px.
- Bouton compte non vérifié en local (comptes désactivés sans `NEON_AUTH_*`).
