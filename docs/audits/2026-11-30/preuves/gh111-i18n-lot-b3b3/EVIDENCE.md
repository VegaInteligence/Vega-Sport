# Preuve E2E — Lot B3b-3 : Internationalisation Player Detail & pages restantes (GH #111 / VI-62)

- **Date** : 2026-12-01
- **Branche** : `feat/i18n-lot-b3b3-player-detail` (worktree `/Users/lemonnierhugo/Agents/worktrees/vega-i18n-b3b3`)
- **Périmètre** :
  - Extension du dictionnaire zéro-bloat de détail (`details-fr.js` + 7 packs JSON statiques `public/i18n/details/{en,es,de,it,nl,pt,ru}.json`) : **2 289 clés** à parité 100 % sur les 8 langues (`fr`, `en`, `es`, `de`, `it`, `nl`, `pt` = `pt-BR`, `ru`).
  - Ajout des localiseurs render-time joueur dans `dashboard/frontend/src/i18n/details-client.js` (zéro modification sous `dashboard/frontend/src/services/`).
  - Localisation complète des **38 composants Player Detail** (`PlayerSeasonProfile`, `PlayerScoutOverview`, `PlayerScoutRail`, `PlayerScoutCharts`, `PlayerScoutCareer`, `PlayerSeasonStats`, `PlayerAdvancedStats`, `PlayerComparison`, `PlayerReplacements`, `PlayerPhysical`, `PlayerProjection`, `PlayerCareerStats`, `PlayerCareerCards`, `PlayerMatchSections`, `PlayerCompetitionMatches`, `PlayerOverviewRadar`, `SeasonShots`, `PlayerDetails`, `PlayerData`, `PlayerObservedValue`, `PlayerHonours`, `PlayerPresenceCard`, `PlayerPositionPitch`, `PlayerRanking`, `PlayerProfileFilters`, `PlayerMarketValueCard`, `PlayerActionValues`, `PlayerHalves`, `PlayerStyleCards`, `PlayerNeighbours`, `PlayerPassPartners`, `PlayerSwap`, `PlayerReturn`, `PlayerFaced`, `PlayerRecent`, `PlayerFormTrends`, `PlayerSimilarity`, `views/PlayerMatchesPage`) et des **4 pages/vues restantes** (`app/compte/page.jsx`, `app/connexion/page.jsx`, `app/joueurs/matchs/page.jsx`, `src/views/AccountPage.jsx`).
  - Ajout du scénario E2E `E11-player-detail-ru` dans `tests/e2e/i18n.e2e.mjs`.

## 1. Prérequis et commandes de reproduction exactes

### Tests unitaires (Node)
```bash
node --test tests/*.test.mjs
```

### Build de production & budgets CI gzippés
```bash
cd dashboard
NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net bun run build
```

### Suite E2E Playwright (`E1`–`E11` + `X1`) sur `next start`
```bash
OUT_DIR=docs/audits/2026-11-30/preuves/gh111-i18n-lot-b3b3
mkdir -p "$OUT_DIR"
(
  cd dashboard
  NEXT_TELEMETRY_DISABLED=1 NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net \
    node node_modules/next/dist/bin/next start frontend -H 127.0.0.1 -p 3133 > "$OUT_DIR/server.log" 2>&1 &
  SERVER_PID=$!
  trap 'kill $SERVER_PID 2>/dev/null || true; wait $SERVER_PID 2>/dev/null || true' EXIT
  for i in $(seq 1 40); do curl -fsS http://127.0.0.1:3133/robots.txt >/dev/null 2>&1 && break; sleep 0.5; done
  PLAYWRIGHT_CORE=/Users/lemonnierhugo/.npm/_npx/31e32ef8478fbf80/node_modules/playwright-core \
    node ../tests/e2e/i18n.e2e.mjs http://127.0.0.1:3133 "$OUT_DIR"
)
```

## 2. Résultats attendus vs observés

### Tests unitaires
- **Attendu** : 100 % PASS (`0` échec), parité 100 % sur les 8 langues (`I18N-1`–`I18N-11`), zéro clé statique `t()`/`td()` manquante, contrats de service préservés.
- **Observé** : **`1 186 / 1 186 PASS`**, `0` échec, `0` skipped (`duration_ms: 9300 ms`).

