# Preuve E2E — Phase A Interface : Mon compte, Carte des tirs, Joueur de la semaine & Favoris

- **Issue GitHub** : `Part of #332` ([VegaInteligence/Vega-Sport#332](https://github.com/VegaInteligence/Vega-Sport/issues/332))
- **Issue Linear** : [`VI-186`](https://linear.app/vegainteligence/issue/VI-186) (`repo:vega-sport`, `Web / UI`)
- **Spécification** : `docs/calculs/09-audit-2026-11/FAILURE_MODES.md` § 90
- **Branche** : `fix/ui-favoris-homogeneity` (basée sur `origin/main` `06b1511a`)
- **Date d'exécution** : `2026-12-01`
- **Périmètre vérifié** :
  - Pilule compte dans l'en-tête (`navigation.css`, `AccountEntry.jsx`) : largeur ajustée au texte (`width: auto; padding: 0 14px`) à partir de `1024 px` pour `-in`, `-out` et `-pending` (libellé masqué dans `.account-entry-pending` pour maintenir la stabilité de boîte `O6`), boutons ronds conservés sous `1024 px` (`40 × 40 px` de 641 à 1023 px, `44 × 44 px` sous 641 px).
  - Bornage des tirs au terrain (`home-insights.js` `onPitch`, `MatchShotMap.jsx` `ShotPitch`) : coordonnées bornées à `[0, 105] × [0, 68]` après miroir domicile sans supprimer de tir ni altérer les xG. Choix retenu : bornage du **centre** du cercle sans retrait par le rayon, afin qu'un tir débordant repose sur la ligne de touche comme tout tir réel de bord de terrain sans déformer les tirs intérieurs proches des lignes.
  - Lien « Joueur de la semaine » (`HomePlayers.jsx`, `home.css`) : `.home-potw-id` devient un `<Link>` vers `/joueurs/?id=<playerId>` (`text-decoration: none`), repli `<button>` uniquement si `playerId` est absent.
  - Unification « Favoris » sur 8 langues (`src/i18n/messages/{fr,en,es,de,it,nl,pt,ru}.js`) : `clubs.myClubs`, `players.myLists` alignés sur `research.favorites` (« Favoris », « Favourites », « Избранное », etc.) et `nations.myTeams` aligné sur `<research.favorites> · {count}`, avec suppression du titre `<Card>` redondant dans `ResearchLists` (`ResearchUI.jsx`).

## Prérequis et commandes exactes de réexécution

```bash
# 1. Tests unitaires (dont onPitch / shotMapPoints dans home-insights.test.mjs et I18N-1..I18N-11)
node --test tests/*.test.mjs

# 2. Build production Next.js avec comptes activés (NEXT_PUBLIC_VEGA_ACCOUNTS=1)
(cd dashboard && \
  NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net \
  NEON_AUTH_BASE_URL=http://127.0.0.1:4100 \
  NEON_AUTH_COOKIE_SECRET=e2e-cookie-secret-0123456789abcdef0123 \
  bun run build)

# 3. Serveur production local + suites Playwright E2E
OUT=docs/audits/2026-12-01/preuves/ui-favoris-phase-a
mkdir -p "$OUT"
PORT=3140
(cd dashboard/frontend && \
  NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net \
  NEON_AUTH_BASE_URL=http://127.0.0.1:4100 \
  NEON_AUTH_COOKIE_SECRET=e2e-cookie-secret-0123456789abcdef0123 \
  bunx next start -H 127.0.0.1 -p "$PORT" > "../../$OUT/server.log" 2>&1) &
SERVER_PID=$!
trap 'kill $SERVER_PID 2>/dev/null || true' EXIT
for i in $(seq 1 40); do curl -fsS "http://127.0.0.1:$PORT/" >/dev/null 2>&1 && break; sleep 0.5; done

PW=/Users/lemonnierhugo/.npm/_npx/31e32ef8478fbf80/node_modules/playwright-core
PLAYWRIGHT_CORE="$PW" node tests/e2e/ui-polish.e2e.mjs "http://127.0.0.1:$PORT" "$OUT"
PLAYWRIGHT_CORE="$PW" node tests/e2e/navbar.e2e.mjs "http://127.0.0.1:$PORT" /tmp/phase-a-e2e/navbar
PLAYWRIGHT_CORE="$PW" node tests/e2e/header.e2e.mjs "http://127.0.0.1:$PORT" /tmp/phase-a-e2e/header
PLAYWRIGHT_CORE="$PW" node tests/e2e/home-buttons.e2e.mjs "http://127.0.0.1:$PORT" /tmp/phase-a-e2e/home-buttons
PLAYWRIGHT_CORE="$PW" node tests/e2e/players-tabs.e2e.mjs "http://127.0.0.1:$PORT" /tmp/phase-a-e2e/players-tabs
PLAYWRIGHT_CORE="$PW" node tests/e2e/nation-page.e2e.mjs "http://127.0.0.1:$PORT" /tmp/phase-a-e2e/nation-page
PLAYWRIGHT_CORE="$PW" node tests/e2e/i18n.e2e.mjs "http://127.0.0.1:$PORT" /tmp/phase-a-e2e/i18n
```

## Résultats ROUGE avant implémentation (`06b1511a` non modifié)

| Contrôle | Résultat avant code |
| --- | --- |
| `node --test tests/home-insights.test.mjs` | **FAIL** (16/17) — `TypeError: onPitch is not a function` |
| `ui-polish.e2e.mjs` `P1` | **FAIL** — `Se connecter` figé à `124 px` (`labelWidth: 76.7`, `expectedWidth: 98.7`) |
| `ui-polish.e2e.mjs` `P2-home` | **FAIL** — 1 tir hors terrain sur `m_36394c` (`cx: 18, cy: -4.2`, sur 28 tirs) |
| `ui-polish.e2e.mjs` `P2-match` | **FAIL** — 1 tir hors rectangle sur `.match-shot-pitch` (`cx: 120, cy: -13.2`, bornes `y: 12..420`) |
| `ui-polish.e2e.mjs` `P3` | **FAIL** — `.home-potw-id` est un `<button>` (`href: null`) |
| `ui-polish.e2e.mjs` `P4-fr` | **FAIL** — `Mes clubs`, `Mes listes`, titre dupliqué `Mes listes`, `Mes sélections · 0` |
| `ui-polish.e2e.mjs` `P4-en` | **FAIL** — `My clubs`, `My lists`, `My national teams · 0` |
| `ui-polish.e2e.mjs` `X1` | **PASS** — `[]` (0 erreur page avec build comptes activés) |

## Résultats attendus vs observés après implémentation

| Vérification | Attendu | Observé | Statut |
| --- | --- | --- | --- |
| Tests unitaires (`node --test tests/*.test.mjs`) | 100 % PASS, 0 échec | **1 187 / 1 187 PASS**, 0 échec (`9,55 s`) | PASS |
| Build production (`bun run build`, comptes ON) | 0 erreur, 0 warning | Compilé en `1,07 s`, `22/22` pages, 0 warning | PASS |
| Budget CI CSS total gzippé | `<= 160 KiB` (max chunk `<= 32 KiB`) | **122,52 KiB** (max **18,49 KiB**) | PASS |
| Budget CI JS total gzippé | `<= 1 280 KiB` (max chunk `<= 110 KiB`) | **1 031,01 KiB** (max **70,47 KiB**) | PASS |
| `ui-polish.e2e.mjs` (`P1`, `P2-home`, `P2-match`, `P3`, `P4-fr`, `P4-en`, `X1`) | 7/7 PASS, 0 erreur page | **7 / 7 PASS** (`Se connecter`: `106,7 / 106,7 px`, 900 px: `40×40`, 390 px: `44×44`; 28/28 tirs bornés accueil & match; POTW `<a>` -> `/joueurs?id=p_1aV8Nj` 0 modale; onglets `Favoris`/`Favourites` sans titre dupliqué) | PASS |
| `navbar.e2e.mjs` (`N1`–`N18`, `X1`) | 100 % PASS, dont `N14` connecté « Mon compte » | **PASS (`EXIT=0`)** — `N14` vérifie la pilule connectée **« Mon compte » à `102 × 40 px`, `999px`** (sous 1024 px : `40 × 40 px`) | PASS |
| `home-buttons.e2e.mjs` (`H1`–`H17`, `X1`) | 18/18 PASS | **18 / 18 PASS (`EXIT=0`)** | PASS |
| `nation-page.e2e.mjs` (`K1`–`K5`, `S1`–`S3`, `X1`, etc.) | 32/32 PASS, dont `S2` « Favoris » | **32 / 32 PASS (`EXIT=0`)** — `S2` vérifie `Favoris · 1` | PASS |
| `i18n.e2e.mjs` (`E1`–`E10`, `X1`) | 20/20 PASS (dont `Избранное` RU et 0 fuite `Favoris`) | **20 / 20 PASS (`EXIT=0`)**, `0` pageErrors, `0` consoleErrors (relance dédiée après 1 flocon transitoire React #418 sur `E2b` lors de la passe parallèle initiale) | PASS |
| `header.e2e.mjs` (27 largeurs 641–1200 px) | `H2b` PASS (1024–1200 px : `106,7 / 106,7 px`) | **34 / 37 PASS** — `H2b` PASS sur les 27 largeurs ; les 3 échecs (`H1`, `H3a-641`, `H5b-641`, débordement page `sideways: 67 px` à 641–700 px) sont **préexistants** : reproduits à l'identique sur `origin/main` (`06b1511a`, `34 / 37 PASS`) | PASS (sans régression) |
| `players-tabs.e2e.mjs` | `T1` PASS (`Performances · Remplaçant · Favoris`) | **27 / 29 PASS** — `T1` PASS ; les 2 échecs (`R7`, `K1` modale comparaison) sont **préexistants** : reproduits à l'identique sur `origin/main` (`06b1511a`, `27 / 29 PASS`) | PASS (sans régression) |
| `accounts.e2e.mjs` (`S10`, `O6`) | Assertions `S10` mises à jour vers § 90 | **Non réexécuté localement** (nécessite la base dédiée PostgreSQL 16 `vega_site_auth_e2e` et le replay `VEGA_FX`) ; l'état connecté de la pilule est couvert par `navbar.e2e.mjs` `N14` | NON RÉEXÉCUTÉ |

## Captures locales générées (non versionnées via `.git/info/exclude`)

- `docs/audits/2026-12-01/preuves/ui-favoris-phase-a/p1-header-account-1440.png` — En-tête 1440 px avec pilule `Se connecter` (`106,7 × 40 px`)
- `docs/audits/2026-12-01/preuves/ui-favoris-phase-a/p2-home-shotmap.png` — Carte des tirs accueil `m_36394c` (tir Dembélé borné sur la ligne `y = 0`)
- `docs/audits/2026-12-01/preuves/ui-favoris-phase-a/p2-match-shotmap.png` — Carte des tirs fiche match `m_36394c` (28/28 dans le terrain)
- `docs/audits/2026-12-01/preuves/ui-favoris-phase-a/p3-potw-player-page.png` — Navigation sur `/joueurs?id=p_1aV8Nj` depuis le Joueur de la semaine
- `docs/audits/2026-12-01/preuves/ui-favoris-phase-a/p4-clubs-tabs-fr.png` — Onglets `/clubs` (`Explorer` / `Favoris`)
- `docs/audits/2026-12-01/preuves/ui-favoris-phase-a/p4-players-tabs-fr.png` — Onglets `/joueurs` (`Performances` / `Remplaçant` / `Favoris`)
- `docs/audits/2026-12-01/preuves/ui-favoris-phase-a/evidence.json` & `server.log`
