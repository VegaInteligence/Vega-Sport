## Power Ranking Next (`power-ranking-v9`, `score-vega-v12`, `vega-award-v4`) & Maquette UI `/power-ranking` | 7 décembre 2026 | branche `feat/power-ranking-v9-v12`

- **Objectif & périmètre** (empilée sur `feat/score-vega-v11@d8691049b7` / PR #458, worktree isolé) : corriger les biais structurels mesurés en production sur les classements Clubs (`power-ranking-v8`), Championnats (`/api/rankings/leagues`), Joueurs (`score-vega-v11`) et Ballon d'Or (`vega-award-v3`), sans migration SQL destructive, et préparer la maquette interactive bureau + téléphone pour l'évolution UI `/power-ranking` avant toute implémentation frontend (`AGENTS.md` Frontend design approval). Coordination Linear MCP indisponible (jeton lié à `Inception_technology1`, non `Vega Inteligence`).
- **Modes de défaillance & TDD rouge-avant-code** : [FAILURE_MODES_POWER_RANKING_V9_V12_V4.md](docs/FAILURE_MODES_POWER_RANKING_V9_V12_V4.md) (`PR9-1`..`PR9-4`, `V12-1`..`V12-3`, `AW4-1`..`AW4-2`) et `backend/tests/test_power_v9_level_v12_award_v4.py` (**9/9 ROUGE** avant code → **9/9 VERT** après implémentation).
- **Briques implémentées** :
  - **Clubs v9 (`power.py`, `power-ranking-v9`)** : Elo hybride zéro-somme Résultat (65 %) + xG (35 %) avec facteur d'écart de buts logarithmique amorti (`club_margin_factor`, anti-farming favoris), régression inter-saison vers l'ancre de ligue (`SEASON_REGRESSION = 0.25`), décomposition `club_attack_defence_form` (Attaque / Défense ajustées adversaire + Forme xGDiff/5 matchs + Δ 30j), exclusion stricte des coupes nationales (`is_non_league_competition` : Taca da Liga, Coppa Italia, etc.) de `agg.league_levels` et `/api/rankings/leagues`.
  - **Joueurs v12 (`level.py`, `score-vega-v12`)** : impact collectif régularisé on-off (`team_xg_impact`, `prior = 1800 min`, poids défense CB 45 % / DM 30 % / FB 30 % / CM 20 % / attaquants 0 %) pour revaloriser les défenseurs positionnels sans casser les identités de bloc ; pondération par qualité de match (`match_quality_weight` enjeux × Elo adverse × amortissement blowout ≥ 4 buts) sur `components` ; lissage d'héritage inter-saison par disponibilité courante (`availability_prev_weight`, ancre `1200 min`) ; décorrélation du bloc `creation` (`xa` 45 %, `big_chances_created` 20 %, `chances_created` 20 %, `assist_execution = assists - xa` 15 % avec `EXECUTION_ALPHA_XA = 6.0`).
  - **Ballon d'Or v4 (`award.py`, `vega-award-v4`)** : connexion du critère collectif en cours de saison (`0 < progress < 1`) aux probabilités Monte Carlo `agg.season_projection_places` (`√progress × Σ P(r)·LEAGUE_RANKS[r]`, repli exact sur classement final à `progress = 1.0`) ; Fair Play asymétrique borné (`fair_play_score` : `+0.50..0.58` en bonus léger de départage, pénalité disciplinaire jusqu'à `0.15` sur cartons rouges).
