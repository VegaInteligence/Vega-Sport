# Preuve E2E — Phase B Interface : Vue d'ensemble, Favoris et contrôles unifiés

- **Issue GitHub** : `Fixes #332` ([VegaInteligence/Vega-Sport#332](https://github.com/VegaInteligence/Vega-Sport/issues/332))
- **Issue Linear** : [`VI-186`](https://linear.app/vegainteligence/issue/VI-186) (`repo:vega-sport`, `Web / UI`)
- **Spécification** : `docs/calculs/09-audit-2026-11/FAILURE_MODES.md` § 90.3
- **Branche** : `feat/ui-homogeneity-phase-b` (basée sur Phase A mergée `317b3d8e`, PR `#333` ; comparée à `origin/main` `42b77bc1`, `0` conflit)
- **Date d'exécution** : `2026-12-01`
- **Environnement** : Node `v26.4.0`, Bun `1.4.4`, Next.js `16.4.6`, Chromium via `playwright-core`

## Périmètre vérifié (décisions validées par Hugo le 2026-12-01)

1. **Vue d'ensemble (« Vos joueurs cette semaine » & « Ils ont aussi brillé » — Variante A)** (`HomePlayers.jsx`, `OverviewPage.jsx`, `home-pills.css`) : cartes hairline éditoriales (`article.card` dans `.home-bento`), `<Kicker>` interne, grille 2 colonnes sur bureau, pli mobile après 5 lignes (`390 px`), lignes `<Link>` navigant vers `/joueurs/?id=...`.
2. **Page Favoris (style éditorial `Vue d'ensemble` + listes multiples en pilules)** (`ResearchUI.jsx`, `favorites.css`, `analysis.css` `.matches-view-switch`) : carte hairline `<article className="favorites-card">` (isolée de `:root .players-page .card` sur `/joueurs`), listes multiples sous forme de pilules interactives (`aria-pressed`), formulaire inline `+ Nouvelle liste` et pilule de suppression discrète.
3. **Contrôles unifiés (option recommandée)** :
   - **Sélecteurs (`SelectPill.jsx` sur `SettingsPicker.jsx`)** : garde `icon &&`, exposition `data-option-count`, panneau `22 px` sans bordure, filtre automatique au-delà de 8 options, bottom sheet sur mobile ; remplacement des **14 `<select>` natifs** hors B3b-3 dans 10 fichiers (`Layout.jsx`, `MatchSections.jsx` ×5, `LeagueHistory.jsx`, `PlayerDirectory.jsx`, `AdvancedFilters.jsx`, `LeagueRoundCards.jsx`, `MatchAnalyses.jsx`, `MatchdaySchedule.jsx`, `CompetitionOptions.jsx` + `CompetitionsPage.jsx`, `ClubsPage.jsx`) et purge du CSS mort (`research.css`, `styles.css`, `phone.css`).
   - **Champs de recherche** : unification en pilules `999 px` sans bordure (`ClubsPage.jsx`, `NationPages.jsx` + `Nations.module.css`, `CupCompetition.jsx`, `NationsCompetition.jsx`, `competition-selector.css`, `ClubScoutUI.jsx` + `ClubScout.module.css`, `Layout.jsx` `QueryField` via `div.home-settings-search`), refonte de `.filter-input-wrap` (`analysis.css`) et neutralisation des `border-radius: 0` mobiles (`phone.css`). `.onb-search` vérifié déjà sans bordure.
   - **Pistes d'onglets `999 px` (état actif ivoire)** : `.segmented-control` (`styles.css`, `phone.css`), `.research-tabs` (`research.css`, indicateur masqué), `.matches-view-switch` (`analysis.css`) et `.match-view-tabs` sticky opaque (`background: linear-gradient(var(--pill-track), var(--pill-track)), var(--bg)` + `box-shadow: inset 0 0 0 1px var(--pill-quiet)`).
   - **`MatchPlayersBoard.jsx`** : **déjà conforme, inchangé** (`match-pills.css:246` rend déjà la recherche en pilule `999 px` sans bordure et `tests/e2e/match-tabs.e2e.mjs` `R45` / § 72 verrouille explicitement son découpage DOM/CSS).

### Commits de la branche (`317b3d8e..343aa4ec`)

- `dcdbb94f` — `test(ui): specify Phase B homogeneity invariants (§ 90.3) and update E2E/unit specs`
- `98d24db2` — `feat(home): rework Vos joueurs and Ils ont aussi brillé in editorial hairline style (Variant A)`
- `04795de5` — `feat(favoris): align Favoris lists with Vue d'ensemble hairline style and pill-track view switch`
- `4351c802` — `feat(ui): add SelectPill and replace all non-B3b-3 native selects`
- `6f4313dc` — `feat(ui): unify search fields and filter-input-wrap as borderless 999 px pills`
- `bf13eae8` — `feat(ui): unify segmented controls, match tabs, and research tabs as pill tracks`
- `8d8aa54f` — `fix(favoris): neutralize generic mobile input rule inside inline new-list form`
- `343aa4ec` — `test: stub Icon and SelectPill in component render tests`

### Fichiers reportés (Lot i18n B3b-3)

Vérifié par `grep -rn "<select" dashboard/frontend/src` : seuls deux fichiers ont été volontairement laissés hors périmètre pour ne pas recouvrir le Lot i18n B3b-3 en cours au démarrage de la Phase B :

- `dashboard/frontend/src/components/PlayerAdvancedStats.jsx` — 2 `<select>` natifs restants (lignes `291` et `368`) ;
- `dashboard/frontend/src/components/PlayerScoutOverview.jsx` — 1 `<input type="search">` restant.

À noter : le worktree B3b-3 n'existe plus sur disque car la PR `#334` (`feat(i18n): localize player detail and remaining pages (Lot B3b-3)`) a depuis été fusionnée dans `origin/main` (`42b77bc1`). Une PR de suivi ciblée sur ces deux fichiers est désormais possible sans risque de conflit.

## Prérequis et commandes exactes de réexécution

```bash
# 1. Tests unitaires complets
node --test tests/*.test.mjs

# 2. Build production Next.js (comptes activés) + vérification des budgets gzip CI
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

# 3. Serveur production local (port 3140) + 17 suites Playwright E2E
OUT=$(mktemp -d /tmp/phase-b-verify-XXXXXX)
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
for suite in \
  ui-homogeneity ui-polish home-buttons nation-page navbar i18n \
  competition-views team-pages league-race players-rankings \
  competition-page club-page match-page match-tabs \
  skeletons-and-tabs header players-tabs; do
  PLAYWRIGHT_CORE="$PW" node "tests/e2e/${suite}.e2e.mjs" "http://127.0.0.1:$PORT" "$OUT/$suite"
done

# 4. Rebuild dédié contre le mock local (port 8791) pour calendar.e2e.mjs (port 3291)
(cd dashboard && \
  NEXT_PUBLIC_API_ORIGIN=http://127.0.0.1:8791 \
  NEON_AUTH_BASE_URL=http://127.0.0.1:4100 \
  NEON_AUTH_COOKIE_SECRET=e2e-cookie-secret-0123456789abcdef0123 \
  bun run build)
PORT_CAL=3291
(cd dashboard/frontend && \
  NEXT_PUBLIC_API_ORIGIN=http://127.0.0.1:8791 \
  NEON_AUTH_BASE_URL=http://127.0.0.1:4100 \
  NEON_AUTH_COOKIE_SECRET=e2e-cookie-secret-0123456789abcdef0123 \
  bunx next start -H 127.0.0.1 -p "$PORT_CAL" > "$OUT/server-cal.log" 2>&1) &
CAL_PID=$!
for i in $(seq 1 40); do curl -fsS "http://127.0.0.1:$PORT_CAL/" >/dev/null 2>&1 && break; sleep 0.5; done
PLAYWRIGHT_CORE="$PW" node tests/e2e/calendar.e2e.mjs "http://127.0.0.1:$PORT_CAL" "$OUT/calendar"
kill "$CAL_PID" 2>/dev/null || true
```

## Résultats ROUGE avant implémentation (`317b3d8e` + specs `dcdbb94f`)

| Contrôle | Résultat avant code |
| --- | --- |
| `node --test tests/home-players-render.test.mjs` | **FAIL (0 / 2)** — structure `home-list-card` et `<section>` non conformes à la Variante A (`article.card` + `<Link>`) |
| `ui-homogeneity.e2e.mjs` `H1` | **FAIL** — sections accueil « Vos joueurs cette semaine » / « Ils ont aussi brillé » hors style hairline éditorial |
| `ui-homogeneity.e2e.mjs` `F1`, `F2` | **FAIL** — page Favoris (`/clubs?clubsView=saved`, `/joueurs?playersView=lists`) sur ancien layout `.research-toolbar` / non hairline |
| `ui-homogeneity.e2e.mjs` `C1`–`C5` | **FAIL** — présence de `<select>` natifs, champs recherche bordés/carrés et onglets non unifiés en pistes `999 px` |
| `ui-homogeneity.e2e.mjs` `H2`, `X1` | **PASS** — seuls 2/10 contrôles passaient avant implémentation |

## Résultats attendus vs observés après implémentation (comparés à `origin/main` `42b77bc1`)

| Vérification | Branche (`343aa4ec`) | `origin/main` (`42b77bc1`) | Analyse / Statut |
| --- | --- | --- | --- |
| Tests unitaires (`node --test tests/*.test.mjs`) | **1 187 / 1 187 PASS** (`0` échec) | — | **PASS** |
| Build production (`bun run build`, comptes ON) | `22/22` pages statiques, `0` erreur | — | **PASS** |
| Budget CI CSS total gzippé (`<= 160` / max `<= 32` KiB) | **124,28 KiB** (max **18,59 KiB**, `chunks/3l2jvit72ouyo.css`) | — | **PASS** |
| Budget CI JS total gzippé (`<= 1 280` / max `<= 110` KiB) | **1 042,38 KiB** (max **70,47 KiB**, `chunks/3uf7vu22toegg.js`) | — | **PASS** |
| `ui-homogeneity.e2e.mjs` (`H1`, `H2`, `F1`–`F3`, `C1`–`C5`, `M1`, `X1`) | **12 / 12 PASS** | N/A (nouvelle suite) | **PASS** (revérifié après correctif mobile `8d8aa54f`) |
| `ui-polish.e2e.mjs` (`P1`, `P2-home`, `P3`, `P2-match`, `P4-fr`, `P4-en`, `X1`) | **7 / 7 PASS** | — | **PASS** |
| `home-buttons.e2e.mjs` (`H1`–`H17`, `X1`) | **18 / 18 PASS** | — | **PASS** |
| `nation-page.e2e.mjs` | **32 / 32 PASS** | — | **PASS** |
| `calendar.e2e.mjs` (rebuild `http://127.0.0.1:8791`, port `3291`) | **24 / 24 PASS** (dont `K11 Mes matchs`) | — | **PASS** |
| `navbar.e2e.mjs` | **21 / 21 PASS** | — | **PASS** |
| `i18n.e2e.mjs` | **20 / 20 PASS** solo (`0` erreur page/console ; 19/20 sur une passe batch suite à 1 flocon transitoire React `#418` sur `E2b-storage-fallback`, repassé 20/20 en solo) | — | **PASS** |
| `league-race.e2e.mjs` | **9 / 10 PASS** | **8 / 10 PASS** | **PASS (amélioration)** — `E1` (éditions Euro 2028…1960) passe sur la branche et échoue sur `main` ; `J1` (`tab.first()` capture l'entrée navbar « Joueurs ») est préexistant |
| `competition-views.e2e.mjs` | **6 / 7 PASS** (`V5` hauteur select téléphone `36 px` PASS) | **6 / 7 PASS** | **PASS (sans régression)** — `V3` (`"Après Journée 12"` vs `/^Après la journée \d+$/`) préexistant |
| `team-pages.e2e.mjs` | **14 / 15 PASS** | **14 / 15 PASS** | **PASS (sans régression)** — `H1` (`"Paris Saint-Germain FC"` vs `"Paris Saint-Germain"`) préexistant |
| `players-rankings.e2e.mjs` | **19 / 20 PASS** solo (1 flocon transitoire `F2` 5 vs 6 faits en batch, repassé à 6 faits en solo) | **19 / 20 PASS** | **PASS (sans régression)** — `S1` (squelette joueur) préexistant |
| `competition-page.e2e.mjs` | **20 / 22 PASS** (`M1`–`M7` tous PASS) | **20 / 22 PASS** | **PASS (sans régression)** — `F2`, `F3` (cookie pays) préexistants |
| `club-page.e2e.mjs` | **29 / 33 PASS** | **29 / 33 PASS** | **PASS (sans régression)** — `S1`, `S2`, `W1`, `L1` préexistants |
| `match-page.e2e.mjs` (`m_36394c`) | **29 / 40 PASS** | **29 / 40 PASS** | **PASS (sans régression)** — 11 échecs identiques préexistants (`V`, `F4`, `P`, `K1`–`K5`, `K7`, `C1`, `C`) |
| `match-tabs.e2e.mjs` | **32 / 40 PASS** (`R42` onglets `.match-view-tabs`, `R43`, `R44`, `R45`, `M11/R19` tous PASS) | **32 / 40 PASS** | **PASS (sans régression)** — 8 échecs identiques préexistants (`R15` `Calendrier`/`Résultats`, `R42` `card.left: 1px` vs `0px`, `R26`, `R5`, `R9`, `R13`, `R10`, `M10/R1`) |
| `skeletons-and-tabs.e2e.mjs` | **20 / 32 PASS** | **20 / 32 PASS** | **PASS (sans régression)** — 12 échecs identiques préexistants (`M1`–`M5` bureau+mobile, `T4`, `T5`) |
| `header.e2e.mjs` | **34 / 37 PASS** | **34 / 37 PASS** (vérifié en Phase A) | **PASS (sans régression)** — `H1`, `H3a-641`, `H5b-641` préexistants |
| `players-tabs.e2e.mjs` | **27 / 29 PASS** | **27 / 29 PASS** (vérifié en Phase A) | **PASS (sans régression)** — `R7`, `K1` préexistants |
| `accounts.e2e.mjs` | **NON RÉEXÉCUTÉ** | — | **NON RÉEXÉCUTÉ** (requiert la base dédiée PostgreSQL 16 `vega_site_auth_e2e` et le replay `VEGA_FX`) |

## Inspection visuelle (bureau 1440 px & mobile 390 px)

Toutes les captures ont été inspectées visuellement avec **`0 px` de débordement horizontal** :

- **Défaut mobile détecté et corrigé en cours de validation** : sur `390 px`, la règle générique `input` de `styles.css` appliquait une bordure rectangulaire grise dans `.favorites-new-form` et provoquait `2 px` de débordement horizontal. Corrigé par `8d8aa54f` (`.favorites-new-form.favorites-new-form input` réinitialisé + formulaire `100 %` / `40 px` sous `640 px`) puis revérifié visuellement (`0 px` de débordement, pilule propre) et par relance complète de `ui-homogeneity.e2e.mjs` (`12/12 PASS`).
- **Captures locales non versionnées inspectées** :
  - Bureau `1440 px` : `h1-home-yours-1440.png`, `h1-home-also-1440.png`, `f1-clubs-favoris-1440.png`, `f2-players-favoris-1440.png`, `c-clubs-explore-1440.png`, `c-nations-1440.png`, `c-match-1440.png`, `c5-competition-round-1440.png`, `power-tabs-1440.png`, `pc-tabs-modal-1440.png`.
  - Mobile `390 px` : `h2-home-also-390.png`, `m1-match-390.png`, `favoris-clubs-filled-390.png`, `favoris-clubs-form-390.png` (revérifiée après `8d8aa54f`), `favoris-clubs-empty-390.png`, `selectpill-sheet-390.png` (bottom sheet `390 px`, `22 px` en haut, calé à `844/844`).
- **4 captures clés conservées dans le dossier d'artefacts de session** :
  - `/Users/lemonnierhugo/.gemini/antigravity/brain/b3f38712-2fec-4542-a125-1fea859b910b/phase-b-after/after-home-also-1440.png`
  - `/Users/lemonnierhugo/.gemini/antigravity/brain/b3f38712-2fec-4542-a125-1fea859b910b/phase-b-after/after-favoris-clubs-1440.png`
  - `/Users/lemonnierhugo/.gemini/antigravity/brain/b3f38712-2fec-4542-a125-1fea859b910b/phase-b-after/after-selectpill-sheet-390.png`
  - `/Users/lemonnierhugo/.gemini/antigravity/brain/b3f38712-2fec-4542-a125-1fea859b910b/phase-b-after/after-match-tabs-1440.png`
