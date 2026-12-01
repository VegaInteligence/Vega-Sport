# Preuves E2E — Lot 1C : SSR des fiches (`#128`) & SEO / Open Graph 1200×630 (`#130`)

- **Date** : 29 novembre 2026
- **Branche** : `feat/lot1c-ssr-seo` (basée sur `main` `b543220c`)
- **Tickets fermés** : `#128` ([Linear VI-68](https://linear.app/vegainteligence/issue/VI-68)), `#130` ([Linear VI-70](https://linear.app/vegainteligence/issue/VI-70))
- **Maquette validée** : `lot1c-ssr-seo-mockup.html` (validation utilisateur explicite « je valide continue le taff »)
- **Cas d'échec documentés avant le code** : `docs/calculs/09-audit-2026-11/FAILURE_MODES_OPTIMISATIONS.md` (`LOT1C-1` à `LOT1C-5`)

## Commandes exactes de reproduction

```bash
# 1. Tests rouges-avant-code LOT1C-1..5 (5/5 FAIL avant → 5/5 PASS après)
node --test tests/lot1c-ssr-seo.test.mjs

# 2. Suite complète du site (1 162 tests)
node --test tests/*.test.mjs

# 3. Build Next.js production (Turbopack)
(cd dashboard && NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net bun run build)

# 4. Vérification E2E SSR HTML + /robots.txt + /sitemap.xml + /api/og 1200x630 + Playwright Chromium
(cd dashboard && NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net NEXT_TELEMETRY_DISABLED=1 \
  node node_modules/next/dist/bin/next start frontend -p 3107)
# Puis requêtes HTTP sur /robots.txt, /sitemap.xml, /joueurs?id=p_2e0FPo, /clubs?id=t_41iFW3,
# /matchs?id=m_1LWSAq, /api/og?kind=player|club|match&id=... et Playwright desktop (1440x900) / mobile (390x844).
```

## Résultats observés (contre l'API CloudFront de production `dngp6kh9jx2bl.cloudfront.net`)

### 1. Tests automatisés & build
- `tests/lot1c-ssr-seo.test.mjs` (`LOT1C-1..12`) : **5/5 FAIL avant → 5/5 PASS après** + **7/7 Codex P1/P2 FAIL avant → 7/7 PASS après** (**12/12 PASS**)
- **Correctifs revue Codex PR #308 (2 P1 + 6 P2, tous reproduits rouges avant correction puis verts)** :
  - `LOT1C-6` (P1, `entity-bootstrap.js`) : inspection réelle de `pagination.pages` (et fusion parallèle jusqu'à 4 pages ; au-delà ou en cas d'échec, `actorReadKey` non ensemencé et totaux partiels omis).
  - `LOT1C-7` (P1, `og-cards.jsx`) : réutilisation du contrat partagé `mediaInitials()` (`format.js`, ex. `Kevin De Bruyne` → `KD`, coque neutre sans `?`/`—`) et des tailles officielles `dashboard/frontend/AGENTS.md` (`96` / `64` px) via `OgMedia` compatible Satori.
  - `LOT1C-8` (P2, `seo.js`) : `SportsEvent.startDate` utilise `timeUtc` ISO directement sans double préfixe de date.
  - `LOT1C-9` (P2, `entity-bootstrap.js`) : omission de `media=1` dans la requête optimiste pour réutiliser le 1-RTT en production (`resolvedMedia: false`, 1 seul appel `/api/read/{kind}`).
  - `LOT1C-10` (P2, `entity-bootstrap.js` + `og-cards.jsx`) : séparation stricte de la `Note Vega` saisonnière (`grade` pondéré aux minutes) et de l'`Indice Vega` (`powerScore`).
  - `LOT1C-11` (2 P2, `entity-bootstrap.js`) : parité stricte `finishedAppearances()` (exclusion des matchs `in_play` ou sans statut `finished` connu) et fusion `fixtures` + `matches` par `id` dans `summarizeClub()` pour inclure les rencontres terminées sans statistiques détaillées.
  - `LOT1C-12` (P2, `entity-bootstrap.js` + `seo.js`) : `observedSum()` préserve `null` pour toute statistique joueur non observée (`minutes`, `goals`, `assists`, `xg`, `xa`) en parité avec `seasonMetric()`, tout en conservant les `0` observés ; `playerDescription()` omet les statistiques `null` au lieu de les afficher à `0`.
- Suite site complète (`node --test tests/*.test.mjs`, incluant inventaire sécurité `tests/api-edge-key.test.mjs`) : **1 169/1 169 PASS**
- Build Next.js production (`bun run build`) : **PASS** (3,0 s, 22/22 pages statiques, routes `/robots.txt`, `/sitemap.xml` `Revalidate: 1h`, `/api/og`, `/joueurs`, `/clubs`, `/matchs`)

### 2. Rendu SSR brut (HTML 1er octet, 1-RTT parallèle + Next Data Cache)

| Route testée | TTFB froid / chaud | Taille HTML | `<title>` dynamique | `rel="canonical"` | `og:image` | JSON-LD | `data-server-entity` | Nom réel dans HTML |
| --- | ---: | ---: | --- | --- | --- | --- | --- | --- |
| `/joueurs?id=p_2e0FPo&tab=ignored` | 1 744 ms / **35 ms** | 463 Ko | `Lamine Yamal — Stats 2026/2027 — Vega Intelligence` | `/joueurs?id=p_2e0FPo` | `/api/og?kind=player&id=p_2e0FPo&season=2026%2F2027` | `Person` | `true` | `Lamine Yamal` |
| `/clubs?id=t_41iFW3&season=2026/2027` | 1 776 ms / **35 ms** | 536 Ko | `Paris Saint-Germain FC — Analyse & stats 2026/2027 — Vega Intelligence` | `/clubs?id=t_41iFW3` | `/api/og?kind=club&id=t_41iFW3&season=2026%2F2027` | `SportsTeam` | `true` | `Paris Saint-Germain` |
| `/matchs?id=m_1LWSAq` | 496 ms / **30 ms** | 423 Ko | `Paris Saint-Germain FC 2–0 FC Lorient — Ligue 1 — Vega Intelligence` | `/matchs?id=m_1LWSAq` | `/api/og?kind=match&id=m_1LWSAq&season=2026%2F2027` | `SportsEvent` | `true` | `Paris Saint-Germain` |

### 3. Crawl SEO & Cartes Open Graph dédiées (`1200×630` paysage)
- `/robots.txt` : **HTTP 200**, autorise `/`, interdit `/api/`, `/compte`, `/connexion`, `/rapport`, `/data/`, déclare `Sitemap: https://vegasport.vercel.app/sitemap.xml`.
- `/sitemap.xml` : **HTTP 200**, **412 URLs** (12 pages annuaires/légales + 200 clubs Power Ranking + 200 joueurs Score Vega, sans `/calendrier` ni `/rapport`).
- `/api/og` (`image/png`, `Cache-Control: public, s-maxage=3600, stale-while-revalidate=86400`, inspectés visuellement) :
  - `kind=player&id=p_2e0FPo` : **1200×630**, `88 421 o` (717 ms avec téléchargement portrait)
  - `kind=club&id=t_41iFW3` : **1200×630**, `88 698 o` (**83 ms**)
  - `kind=match&id=m_1LWSAq` : **1200×630**, `93 Ko` (**88 ms**, après ajustement police noms longs + formatage `Journée 12` / `28 nov. 2026`)

### 4. Playwright Chromium (hydratation réelle bureau `1440×900` + mobile `390×844`)
- **6/6 PASS** (`player`, `club`, `match` × `desktop` / `mobile`) : `data-server-entity="true"`, `data-page-ready="true"`, **0 erreur console**, **0 erreur/warning d'hydratation React**, **0 débordement horizontal** (`scrollWidth === 1440` sur bureau et `390` sur mobile).
