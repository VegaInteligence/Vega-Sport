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
  - **Zéro modification** visuelle/CSS/JSX (`MatchLive.jsx`, `MatchLive.module.css` intacts) et **zéro modification** sous `backend/vega/` ou `backend/api/src/`.

## 1. Discipline Tests-First (RED → GREEN)

### Vague initiale
1. **`tests/live-client.test.mjs`** (`L1`–`L7`), **`tests/home-ticker.test.mjs`** (`K1`), **`tests/calendar-week.test.mjs`** :
   - `RED` observé avant implémentation : `LIVE_SPAN_MS = 3 h`, rejet de `m_v12345678..m_v1234567890`, `503` sans `status`/`retryable`/`retryAfterMs`, absence de reconnexion backoff / `online` / `onReconnect` / garde de sockets obsolètes dans `subscribeLive`.
2. **`tests/match-live.test.mjs`** (`M1`–`M7`) :
   - `RED` observé avant implémentation : `95'` (`period=null`) et `105+2'` (`period=null`) classés sous `Prolongation` et faussant le score 90' ; permutation `[95' second_half, 93' null, 92' extra_time]` corrigée par ordre total basé sur la phase effective (`first_half=1`, `regular=2`, `extra=3`).
3. **`tests/use-live-match.test.mjs`** (`H1`–`H8`, exécuté sur vrai `react-dom/client` `createRoot` + `React.act`) :
   - `RED` observé avant implémentation : perte des deltas WS précoces avant résolution de `readLive()`, absence de retry `503 Retry-After`, absence de `onReconnect` et de rafraîchissement immédiat `/live/config` sur `onRefused`.
4. **`backend/api/test/edge-logs.test.mjs`** (`GH149-b`) :
   - `RED` observé avant implémentation : `/api/matches/m_v12345678/summary` classé `"other"` au lieu de `"matches.id.summary"`.

### Correctifs d’audit Round 2 (`P1-1`, `P2-1..P2-5`, tous confirmés RED avant implémentation)
- **`P1-1`** : compteur monotone `configGen` dans `live-client.js` (un `loadLiveConfig()` en vol avant `forgetLiveConfig()` n’écrase jamais `cached` ni un `pending` plus récent) + `refusedConfigRef` dans `useLiveMatch.js` (deux réponses `/live/config` obsolètes consécutives à `t=0` et `t=30 s` dans le TTL CloudFront 60 s ne verrouillent jamais le cache ; la clé tournée à `t=60 s` reconnecte le WebSocket).
- **`P2-1`** : conservation de `current.current` lors d’une rotation `config` sur le même `id` (zéro retour arrière vers une révision CloudFront plus ancienne) et retour `active && state?.match === id ? state : null` (zéro flash 1-render inter-matchs).
- **`P2-2`** : un `404` (`null`) en retard d’une requête obsolète (`seq !== loadSeq`) n’efface jamais un snapshot plus récent.
- **`P2-3`** : (a) une rafale de deltas de gap ne coupe pas un timer `503 Retry-After` actif et ne duplique pas un `readLive` en vol ; (b) le suffixe non appliqué (`rev > next.revision`) reste en file `pending` jusqu’à comblement du gap ; (c) le premier delta WS arrivant après un `404` initial au repos lance immédiatement un `load()` borné sans attendre 30 s.
- **`P2-4`** : (a) `hasConnectedOnce` empêche un événement `online` antérieur au tout premier `connection_ack` de déclencher `onReconnect()` ; (b) `parseRetryAfter()` exige une forme HTTP-date RFC 9110 / RFC 7231 stricte avant `Date.parse`, si bien que `"1, 2"` ou `"2026-12-01"` retombent sur le défaut `1000 ms` au lieu d’être bornés à `250 ms`.
- **`P2-5`** : l’E2E utilise `Retry-After: 2` (distinct du défaut `1000 ms`), horodate l’arrivée HTTP #2 avant `await earlyDeltaSent`, nettoie les timers `withTimeout` dans `.finally()`, et versionne `report.json` aux côtés de `EVIDENCE.md`.

## 2. Suites exécutées et résultats

| Vérification | Commande de réexécution | Résultat attendu | Résultat réel |
| --- | --- | --- | --- |
| Suite unitaire complète du site | `node --test tests/*.test.mjs` | 0 échec, 0 skip | **1 250 / 1 250 PASS** (`0` fail, `0` skip, `10,5 s`) |
| Tests Edge Logs CloudFront Function | `(cd backend/api && node --test test/edge-logs.test.mjs)` | 10 / 10 PASS (IDs `v[0-9]{7,10}` + bornes `6`/`11` chiffres) | **10 / 10 PASS** (`1,72 s`) |
| Validation CloudFormation (`api.yaml`) | `cfn-lint --regions us-east-2 -- infra/aws/api.yaml` | 0 erreur | **0 erreur, exit 0** (`cfn-lint 1.43.0`) |
| Build Next.js prod + budgets gzip | `(cd dashboard && NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net bun run build)` + script CI gzip | Build vert, 166/166 SSG, 4/4 budgets gzip | **PASS** (`166/166` SSG ; CSS `126 826 / 163 840 B`, max CSS `18 884 / 32 768 B`, max JS `72 934 / 112 640 B`, total JS `1 225 307 / 1 310 720 B`) |
| E2E Playwright Chromium (desktop + mobile) | Voir § 3 ci-dessous | `503 Retry-After: 2 -> 200`, replay delta précoce, reconnexion WS, rotation clé refusée, ordre ET `91'-105'`, `overflowX=0`, `0 pageerror` | **PASS desktop & mobile** (`report.json` commité + captures locales sur disque) |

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
- **Phase 1 — `503 Retry-After: 2` → `200 OK` + Replay delta WS précoce + Séparateur `Prolongation`** :
  - Lecture HTTP #1 `GET /live/matches/m_v12345678` → `503` avec `Retry-After: 2` (distinct du défaut `1000 ms`).
  - Pendant l’attente du retry, WebSocket #1 s’abonne à `/live/match/m-v12345678` (`e2e-key-1`) et pousse le delta **rev 5** (`95’`, `period: null`, but extérieur *Georges Mikautadze*, score `1–2`) alors que `current.current === null`.
  - Lecture HTTP #2 (~2 s après le `503`, horodatée à réception avant `await earlyDeltaSent`) → `200` snapshot **rev 4** (`25’` *Bradley Barcola*, `90+4’` *Rayan Cherki* avec `period: null`, `period: "extra_time"`, score `1–1`).
  - **Attendu & observé** : le delta précoce rev 5 est rejoué immédiatement sur rev 4 ; dans le DOM `<ol>`, `95’` (`1–2`) s’affiche **au-dessus** de `Prolongation 1–1`, et `90+4’` (`1–1`) **en dessous** de `Prolongation 1–1`.
- **Phase 2 — Coupure WS → reconnexion backoff → rechargement immédiat `onReconnect`** :
  - Fermeture forcée de WebSocket #1 (`code 1006`) alors que le serveur avance à **rev 8** (`105+2’` *Vitinha* `2–2` + `108’` carton jaune *Corentin Tolisso*, tous deux `period: null`).
  - **Attendu & observé** : WebSocket #2 se reconnecte automatiquement en `< 1 s`, `onReconnect` déclenche immédiatement la lecture HTTP #3 (`rev 8`, sans attendre l’intervalle 30 s) ; `108’`, `105+2’` et `95’` s’affichent tous **au-dessus** de `Prolongation 1–1`.
- **Phase 3 — Refus AppSync (`connection_error`) → rotation immédiate `/live/config` → delta rev 9** :
  - WebSocket #2 reçoit `connection_error` (`UnauthorizedException`) puis se ferme.
  - **Attendu & observé** : `forgetLiveConfig()` + rafraîchissement immédiat `GET /live/config` #2 (`e2e-key-2`), reconnexion WebSocket #3 avec la nouvelle clé et rendu du delta **rev 9** (`116’` *Désiré Doué* `3–2`) en tête du fil.

### Mesures réelles (`report.json`)

| Viewport | `503 -> 200` (`Retry-After: 2`) | Reconnexion WS + reload `onReconnect` | Rotation clé sur `connection_error` | `overflowX` | `pageerror` | Capture locale |
| --- | --- | --- | --- | --- | --- | --- |
| **Desktop** (`1280×800`) | **`2 005 ms`** | **`985 ms`** | **`11 ms`** | **`0 px`** | **`0`** | `desktop-et-recovery.png` |
| **Mobile** (`393×852`, iPhone 15) | **`2 004 ms`** | **`811 ms`** | **`8 ms`** | **`0 px`** | **`0`** | `mobile-et-recovery.png` |

### Artefacts enregistrés

- [`report.json`](./report.json) *(versionné dans Git)* — trace complète des requêtes HTTP, connexions WebSocket, délais mesurés et ordre exact des lignes DOM à chaque phase.
- `desktop-et-recovery.png` & `mobile-et-recovery.png` *(générés sur disque dans ce répertoire à chaque exécution E2E ; laissés non versionnés pour respecter `.git/info/exclude` et la légèreté du dépôt)*.
