# Preuve E2E & Vérification — Track 1 : Frontend Live Stage 1C Client Recovery & Synthetic ID Regex Parity

- **Branche** : `feat/live-stage-1c-client-recovery` (base `origin/main@e7a21aa4`)
- **Date** : 2026-12-04
- **Périmètre** :
  - `dashboard/frontend/src/services/live-client.js`
  - `dashboard/frontend/src/hooks/useLiveMatch.js`
  - `dashboard/frontend/src/services/match-live.js`
  - `dashboard/frontend/src/services/home-insights.js` (statut terminal `"awarded"` dans `OVER`)
  - `dashboard/frontend/src/services/calendar-week.js` (statut terminal `"awarded"` dans `OVER`)
  - `infra/aws/api.yaml` (ligne 267 `EdgeFamily` `ID` regex `v[0-9]{7,10}`)
  - Tests : `tests/live-client.test.mjs`, `tests/match-live.test.mjs`, `tests/use-live-match.test.mjs`, `tests/home-ticker.test.mjs`, `tests/calendar-week.test.mjs`, `backend/api/test/edge-logs.test.mjs`, `tests/e2e/live-stage-1c.e2e.mjs`
  - **Zéro modification** visuelle/CSS/JSX (`MatchLive.jsx`, `MatchLive.module.css` intacts) et **zéro modification** sous `backend/vega/live/` ou `backend/vega/panna/`.

## 1. Discipline Tests-First (RED → GREEN)

Chaque mode de défaillance a été documenté et testé en échec (`RED`) avant toute édition de code de production :

1. **`tests/live-client.test.mjs`** (`L1`–`L7`), **`tests/home-ticker.test.mjs`** (`K1`), **`tests/calendar-week.test.mjs`** :
   - `RED` observé avant implémentation : `LIVE_SPAN_MS = 3 h` (échec sur `4.5 h` et `"awarded"`), rejet de `m_v12345678..m_v1234567890`, `503` sans `status`/`retryable`/`retryAfterMs`, absence de reconnexion backoff / `online` / `onReconnect` / garde de sockets obsolètes dans `subscribeLive`.
