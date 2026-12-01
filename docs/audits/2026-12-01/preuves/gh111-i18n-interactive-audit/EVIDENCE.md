# Preuve E2E — Audit i18n interactif (survols, sous-menus, cartes/modales, auth et rapports)

- **Référence** : suite de [#111](https://github.com/VegaInteligence/Vega-Sport/issues/111) / Linear `VI-62`
- **Branche** : `fix/i18n-hovers-submenus-modals`
- **Date d'exécution** : `2026-12-01`
- **Scope vérifié** :
  - Sous-menus du header (`Compétitions`, `Équipes`, `Joueurs`) et menu compte (`AccountEntry`, `AccountParts`, `AccountLetter`)
  - Modales et panneaux ouverts au clic (`SavedViews`, `ResearchLists` liste par défaut, `MetricInfo`, `PlayerDialog`, `RankingDialog`, alertes `ResearchContext`/`FootballContext`, erreurs `UI.AsyncState`)
  - Infobulles et cartes au survol (`MatchKpis`, `MatchLineups` titulaires + `BasisLine` + unité `мин` en russe, `PlayerDetails` unité `мин` en russe)
  - Flux `/connexion` (`SignInPage` : connexion, inscription, mot de passe oublié, `aria-label` mot de passe, erreurs auth/OAuth)
  - Page `/rapport` (thread, 6 légendes, unités `см`) et cartes Satori serveur `/api/rapport/image` (`report-cards.jsx` slides 1–6 joueur/club/match) + `/api/og` (`og-cards.jsx` postes et pays)
  - Contrat préservé : **0 modification** sous `dashboard/frontend/src/services/*`

## 1. Prérequis et commandes exactes de rejeu

```bash
# 1) Suite complète de tests unitaires (parité des 8 langues + boundary serveur-only I18N-11)
node --test tests/*.test.mjs

# 2) Build de production + mesure des 4 budgets gzippés CI
cd dashboard
NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net bun run build
cd ..

# 3) Suite E2E Playwright (E1–E12 + X1) contre `next start` (avec variables d'env test pour /connexion)
OUT_DIR="docs/audits/2026-12-01/preuves/gh111-i18n-interactive-audit"
mkdir -p "$OUT_DIR"
(
  cd dashboard
  NEXT_TELEMETRY_DISABLED=1 \
  NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net \
  NEON_AUTH_BASE_URL=http://127.0.0.1:3139 \
  NEON_AUTH_COOKIE_SECRET=test-cookie-secret-32-chars-minimum \
  node node_modules/next/dist/bin/next start frontend -p 3133 > "$OUT_DIR/server.log" 2>&1 &
  PID=$!
  trap 'kill $PID 2>/dev/null || true; wait $PID 2>/dev/null || true' EXIT
  for i in $(seq 1 40); do
    if curl -sf http://127.0.0.1:3133/robots.txt >/dev/null; then break; fi
    sleep 0.5
  done
  cd ..
  PLAYWRIGHT_CORE=<path-to-playwright-core> \
  node tests/e2e/i18n.e2e.mjs http://127.0.0.1:3133 "$OUT_DIR"
)
```

## 2. Résultats observés

### Tests unitaires (`node --test tests/*.test.mjs`)
- **Résultat** : **1 187 / 1 187 PASS**, `0` échec (`9,05 s`).
- Inclut `I18N-2` (parité 100 % des clés et placeholders sur les 8 catalogues `messages/*.js`), `I18N-10` (glossaires statiques), `I18N-11` (parité 100 % de `details-fr.js` + 7 `public/i18n/details/*.json`, zéro clé statique `t()`/`td()` manquante, boundary serveur-only strict).

### Build de production & budgets CI gzippés
| Budget CI (gzip) | Mesuré | Plafond | Statut |
| --- | ---: | ---: | --- |
| Total CSS | `122.52 KiB` | `<= 160 KiB` | PASS |
| Max CSS chunk | `18.49 KiB` | `<= 32 KiB` | PASS |
| Max JS chunk | `87.38 KiB` | `<= 110 KiB` | PASS |
| Total JS | `1,061.01 KiB` | `<= 1,280 KiB` | PASS |

### Suite Playwright réelle (`tests/e2e/i18n.e2e.mjs`)
- **Résultat global** : **22 / 22 PASS**, `0` échec.
- `X1-zero-page-errors` : `pageErrors: []`, `consoleErrors: []`.
- `E1`–`E11` : tous PASS sans régression (priorité IP/cookie/localStorage, 8 langues, polices cyrilliques auto-hébergées, mobile 393px, accueil, 8 annuaires/classements, glossaire, détails match/compétition/club/nation/joueur).
- `E12-interactive-hovers-submenus-modals-ru` : **PASS** sur tous les sous-contrôles en russe :
  - **3 sous-menus du header** : `Разделы / Лиги / Все турниры / Архив / Лига чемпионов`, `Клубы / Сборные`, `Все игроки / Рейтинг силы / Гонка за Золотой мяч`, zéro fuite française.
  - **Modale `SavedViews` + sélecteur `ResearchLists`** : titre localisé, bouton fermer `aria-label="Закрыть"`, liste par défaut `Моя подборка (0)` (zéro `"Ma sélection"`).
  - **Survol `MatchKpis`** : carte d'explication xG + mi-temps + occasions les plus dangereuses en russe (`Ожидаемые голы · xG`, `1-й тайм`, `2-й тайм`, `САМЫЕ ОПАСНЫЕ МОМЕНТЫ`).
  - **Survol `MatchLineups`** : bulle titulaire en russe (`Matvey Safonov · 57 · 90 мин · 40/43 передачи · Сейвов: 2`, zéro `min` latin).
  - **Modale `PlayerDialog` ouverte au clic** : `Клуб в этом матче`, `Вратарь`, `Оценка Vega`, `11-е оценка из 29`, `Старт 90 мин`, `Сводка`, `Вся статистика`, `Сейвы`, zéro fuite française.
  - **Modale `RankingDialog` ouverte au clic** : `Индекс: атака`, `31 клубов · Европа · сопоставимый уровень`, `4-е из 31 · 84 / 100 · перцентиль 84`, formule de moyenne des перцентилей traduite.
  - **Flux `/connexion`** : formulaire `Вход.`, `Продолжить с Google`, `Электронная почта`, `Пароль`, `aria-label="Показать пароль"`, bascule `Создать аккаунт` et `Забыли пароль?` vérifiées avec `**/api/auth/**` mocké en `200 null`.
  - **Page `/rapport` + cartes Satori `/api/rapport/image`** : thread russe (`Lamine Yamal (FC Barcelona) в шести карточках. Рейтинг Vega 98/100, 1-е место. 14 голов и 15 ассистов в 18 матчах этого сезона.`), 6/6 légendes traduites (`1. Игрок` … `6. Лучшие матчи`).

## 3. Inspection visuelle des captures (non commitées)

Les 5 captures locales générées dans `docs/audits/2026-12-01/preuves/gh111-i18n-interactive-audit/` ont été inspectées visuellement avant ouverture de la PR :
1. `e12-ru-header-submenu.png` : sous-menu `Турниры` 100 % en cyrillique (`РАЗДЕЛЫ`, `ЛИГИ`, `Все турниры`, `Архив`, `Лига чемпионов`), aucun débordement.
2. `e12-ru-match-hover-bubble.png` : infobulle de survol sur titulaire (`Matvey Safonov · 57 · 90 мин · 40/43 передачи · Сейвов: 2`) et bancs de touche intégralement traduits.
3. `e12-ru-ranking-modal.png` : modale `RankingDialog` (`Индекс: атака`) lisible, alignée et 100 % traduite.
4. `e12-ru-signin.png` : écran `/connexion` (`Вход.`) net en cyrillique, hiérarchie et contrastes préservés.
5. `e12-ru-report.png` : page `/rapport` et 3 premières cartes PNG Satori (`/api/rapport/image?n=1..3`) intégralement en russe (`Игрок`, `Центрфорвард · 19 лет · Испания`, `Контракт до 2031`, `Рейтинг Vega за сезон`, `1-е в рейтинге Vega · 1-е на позиции`, `Сезон в цифрах`, `Удары (в створ)`, `Профиль по фазам игры`, `Завершение` … `Владение мячом`, `81-й перцентиль` … `100-й перцентиль`), zéro fuite française.
