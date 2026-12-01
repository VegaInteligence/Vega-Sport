# Preuve E2E — Remplaçant : filtres de valeur « ≤ 50 M€ » sans décimale

- **Référence** : `Related: #334` (Lot i18n B3b-3) / Linear [`VI-62`](https://linear.app/vegainteligence/issue/VI-62) (`repo:vega-sport`, `Web / UI`)
- **Branche** : `fix/players-repl-value-chips` (basée sur `origin/main` `78c76ce3`, après fusion de `#338`)
- **Date d'exécution** : `2026-12-01`
- **Environnement** : Node `v26.4.0`, Bun `1.4.4`, Next.js `16.4.6`, Chromium via `playwright-core`

## Cause et correctif

- **Cause** : dans `PlayerReplacements.jsx:726`, la PR `#334` (Lot B3b-3) avait réutilisé `formatMarketAmount(Number(id), locale, td)` pour les seuils arrondis `VALUE_FILTERS` (`50 000 000`, `25 000 000`). Or `formatEuros` affiche 1 décimale sous `100 M€`, ce qui rendait `« ≤ 50,0 M€ »` et `« ≤ 25,0 M€ »` (et faisait expirer `players-tabs.e2e.mjs` sur `≤ 50 M€`).
- **Correctif (`dashboard/frontend/src/components/PlayerReplacements.jsx`)** : les puces de filtre formatent désormais le seuil entier en millions via `td("club.eurMillion", { value: formatLocalizedNumber(Number(id) / 1e6, 0, locale) })` à l'intérieur de `td("player.repl.valMax", ...)`. La clé `club.eurMillion` existe dans les 8 catalogues (`fr`, `en`, `es`, `de`, `it`, `nl`, `pt`, `ru`). `formatEuros`, `formatMarketAmount` et l'affichage des valeurs marchandes sur les fiches/lignes restent inchangés ; aucune clé i18n ajoutée et `tests/e2e/players-tabs.e2e.mjs` reste intact.

## Commandes exactes de réexécution

```bash
# 1. Tests unitaires
node --test tests/*.test.mjs

# 2. Build production Next.js + budgets gzip
(cd dashboard && \
  NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net \
  NEON_AUTH_BASE_URL=http://127.0.0.1:4100 \
  NEON_AUTH_COOKIE_SECRET=e2e-cookie-secret-0123456789abcdef0123 \
  bun run build)

# 3. Serveur local (port 3140) + suites E2E
OUT=$(mktemp -d /tmp/players-repl-verify-XXXXXX)
(cd dashboard/frontend && \
  NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net \
  NEON_AUTH_BASE_URL=http://127.0.0.1:4100 \
  NEON_AUTH_COOKIE_SECRET=e2e-cookie-secret-0123456789abcdef0123 \
  bunx next start -H 127.0.0.1 -p 3140 > "$OUT/server.log" 2>&1) &
SPID=$!
trap 'kill $SPID 2>/dev/null || true' EXIT
for i in $(seq 1 40); do curl -fsS http://127.0.0.1:3140/ >/dev/null 2>&1 && break; sleep 0.5; done

PW=/Users/lemonnierhugo/.npm/_npx/31e32ef8478fbf80/node_modules/playwright-core
PLAYWRIGHT_CORE="$PW" node tests/e2e/i18n.e2e.mjs http://127.0.0.1:3140 "$OUT/i18n"
PLAYWRIGHT_CORE="$PW" node tests/e2e/players-tabs.e2e.mjs http://127.0.0.1:3140 "$OUT/players-tabs"
PLAYWRIGHT_CORE="$PW" node tests/e2e/ui-homogeneity.e2e.mjs http://127.0.0.1:3140 "$OUT/ui-homogeneity"
```

## Résultats ROUGE avant correctif (`origin/main` `78c76ce3`)

| Vérification | Résultat avant correctif |
| --- | --- |
| `players-tabs.e2e.mjs` | **12 / 13** — `FAIL RUN` : timeout 30 s en attente de `getByRole('group', { name: 'Valeur' }).getByRole('button', { name: '≤ 50 M€', exact: true })` (les puces affichaient `≤ 50,0 M€` / `≤ 25,0 M€`) |

## Résultats VERT après correctif

| Vérification | Observé | Statut |
| --- | --- | --- |
| `club.eurMillion` sur 8 langues | Présent dans `details-fr.js` + `public/i18n/details/{en,es,de,it,nl,pt,ru}.json` | **PASS** |
| Tests unitaires (`node --test tests/*.test.mjs`) | **1 187 / 1 187 PASS** (`0` échec, `12,20 s`) | **PASS** |
| Build production (`bun run build`) | `22/22` pages statiques, `0` erreur | **PASS** |
| Budget CI CSS gzippé (`<= 160` / max `<= 32` KiB) | **124,27 KiB** (max **18,59 KiB**, `3l2jvit72ouyo.css`) | **PASS** |
| Budget CI JS gzippé (`<= 1 280` / max `<= 110` KiB) | **1 065,92 KiB** (max **87,56 KiB**, `346trf29_n4iq.js`) | **PASS** |
| `players-tabs.e2e.mjs` | **27 / 29 PASS** — `R3` s'exécute et passe (40 candidats `<= 50 M€`) ; seuls `R7` et `K1` échouent à l'identique de la base pré-`#334` | **PASS (sans régression)** |
| `i18n.e2e.mjs` (solo) | **22 / 22 PASS** (`0` erreur page/console, dont `E12-interactive-hovers-submenus-modals-ru`) | **PASS** |
| `ui-homogeneity.e2e.mjs` | **14 / 14 PASS** (`0` erreur page) | **PASS** |
| Puces `Valeur` en DOM (`1365 px`) | `["Toutes", "≤ 50 M€", "≤ 25 M€"]` (valeurs individuelles des joueurs conservées à 1 décimale : `40,0 M€`, `35,0 M€`, etc.) | **PASS** |

## Capture conservée

- `/Users/lemonnierhugo/.gemini/antigravity/brain/b3f38712-2fec-4542-a125-1fea859b910b/players-repl-after/players-repl-value-chips-1365.png` — Onglet `Remplaçant` (`1365 × 900 px`) affichant `Toutes · ≤ 50 M€ · ≤ 25 M€`.
