# E2E Verification Evidence — GH #416 / VI-216 (Unification UI des 4 Piliers)

- **Date**: 2026-12-05
- **Issue**: `VegaInteligence/Vega-Sport#416` / Linear `VI-216`
- **Branch**: `feat/ui-4-piliers`
- **Design approval**: Approved by Hugo via 8 live Before/After captures (2026-12-05) with explicit constraint: zero algorithm version numbers (`v2`, `v8`, `v9`, `v10`) and zero internal algorithm names (`VOR`, `CTMC`, `Dixon-Coles`, `Shin`) in any user-facing string.

## 1. Automated Site Tests, i18n Parity & Production Build

### Exact Rerun Commands
```bash
cd dashboard && bun install --frozen-lockfile && cd ..
node --test tests/*.test.mjs
cd dashboard && NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net bun run build
```

### Observed Results
- **Site unit & contract suite (`node --test tests/*.test.mjs`)**: **1333 / 1333 PASS** (`0 fail`, `10.6 s`), including:
  - `tests/gh416-ui-4-piliers.test.mjs` (5/5 PASS; verified 4/5 RED before implementation)
  - `tests/i18n-core.test.mjs` (100 % key & placeholder parity across all 8 locales `fr/en/es/de/it/nl/pt/ru` in `messages/*.js`, `details-fr.js` + `public/i18n/details/*.json`, `glossary.js` + `public/i18n/glossary/*.json`, zero missing static keys)
  - `tests/player-recent-form.test.mjs`, `tests/home-players-render.test.mjs`, `tests/match-grades.test.mjs`, `tests/season_player_render.test.mjs`, `tests/media-initials.test.mjs`, `tests/p0-frontend-logic.test.mjs`
- **Zero-leakage audit across all 24 locale & glossary files (8 languages)**: **0 hits** for `\b(v8|v9(\.1)?|v10|v2|CTMC|Dixon-Coles|Shin)\b` (case-insensitive) and `\bVOR\b` (case-sensitive).
- **Next.js 16.4.6 production build**: Compiled cleanly (`166/166` static pages).
- **Bundle size budgets (same check as `.github/workflows/ci.yml`)**:
  - `total CSS gz`: `127,663 / 163,840 bytes` — PASS
  - `max single CSS gz`: `18,992 / 32,768 bytes` — PASS
  - `max single JS chunk gz`: `74,395 / 112,640 bytes` — PASS
  - `total JS gz`: `1,219,558 / 1,310,720 bytes` — PASS

## 2. Live Local Production Server Visual E2E (Desktop `1440×900` + Mobile `375×812`)

### Exact Setup & Rerun Command
```bash
cd dashboard && NEXT_TELEMETRY_DISABLED=1 NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net node node_modules/next/dist/bin/next start frontend --hostname 127.0.0.1 --port 3146
```
Verified via live headless browser against `http://127.0.0.1:3146` with cookie banner dismissed (`Refuser`).

### Verified Checks (All PASS, 0 Console / Runtime Errors)
1. **`/joueurs` (`1440×900`)**: Single season level column `Score Vega` (`/100`, e.g. Lamine Yamal `98`, Kylian Mbappé `95`); redundant `Note Vega` column absent from `DEFAULT_COLUMNS`.
2. **Player Profile — `Vue d'ensemble` (`Lamine Yamal`, `p_2e0FPo`, `1440×900`)**:
   - KPI strip: `Note / match` → `7,5` `sur 10`.
   - Main tile: `Score Vega` (`sur 100`) → `98` (`Niveau actuel`, `1er sur 3 922 au poste`), no `Indice Vega`.
   - Role bars heading: `Profil par rôle` (`Percussion 97`, `Présence offensive 95`, `Création 91`, `Récupération 65`).
   - `Forme récente` (`FormBars.jsx`, caught & fixed during visual E2E then re-verified): subtitle `10 derniers matchs · moy. 7,2`, reference line `7,2`, all 10 bar labels & aria-labels on `/10` (`7,8`, `7,7`, `7,2`, `6,0`, `8,3`, `5,9`, `8,0`, `6,4`, `8,1`, `5,2`).
3. **Player Profile — `Matchs` (`Lamine Yamal`, `1440×900`)**:
   - `Par compétition` (`Note /10`): `LaLiga 7,5`, `Champions League 7,2`.
   - `Note par match` chart: Y-axis ticks `2`, `4`, `6`, `8`, `10` (fixed from `[2.5, 5, 7.5, 10]` rounding to `3/5/8/10`, then re-verified) with `Moyenne 7,5`.
   - Match rows (`Note /10`): `5,2`, `8,1`, `6,4`, `8,0`, `5,9`, `8,3`, `6,0`, `7,2`…
4. **Finished Match — `Compositions` (`RC Deportivo de A Coruña 1–5 FC Barcelona`, `m_4fVjJA`, `1440×900`)**:
   - Pitch markers & substitutes render `/10` (`Raphinha 8,5`, `Yamal 8,1`, `Pedri 8,0`, `García 6,9`, `Román 3,5`).
   - Board header: `Note /10` with 1-decimal `/10` values.
5. **Club Profile (`Paris Saint-Germain FC`, `t_41iFW3`, `1440×900`)**:
   - Hero: `Force Club` → `97` (`Elo 1 972 · 5e`, unified directly with Elo power ranking via `useClubRanking`).
   - Tactical card: `Profil tactique` + `Centiles par phase de jeu` (`Attaque 78`, `Défense 49`, `Contrôle 87`, `Pressing et duels 18`, `Coups de pied arrêtés 64`, `Finition et gardien 73`).
   - `Matchs et tendances`: `Évolution du score après le 1er changement`, `+14 constatés après la 1re entrée`, `Ce qui suit un changement ne lui est pas forcément dû.`
   - `Effectif`: `Note /10` column with 1-decimal `/10` match ratings (`Vitinha 7,0`, `Fabián Ruiz 6,6`, `Achraf Hakimi 6,1`…).
6. **`/power-ranking` (`1440×900`)**: Players tab column `Score Vega` (`Vitinha 94,1`, `Arda Güler 93,0`); Clubs tab column `Force Club` (`Manchester City FC 97`, `Paris Saint-Germain FC 97`).
7. **`/classement-joueurs` (`1440×900`)**: Podium `Score de la saison` (`Lamine Yamal 98,4`, `Kylian Mbappé 95,4`, `Vitinha 93,9`), list header `Score saison`, zero algorithm versions or `VOR`.
8. **Mobile (`375×812`)**: Verified `/joueurs`, Player profile (`Lamine Yamal`), and Club profile (`Paris Saint-Germain FC`) — `375px` exact body/main width, zero horizontal page overflow, zero clipped figures.
