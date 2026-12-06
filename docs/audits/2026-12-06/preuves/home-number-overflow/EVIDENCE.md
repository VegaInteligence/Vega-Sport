# Preuves E2E — Fix débordement horizontal `.home-number` sur `/` (`641–660 px`)

- **Date** : 6 décembre 2026
- **Cause racine** : dans `dashboard/frontend/src/home.css`, les règles de colonne bureau `.home-stack > .home-number { flex: none; }`, `.home-stack > .home-potw { flex: 1; }` et `.home-stack > .home-streak, .home-stack > .home-defence { flex: 1 0 auto; }` (spécificité `(0,2,0)`) prenaient le dessus sur `.home-stack > * { flex: 1 1 320px; }` (`(0,1,0)`) lorsque `.home-stack` passe en rangée `flex-wrap: wrap` sous `1180 px`. La carte `.home-number` refusait alors de rétrécir sous sa largeur intrinsèque (`643 px`), causant `sideways: 26` à `641 px` et `sideways: 7` à `660 px`.
- **Correctif** : ajout de `max-width: 100%` sur `.home-stack > *` et d'un bloc `@media (min-width: 641px) and (max-width: 1180px)` rétablissant `flex: 1 1 320px` pour `.home-potw`/`.home-streak`/`.home-defence` et `flex: 1 1 100%` pour `.home-number` (ligne compacte pleine largeur, sans étirement vertical à côté de `.home-potw`).

## Reproduction

```bash
(cd dashboard && \
  NEON_AUTH_BASE_URL=http://127.0.0.1:9 \
  NEON_AUTH_COOKIE_SECRET=0123456789abcdef0123456789abcdef \
  ORION_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net \
  NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net \
  bun run build && \
  node node_modules/next/dist/bin/next start frontend -p 3052 -H 127.0.0.1)

PLAYWRIGHT_CORE="<path-to-playwright-core>" \
  node tests/e2e/header.e2e.mjs http://127.0.0.1:3052 docs/audits/2026-12-06/preuves/home-number-overflow/header
```

## Résultats observés

- **`tests/e2e/header.e2e.mjs`** : **37/37 PASS** (`H0`, `H1` sur les 27 largeurs `641–1200 px`, `H2a`/`H2b`, `H3` + `H3a`–`H3f` à `641`/`768`/`919 px`, `H4a`/`H4b`, `H5a`/`H5b` tactile `641`/`768`/`1024 px`, `H6`, `H7a`/`H7b`, `X1` zéro erreur console/page).
- **Sonde `.home-number` sur `/`** :
  - `641 px` : `w: 593, h: 104, right: 617, sideways: 0`
  - `660 px` : `w: 612, h: 104, right: 636, sideways: 0`
  - `768 px` : `w: 720, h: 104, right: 744, sideways: 0`
  - `1024 px` : `w: 976, h: 104, right: 1000, sideways: 0`
  - `390 px` : `w: 362, h: 129, right: 376, sideways: 0`
- **Build Next.js** : `167/167` pages statiques en 2,5 s.
