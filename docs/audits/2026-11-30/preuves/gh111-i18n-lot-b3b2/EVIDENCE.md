# Preuve E2E — Lot B3b-2 i18n (Détail Club & Détail Nation)

- **Issue GitHub** : `Part of #111` (Linear `VI-62`)
- **Branche** : `feat/i18n-lot-b3b2-club-nation-detail` (basée sur `main` `7b65b5ec`)
- **Date d'exécution** : `2026-12-01`
- **Périmètre vérifié** :
  - Extension du dictionnaire zéro-bloat `details` à **1 440 clés** (+767 clés `club.*`, `absence.*`, `stadium.*`, `nation.*`) sur les 8 langues (`details-fr.js` + `public/i18n/details/{en,es,de,it,nl,pt,ru}.json`).
  - Helpers de localisation côté rendu dans `dashboard/frontend/src/i18n/details-client.js` (aucun module `services/*` modifié, 100 % compatible Docker backend).
  - Localisation complète des 15 composants Détail Club & Détail Nation (`ClubScoutUI`, `ClubScoutTabs`, `ClubScoutProfile`, `ClubScoutAdvanced`, `ClubProfile`, `StandingsClubProfile`, `ClubRanking`, `ClubInformation`, `ClubSubstitutions`, `ClubPassingTriangle`, `TeamHero`, `Absences`, `StadiumDialog`, `StadiumMap`, `NationPages`).
  - Nouveau scénario Playwright `E10-club-and-nation-details-ru` (fiche club top-flight Paris Saint-Germain FC `id=t_41iFW3` + index `/nations` en cyrillique + fiche sélection Espagne `Испания` `id=t_486gYN` + SEO SSR `og:locale=ru_RU`).

## Prérequis et commande exacte de réexécution

```bash
# 1. Tests unitaires & parité 8 langues (I18N-1 à I18N-11)
node --test tests/*.test.mjs

# 2. Build production Next.js + budgets gzippés CI
(cd dashboard && NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net bun run build)

# 3. Suite Playwright E1-E10 + X1 contre le serveur production
OUT=docs/audits/2026-11-30/preuves/gh111-i18n-lot-b3b2
mkdir -p "$OUT"
PORT=3132
(cd dashboard/frontend && NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net bunx next start -H 127.0.0.1 -p "$PORT" > "../../$OUT/server.log" 2>&1) &
SERVER_PID=$!
trap 'kill $SERVER_PID 2>/dev/null || true' EXIT
for i in $(seq 1 40); do curl -fsS "http://127.0.0.1:$PORT/" >/dev/null 2>&1 && break; sleep 0.5; done
PLAYWRIGHT_CORE=/Users/lemonnierhugo/.npm/_npx/31e32ef8478fbf80/node_modules/playwright-core \
  node tests/e2e/i18n.e2e.mjs "http://127.0.0.1:$PORT" "$OUT"
```

## Résultats attendus vs observés

| Vérification | Attendu | Observé | Statut |
| --- | --- | --- | --- |
| Tests unitaires (`node --test tests/*.test.mjs`) | 100 % PASS, 0 échec (`I18N-1`–`I18N-11` inclus) | **1 186 / 1 186 PASS**, 0 échec (`9,8 s`) | PASS |
| Build production (`bun run build`) | 0 erreur, 0 warning | Compilé en `1,04 s`, 0 warning, 0 erreur (`22/22` pages) | PASS |
| Budget CI CSS total gzippé | `<= 160 KiB` | **122,51 KiB** | PASS |
| Budget CI CSS max chunk gzippé | `<= 32 KiB` | **18,49 KiB** | PASS |
| Budget CI JS total gzippé | `<= 1 280 KiB` | **1 031,51 KiB** (+15,06 KiB vs Lot B3b-1) | PASS |
| Budget CI JS max chunk gzippé | `<= 110 KiB` | **70,45 KiB** | PASS |
| Playwright E2E `E1`–`E10` + `X1` | 20/20 PASS, `0` pageErrors, `0` consoleErrors | **20 / 20 PASS**, `0` pageErrors, `0` consoleErrors | PASS |
| Inspection visuelle `e10-ru-club-detail.png` | Fiche PSG 100 % cyrillique, 0 fuite FR, 0 overflow | 8 onglets, KPIs, pizza, phases & sous-titre `(Европа · сопоставимый уровень)` en russe, 0 fuite FR, `overflow: false` | PASS |
| Inspection visuelle `e10-ru-nation-detail.png` | Fiche Espagne (`Испания`) 100 % cyrillique, 0 fuite FR, 0 overflow | Héro, courbe Elo avec dates russes, prochains matchs, derniers résultats & tournois majeurs en russe, `og:locale=ru_RU`, `overflow: false` | PASS |

## Extrait vérifié de `E10-club-and-nation-details-ru`

- **Club testé** : `Paris Saint-Germain FC` (`/clubs?season=2026%2F2027&focus=europe&id=t_41iFW3&clubLeague=l_3FJFUl&clubLeagueName=Ligue+1&clubSeason=2026%2F2027&clubTeam=Paris+Saint-Germain+FC`)
  - SSR : HTTP `200`, `og:locale` = `ru_RU`
  - Marqueurs russes trouvés (16/16) : `Обзор`, `Статистика`, `Продвинутая статистика`, `Стиль игры`, `Матчи и тренды`, `Состав`, `Сравнение`, `Похожие клубы`, `Индекс Vega`, `Баланс`, `Голы`, `Форма`, `Профиль эффективности`, `Последние матчи`, `Ближайшие матчи`, `Отчёт`
  - Fuites françaises (`forbiddenFr`, incluant `Europe · niveau comparable` et `Top 7 Europe + UEFA`) : `[]`
- **Index & fiche nation testés** : `/nations` -> `Испания` (`/nations?season=2026%2F2027&focus=europe&id=t_486gYN`)
  - Index `/nations` : noms cyrilliques confirmés (`Испания`, `Англия`, `Аргентина`, `Франция`, `Португалия`, `Германия`, `Бельгия`, `Колумбия`, `Бразилия`, `Марокко`)
  - SSR : HTTP `200`, `og:locale` = `ru_RU`
  - Fuites françaises : `[]`, `overflow: false`

## Notes

- Les captures locales (`e10-ru-club-detail.png`, `e10-ru-nation-detail.png`), `evidence.json` et `server.log` restent non versionnés dans le dossier gitignoré `docs/audits/2026-11-30/preuves/gh111-i18n-lot-b3b2/`.
- Un premier passage visuel sur `e10-ru-club-detail.png` avait détecté la fuite `(Europe · niveau comparable)` dans le sous-titre du profil de performance (provenant du libellé rebasé de `services/club-scout.js`) ; `localizeReferentialLabel` a été ajouté dans `details-client.js`, retesté (1 186/1 186), reconstruit et vérifié visuellement sur une nouvelle capture (`Европа · сопоставимый уровень`).
