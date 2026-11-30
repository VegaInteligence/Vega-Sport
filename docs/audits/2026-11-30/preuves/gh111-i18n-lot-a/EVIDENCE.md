# Preuve E2E — #111 / VI-62 (Lot A : Socle i18n 8 langues, priorité Compte → Cookie → IP, polices cyrilliques, sélecteur footer & compte)

Date : 2026-11-30  
Branche : `feat/i18n-8-languages-core`  
Périmètre : **Lot A de `#111` (`VI-62`)** — socle i18n zéro-dépendance 8 langues (`fr`, `en`, `es`, `de`, `it`, `nl`, `pt` en `pt-BR`, `ru`), Next.js 16 `proxy.js` (priorité stricte **Compte → Cookie `vega.lang` → Pays IP → `en`**, défaut `fr` sans en-tête IP), persistance contrat préférences v1 & fusion compte (`user-preferences.js`, `local-preferences.js`, `PreferencesSync.jsx`), polices cyrilliques auto-hébergées SIL OFL 1.1 (`Inter` + `EB Garamond`), découplage Lot 0 des codes de poste (`canonicalPositionLine`/`canonicalPositionCode`), sélecteur `<LanguagePicker>` (footer + `/compte#parametres`), et internationalisation de la coquille globale (navigation, footer, consentement, recherche, compte, connexion, 404/erreur, dates `Intl`).

> Note de périmètre : les vues métier détaillées (accueil, pages joueurs/clubs/matchs/compétitions, glossaire, textes légaux, images OG/rapports et exports CSV) relèvent du **Lot B** de `#111`.

---

## 1. Configuration et commandes de reproduction

```bash
# 1. Tests unitaires (1 181 tests dont I18N-1a/b, I18N-2..I18N-6)
node --test tests/*.test.mjs

# 2. Build de production Next.js 16 (Turbopack) + budgets gzippés CI
cd dashboard && NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net bun run build

# 3. E2E Playwright contre `next start` (port éphémère)
PORT=$(node -e 'const net=require("net");const s=net.createServer();s.listen(0,"127.0.0.1",()=>{console.log(s.address().port);s.close();})')
(cd dashboard && NEXT_TELEMETRY_DISABLED=1 NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net node node_modules/next/dist/bin/next start frontend -H 127.0.0.1 -p "$PORT") &
SERVER_PID=$!
trap "kill $SERVER_PID 2>/dev/null || true" EXIT
PLAYWRIGHT_CORE=<path-to-playwright-core> \
  node tests/e2e/i18n.e2e.mjs "http://127.0.0.1:$PORT" docs/audits/2026-11-30/preuves/gh111-i18n-lot-a
```

---

## 2. Résultats attendus vs observés

### Tests unitaires (`node --test tests/*.test.mjs`)
- **Attendu** : `I18N-1a`..`I18N-6` rouges avant code puis verts après implémentation ; 0 régression sur les 1 174 tests existants.
- **Observé** : **1 181 / 1 181 PASS** (`0 fail`, `0 skipped`, `duration_ms: 9008.9`).

### Build Next.js 16 & budgets CI (`dashboard/frontend/.next/static/chunks/`)
- **Build** : `✓ Compiled successfully in 600ms`, `✓ Generating static pages (22/22)`, `ƒ Proxy (Middleware)` actif.
- **Budgets gzippés** :

| Métrique | Observé | Budget CI | Statut |
| --- | ---: | ---: | --- |
| Total CSS gz | 124 903 o (122,0 KiB) | 163 840 o (160 KiB) | PASS |
| Max single CSS gz | 18 791 o (18,4 KiB) | 32 768 o (32 KiB) | PASS |
| Max single JS chunk gz | 71 705 o (70,0 KiB) | 112 640 o (110 KiB) | PASS |
| Total JS gz | 997 997 o (974,6 KiB) | 1 310 720 o (1 280 KiB) | PASS |

### E2E Playwright (`tests/e2e/i18n.e2e.mjs`, 15 / 15 PASS)