2. **`tests/match-live.test.mjs`** (`M1`–`M7`) :
   - `RED` observé avant implémentation : `95'` (`period=null`) et `105+2'` (`period=null`) classés sous `Prolongation` et faussant le score 90' ; permutation non-transitive `[95' second_half, 93' null, 92' extra_time]` détectée et corrigée par ordre total basé sur la phase effective (`first_half=1`, `regular=2`, `extra=3`).
3. **`tests/use-live-match.test.mjs`** (`H1`–`H8`, exécuté sur vrai `react-dom/client` `createRoot` + `React.act`) :
   - `RED` observé avant implémentation : perte des deltas WS précoces avant résolution de `readLive()`, absence de retry `503 Retry-After`, absence de `onReconnect` et de rafraîchissement immédiat `/live/config` sur `onRefused` (y compris déblocage de cache si `/live/config` renvoie temporairement la même clé refusée).
4. **`backend/api/test/edge-logs.test.mjs`** (`GH149-b`) :
   - `RED` observé avant implémentation : `/api/matches/m_v12345678/summary` classé `"other"` au lieu de `"matches.id.summary"`.

## 2. Suites exécutées et résultats

| Vérification | Commande de réexécution | Résultat attendu | Résultat réel |
| --- | --- | --- | --- |
| Suite unitaire complète du site | `node --test tests/*.test.mjs` | 0 échec, 0 skip | **1 246 / 1 246 PASS** (`0` fail, `0` skip, `10,1 s`) |
| Tests Edge Logs CloudFront Function | `(cd backend/api && node --test test/edge-logs.test.mjs)` | 10 / 10 PASS (IDs `v[0-9]{7,10}` + bornes `6`/`11` chiffres) | **10 / 10 PASS** (`1,45 s`) |
| Validation CloudFormation (`api.yaml`) | `cfn-lint --regions us-east-2 -- infra/aws/api.yaml` | 0 erreur | **0 erreur, exit 0** (`cfn-lint 1.43.0`) |
| Build Next.js prod + budgets gzip | `(cd dashboard && NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net bun run build)` + script CI gzip | Build vert, 166/166 SSG, 4/4 budgets gzip | **PASS** (`166/166` SSG ; CSS `126 826 / 163 840 B`, max CSS `18 884 / 32 768 B`, max JS `72 934 / 112 640 B`, total JS `1 224 686 / 1 310 720 B`) |
| E2E Playwright Chromium (desktop + mobile) | Voir § 3 ci-dessous | `503 Retry-After -> 200`, replay delta précoce, reconnexion WS, rotation clé refusée, ordre ET `91'-105'`, `overflowX=0`, `0 pageerror` | **PASS desktop & mobile** (`report.json` + screenshots ci-dessous) |

## 3. Preuve E2E navigateur réel (`tests/e2e/live-stage-1c.e2e.mjs`)

### Mise en place et commande exacte de réexécution

1. Construire le frontend en production (`cd dashboard && NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net bun run build`).
2. Démarrer Next.js sur un port local (`PORT=3199`) :
   ```bash
   (cd dashboard && node node_modules/next/dist/bin/next start frontend --hostname 127.0.0.1 --port 3199) &
   SERVER_PID=$!
   trap 'kill "$SERVER_PID" 2>/dev/null || true' EXIT
   PLAYWRIGHT_CORE=/Users/lemonnierhugo/.npm/_npx/31e32ef8478fbf80/node_modules/playwright-core \
     node tests/e2e/live-stage-1c.e2e.mjs http://127.0.0.1:3199 docs/audits/2026-12-04/preuves/live-stage-1c
   ```

### Entrées et scénario vérifié

- **Identifiant synthétique 8 chiffres** : `m_v12345678` (coup d’envoi à `now - 3,5 h`, dans la fenêtre alignée `4,5 h`).
- **Phase 1 — `503 Retry-After: 1` → `200 OK` + Replay delta WS précoce + Séparateur `Prolongation`** :
  - Lecture HTTP #1 `GET /live/matches/m_v12345678` → `503` avec `Retry-After: 1`.
  - Pendant l’attente du retry, WebSocket #1 s’abonne à `/live/match/m-v12345678` (`e2e-key-1`) et pousse le delta **rev 5** (`95’`, `period: null`, but extérieur *Georges Mikautadze*, score `1–2`) alors que `current.current === null`.
  - Lecture HTTP #2 (~1 s après le `503`) → `200` snapshot **rev 4** (`25’` *Bradley Barcola*, `90+4’` *Rayan Cherki* avec `period: null`, `period: "extra_time"`, score `1–1`).
  - **Attendu & observé** : le delta précoce rev 5 est rejoué immédiatement sur rev 4 ; dans le DOM `<ol>`, `95’` (`1–2`) s’affiche **au-dessus** de `Prolongation 1–1`, et `90+4’` (`1–1`) **en dessous** de `Prolongation 1–1`.
- **Phase 2 — Coupure WS → reconnexion backoff → rechargement immédiat `onReconnect`** :
  - Fermeture forcée de WebSocket #1 (`code 1006`) alors que le serveur avance à **rev 8** (`105+2’` *Vitinha* `2–2` + `108’` carton jaune *Corentin Tolisso*, tous deux `period: null`).
  - **Attendu & observé** : WebSocket #2 se reconnecte automatiquement en `< 1 s`, `onReconnect` déclenche immédiatement la lecture HTTP #3 (`rev 8`, sans attendre l’intervalle 30 s) ; `108’`, `105+2’` et `95’` s’affichent tous **au-dessus** de `Prolongation 1–1`.
- **Phase 3 — Refus AppSync (`connection_error`) → rotation immédiate `/live/config` → delta rev 9** :
  - WebSocket #2 reçoit `connection_error` (`UnauthorizedException`) puis se ferme.
  - **Attendu & observé** : `forgetLiveConfig()` + rafraîchissement immédiat `GET /live/config` #2 (`e2e-key-2`), reconnexion WebSocket #3 avec la nouvelle clé et rendu du delta **rev 9** (`116’` *Désiré Doué* `3–2`) en tête du fil.

### Mesures réelles (`report.json`)

| Viewport | `503 -> 200` (`Retry-After: 1`) | Reconnexion WS + reload `onReconnect` | Rotation clé sur `connection_error` | `overflowX` | `pageerror` | Capture |
| --- | --- | --- | --- | --- | --- | --- |
| **Desktop** (`1280×800`) | **`1 007 ms`** | **`886 ms`** | **`8 ms`** | **`0 px`** | **`0`** | [`desktop-et-recovery.png`](./desktop-et-recovery.png) |
| **Mobile** (`393×852`, iPhone 15) | **`1 006 ms`** | **`965 ms`** | **`10 ms`** | **`0 px`** | **`0`** | [`mobile-et-recovery.png`](./mobile-et-recovery.png) |

### Artefacts enregistrés

- [`report.json`](./report.json) — trace complète des requêtes HTTP, connexions WebSocket, délais mesurés et ordre exact des lignes DOM à chaque phase.
- [`desktop-et-recovery.png`](./desktop-et-recovery.png) — capture desktop (`1280×800`) de l’état final vérifiant `116’`, `108’`, `105+2’`, `95’` au-dessus de `Prolongation 1–1` et `90+4’` en dessous.
- [`mobile-et-recovery.png`](./mobile-et-recovery.png) — capture mobile (`393×852`) avec `overflowX = 0`.
