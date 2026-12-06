# Preuves E2E — GH #457 / VI-233 : Refonte mobile des pages de détail (Phase 3/3)

- **Date** : 2026-12-06
- **Issue** : `VegaInteligence/Vega-Sport#457` / Linear `VI-233`
- **Branche** : `feat/gh457-mobile-detail-pages`
- **Design approuvé** : maquette interactive Vercel Design [`docs/maquettes/mobile-phase3-fiches.html`](../../../../maquettes/mobile-phase3-fiches.html) et planche avant/après [`docs/maquettes/mobile-phase3-avant-apres.png`](../../../../maquettes/mobile-phase3-avant-apres.png), validée par le propriétaire le 2026-12-06 avec la précision explicite de **conserver l'ombre radiale à la couleur de l'équipe** (`--team-tint` sur Club & Nation, teinte `--home` / `--away` sur Match).
- **Périmètre** : `≤ 640 px` uniquement ; bureau (`≥ 641 px`) strictement inchangé.
  - **En-têtes plein cadre (`border-radius: 0`, edge-to-edge)** sur les 5 pages de détail :
    - **Match** (`/matchs/?id=…`) : carrousel `.thread` masqué sur téléphone (sélecteur de journée `.center` centré conservé + inversion sombre des logos Ligue 1 / Premier League / Champions League), teinte radiale subtile `--home` / `--away`, mention « Domicile » / « Extérieur » masquée, bandeau `.match-kpis` compact sur une ligne (`55 px`), titre condensé dans la barre du haut avec score (`Deportivo 1–5 Barcelona`, déclenché uniquement quand `.scoreboard-main` passe sous la barre via `data-phone-anchor`).
    - **Club & Nation** (`/clubs/?id=…`, `/nations/?id=…`) : `.team-hero` plein cadre remontant sous la barre du haut en verre avec conservation de la teinte radiale `--team-tint`, grille de métriques 3×2 en filets hairline (`315 px` sur Club, `319 px` sur Nation), pastilles de forme `V / N / D` carrées (`border-radius: 3px`).
    - **Joueur** (`/joueurs/?id=…`) : identité plein cadre (portrait `64×64` sur l'échelle média `AGENTS.md`) placée au-dessus des filtres via flex `order`, filtres sur plusieurs lignes propres sans troncature (`height: auto`, préfixe redondant « Période » masqué), texte d'aide `.peers` et barre flottante bureau `.floating` masqués, 5e tuile KPI pleine largeur, titre condensé non tronqué (`Lamine Yamal`) grâce aux bornes asymétriques de `.topbar.is-detail .topbar-title`.
    - **Compétition** (`/competitions/?id=…`) : `.edition-head--page` en `display: contents` sur téléphone pour que `.edition-tools` colle sur toute la hauteur de page, barre `.edition-bar` sans rétrécissement des sélecteurs (`2026/2027` et `Champions League` entiers), sélecteur de vues converti en onglets soulignés collants opaques (`width: 375 px`).
  - **Onglets collants opaques unifiés** (`position: sticky; top: var(--header-h); background: var(--bg); z-index: 25; height: 36 px`) sur les 5 pages de détail, scellés sans fuite sous `.topbar.is-detail::before`.

## 1. Mise en place et commande de reproduction

```bash
cd dashboard/frontend
NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net ORION_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net NEXT_TELEMETRY_DISABLED=1 npm run build
NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net ORION_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net npx next start -H 127.0.0.1 -p 3107
# Dans un second terminal, à la racine du dépôt :
PLAYWRIGHT_CORE=<chemin vers playwright-core> node tests/e2e/mobile-detail-pages.e2e.mjs http://127.0.0.1:3107 docs/audits/2026-12-06/preuves/gh457-mobile-detail-pages
```

## 2. Rouge d'abord (`red/evidence.json` — avant implémentation Phase 3)

Exécuté contre la build Phase 1+2 avant toute modification Phase 3 : **2/9 PASS** (`P3-S1`, `P3-D1` PASS ; tous les contrôles Phase 3 `P3-M1`, `P3-M2`, `P3-C1`, `P3-P1`, `P3-K1`, `P3-N1` échouent comme attendu) :
- `P3-M1` FAIL : `.thread` visible, `.match-kpis` `208 px`, `.match-view-tabs` à `y = 564 px`, `Domicile · 442` / `Extérieur · 433`.
- `P3-M2` FAIL : `.match-view-tabs` transparent (`alpha = 0`), titre sans score (`RC Deportivo de A Coruña — FC Barcelona`).
- `P3-C1` FAIL : `.team-hero` carte `347×400 px`, `radius: 14`, pastilles rondes `999 px`, `.research-tabs` `static` et transparent.
- `P3-P1` FAIL : filtres (`y = 78`) au-dessus du nom (`y = 132`), pilules tronquées (`right = 473`), `.research-tabs` `static`, titre `Lamine Yamal` tronqué (`titleClipped: true`).
- `P3-K1` FAIL : `.edition-tools` `static` (`alpha: 0.05`), pilules `radius: 999`.
- `P3-N1` FAIL : `.team-hero` carte `347×414 px`, `radius: 14`, pastilles `999 px`, `.research-tabs` `static`.

## 3. Résultat vert (`evidence.json` — rebasé sur `origin/main@49ac9826`)

### Suite Phase 3 (`tests/e2e/mobile-detail-pages.e2e.mjs`) — **10/10 PASS**

| Contrôle | Résultat | Mesures clés |
| --- | --- | --- |
| `P3-M1` Match 375 px | PASS | `.thread` masqué, sélecteur de journée visible, `.match-kpis` `55 px`, onglets à `y = 279 px`, formations `["442", "433"]` (sans « Domicile »/« Extérieur ») |
| `P3-M2` Match défilé | PASS | `.match-view-tabs` `sticky` à `top = 52 px`, `height = 36 px`, `alpha = 1` (`rgb(14, 15, 18)`), titre barre du haut `Deportivo 1–5 Barcelona` |
| `P3-M2b` Score live défilé | PASS | mise à jour de `data-phone-title` sans défilement rafraîchit `.topbar-title` (`Deportivo 1–5 Barcelona` → `Deportivo 2–5 Barcelona`) via `MutationObserver` téléphone dans `SiteHeader.jsx` (PR #465 Codex P2 `4817606609`) |
| `P3-C1` Club 375 px | PASS | `.team-hero` plein cadre `375×315 px`, `radius = 0`, teinte radiale `--team-tint` conservée (`hasTint: true`), pastilles `V/N/D` carrées (`3 px`), `.research-tabs` `sticky` opaque (`alpha = 1`) |
| `P3-P1` Joueur 375 px | PASS | identité (`y = 66 px`) au-dessus des filtres (`y = 245 px`), portrait `64×64`, 0 pilule tronquée (`clippedPills: []`), `.floating` masqué, titre `Lamine Yamal` complet (`titleClipped: false`), `.research-tabs` `sticky` opaque (`alpha = 1`) |
| `P3-K1` Compétition 375 px | PASS | `2026/2027` entier (`sw = 72, cw = 72`), `.edition-tools` `sticky` plein cadre `375×36 px` (`alpha = 1`), onglets soulignés (`radius = 0`, `activeBgAlpha = 0`) |
| `P3-N1` Nation 375 px clair | PASS | `.team-hero` plein cadre `375×319 px`, `radius = 0`, teinte radiale `--team-tint` conservée (`hasTint: true`), pastilles `3 px`, `.research-tabs` `sticky` opaque clair (`rgb(246, 248, 251)`, `alpha = 1`) |
| `P3-S1` Débordements & média | PASS | `0 px` de débordement sur les 5 pages à `375 px` et `320 px` (`badOverflows: []`) ; tous les logos/portraits sur l'échelle `AGENTS.md` (`40/48/64 px`, `badMedia: []`) |
| `P3-D1` Bureau 1280×900 | PASS | inchangé : `.thread` visible, `.team-hero` arrondi `22 px` + onglets pilules `999 px` `static`, compétition pilules `999 px`, ordre joueur bureau conservé |
| `P3-X1` Console & erreurs | PASS | `[]` (zéro erreur page, zéro erreur console, zéro `#418`) |

### Régressions mobiles & gardes mécaniques

- `tests/e2e/mobile-app-shell.e2e.mjs` : **23/23 PASS** (`X1: []`)
- `tests/e2e/mobile-density.e2e.mjs` : **26/26 PASS** (`X1: []`)
- `tests/e2e/mobile-matches-day.e2e.mjs` : **17/17 PASS** (`X1: []`, `X2: []`)
- Gardes mécaniques & `LOT1C` (`lot1c-ssr-seo`, `media-component-guard`, `ui-hygiene-guard`, `media-initials`, `competition-logos-guard`, `account-contract-parity`) : **32/32 PASS**
- Suite unitaire `node --test tests/*.test.mjs` : **0 échec fonctionnel** (seuls les 2 tests préexistants sensibles à l'espace `%20` dans le chemin macOS local : `api-edge-key`, `publication-changed` F10)
- Prettier `--check` sur les 14 fichiers frontend modifiés : **OK**

### Build et budgets CI (Next.js 16.4.6 Turbopack)

| Mesure | Valeur | Budget CI | Statut |
| --- | --- | --- | --- |
| Total CSS gz | 138 969 o | 163 840 o | PASS |
| Largest CSS gz | 22 577 o | 32 768 o | PASS |
| Largest JS gz | 102 868 o | 112 640 o | PASS |
| Total JS gz | 1 300 048 o | 1 310 720 o | PASS |

## 4. Limites connues

- Vérifié sur Chromium headless (`375×812`, `320×640`, `1280×900`, thèmes sombre et clair) ; non testé sur iPhone physique (le moteur WebKit reste couvert par `mobile-app-shell.e2e.mjs` `M14`).
- Les routes de détail sont validées sur des entités représentatives de production (Match `m_4fVjJA`, Club `t_41iFW3`, Joueur `p_2e0FPo`, Compétition `l_4WFCIZ`, Nation `nat_fra`).
