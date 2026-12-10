# Preuve E2E — GH #394 / VI-207 (Pass de vitesse global)

- **Date**: 2026-12-05 (CET)
- **Branche**: `perf/site-speed-and-211` (worktree `/Users/lemonnierhugo/Agents/worktrees/vega-speed-pass`)
- **Base PostgreSQL**: locale PostgreSQL 18.3 (`vega_v2_api_node_test`, rôle de production `vega_read`)
- **Serveur Read API**: `tests/e2e/support/read-api-server.mjs` sur `http://127.0.0.1:18791` (`--delay 120` ms)
- **Serveur Frontend**: Next.js 16.4.6 (`next build` + `next start`) sur `http://127.0.0.1:18792` (`NEXT_PUBLIC_API_ORIGIN=http://127.0.0.1:18791`)
- **Navigateur**: Playwright Chromium 159 (`chromium-1255`), locale `fr-FR`, fuseau `Europe/Paris`

## Commande de reproduction exacte

```bash
# 1. Build frontend pointant sur la Read API locale
cd dashboard/frontend
NEXT_PUBLIC_API_ORIGIN="http://127.0.0.1:18791" npm run build

# 2. Démarrer Read API (rôle vega_read, latence simulée 120ms) et Next.js
cd ../..
node tests/e2e/support/read-api-server.mjs \
  "postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_api_node_test" \
  18791 --delay 120 --log docs/audits/2026-12-05/preuves/gh394-speed-pass/api-requests.jsonl &
(cd dashboard/frontend && NEXT_PUBLIC_API_ORIGIN="http://127.0.0.1:18791" npx next start -H 127.0.0.1 -p 18792) &

# 3. Exécuter la suite E2E
PLAYWRIGHT_CORE=/Users/lemonnierhugo/.npm/_npx/31e32ef8478fbf80/node_modules/playwright-core/index.js \
  node tests/e2e/gh394-speed-pass.e2e.mjs \
  "http://127.0.0.1:18792" \
  "http://127.0.0.1:18791" \
  "docs/audits/2026-12-05/preuves/gh394-speed-pass"
```

## Résultats observés (18/18 checks PASS sur 7 scénarios)

| # | Scénario | URL | Vérifications | Résultat |
| --- | --- | --- | --- | --- |
| 1 | Home desktop | `/` | 0 `pageerror`, 0 prefetch `/matchs?_rsc=`, `<= 1` appel client `/api/read/home` (coalescing singleflight côté SSR observé à la milliseconde près dans `api-requests.jsonl`) | PASS (3/3) |
| 2 | Match à venir desktop | `/matchs?tab=upcoming&id=m_aaaaa6&competition=l_3FJFUl&sourceSeason=2025%2F2026` | 0 `pageerror`, `MatchNav` utilise `/api/fixtures/season?detail=nav` sans `generation=`, contexte club utilise `played=1&detail=preview&limit=100` (1 page), lectures club démarrées en parallèle de `/api/scouting/routes` | PASS (4/4) |
| 3 | Fiche club desktop | `/clubs?id=t_aaaaa1` | 0 `pageerror`, 1 seul `/api/clubs/europe/summary` et 0 `/api/clubs/europe/matches`, tuile « Sans encaisser » affiche `67 % · 2 matchs` (jamais `0 matchs`), 0 `/similar` sur Vue d'ensemble puis déclenché à la demande sur clic onglet `Comparaison` | PASS (4/4) |
| 4 | Annuaire joueurs | `/joueurs` | 0 `pageerror`, `/api/read/players` omet `generation=` (éligible 304 versionné + `v` transmis sur pages suivantes) | PASS (2/2) |
| 4b | Fiche joueur | `/joueurs?id=p_aaaab1` | 0 `pageerror`, SSR consomme `/api/read/player?detail=summary`, onglet `Statistiques` déclenche cohorte `/api/read/players?detail=profile&whole=1&minTotalMinutes=450&teams=...` sans `generation=` | PASS (2/2) |
| 5 | Compétitions | `/competitions` | 0 `pageerror`, 0 appel `/api/rankings/round` avec `round=` vide | PASS (2/2) |
| 6 | Match à venir mobile (390×844) | `/matchs?tab=upcoming&id=m_aaaaa6&competition=l_3FJFUl&sourceSeason=2025%2F2026` | 0 `pageerror`, rendu complet du bandeau et des probabilités sans débordement | PASS (1/1) |