### Build de production & budgets CI gzippés
- **Build Next.js 16.4.6 (Turbopack)** : **PASS** (`0` erreur, `0` avertissement, 22/22 routes compilées).
- **Budgets CI gzippés** :
  | Métrique | Observé | Budget CI | Statut |
  | --- | ---: | ---: | --- |
  | Total CSS (27 fichiers) | `122.51 KiB` | `<= 160 KiB` | PASS |
  | Plus gros chunk CSS | `18.49 KiB` | `<= 32 KiB` | PASS |
  | Plus gros chunk JS | `83.86 KiB` | `<= 110 KiB` | PASS |
  | Total JS (85 chunks) | `1 043.21 KiB` | `<= 1 280 KiB` | PASS |

### Suite Playwright (`E1`–`E11` + `X1`)
- **Attendu** : 21 / 21 checks PASS, `pageErrors: 0`, `consoleErrors: 0`, zéro fuite française, zéro débordement horizontal, `og:locale="ru_RU"` sur le SSR joueur.
- **Observé** : **`21 / 21 PASS`**, `0` échec, `pageErrors: []`, `consoleErrors: []` (le 404 fonctionnel du endpoint optionnel `/api/players/{id}/return` prévu par `services/player-return.js:42` pour un joueur non convalescent est filtré par URL exacte, tout autre 404 reste bloquant).
  - `E1`–`E10` : **20 / 20 PASS** (IP `AR → es`, cookie `fr` > IP `RU`, restauration `localStorage`, fallback `JP → en`, cycle des 8 langues + police cyrillique, mobile 393px, accueil, 8 répertoires/classements, chrome/glossaire/légal, détail match & compétition, détail club & nation).
  - `E11-player-detail-ru` (`http://127.0.0.1:3133/joueurs?season=2026%2F2027&focus=europe&id=p_2e0FPo` — Lamine Yamal) : **PASS** :
    - SSR HTTP `200`, `og:locale="ru_RU"`.
    - Onglet **Обзор** (`e11-ru-player-detail.png`) : 11 marqueurs russes vérifiés, `leakedFr: []`, `overflow: false`.
    - Onglet **Статистика** (`e11-ru-player-detail-tab.png`) : tableau détaillé + carte des tirs (`Карта ударов`) + zones d'activité (`Зоны активности`), `leakedFr: []`, `overflow: false`.
    - Onglet **Матчи** : contenu cyrillique vérifié, `leakedFr: []`, `overflow: false`.
  - `X1-zero-page-errors` : **PASS** (`pageErrors: []`, `consoleErrors: []`).

## 3. Inspection visuelle des captures (`read_file`)
- **`e11-ru-player-detail.png`** (non versionnée) : en-tête joueur (`Нападающий · среди игроков атаки`, `[ES] Испания`, `19 лет · 13 июл. 2007 г.`, `1,80 м`, `Левая`, `Контракт до 06/2031`, `Сборная 20 матчей · 8 гол. · Испания`, `Игровое время 89,8% · 1 535 / 1 710 мин · 90 мин/матч`), les 9 onglets en cyrillique, les 6 KPIs, les 4 tuiles (`РЫНОЧНАЯ СТОИМОСТЬ 220 млн €`, `ИНДЕКС VEGA 98 · 1-е из 3 878 на позиции`, `ЗАНИМАЕМЫЕ ПОЗИЦИИ` avec postes `ПЗ / АПЗ / НАП` et `Направление атаки →`, `ДОСТУПНОСТЬ 3 пропусков · 14 нед. · доступен · История травм →`) et `Статистический профиль`. Aucune fuite française, aucun débordement.
- **`e11-ru-player-detail-tab.png`** (non versionnée) : `Подробная статистика`, sélecteur `Всего / За 90 мин. / За матч`, `Минимум минут 450`, `Карта ударов` (`Удары 97`, `Голы 14`, `Суммарный xG 12,81`, `После удара -0,83`, légende complète en russe), `Зоны активности` (`Локализованные действия · атака направо`). Aucune fuite française, aucun débordement.
