# Preuves E2E — GH #445 / VI-229 : Power Ranking (navbar + onglet Nations) et alignement `/nations/`

- **Date** : 6 décembre 2026
- **Branche** : `feat/gh445-power-ranking-nations-nav` (worktree `/Users/lemonnierhugo/Developer/Coding Project/Vega-Sport-gh445`, issu de `origin/main@25baaf89`)
- **Issues** : GitHub `VegaInteligence/Vega-Sport#445` · Linear `VI-229`
- **Maquette validée** : `docs/maquettes/power-ranking-nations-navbar.html` (validation explicite utilisateur « envoie »)
- **Référentiel design** : `vercel.com/design.md` (`v2.3.0`) + companion `vercel-brand.css`

## 1. Setup & prérequis

- Node.js `v26.4.0`, Bun `1.4.4`, Chromium headless via `playwright-core`
- Build de production Next.js `16.4.6` (Turbopack) avec l'API publique `https://dngp6kh9jx2bl.cloudfront.net`
- Pour `header.e2e.mjs` (bouton compte actif dans l'en-tête comme en production) : `NEON_AUTH_BASE_URL=http://127.0.0.1:9` et `NEON_AUTH_COOKIE_SECRET=0123456789abcdef0123456789abcdef` au build et au `next start`

## 2. Commandes exactes de reproduction

```bash
# 1. Tests unitaires & contrats CI
node --test tests/i18n-core.test.mjs \
  tests/media-initials.test.mjs \
  tests/navbar-player-ranking.test.mjs \
  tests/route-skeleton.test.mjs \
  tests/site-optimizations-lots-1-2-3.test.mjs \
  tests/frontend-v10-cutover.test.mjs \
  tests/competition-logos-guard.test.mjs

# 2. Build production CI (sans NEON_AUTH_*) + budgets Next.js
(cd dashboard && NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net bun run build)

# 3. Build + serveur local avec bouton compte pour la batterie E2E complète
(cd dashboard && \
  NEON_AUTH_BASE_URL=http://127.0.0.1:9 \
  NEON_AUTH_COOKIE_SECRET=0123456789abcdef0123456789abcdef \
  ORION_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net \
  NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net \
  bun run build && \
  node node_modules/next/dist/bin/next start frontend -p 3047 -H 127.0.0.1)

# 4. Suites E2E Playwright
OUT="docs/audits/2026-12-06/preuves/gh445-power-ranking-nations-nav"
PLAYWRIGHT_CORE="<path-to-playwright-core>" node tests/e2e/power-ranking-nations-nav.e2e.mjs http://127.0.0.1:3047 "$OUT/gh445"
PLAYWRIGHT_CORE="<path-to-playwright-core>" node tests/e2e/navbar.e2e.mjs http://127.0.0.1:3047 "$OUT/navbar"
PLAYWRIGHT_CORE="<path-to-playwright-core>" node tests/e2e/nation-page.e2e.mjs http://127.0.0.1:3047 "$OUT/nation-page"
PLAYWRIGHT_CORE="<path-to-playwright-core>" node tests/e2e/header.e2e.mjs http://127.0.0.1:3047 "$OUT/header"
```

## 3. Résultats observés

| Suite | Attendu | Observé | Statut |
| --- | --- | --- | --- |
| Tests ciblés (`7` fichiers) | 42/42 PASS | 42/42 PASS (302 ms) | PASS |
| Suite complète `node --test tests/*.test.mjs` | 1 375/1 375 PASS en CI | 1 373/1 375 PASS en local ; 2 échecs liés uniquement à l'espace dans le chemin macOS (`Coding%20Project`) dans 2 tests préexistants non modifiés (`api-edge-key.test.mjs`, `publication-changed.test.mjs`) | PASS (avec réserve chemin local) |
| Build production CI (167 pages) | 0 erreur | 167/167 pages statiques en 3,1 s | PASS |
| Budgets bundle Next.js (CI) | CSS ≤ 160 KiB, max CSS ≤ 32 KiB, max JS ≤ 110 KiB, JS total ≤ 1 280 KiB | CSS `128,6 KiB`, max CSS `21,2 KiB`, max JS `73,3 KiB`, JS total `1 227,5 KiB` | PASS (4/4) |
| `tests/e2e/power-ranking-nations-nav.e2e.mjs` (`P1`–`P7`, `X1`) | 8/8 PASS | **8/8 PASS** (`gh445/evidence.json`) | PASS |
| `tests/e2e/navbar.e2e.mjs` (`N1`–`N18`, `X1`) | 20/20 PASS | **20/20 PASS** (`navbar/evidence.json`) | PASS |
| `tests/e2e/nation-page.e2e.mjs` (`K1`–`K5`, `H1`, `B1`–`B3`, `T1`–`T3`, `O1`–`O6`, `S1`–`S3`, `L1`–`L2`, `P1`, `X1`) | 32/32 PASS | **31/32 PASS** (`S2` passe avec `<th scope="row">`, 0 régression). Seul échec : `X1` (erreur React `#418` préexistante sur `/nations`, suivie sur `VI-228` — différence ICU Node vs Chromium dans `national-flags.js` sur `Palestine` / `Macao`, hors périmètre et non touchée). | 31/32 (1 préexistant `VI-228`) |
| `tests/e2e/header.e2e.mjs` (`H0`–`H7`, `X1`) | 37/37 PASS | **35/37 PASS** — tous les contrôles `.topbar` passent aux 27 largeurs 641–1200 px (`height: 56`, 6 menus cliquables, `room: 26,3 px >= 12`, `partsOverlap: -8`, `actionsOverlap: -10`, `right: 627 <= 641`, tous les tests tactiles `H5a`/`H5b`/`H6`/`H7` et `X1` PASS). Seuls 2 échecs : `H1` (641/660 px) et `H3a-641` sur `sideways: 26` / `7` causés par une carte préexistante de la page d'accueil `a.card.home-number` (`width: 643px`, `right: 667px`, hors périmètre navbar). | 35/37 (2 préexistants `/` `.home-number`) |

## 4. Détail des vérifications GH #445 (`power-ranking-nations-nav.e2e.mjs`)

- **P1 (Navbar 1440 px)** : 6 entrées dans l'ordre exact `Vue d’ensemble · Compétitions · Équipes · Joueurs · Power Ranking · Calendrier`, piste centrée à `720 px`, hauteur `56 px`, débordement horizontal `0`.
- **P2 (Panneaux de survol)** : `Power Ranking` affiche `[Clubs, Joueurs, Nations]` ; `Joueurs` affiche uniquement `[Tous les joueurs, Classement Ballon d’Or]` (doublon retiré) ; `Équipes` conserve `[Clubs, Nations]` ; même panneau unique glissant (`samePanel: true`).
- **P3 (Navigation & synchronisation d'onglet)** : clic sur `Nations` → `/power-ranking?season=2026%2F2027&focus=europe&tab=nations` (`Power Ranking` actif dans la navbar, tuile `Nations` marquée `aria-current="page"`), puis bascule live via survol vers `Clubs` puis `Joueurs`.
- **P4 (`/power-ranking/`)** : segments ordonnés `[Clubs, Joueurs, Nations]`, défaut `Clubs`, rétrocompatibilité `?role=` → `Joueurs`, conservation explicite de `tab=clubs` lorsqu'un `?role=` reste dans l'URL (rechargement et menu navbar cohérents sur `Clubs`), Top 3 + tableau à partir du rang `4` sur les 3 onglets (197 clubs, 47 joueurs, 212 nations), 0 `.card-note`, tous les en-têtes et cellules numériques alignés à droite, badges `V/N/D` carrés (`border-radius: 0px`).
- **P5 (`/nations/`)** : design identique à Power Ranking Club (`h1` `Nations` + champ recherche + sélecteur saison sur la ligne de titre, segments pilules `Classées cette saison · 215`, `Toutes les sélections · 226`, `Favoris · 0`, Top 3 Espagne / Angleterre / Argentine + tableau rang 4+ à partir de France `2 069`, recherche « France » masque le Top 3 et le rétablit à l'effacement, lien vers fiche `/nations/?id=...` opérationnel).
- **P6 (Responsive 641 / 760 / 1024 px & thème clair)** : 6 entrées dégagées du logo et des actions (`gapLeft >= 8`, `gapRight >= 8`, `sideways: 0`), thème clair avec pilule active sombre `rgb(11, 13, 15)`.
- **P7 (Mobile 390 px & 320 px)** : Top 3 empilé en 1 colonne, `sideways: 0` sur `/nations` et `/power-ranking?tab=nations`, colonnes `Rang · Sélection · Elo Vega` simultanément visibles sous 640 px (`min-width: 0`), et à `320 px` les 6 entrées du `.tabbar` (dont `Ranking` actif) tiennent intégralement dans `[12..308]` (`allInsideBar: true`, `sideways: 0`).
- **X1 (Erreurs)** : 0 nouvelle erreur console/page/hydratation introduite (`newErrors: []`).

## 5. Captures locales inspectées

Situées dans `docs/audits/2026-12-06/preuves/gh445-power-ranking-nations-nav/gh445/` (exclues de git via `.git/info/exclude`) :
- `01-navbar-hover-power-ranking-1440.png`
- `02-power-ranking-nations-1440.png`
- `03-power-ranking-clubs-1440.png`
- `04-nations-page-1440.png`
- `05-power-ranking-nations-1024.png`
- `06-nations-page-1440-light.png`
- `07-mobile-nations-390.png`
- `08-mobile-power-ranking-nations-390.png`
- `09-mobile-power-ranking-320.png`