## Bugs réels détectés et corrigés (E2E + Double revue Fable 5.2 High / Astra 6.2 High)

1. **`readCompactPages` forçait `limit=25` sur `detail=preview`** (`dashboard/frontend/src/services/compact-reads.js`) : détecté par l'E2E, corrigé + couvert par test contrat (`SP-5`).
2. **`Projection` joueur tronquée par `levelPeers`** (`PlayerSeasonProfile.jsx` & `PlayersPage.jsx`) : restreint `teams` uniquement aux `COHORT_VIEWS` avec synchronisation par `hintsKey`.
3. **Tuile club « Sans encaisser » affichait `0 matchs`** (`europe-pool.js`, `club-scout.js`, `ClubScoutTabs.jsx`) : détecté en double revue et confirmé sur capture, corrigé via `cleanSheetsCount` + restauration de `rows` dans `measuredSelf`, re-vérifié par E2E (`67 % · 2 matchs`) et test de parité bit-à-bit `buildEuropePoolFromSummary` vs `buildEuropePool`.
4. **Correctifs d'invalidation et de robustesse issus des revues** :
   - `probable.py` : `m.home_team_id IS DISTINCT FROM t.team_id`, empreinte exacte par `bit_xor(hashtext(...))` + `max(updated_at)` (incluant `lineup_players` et `player_match_stats`), coupure glissante 400 jours, clé unique par DSN + vérification méthode & lignes enfants.
   - `power.py` : `partial_years()` sans cache fragile (sonde `LATERAL LIMIT 1` + filtre `(s - 1) not in present_set`, live en < 2 ms).
   - `matches.mjs` : filtre `api.editions` sur `season OR native_label`, et parité `413` sur `HEAD`.
   - `europe.mjs` : versionnement UEFA via `api.versions` (`resource_kind='ranking'`) + `retrieved_at`.
   - `actors.mjs` & `MatchContext.jsx` : club toujours présent dans `teams` même avec 0 match joué sous `played=1`, rejet `400` de `detail=preview&include=shots`, `.catch(() => {})` sur `clubReadsPromise`.
   - `home.mjs` & `OverviewPage.jsx` : validateur sémantique complet (scores internationaux individuels, `api.editorial_lists`, `api.power_clubs`, niveaux locaux & `standing_rows`, et validateur kickoff aussi pour `generation=`), + révalidation périodique d'un onglet ouvert via `summary.revalidate()` sans casser l'hydratation SSR.
   - `players.mjs` & `PlayersPage.jsx` : contrôle `pub_gen` anti split-brain, warm-up `EDITIONS_CACHE`, et transmission de `v` sur la pagination de l'annuaire (reset page 1 sur `409`).
   - `club-scout.js` : respect de `generation` explicite (`?v=`) et fallback `404` rolling deploy sur `/api/clubs/europe/summary`.

## Artefacts générés

- `results.json` : journal complet des 18 assertions, requêtes réseau client, statuts et tailles octets.
- `api-requests.jsonl` : journal côté serveur Read API (incluant appels SSR et coalescing singleflight).
- Captures d'écran : `home-desktop.png`, `upcoming-match-desktop.png`, `upcoming-match-mobile.png`, `club-overview-desktop.png`, `players-directory-desktop.png`, `player-profile-desktop.png`.

## Suites de tests validées après correctifs finaux

- Python backend (`test_gh394_speed_and_worker.py`, `test_probable_lineups.py`, `test_power.py`, `test_deploy_migrations.py`, `test_vague2_worker_optimisations.py`) : **121/121 PASS**
- Read API (`backend/api/test/*.test.mjs`, exécution séquentielle PostgreSQL 18.3) : **508/508 PASS**
- Frontend & contrats (`tests/*.test.mjs`, incluant parité bit-à-bit `buildEuropePoolFromSummary` vs `buildEuropePool`) : **1 283/1 283 PASS**
- E2E Playwright live : **18/18 PASS**
- Build production Next.js 16.4.6 : **166/166 pages statiques compilées sans erreur**