- **Validation** ([EVIDENCE.md](docs/audits/2026-12-07/preuves/power-ranking-v9-v12-v4/EVIDENCE.md)) : **202/202 tests Python non-DB PASS** (`288` total, `86` PG18-skippés exécutés en CI GitHub), `py_compile` OK, `tests/frontend-v10-cutover.test.mjs` 5/5 PASS ; backtest synthétique Clubs `v8 → v9` : Brier `0.15645 → 0.15579` (`+0.42 %`) et corrélation force réelle `r = 0.8764 → 0.9304` (`+0.0541`).
- **Maquette UI (attente validation design)** : `docs/maquettes/power-ranking-next.html` (bureau 1280 px + téléphone 375 px, onglets Clubs · Joueurs · Nations · Championnats, filtres Ligue / Âge / Nationalité / Poste + recherche directe, Δ 30j + Attaque/Défense/Forme, décomposition transparente du score au clic). **Aucune modification frontend tant que la maquette n'est pas validée explicitement.**
- **Prochaine action** : pousser `feat/power-ranking-v9-v12`, ouvrir la PR (empilée sur PR #458), suivre CI PG18 + PR #458, et recueillir le feu vert design sur la maquette `/power-ranking`.

---

## Score Vega v11 (`score-vega-v11`) & Award v3 (`vega-award-v3`) | 6 décembre 2026 | branche `feat/score-vega-v11`

- **Objectif & périmètre** (rebasée sur `origin/main@5ba2887174`, worktree isolé) : ajouter proprement au-dessus de la PR #434 (`score-vega-v10.1` / `vega-award-v2.1`) les briques statistiques manquantes qui laissaient 6 joueurs de ligues mineures dans le Top 10 Ballon d'Or live (Union SG #3, Twente #5, Dunajská Streda Slovaquie #6, Lech Poznań #7, LASK #9, Al Sadd Qatar #10) et le gardien mono-stat Verbruggen #6 en `/power-ranking`, tout en préservant 100 % des acquis de la PR #434 (réparation Opta, centrage biais xGOT, `keeper_scale`, `PSI = 10.0` uniforme, `start_share_prior` centré par poste, `prematch_ctx` 2-features, tri déterministe, arrondi JSONB). Coordination Linear MCP non disponible (accès refusé sur l'espace Vega Inteligence).
- **Modes de défaillance & TDD rouge-avant-code** : [FAILURE_MODES_SCORE_V11_AND_AWARD_V3.md](docs/FAILURE_MODES_SCORE_V11_AND_AWARD_V3.md) (`V11-1`..`V11-4`, `AW3-1`) et `backend/tests/test_score_v11_and_award_v3.py` (5/5 rouge sur `v10.1/v2.1` → 5/5 vert après implémentation).
- **Briques ajoutées** :
  - `V11-1` : `dom_club_weight(league_c)` modulée par la force de la ligue (`0.25` ≤ 1400 Elo → `0.85` ≥ 1700 Elo ; dominance négative toujours à `0.85`) avec `PSI = 10.0` uniforme conservé.
  - `V11-2` : facteur de traduction de ligue asymétrique `league_translation(league_c) ∈ [0.55, 1.00]` sur `blocks > 0`.
  - `V11-3` : désatténuation Empirical Bayes $\tau = \sqrt{\mathrm{Var}(\text{raw}) / \mathbb{E}[k_c]}$, poids exacts $k_c$ (dont `finishing_execution` sur `npxg`), garde-fou composante `±4.0`, `BLOCK_BOUND = 3.0`.
  - `V11-4` : modèle gardien multi-blocs (`shot_stopping` 60 % centré xGOT + `distribution` 20 % + `aerial` 10 % + `depth` 10 %) combiné à `keeper_scale`.
  - `AW3-1` (`award.py`, `vega-award-v3`) : `env_elo` incluant la dominance modulée, traduction de ligue `league_translation(league_c)` sur le VOR individuel positif, plafond anti-glitch GK `±3.0/90` et garde-fou `x/sd` par match (`±10.0`, `±8.0` défense).
- **Validation** ([EVIDENCE.md](docs/audits/2026-12-06/preuves/score-vega-v11/EVIDENCE.md)) : **81/81 tests Python non-DB PASS** (dont l'intégralité des tests unitaires PR #434 `test_ranking_calibration`, `test_level`, `test_award`, `test_phase1_v10_and_award_v2`, `test_score_v11_and_award_v3` ; 2 tests PG18 skippés localement faute de DSN), `evaluate_level.py` OK, `py_compile` OK, `tests/frontend-v10-cutover.test.mjs` 5/5 PASS.
- **Prochaine action** : pousser `feat/score-vega-v11` (`--force-with-lease`), ouvrir la PR vers `main`, vérifier CI PG18 + revue Codex avant fusion.

---

## CloudWatch alert severity tiering | 6–7 décembre 2026 | branche `feat/gh459-alerts-severity-tiering`

- **Objectif & issues** : GitHub `VegaInteligence/Vega-Sport#459` / PR `#460` (suivi de `#450` / PR `#455` / `VI-232`). Coordination Linear `Vega Inteligence` non effectuée via MCP (connecteur lié à `Inception_technology1`), vérifiée via GitHub `#450` / `#455`.
- **Décisions validées par l'utilisateur (6 déc.)** :
  - **Critique (27 alarmes : 25 dans `alerts.yaml` + 2 dans `alerts-edge.yaml`)** : conservent `AlarmActions: [!Ref Topic]` et `OKActions: [!Ref Topic]` (`ALARM` + `OK` par e-mail via `vega-v2-alerts`). Contrat fail-closed : toute nouvelle alarme est critique par défaut (prévention VI-33).
  - **Warning (9 alarmes dans `alerts.yaml`)** : `vega-v2-api-p95`, `vega-v2-api-route-5xx`, `vega-v2-api-copies`, `vega-v2-db-high-swap`, `vega-v2-db-cpu-credits`, `vega-v2-db-cpu-surplus`, `vega-v2-worker-score-lag`, `vega-v2-worker-provider-deferrals`, `vega-v2-live-stale-feed` — **dashboard CloudWatch uniquement** (omission propre de `AlarmActions`/`OKActions`, zéro e-mail, mention `warning — dashboard only` dans `AlarmDescription`).
  - **Dashboard CloudWatch `vega-v2`** : scindé en deux widgets distincts **Critical alarms (email)** et **Warning alarms (dashboard only)** couvrant exhaustivement les 34 alarmes `us-east-2` sur les 16 combinaisons de paramètres conditionnels.
  - Zéro nouveau droit IAM, zéro renommage d'ID logique ou `AlarmName`, déployable en autonome via `components=alerts`.
- **Preuve & validation** : [EVIDENCE.md](docs/audits/2026-12-06/preuves/gh459-alerts-severity-tiering/EVIDENCE.md) (`FM-ST-1`..`FM-ST-7`, RED `24 failures` avant édition YAML → GREEN `86/86` suites ciblées, `185/185` sur les 11 suites infra/déploiement/CI, `cfn-lint` 0 erreur / 0 warning sur `us-east-2` et `us-east-1`). Rebasée sur `origin/main@0122b3999b` le 7 déc.
- **Prochaine action** : merger PR `#460` dès validation CI + feu vert utilisateur, puis déclencher `Deploy` (`components=alerts`) et vérifier les alarmes en prod.

---

# WORKLOG — GH #457 / VI-233 : Refonte mobile des pages de détail (Phase 3/3)

- **Goal**: sur téléphone (`≤ 640 px`), unifier les 5 pages de détail (Match, Club, Joueur, Compétition, Nation) avec des en-têtes plein cadre (en conservant l'ombre radiale à la couleur de l'équipe validée par le propriétaire le 2026-12-06) et des onglets soulignés collants opaques (`top: var(--header-h)`). Bureau (`≥ 641 px`) strictement inchangé.
- **Issue**: `GH #457` / `VI-233` (`In Progress`), branche `feat/gh457-mobile-detail-pages` (worktree `Vega-Sport-gh457`).
- **Design approuvé**: maquette interactive `docs/maquettes/mobile-phase3-fiches.html` & `docs/maquettes/mobile-phase3-avant-apres.png`, validée le 2026-12-06 avec la demande explicite de garder l'ombre radiale à la couleur de l'équipe (`--team-tint` sur Club/Nation, teinte `--home`/`--away` sur Match).
- **Key decisions**:
  - Barre du haut (`.topbar.is-detail`): fond solide scellé jusqu'à `var(--header-h)` (`::before`) pour empêcher tout débordement visuel derrière les onglets collants ; bornes asymétriques de `.topbar-title` (1–2 actions centrées, 3 actions alignées à gauche sur Joueur pour afficher « Lamine Yamal » sans troncature) ; `data-phone-anchor` dans `SiteHeader.jsx` pour n'afficher le score condensé sur Match (`Deportivo 1–5 Barcelona`) qu'une fois `.scoreboard-main` passé sous la barre.
  - Onglets collants opaques unifiés (`position: sticky; top: var(--header-h); background: var(--bg); z-index: 25; height: 36 px`) sur `.match-view-tabs`, `.team-page .research-tabs`, `.players-page .player-main > .research-tabs`, et `.competitions-page .edition-head--page .edition-tools` (`.edition-head--page { display: contents; }` sur téléphone ; `.players-tabs-row .research-tabs` de l'index `/joueurs/` reste inline).
  - Match : `.thread`/`.threadLoading` masqués, sélecteur de journée centré conservé + inversion sombre des logos Ligue 1 / PL / UCL, `.scoreboard-venue` masqué sur téléphone sans point médian orphelin, `.match-kpis` sur une ligne (`55 px`), teinte `--home`/`--away` conservée.
  - Club & Nation : `.team-hero` plein cadre remontant derrière la barre du haut avec teinte radiale `--team-tint`, grille 3×2 en filets hairline (`315 px` Club, `319 px` Nation), pastilles `V/N/D` carrées (`3 px`).
  - Joueur : `.player-page-stack` (`display: contents` sur bureau, flex `order` sur téléphone pour placer l'identité avant les filtres), `.player-head` plein cadre (`64×64`), `.player-bar` en wrap propre (`height: auto`, préfixe « Période » masqué), `.peers` et `.floating` masqués, 5e tuile KPI pleine largeur.
  - Compétition : `.edition-bar > .settings-picker { flex: none; }` (`2026/2027` et `Champions League` entiers) et `.edition-tools` pleine largeur `375 px`.
- **Progress**: rebasé sur `origin/main@49ac9826` (PR #454, #462, #435 et #453 fusionnées). Red-first `mobile-detail-pages.e2e.mjs` (2/9) → vert **9/9 PASS** (`P3-X1: []`), régressions mobiles **75/75 PASS** (`mobile-app-shell` 23/23, `mobile-density` 26/26, `mobile-matches-day` 17/17), gardes mécaniques/LOT1C **32/32 PASS**, budgets **4/4 PASS** (CSS `138 969 / 163 840 o`, max CSS `22 577 / 32 768 o`, max JS `102 771 / 112 640 o`, JS total `1 299 951 / 1 310 720 o`), Prettier 100 % conforme.
- **Next action**: pousser `feat/gh457-mobile-detail-pages`, ouvrir la PR (`Fixes #457`), valider CI + Codex, fusionner et nettoyer.

---

# WORKLOG — GH #436 / VI-224 : onglet Matchs par jour (phase 2/3)

- **Goal**: sur téléphone (≤ 640 px), l'onglet Matchs (`/matchs/`, `CalendarPage.jsx`) devient la liste du jour d'une app. Bureau inchangé.
  - titre « Matchs » ;
  - bandeau des jours et filtres Tous · En direct · Mes matchs collés sous la barre du haut ;
  - groupes par compétition repliables (nombre de matchs, chevron vers la compétition) ;
  - lignes aérées comme avant, avec la barre colorée victoire / nul / défaite et ses % (retour du 2026-12-06).
- **Issue**: `GH #436` / `VI-224` (In Progress, bloquée par VI-219). Branche `feat/gh436-mobile-matches-day`, partie de `feat/gh422-mobile-app-shell` (#435), worktree `Vega-Sport-gh436`.
- **Coordination**: Linear revérifié le 2026-12-06 avant l'implémentation : aucune autre issue active ne touche `CalendarPage.jsx` (VI-223 / #432 : `MatchdaySchedule.jsx`, `match-nav.js`).
- **Maquette v1** (2026-12-06) : lignes compactes de 64 px, sans barre de chances. Retour du propriétaire : « je trouve ça trop compact ta version et aussi j'aimais bien avant avec les couleurs des % de victoire défaite et nul ». Abandonnée.
- **Maquette v2 validée le 2026-12-06 : variante A** (« Variant A »), `docs/maquettes/mobile-matchs-avant-apres.png`. La ligne garde sa mise en page (équipes l'une sous l'autre, heure ou score en pastille à droite, ~116 px) et sa barre ; les % prennent la couleur de la barre. Variante B (heure à gauche) écartée. GH #436 et VI-224 mis à jour (critères « 64 px » et « −35 % » retirés).
- **Key decisions**:
  - Titre : `h1[data-phone-title="Matchs"]` dessiné par `::before` sur téléphone, « Calendrier » reste le texte de la page (bureau, tests, robots) ; la barre du haut lit `data-phone-title` (`SiteHeader.jsx`).
  - Filtres : groupe `.calendar-filters` dans `.calendar-side` ; sur bureau `display: contents` et Tous/En direct masqués, donc la rangée d'avant (semaine, Aujourd'hui, Mes matchs) ne change pas ; sur téléphone la pastille « En direct » de l'en-tête du jour est masquée.
  - Replis : `useSyncExternalStore` sur `sessionStorage` `vega:calendar-folded` (instantané serveur vide, donc hydratation propre) ; bouton `aria-expanded` dont le `::before` couvre l'en-tête, chevron-lien au-dessus. Sur bureau les replis sont ignorés.
  - Bandeau collant `top: var(--header-h)`.
  - **Jours du bandeau sans nombres sur téléphone** (propriétaire, 2026-12-06, sur la build verte : « enlève ces nombres du calendrier ») : jours de 44 px ; le nombre reste dans le nom accessible ; le bureau garde ses nombres. GH #436 et VI-224 mis à jour.
  - **Point rouge direct (M11/M11b/M11c) & écussons (M12)** : point rouge `4×4 px` (`.calendar-day-live`) affiché sous la date sur téléphone pour tout jour avec du direct (masqué sur bureau, `, En direct` dans `aria-label`) ; `weekEntries` (toute la semaine visible) alimente à la fois `useClock` (Codex rev 1 P2) et `liveCandidateIds` `/live/scores` (Codex rev 2 P2 `4817201170`, `M11c`) ; `.calendar-crest` et `.calendar-group-logo` passés à `var(--media-24)` (`24×24 px`, échelle `AGENTS.md`, Codex rev 1 P1).
- **Défaut existant relevé (hors périmètre)** : React #418 (hydratation) sur `/matchs/?day=…` traité dans `GH #439` / `VI-225` (PR #454). L'E2E le liste à part (X1) et vérifie que le jour rendu par le serveur s'hydrate sans erreur (X2).
- **Progress**: PR #453 ouverte et tous les constats Codex rev 1 + rev 2 traités (P1 `.calendar-group-logo` `24×24`, P2 horloge semaine entière + abonnement `/live/scores` semaine entière `weekEntries`).
  - **E2E** `tests/e2e/mobile-matches-day.e2e.mjs` : `m11c-red` 16/17 → vert **17/17 PASS**.
  - **M9** (contraste des %) : corrigé par `#a35f0c` en thème clair (5:1).
  - **Bureau** : 0 pixel de différence à 1280 px (`liveDots: 0`, nombres conservés).
  - **Suites existantes** : coque **19/19**, densité **25/25**, `navbar` **19/19**.
  - **Unitaires** : **1 399/1 401** (les 2 échecs viennent de l'espace dans le chemin local `Coding Project`, comme sur `main`).
  - **Budgets** : **4/4 PASS** (CSS `137 231 / 163 840 o`, max CSS `21 815 / 32 768 o`, max JS `101 289 / 112 640 o`, JS total `1 283 171 / 1 310 720 o`).
  - **WebKit** : OK.
  - **Preuves** : `docs/audits/2026-12-06/preuves/gh436-mobile-matches-day/EVIDENCE.md`.
- **Next action**: rebaser sur `main` après merge de PR #435, pousser le correctif `M11c`, répondre/résoudre le fil Codex `4817201170`, puis fusionner une fois la CI 100 % verte.

---

# WORKLOG — GH #422 / VI-219 : coque « app » téléphone (phase 1)

- **Goal**: sur téléphone (≤ 640 px), faire du site une application web : barre d'onglets en verre liquide (Accueil · Matchs · Compétitions · Équipes · Joueurs), barre du haut avec retour, titre compact et actions, mémoire par onglet, segments pour les sections à plusieurs pages. Bureau inchangé.
- **Issue**: `GH #422` / `VI-219` (In Progress), branche `feat/gh422-mobile-app-shell` (worktree `Vega-Sport-gh422`).
- **Design approuvé**: prototype `docs/maquettes/mobile-app-a-b.html` (« A + idées de B »), verre liquide validé le 2026-12-06 (« Oui, le verre »). Phases 2 (onglet Matchs par jour) et 3 (fiches à grand en-tête) hors périmètre.
- **Key decisions**:
  - Onglet actif : une page racine allume son onglet ; une fiche reste dans l'onglet d'où on l'a ouverte ; retour/avant du navigateur → l'onglet où elle a été montrée ; entrée directe externe sur une fiche → sa propre section sans écraser la mémoire de l'onglet précédent (`services/tab-memory.js`, `sessionStorage` `vega:tabs`).
  - Compatibilité Power Ranking bureau (PR #448 / VI-229) : le bureau garde les 6 menus de `navigation.js` (`Power Ranking` dédié), et le téléphone mappe `/power-ranking/` sur l'onglet `Joueurs` avec les 3 segments `Tous · Power Ranking · Ballon d'Or`.
  - Détection des fiches par `routeEntitySegment(usePathname())` + query lue dans un `SearchWatcher` sous `Suspense` (sinon le prérendu statique échoue).
  - Verre de la barre du haut sur `::before` (un `backdrop-filter` sur l'élément casserait les enfants `fixed`) ; feuille de recherche en portail sur `body`.
  - Réfraction des bords seulement sur Chromium (≥ 4 Go) ; Safari/iPhone : flou + reflets. Mouvement réduit et transparence réduite respectés.
  - Bouton calendrier du haut retiré ; recherche en pastille en haut. Liens « retour » internes des fiches match/club/nation/joueur masqués sur téléphone (le bouton retour du haut les remplace).
  - Débordement horizontal préexistant de l'accueil à 375 px (`.home-stack` en colonne qui revient à la ligne → 404 px) corrigé : `flex-wrap: nowrap` sur téléphone.
- **Progress**: phase 1 + densité + tous les correctifs revue Codex PR #435 (rev 1–3 : `--media-40`, `pageIdentity` trail, external deep-link ownership, keyboard focus minimized bar, `M7c` per-history-slot ownership, `D6b` explicit active sort column, `M9d` standings-only club detail classification + `ClubsPage` `useStaticQuery`).

---

## CI : isolation frontend/backend, push `main` par zone, suite `panna` et rééquilibrage des shards | 6 décembre 2026 | branche `perf/gh461-ci-zone-isolation`

- **Objectif & issues** : GitHub `VegaInteligence/Vega-Sport#461` · Linear `VI-235` (statut `In Progress`, worktree `Vega-Sport-gh461`, base `origin/main@23291970`).
  - Éliminer les 12–23 min (14–15 jobs, 55–65 runner-min) sur les PR/merges purement frontend, empêcher les PR backend de lancer `Site tests and build`, et ramener les runs backend de 17–20 min à ~4–5,5 min.
- **Direction validée par l'utilisateur (2026-12-06)** :
  1. Isolation bidirectionnelle frontend ↔ backend dans `backend/ci/changed_suites.py` (suppression de la liste blanche `SITE_ONLY` au profit du graphe exact des dépendances `Dockerfile.dockerignore` + imports JS/JSON, `TESTS["site"]` borné à `tests/*.test.mjs` + `tests/support/*.mjs`, garde sur noms nus dans `named_by()`, découplage `MatchNav.jsx` dans `test_image_identity.py` / `test_deploy_flow.py`, exclusion de `durations.json` de `EVERYTHING`).
  2. `push` sur `main` par zone via `backend/ci/main_base.py` (diff depuis le dernier ancêtre premier-parent `main` vérifié vert GH196-c, repli fail-closed `--full` sur erreur/force-push/`workflow_dispatch`), avec `deploy.yml`/`check_deploy_ci.py` fail-closed.
  3. Découpage de la suite `panna` (`panna-1..4`, ~67 % du temps Python) hors de `python` (`python-1..3`), ajout des 5 gros modules Panna E2E à `UNIT_BY_METHOD`, et rafraîchissement complet de `durations.json`.
- **Modes de défaillance** : [ci-zone-isolation-failure-modes.md](docs/audits/2026-12-06/ci-zone-isolation-failure-modes.md) (`FM-CI-1`..`FM-CI-7`).
- **Validation** ([EVIDENCE.md](docs/audits/2026-12-06/preuves/gh461-ci-zone-isolation/EVIDENCE.md)) : RED baseline (`65 failures`) → GREEN (`157/157` + `27/27` suites CI/deploy/infra/panna-static PASS), 4/4 scénarios E2E du vrai script bash `ci.yml` (`main_base.py` + `changed_suites.py`) PASS, replay CLI des 10 derniers PRs/pushs vérifié, équilibrage 477/477 unités (`python-1..3` 183s, `panna-1..4` 280s, `deploy-1..4` 227s, `api-1..2` 116s, `max/mean = 1.000`).
- **Prochaine action** : commiter, pousser `perf/gh461-ci-zone-isolation`, ouvrir la PR (`Fixes #461`) et vérifier l'exécution complète de la CI GitHub (17 jobs).

---

# WORKLOG — GH #443 / VI-228 : hydratation de `/competitions`, `/nations` et `/power-ranking` (React #418)

- **Goal** : éliminer les erreurs d'hydratation React #418 sur les routes statiques `/competitions`, `/nations` et `/power-ranking` dans Chromium, WebKit et toutes les langues.
- **Issue** : `GH #443` / `VI-228` (In Progress). Branche `fix/directory-hydration-418`, empilée sur `fix/matchs-hydration-418` (PR #454 / `GH #439`), worktree `Vega-Sport-matchs418`.
- **Key decisions** :
  - Table statique `src/i18n/region-names.js` générée par `dashboard/scripts/region-names.mjs` (280 régions × 8 langues, noms courts pour HK/MO/PS), utilisée par `formatRegionName` (`engine.js`) et `national-flags.js` au lieu d'`Intl.DisplayNames`.
  - `CompetitionsPage.jsx`, `NationsPage.jsx` et `PowerRankingPage.jsx` (`useUrlState`) lisent la query via `useStaticQuery(useSearchParams())`.
  - `PowerRankingUI.jsx` et `PowerRankingPage.jsx` passent `locale` issu de `useI18n()` à `number(value, digits, locale)` pour éviter tout écart SSR/client en `en`/`de`/`it`/`pt`/`ru` (`N3`, `P5`).
- **Progress** : validé (`directory-hydration.e2e.mjs` **13/13 PASS**, `matchs-hydration.e2e.mjs` **10/10 PASS**, `power-ranking-nations-nav.e2e.mjs` **8/8 PASS** avec `preExistingVi228Count: 0`, unitaires **1 399/1 401**, budgets **4/4 PASS** : CSS `134 729 / 163 840 o`, max CSS `21 687 / 32 768 o`, max JS `97 321 / 112 640 o`, JS total `1 288 630 / 1 310 720 o`). Preuves : `docs/audits/2026-12-06/preuves/gh443-directory-hydration/EVIDENCE.md`.

---

# WORKLOG — GH #439 / VI-225 : hydratation de `/matchs` (React #418)

- **Goal** : `/matchs` s'hydrate sans erreur, quelles que soient la query de l'adresse et l'horloge du visiteur. ISR conservé.
- **Issue** : `GH #439` / `VI-225` (In Progress). Branche `fix/matchs-hydration-418`, rebasée sur `origin/main@5447dd56`, worktree `Vega-Sport-matchs418`. Défaut relevé pendant VI-224.
- **Cause** : la page est `force-static` (ISR 300 s). Son HTML est rendu sans query (`useSearchParams()` vide côté serveur) et à l'heure de génération. Le client hydratait avec la vraie query (`day`, `week`, `tab`, `league`, `focus`, `season`) et `Date.now()`.
- **Key decisions** :
  - `StaticRenderContext` (`src/hooks/useStaticRender.js`) posé par `renderDirectoryRoute` via `Providers` (`renderedAt = bootstrap.createdAt ?? Date.now()`).
  - `useStaticQuery(useSearchParams())` utilisé dans `FootballProvider`, `DataProviders`, `MatchesPage` et `CalendarPage`.
  - Horloge du calendrier initialisée à `renderedAt` pendant l'hydratation, puis `Date.now()` au montage ; `useLiveScores` attend la fin de l'hydratation (`H9`).
  - Harnais des tests de composants (`tests/support/render-component.mjs`) résout `useStaticRender.js` vers le vrai module.
- **Progress** : rebasé sur `origin/main@5447dd56`, validé (`matchs-hydration.e2e.mjs` **10/10 PASS**, unitaires **1 399/1 401**, budgets **4/4 PASS** : CSS `134 729 / 163 840 o`, max CSS `21 687 / 32 768 o`, max JS `97 280 / 112 640 o`, JS total `1 277 386 / 1 310 720 o`), commité et PR ouverte (`Fixes #439`). Preuves : `docs/audits/2026-12-06/preuves/gh439-matchs-hydration/EVIDENCE.md`.

---

## CloudWatch anti-flap & live freshness tuning | 6 décembre 2026 | branche `fix/gh450-alerts-anti-flap`

- **Objectif & issues** : GitHub `VegaInteligence/Vega-Sport#450` · Linear `VI-232` (statut `In Progress`, lié à `VI-195`).
  - Stopper les ~115 e-mails d'alerte AWS SNS reçus les 5–6 déc. (`vega-v2-live-stale-feed` 46, `vega-v2-api-p95` 34, `vega-v2-api-route-5xx` 28, `vega-v2-api-5xx` 4 + échos `vega-v2-worker-score-lag` 8) tout en préservant la détection des vrais incidents.
- **Décisions clés** :
  - `vega-v2-live-stale-feed` : `Period: 60`, `5/5`, `Maximum > 300 s` (replay 7 j live : `46 -> 2` ; 0 faux positif samedi/dimanche, stall réel du 4 déc. détecté en 5 min).
  - Élimination systémique du flapping modulo-5 sur les 14 alarmes multi-périodes `Period: 300` non-heartbeat (`alerts.yaml` + `alerts-edge.yaml`) en fenêtres glissantes uniques `1/1` (`600/900/1800 s`) avec statistiques résistantes aux pics d'une minute (`Sum`, `Average`, `p90`/`p95`, `INSIGHT_RULE_METRIC` — jamais `Maximum`/`Minimum` sur `Period >= 600`).
  - Preuve & tests-first : [EVIDENCE.md](docs/audits/2026-12-06/preuves/gh450-alerts-anti-flap/EVIDENCE.md) (`FM-1`..`FM-10`, RED `28 failures` avant édition YAML).
- **Prochaine action** : valider tests GREEN + `cfn-lint`, ouvrir PR (`Fixes #450`), résoudre les retours Codex/CI, merger, déployer `components=alerts` (`us-east-2` & `us-east-1`) et vérifier live dans CloudWatch.

---

## Power Ranking (navbar + onglet Nations) & refonte `/nations/` | 6 décembre 2026 | branche `feat/gh445-power-ranking-nations-nav`

- **Objectif & issues** : GitHub `VegaInteligence/Vega-Sport#445` · Linear `VI-229` (statut `In Progress`).
  1. Aligner `/nations/` (`NationIndex`) sur le design Power Ranking Club (Top 3 + tableau plein cadre, même grammaire `vercel.com/design.md`, profils nationaux `/nations/?id=...` inchangés).
  2. Ajouter l'onglet **Nations** dans `/power-ranking/` (ordre `Clubs · Joueurs · Nations`, défaut `Clubs`, rétrocompatibilité `?role=` → `Joueurs`).
  3. Ajouter l'entrée de premier niveau **Power Ranking** dans la navbar avec menu survol **Clubs · Joueurs · Nations** et retirer le doublon dans **Joueurs**.
- **Maquette & décisions clés** :
  - Skill `https://vercel.com/design.md` (`v2.3.0`) + `vercel-brand.css` synchronisés sous `~/.agents/skills/vercel-brand-guidelines/`.
  - Maquette interactive `docs/maquettes/power-ranking-nations-navbar.html` validée explicitement par l'utilisateur (« envoie »).
  - Composants partagés extraits dans `dashboard/frontend/src/components/PowerRankingUI.jsx` (`RankingScore`, `RankingTopThree`, `NationCrest`, `NationRecord`, `NationsRankingView`, seuil élite uniforme `NATION_ELITE_ELO = 2050`, cellules nom nation en `<th scope="row">` pour l'accessibilité et la compatibilité `nation-page.e2e.mjs` `S2`).
  - Suppression des paragraphes `.card-note` au profit d'un compteur discret dans l'en-tête de carte, alignement numérique à droite sur tous les `th`/`td`, badges `V/N/D` carrés (`border-radius: 0`), et `min-width: 0` sous 640 px pour afficher `Rang · Sélection · Elo Vega` ensemble sur mobile 390 px.
  - Aucune modification des fichiers appartenant aux chantiers parallèles (`VI-228` `national-flags.js`, `VI-219`/`VI-224` shell mobile).
- **Validation** ([EVIDENCE.md](docs/audits/2026-12-06/preuves/gh445-power-ranking-nations-nav/EVIDENCE.md)) :
  - Tests ciblés : **42/42 PASS** ; suite complète `node --test tests/*.test.mjs` : **1 373/1 375 PASS** (2 échecs locaux préexistants liés à l'espace dans le répertoire `Coding Project`).
  - Build Next.js : **167/167 pages** en 3,1 s ; **4/4 budgets CI verts** (CSS `128,6/160 KiB`, max CSS `21,2/32 KiB`, max JS `73,3/110 KiB`, JS total `1 227,5/1 280 KiB`).
  - E2E Playwright : `power-ranking-nations-nav.e2e.mjs` **8/8 PASS**, `navbar.e2e.mjs` **20/20 PASS**, `nation-page.e2e.mjs` **31/32 PASS** (seul `X1` préexistant `VI-228`), `header.e2e.mjs` **35/37 PASS** (tous les contrôles `.topbar` passent ; 2 échecs `sideways` à 641/660 px causés par `a.card.home-number` sur `/`).
- **Prochaine action** : commiter sur `feat/gh445-power-ranking-nations-nav` (`Fixes #445`), synchroniser le commentaire de validation sur `VI-229`, puis pousser / ouvrir la PR selon instruction utilisateur.

---

## Optimisations site (Lots 1–4) | 5–6 décembre 2026 | branche `perf/site-optimizations`

- **Objectif & périmètre** (rebasée sur `origin/main@952231b20a`, worktree isolé `/home/romai/.gemini/antigravity/brain/5fcd7b0e-c53c-41f3-baa4-3885a67ca7b0/scratch/wt`, zéro modification du checkout principal) : livrer les 4 lots d'optimisations frontend/SSR/sécurité/i18n/brand-readiness sans régression visuelle ni rupture de contrat API/URL. Coordination Linear non effectuée via MCP (serveur connecté à un autre espace de travail, accès refusé).
- **Modes de défaillance & tests rouge-avant-code** : [site-optimizations-failure-modes.md](docs/audits/2026-12-05/site-optimizations-failure-modes.md) (`OPT-1A`..`OPT-3C`, `tests/site-optimizations-lots-1-2-3.test.mjs` 10/10 PASS) et [site-optimizations-lot4-failure-modes.md](docs/audits/2026-12-05/site-optimizations-lot4-failure-modes.md) (`OPT-4A`..`OPT-4F`, `tests/site-optimizations-lot4.test.mjs` 6/6 PASS).
- **Implémentation** :
  - **Lot 1 (Perf & Sécurité)** : formateurs purs `src/i18n/formatters.js` (`OPT-1A`) ; découpage CSS par route (`national-flags.css`, `competition-selector.css`, `research.css`, `match-analysis.css`, `player-performance.css` lazy **0 Ko** au chargement initial) (`OPT-1B`) ; `priority` LCP (`OPT-1C`) ; garde SSRF `src/server/safe-card-image.js` + `CSP_ENFORCE=1` optionnel (`OPT-1D`).
  - **Lot 2 (Fluidité INP & i18n/fuseau)** : 3 sous-contextes mémoïsés `FootballContext.jsx` + `instantEmptySeason` (`OPT-2A`) ; `activeLocale()` + `useVisitorTimeZone()` (`OPT-2B`) ; branchement `preferences.homePriority` (`OPT-2C`).
  - **Lot 3 (SSR+ISR, Sitemap & Brand Config)** : SSR+ISR (`force-static`, `revalidate = 300`) sur 6 répertoires (`/power-ranking`, `/classement-joueurs`, `/competitions`, `/nations`, `/matchs`, `/archives`) (`OPT-3A`) ; `/sitemap.xml` enrichi (`OPT-3B`) ; `src/brand-config.js` + JSON-LD/Twitter localisés (`OPT-3C`).
  - **Lot 4 (Isolation i18n, Hooks, SSR 8/8, Manifest & CSS global)** : `public/i18n/details/fr.json` (2 329 clés) + suppression `import("./details-fr.js")` dans `details-registry.js` + migration des 12 derniers composants formateurs vers `formatters.js` (`OPT-4A`, 0 Ko `details-fr.js` sur `/power-ranking`, `/classement-joueurs`, `/matchs`, `/archives`, `/clubs`, `/joueurs`) ; `refreshManifest`/`setPlayer` stables dans `FootballDataContext` + migration de 64 composants/vues vers `useFootballData()`/`useFootballFilters()` + propagation des sous-contextes dans `ClubsPage`/`PlayersPage` (`OPT-4B`) ; SSR+ISR sur `/clubs` et `/joueurs` (8/8 répertoires complets) + lecture bootstrap synchrone sur `ClubsPage` + `<Suspense>` resserré dans `PlayerWorkspace` (`OPT-4C`) ; `app/manifest.js` dynamique piloté par `brand-config.js` + redirection 308 `/site.webmanifest` → `/manifest.webmanifest` + suppression `public/site.webmanifest` (`OPT-4D`) ; extraction de `src/club-profile.css`, `src/reports.css` et `/* Lineups and events */` → `src/match-analysis.css` (`styles.css` −16,0 Ko brut, plus gros chunk CSS 23,4 → 21,1 Ko gz) (`OPT-4E`) ; `decoding="async"` sur `ApiImage.jsx` (`OPT-4F`).
- **Validation** ([EVIDENCE.md](docs/audits/2026-12-05/preuves/site-optimizations-lots-1-2-3/EVIDENCE.md)) : **1 307 / 1 307 tests Node PASS** (Node v24.18.0), build Next.js **167/167 pages** et 4/4 budgets CI verts (`CSS gz 127,9 Ko / 160`, `max CSS 21,1 Ko / 32`, `max JS 73,1 Ko / 110`, `total JS 1 215,0 Ko / 1 280`), E2E **22/22 HTTP/SSR + 9/9 Chromium headless PASS** (0 erreur page/console/hydratation, captures `clubs-desktop.png` et `joueurs-desktop.png` vérifiées). *Non exécuté localement* : les 8 tests `tests/react-runtime.mjs` nécessitant le binaire Linux `bun`.
- **Prochaine action** : branche poussée sur `origin/perf/site-optimizations` ; suivi CI GitHub (dont les 8 tests `bun`). Restent volontairement hors lot car décisions produit/infra distinctes : bascule `CSP_ENFORCE=1` après observation live de `/api/csp-report`, URLs publiques `/en/...` (`hreflang`) / slugs SEO, et `srcSet` multi-résolutions backend.

# WORKLOG — GH #418 / VI-218

- **Goal**: Prevent and surgically repair cross-provider exact same-day match duplicates (`PN-109`, 6 prod pairs in MLS / Liga MX / Liga Profesional) and same-provider mid-season team-key splits (`PN-110`, Serie B Italia `LR Vicenza` `813`/`t_3ve04n` vs `Vicenza` `13539`/`t_0oRsTk`, 27 overlapping fixtures), then deploy AWS + Vercel prod, run guarded `--dry-run` → apply Fargate repairs, and verify live production end-to-end.
- **Issue**: `GH #418` / `VI-218` (In Progress)
- **Key decisions**:
  - Completed dual adversarial code review (**Claude Fable 5.2 High** + **Codex Astra 6.2 High**) on Round-1 and resolved ALL 22 verified findings in Round-2:
    - Hoisted `_KEYED_MATCH_TABLES`, `_load_core_match_table_cols`, and `_find_fk_table_conflict` to module scope in `reconcile.py`.
    - Fixed `Store._has_identity_review` (initialized in `Store.__init__`, zero `_cache_get("meta", ...)`) and `ops.identity_review.candidate_entity_ids` column + pending-only conflict guard.
    - Tightened `SAME_PROVIDER_TEAM_SPLIT` (incremental fixture tracking + 3-day window + all-score-phase unplayed ghost evidence + tie suppression) and `CROSS_PROVIDER_DUPLICATE_MATCH` (includes `moved` + verified `core.provider_ids` bindings + fixed `item["fx"]` review label).
    - Added `ignore_pre_match=True` to `_find_played_fact_mids` so pre-match h2h/forecast lineups on unplayed ghosts never block or misclassify `rotate_team_key`, and discarded ghost pre-match tables before keyed merge.
    - Unified `rotate_team_key` Beat 1 + Beat 2 into ONE atomic Postgres transaction with Store-aligned lock order (`fixture_ed` → `core.matches` → `core.teams` → `ops.provider_links` incl. `extra_dup_pl` → `ops.reep_links`), rolling back completely if `merged_ov != len(overlap_specs)`, plus post-commit Beat-3 recovery if `dup.merged_into == canon_id` with 0 remaining dup matches.
    - Replaced pre-lock destructive forecast move/delete with non-destructive `INSERT ... ON CONFLICT (match_id) DO NOTHING` + explicit non-autocommit commit + Step B `allow_loser_forecasts` verification + `ON DELETE CASCADE`.
    - Preserved dated `core.entity_names` (`valid_from`/`valid_to`), newer `as_of` on `core.standings_official`, coalesced non-match team payloads, closed pending `ops.identity_review` rows (`status='linked'`), rekeyed retained `agg.*` rows (`player_match_grades.team_id` preserving `first_z`, `round_teams`, `player_power*`, etc.), purged rebuildable `agg.*` tables, and audited 0 residual `dup_id` references across all `agg.*`.
    - Enforced strict 1-to-1 `parse_match_pair_specs`, `round_id` validation on `explicit_match_pair`, per-pair locked `loser_is_opta_only` gating of `adopt_opta_date`, `keep_src` on unplayed `explicit_match_pair`, `_can_delete_agg(require_grade_write=True)`, `AGG_NOT_INSPECTED` dry-run guard, and `_drain_fixture_agg_pending` `incomplete` propagation.
  - Zero overlap with `#186`, `VI-210`, `VI-214`, `VI-215`.
- **Progress**:
  - Track 1 (`GH #417` / `VI-217`, PR `#420`) merged to `main` (`54383be9`) with 17/17 CI checks green and Linear `VI-217` marked Done.
  - Track 2 (`GH #418` / `VI-218`) Round-2 fixes applied and unit-verified locally.
- **Next action**: Run targeted Round-2 self-audit + Python tests, commit & open PR for `GH #418`, verify all PG18 CI suites green, squash-merge to `main`, trigger AWS `deploy.yml`, execute guarded Fargate `--dry-run` → apply repairs, and verify live production end-to-end.
