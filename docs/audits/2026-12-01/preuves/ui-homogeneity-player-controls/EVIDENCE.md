# Preuve E2E — Suivi Phase B : contrôles unifiés sur la fiche joueur (stats avancées & comparaison)

- **Issue GitHub** : `Part of #332` ([VegaInteligence/Vega-Sport#332](https://github.com/VegaInteligence/Vega-Sport/issues/332)) — suivi des 2 fichiers reportés pendant le Lot i18n B3b-3 (`#334`)
- **Issue Linear** : [`VI-186`](https://linear.app/vegainteligence/issue/VI-186) (`repo:vega-sport`, `Web / UI`)
- **Direction visuelle** : réutilise directement la direction Phase B validée par Hugo le 2026-12-01 (`SelectPill` + pilules recherche `999 px` sans bordure, `FAILURE_MODES.md` § 90.3) — aucune nouvelle maquette requise
- **Branche** : `fix/ui-homogeneity-player-controls` (basée sur `origin/main` `06dd2fc9`, Phase B PR `#337` mergée ; aucun recouvrement avec les commits suivants `2e483237` / `c0e7532f` sur `origin/main`)
- **Date d'exécution** : `2026-12-01`
- **Environnement** : Node `v26.4.0`, Bun `1.4.4`, Next.js `16.4.6`, Chromium via `playwright-core`

## Périmètre vérifié

1. **`dashboard/frontend/src/components/PlayerAdvancedStats.jsx`** :
   - Remplacement des deux derniers `<select>` natifs de toute l'application (`Minutes minimum` et `Tri` dans `Distribution`) par `SelectPill`, sans ajout de nouvelle clé i18n (toutes les clés `td(...)` du Lot B3b-3 sont préservées).
   - Vérifié par `grep -rn "<select" dashboard/frontend/src` : seule la ligne de commentaire JSDoc `SelectPill.jsx:115` subsiste.
2. **`dashboard/frontend/src/components/PlayerScoutOverview.jsx`** :
   - Enveloppement du champ de recherche `PlayerScoutCompare` (`<input type="search">`) dans `<label className="home-settings-search">` avec `<Icon name="search" />` (pilule `999 px` sans bordure, fond d'input transparent).
3. **`dashboard/frontend/src/components/PlayerScout.module.css`** :
   - Suppression de la règle morte `.control select`.
   - Ajout de `grid-template-columns: minmax(0, 1fr);` sur `.advanced` pour corriger le débordement horizontal mobile préexistant (`57 px` sur Synthèse/Télémétrie, `82 px` sur Distribution en `390 px`) et permettre aux pistes `.segmented-control` de défiler dans leur propre conteneur sans altérer la mise en page bureau `1440 px`.

## Prérequis et commandes exactes de réexécution

```bash
# 1. Zéro <select> natif restant dans dashboard/frontend/src
grep -rn "<select" dashboard/frontend/src

# 2. Tests unitaires complets
node --test tests/*.test.mjs

# 3. Build production Next.js (comptes activés) + budgets gzip CI
(cd dashboard && \
  NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net \
  NEON_AUTH_BASE_URL=http://127.0.0.1:4100 \
  NEON_AUTH_COOKIE_SECRET=e2e-cookie-secret-0123456789abcdef0123 \
  bun run build)

node -e '
const fs = require("fs"), path = require("path"), zlib = require("zlib");
function measure(ext) {
  const dir = "dashboard/frontend/.next/static/chunks";
  let total = 0, max = 0, maxName = "";
  for (const f of fs.readdirSync(dir)) {
    if (!f.endsWith(ext)) continue;
    const gz = zlib.gzipSync(fs.readFileSync(path.join(dir, f))).length;
    total += gz;
    if (gz > max) { max = gz; maxName = f; }
  }
  return { totalKiB: +(total / 1024).toFixed(2), maxKiB: +(max / 1024).toFixed(2), maxName };
}
console.log({ css: measure(".css"), js: measure(".js") });
'

# 4. Serveur production local (port 3140) + suites Playwright E2E
OUT=$(mktemp -d /tmp/player-controls-verify-XXXXXX)
PORT=3140
(cd dashboard/frontend && \
  NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net \
  NEON_AUTH_BASE_URL=http://127.0.0.1:4100 \
  NEON_AUTH_COOKIE_SECRET=e2e-cookie-secret-0123456789abcdef0123 \
  bunx next start -H 127.0.0.1 -p "$PORT" > "$OUT/server.log" 2>&1) &
SERVER_PID=$!
trap 'kill $SERVER_PID 2>/dev/null || true' EXIT
for i in $(seq 1 40); do curl -fsS "http://127.0.0.1:$PORT/" >/dev/null 2>&1 && break; sleep 0.5; done

PW=/Users/lemonnierhugo/.npm/_npx/31e32ef8478fbf80/node_modules/playwright-core
PLAYWRIGHT_CORE="$PW" node tests/e2e/ui-homogeneity.e2e.mjs "http://127.0.0.1:$PORT" "$OUT/ui-homogeneity"
PLAYWRIGHT_CORE="$PW" node tests/e2e/players-rankings.e2e.mjs "http://127.0.0.1:$PORT" "$OUT/players-rankings"
PLAYWRIGHT_CORE="$PW" node tests/e2e/players-tabs.e2e.mjs "http://127.0.0.1:$PORT" "$OUT/players-tabs"
PLAYWRIGHT_CORE="$PW" node tests/e2e/i18n.e2e.mjs "http://127.0.0.1:$PORT" "$OUT/i18n"
```

## Résultats ROUGE avant implémentation (`origin/main` `06dd2fc9` non modifié)

| Contrôle | Résultat avant code (`06dd2fc9`) |
| --- | --- |
| `ui-homogeneity.e2e.mjs` `P1` (`p_1aV8Nj`) | **FAIL** — `2` `<select>` natifs sur `/joueurs?id=p_1aV8Nj&playerView=advanced` (`advPills: 0`), `1` `<input type="search">` nu sur `/joueurs?id=p_1aV8Nj&playerView=compare` (`inputBg: rgb(21, 23, 27)`, `pillAncestor: null`) |
| `ui-homogeneity.e2e.mjs` `P2` (`390 px`, `p_1aV8Nj`) | **FAIL** — débordement horizontal sur les 3 sous-vues : `Synthèse du rôle` (`57 px`), `Télémétrie` (`57 px`), `Distribution complète` (`82 px`) |
| `players-tabs.e2e.mjs` (référence `main` `06dd2fc9`) | **12 / 13** — `FAIL RUN` (timeout sur `getByRole('group', { name: 'Valeur' }).getByRole('button', { name: '≤ 50 M€', exact: true })`) |

## Résultats attendus vs observés après implémentation

| Vérification | Branche (`fix/ui-homogeneity-player-controls`) | `origin/main` (`06dd2fc9`) | Statut |
| --- | --- | --- | --- |
| `grep -rn "<select" dashboard/frontend/src` | Seul commentaire `SelectPill.jsx:115` (`0` élément JSX `<select>`) | 2 `<select>` dans `PlayerAdvancedStats.jsx` | **PASS** |
| Tests unitaires (`node --test tests/*.test.mjs`) | **1 187 / 1 187 PASS** (`0` échec, `9,53 s`) | — | **PASS** |
| Build production (`bun run build`, comptes ON) | `22/22` pages statiques, `0` erreur | — | **PASS** |
| Budget CI CSS total gzippé (`<= 160` / max `<= 32` KiB) | **124,27 KiB** (max **18,59 KiB**, `3l2jvit72ouyo.css`) | — | **PASS** |
| Budget CI JS total gzippé (`<= 1 280` / max `<= 110` KiB) | **1 047,07 KiB** (max **83,86 KiB**, `2dsqzanlkqkbk.js`) | — | **PASS** |
| `ui-homogeneity.e2e.mjs` (`H1`, `H2`, `F1`–`F3`, `C1`–`C5`, `P1`, `P2`, `M1`, `X1`) | **14 / 14 PASS** — `P1` (`0` select, `2` `SelectPill`, changement `450 min` → `900 min` vérifié, `1` recherche pilule `0` `badSearches`), `P2` (`0 px` sur les 3 sous-vues en `390 px`) | 12 / 14 (`P1` FAIL, `P2` FAIL) | **PASS** |
| `i18n.e2e.mjs` (solo) | **21 / 21 PASS** (`0` erreur page/console, dont `E11-player-detail-ru` ; 20/21 lors de la passe batch sur flocon transitoire React `#418` `E2b`, repassé 21/21 solo) | — | **PASS** |
| `players-rankings.e2e.mjs` | **19 / 20 PASS** (seul `S1` squelette joueur préexistant) | 19 / 20 PASS (`S1`) | **PASS (sans régression)** |
| `players-tabs.e2e.mjs` | **12 / 13 PASS** (même `FAIL RUN` sur `≤ 50 M€`) | **12 / 13 PASS** (même `FAIL RUN` sur `≤ 50 M€`) | **PASS (sans régression)** |

### Note sur l'échec préexistant de `players-tabs.e2e.mjs` (hors périmètre)

La suite `players-tabs.e2e.mjs` s'arrête à `12/13` à l'identique sur `origin/main` (`06dd2fc9`) comme sur cette branche (`FAIL RUN`, timeout sur `getByRole('button', { name: '≤ 50 M€', exact: true })`). Cause exacte vérifiée : le Lot i18n B3b-3 (PR `#334`, `42b77bc1`) a basculé `VALUE_FILTERS` dans `PlayerReplacements.jsx:726` vers `formatMarketAmount(50e6)` → `formatEuros(50e6)` (`1` décimale sous `100 M€`), ce qui affiche désormais `« ≤ 50,0 M€ »` au lieu de `« ≤ 50 M€ »`. Ce comportement est préexistant et hors périmètre de cette PR.

## Inspection visuelle (bureau 1440 px & mobile 390 px)

Toutes les captures ont été inspectées visuellement avec **`0 px` de débordement horizontal** :

- **Bureau `1440 px`** : les pilules `450 min` (`102 × 40 px`) et `Par famille` (`116 × 40 px`) sont alignées sur leurs barres respectives, la mise en page bureau est inchangée, et la recherche de comparaison (`1366 × 36 px`) est une pilule `999 px` sans bordure.
- **Mobile `390 px`** : `0 px` de débordement sur `Stats avancées` (les pistes `.segmented-control` défilent dans leur rail arrondi), bottom sheet `SelectPill` calé en bas (`390 px`, `22 px` en haut, `0 px` de débordement), et recherche comparaison (`336 × 36 px`, `999 px`, `0 px` de débordement).
- **4 captures clés conservées dans le dossier d'artefacts de session** :
  - `/Users/lemonnierhugo/.gemini/antigravity/brain/b3f38712-2fec-4542-a125-1fea859b910b/player-controls-after/player-advanced-1440.png`
  - `/Users/lemonnierhugo/.gemini/antigravity/brain/b3f38712-2fec-4542-a125-1fea859b910b/player-controls-after/player-advanced-390.png`
  - `/Users/lemonnierhugo/.gemini/antigravity/brain/b3f38712-2fec-4542-a125-1fea859b910b/player-controls-after/player-advanced-sheet-390.png`
  - `/Users/lemonnierhugo/.gemini/antigravity/brain/b3f38712-2fec-4542-a125-1fea859b910b/player-controls-after/player-compare-390.png`