| Check | Attendu | Observé | Statut |
| --- | --- | --- | --- |
| `E1-AR-es` | 1re visite `x-vercel-ip-country: AR` sans cookie → `<html lang="es">`, nav/footer espagnols, cookie `vega.lang=es` | `lang=es`, `cookie=es`, `Resumen` + `Información` + `Español`, `overflow=false` | PASS |
| `E2-FR-cookie-beats-RU-IP` | Cookie `vega.lang=fr` + IP `RU` (`ru-RU`) → reste `<html lang="fr">`, cookie conservé `fr` | `lang=fr`, `cookie=fr`, `Vue d’ensemble` + `Informations` + `Français` | PASS |
| `E2b-localStorage-restores-expired-cookie` | Cookie `vega.lang` absent/expiré, `statarena.language="fr"` en `localStorage` + IP `RU` → restaure `fr` sans erreur d’hydratation et réécrit `vega.lang=fr` | `lang=fr`, `cookie=fr`, `Vue d’ensemble` + `Informations` + `Français`, 0 `pageerror` | PASS |
| `E3-JP-en-fallback` | 1re visite `x-vercel-ip-country: JP` (hors 8 langues) → `<html lang="en">`, cookie `vega.lang=en` | `lang=en`, `cookie=en`, `Overview` + `Information` + `English` | PASS |
| `E4a-all-8-options-present` | 8 noms natifs + codes ISO dans le popover du footer | `fr`, `en`, `es`, `de`, `it`, `nl`, `pt` (`Português (Brasil)`), `ru` (`Русский`) | PASS |
| `E4-switch-{en,es,de,it,nl,pt,ru}` | Bascule immédiate UI + `<html lang>` + cookie `vega.lang`, 0 débordement à `1365×900` | 7/7 langues basculées immédiatement, cookie persisté, `overflow=false` | PASS |
| `E4-reload-ru-and-cyrillic-font` | Après `reload()`, persiste `ru`, polices cyrilliques servies `200` et `STATARENA Inter` chargée | `lang=ru`, `inter-cyrillic.woff2` `200`, `eb-garamond-cyrillic.woff2` `200`, `hasInter=true` | PASS |
| `E5-mobile-touch-and-overflow` | Mobile `393×852` : cibles ≥ 44 px, tabbar traduite (`Início` / `Главная`), popover aligné à droite sans débordement | `triggerH=44`, `optionH=44`, `openOverflow=false`, `popoverBox={x:85, w:224, right:309}` | PASS |
| `X1-zero-page-errors` | 0 `pageerror`, 0 `console.error` | `pageErrors=[]`, `consoleErrors=[]` | PASS |

---

## 3. Artefacts inspectables

- `docs/audits/2026-11-30/preuves/gh111-i18n-lot-a/evidence.json`
- `docs/audits/2026-11-30/preuves/gh111-i18n-lot-a/e1-ar-es-desktop.png`
- `docs/audits/2026-11-30/preuves/gh111-i18n-lot-a/e2-fr-cookie-in-ru-desktop.png`
- `docs/audits/2026-11-30/preuves/gh111-i18n-lot-a/e3-jp-en-desktop.png`
- `docs/audits/2026-11-30/preuves/gh111-i18n-lot-a/e4-ru-footer-open-desktop.png`
- `docs/audits/2026-11-30/preuves/gh111-i18n-lot-a/e5-ru-mobile-393.png`

## 4. Limites connues (couvertes par le Lot B)

- Le flux authentifié `/compte#parametres` (sélection de langue synchronisée vers `PUT /account/preferences` sur un compte Better Auth connecté) est validé côté contrat et fusion dans `tests/i18n-core.test.mjs` (`I18N-4`) et monté dans `AccountLetter.jsx`, mais non exercé en E2E navigateur sur ce serveur local sans backend Neon Auth.
- Les vues métier (corps de l’accueil, pages joueurs/clubs/matchs/compétitions, pages légales, images OG/rapports et exports CSV) restent en français jusqu’au Lot B.
