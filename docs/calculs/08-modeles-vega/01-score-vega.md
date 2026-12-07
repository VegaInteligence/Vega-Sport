# Score Vega v11 — Note globale de niveau du joueur (`score-vega-v11`)

> **Objet** : attribuer une **note globale de niveau sur 100** reflétant la qualité réelle d'un joueur par 90 minutes à son poste, sur **toutes les compétitions officielles qu'il dispute** (clubs et équipes nationales).
>
> **Moteur unifié avec le Ballon d'Or v3** : **Score Vega v11** et **[Ballon d'Or v3](02-ballon-dor.md)** partagent **une seule et même implémentation du moteur football** (même ledger buts/passes/arrêts, mêmes blocs de jeu log-rate, mêmes poids des 9 postes incluant les profils buteur et latéral explosif, même courbe de traduction de championnat et même périmètre clubs + sélections).
>
> Ils ne diffèrent que par leur finalité :
> - **Score Vega v11** = *Quel est le vrai niveau actuel du joueur par 90 min ?* (fenêtre glissante $N + w_{N-1}(\varphi)\cdot(N-1)$ convergeant vers `0,3`, taux par 90 min lissé en deux vitesses contre les petits échantillons, enjeux couperets doux, filtre garbage time, a priori club léger `PSI = 5,0`, zéro trophée).
> - **Ballon d'Or v3** = *Qui a fait la meilleure saison cette année ?* (saison $N$ uniquement, volume cumulé sans lissage du ledger, pleins enjeux couperets + momentum de fin de match, `env_bonus = 0`, `60 %` Individuel + `30 %` Trophées acquis + `10 %` Fair-play).
>
> **Code de référence** : `backend/vega/level.py` (`LEVEL_VERSION = "score-vega-v11"`), servi par `/api/rankings/level` (`agg.player_level`, `agg.player_level_positions`, `agg.player_level_cells`, `agg.level_runs`).

---

## 1. Périmètre, calendrier, univers et fenêtre temporelle

- **Matchs lus** : **toutes les compétitions officielles terminées** (clubs + équipes nationales seniors : championnats, Ligue des Champions, Europa/Conference, Coupe du Monde des Clubs, coupes nationales, Coupe du Monde, Euro, Copa América, CAN, Nations League, qualifications officielles à $a_m = 1.00$). Les matchs amicaux sont exclus.
- **Clé de cycle** : tout match est rattaché à l'année sportive du **1er août $N$ au 31 juillet $N+1$** par sa **date de coup d'envoi officielle** (jamais par `competition_season_id`, afin de gérer proprement les ligues calendaires MLS/Brésil/Nordiques et les tournois quadriennaux).
- **Fenêtre glissante sans décrochage au 1er août** :
  $$w_{N-1}(\varphi) = 1.0 - 0.7\,\varphi$$
  où $\varphi \in [0, 1]$ est la fraction écoulée du cycle (poids `1,0` au 1er août → décroît continûment jusqu'à **`0,3`** en fin de saison). Évite la rupture brutale au 1er août où 3 matchs de septembre écraseraient toute une saison d'élite précédente. Les sommes suffisantes brutes $(S_N, E_N)$ et $(S_{N-1}, E_{N-1})$ sont combinées **avant** tout logarithme ou prior : $(S_N + w S_{N-1}) / (E_N + w E_{N-1} + \text{prior})$. Un joueur sans minute officielle en saison $N$ n'est pas classé.
- **Univers séparés** : football masculin (`men`) et féminin (`women`) centrés et classés indépendamment.
- **9 postes** : avant-centre (`centre_forward`), milieu offensif (`attacking_midfielder`), ailier (`winger`), milieu latéral (`wide_midfielder`), milieu central (`central_midfielder`), milieu défensif (`defensive_midfielder`), latéral (`full_back`), défenseur central (`centre_back`), gardien (`goalkeeper`).
- **Polyvalence** : chaque match est affecté à un poste déterministe (100 % des minutes et événements sans double comptage). Un joueur est jugé à son poste principal (plus grand volume de minutes physiques pondérées par $w_{N-1}$) plus tout poste secondaire atteignant **`450` minutes physiques pondérées** (`ACQUIRED_MINUTES = 450`), avec partage corrélé $\rho$ entre postes acquis. Le score affiché en tête est la moyenne pondérée par les minutes sur les postes acquis.

---

## 2. Pondération des matchs (enjeux doux, adversaire, garbage time, traduction non-annulée)

> **Règle d'or anti-annulation (P0-1)** : le poids d'importance d'un match $\omega_m$ porte **uniquement** le poids de saison, l'enjeu couperet et la force relative de l'adversaire — **jamais** `league_translation` ($\tau$). La traduction $\tau$ est appliquée **une seule fois après agrégation sur l'excès positif par compétition**, afin qu'elle ne s'annule jamais entre numérateur et dénominateur et ne pardonne jamais un niveau négatif.

$$\omega_m^{\text{SV}} = w_{\text{saison}}(m) \cdot a_m^{\text{SV}} \cdot \text{opp}_m^{\text{SV}}$$

### A. Force relative de l'adversaire ($\text{opp}_m^{\text{SV}}$)

$$\text{opp}_m^{\text{SV}} = \mathrm{clip}\!\left(1 + \frac{\text{Elo}_{\text{opp}} - \overline{\text{Elo}}_c}{2000},\; 0.90,\; 1.10\right)$$

- Mesure l'écart pré-match de l'adversaire par rapport à la moyenne de la compétition (`1,00` si Elo absent).
- Exemple : en Premier League ($\overline{\text{Elo}} \approx 1\,826$), un choc **Manchester City – Arsenal** (`Elo_opp = 1 980`) reçoit **`1,077×`**, tandis qu'un adversaire bas de tableau (`1 580`) reçoit **`0,90×`** (en plus des attentes pré-match déjà ajustées à $\Delta_{\text{Elo}}$).

### B. Intensité couperet douce ($a_m^{\text{SV}}$)

| Compétition | Poules / Saison rég. | Barrages / 1/16 | 1/8 | 1/4 | 1/2 | **Finale** |
|---|---:|---:|---:|---:|---:|---:|
| **Coupe du Monde** | `1,00×` | `1,10×` *(1/16 2026)* | `1,20×` | `1,30×` | `1,45×` | **`1,60×`** |
| **Ligue des Champions** | `1,00×` | `1,08×` *(barrages KO)* | **`1,15×`** | **`1,25×`** | **`1,35×`** | **`1,50×`** |
| **Euro / Copa América** | `1,00×` | — | `1,10×` | `1,20×` | `1,30×` | **`1,45×`** |
| **Europa League / Libertadores / CdM Clubs (32 éq.)** | `1,00×` | `1,03×` | `1,05×` | `1,10×` | `1,15×` | **`1,25×`** |
| **Conference / Nations League / CAN / Asie / Gold Cup** | `1,00×` | `1,00×` | `1,00×` | `1,05×` | `1,10×` | **`1,15×`** |
| **Coupe nationale** | `1,00×` | `1,00×` | `1,00×` | `1,00×` | `1,02×` | **`1,05×`** |
| **Championnat & qualifications** *(incl. 3e place `1,00×`)* | `1,00×` | — | — | — | — | — |

*(Classification des tours : reconnaître explicitement `Knockout round play-offs` et `stage = 'playoff'` au même rang que `1/16` pour les barrages à élimination directe — `1,08×` en LDC — tout en gardant les tours de qualification préliminaires strictement exclus à `1,00×`.)*

### C. Filtre garbage-time ($c_s^{\text{SV}}$ et exposition ajustée $\tilde t_{pm}$, via `core.shots`)

- **Match compétitif (`|écart| ≤ 2` avant le tir)** : $c_s^{\text{SV}} = \mathbf{1,00}$ (pas de bonus clutch tardif sur Score Vega).
- **Garbage time (`|écart| ≥ 3`, ex. 5-0)** : $c_s^{\text{SV}} = \mathbf{0,60}$.
- **Normalisation de couverture** : $\tilde c_s^{\text{SV}} = c_s^{\text{SV}} / \bar c^{\text{SV}}$ ($\bar c^{\text{SV}}$ = moyenne pondérée par xG de $c_s^{\text{SV}}$ sur les tirs couverts de la saison) afin de ne créer aucun biais entre compétitions avec ou sans `core.shots`.
- **Exposition cohérente au dénominateur (P0-4)** : pour qu'un match gagné 5-0 ne pénalise pas le taux par 90 min, les minutes d'exposition du ledger sont ajustées de la même fraction :
  $$\tilde t_{pm} = t_{pm} \cdot (1 - 0.4\,g_{pm})$$
  où $g_{pm}$ est la part des minutes du joueur disputées à $|\text{écart}| \ge 3$ (repli $c = 1, \tilde t = t$ si la timeline des buts de `core.shots` ne reproduit pas le score officiel).

### D. Traduction de compétition asymétrique ($\tau_{cs}$, appliquée **après** agrégation par compétition)

$$\tau(\text{elo}_{cs}) = \max\!\left(0.35,\; \exp\!\left(-\left(\frac{\max(0,\; 1780 - \text{elo}_{cs})}{340}\right)^2\right)\right)$$

- Premier League (`1 826 Elo`) → **`1,000`** · Bundesliga / LaLiga / Serie A (`~1 700–1 720`) → **`~0,946–0,962`** · Ligue 1 (`~1 682`) → **`~0,920`** · Belgique / Pays-Bas (`1 555–1 570`) → **`0,645–0,683`** · MLS (`1 521`) → **`0,557`** · Qatar / Slovaquie (`≤ 1 431,6`) → **`0,350`** (plancher).
- Pour les championnats domestiques **et les coupes nationales**, $\text{elo}_{cs}$ lit la moyenne Elo des **membres réels de la saison** du championnat national ($L_{j,s}$, voir [Elo des championnats](06-elo-championnats.md)) : un indicateur explicite `is_international` sépare les compétitions internationales des coupes nationales (ne **jamais** déduire le caractère international depuis $a_m^{\text{SV}} > 1.0$, ce qui ferait sauter le plafond domestique en demi-finale/finale de coupe nationale !). Pour les coupes continentales (LDC, Europa, CdM Clubs), $\text{elo}_{cs}$ utilise le plateau de la phase ; pour les **sélections nationales**, il applique le **[pont hybride Clubs ↔ Sélections](05-elo-clubs-et-selections.md#4-pont-déchelle-clubs--sélections-verrouillé--pour-score-vega-v11--ballon-dor-v3)** calibré sur les effectifs ($\rho_m = \max(P_E, \min(\tilde R_{\text{opp}}, 1780))$, avec $P_E = -\infty$ sur les qualifications afin qu'un `7–0` contre Saint-Marin reste au plancher `0,35` tandis qu'Espagne–France à l'Euro vaut `1,00`). L'univers féminin utilise sa propre jauge ancrée à `1 780`.
- **Application par compétition** : un joueur disputant à la fois la MLS ($\tau = 0,56$) et la Coupe du Monde ($\tau = 1,00$) voit son excès positif MLS traduit exactement à **`0,56`** et son excès positif Coupe du Monde à **`1,00`**, sans jamais pardonner un excès négatif ($\tau = 1$ si $\le 0$).

---

## 3. Moteur football unifié (Bloc 1 Ledger en deux vitesses + Bloc 2 Jeu)

### A. Bloc 1 — Ledger « Buts, Passes & Arrêts » (taux par 90 min lissé en deux vitesses)

Même définition exacte du ledger que le Ballon d'Or v3, en unités-but (chaque composante centrée par poste sur les matchs couverts ; toute composante non couverte = `0` sans pénalité ; tirs au but exclus ; CSC exclus des tirs subis par le gardien) :

- **Tirs dans le jeu (couple `(but, xG)` pondéré ensemble)** :
  $$L_{\text{shots},pm} = \sum_{s \in \text{tirs NP}} \tilde c_s^{\text{SV}} \cdot \big(0.75\,\mathbb{1}_{\text{but}_s} - 0.25\,\text{xG}_s\big)$$
  *(Repli match si `core.shots` absent : $0.75\,\text{npG} - 0.25\,\text{npxG}$ ; si `npxG` est `NULL` avec `npG` présent, imputer $0.10 \times \text{tirs}$ plutôt que payer `0,75` brut.)*
- **Passes décisives & création attendue** (au poids $c = 1$, aucun lien tireur-passeur deviné) :
  $$L_{\text{ast},pm} = 0.25\,A_{pm} + 0.30\,\text{xA}_{pm}$$
- **Penalties & événements rares** (masquage strict par terme si couverture incomplète : jamais de `pen_missed = NULL` forcé à `0`) :
  $$L_{\text{pen},pm} = (P_{pm} - Q_{pm}) + 0.55(\text{PW}_{pm} - \text{PC}_{pm}) - 0.65\,\text{OG}_{pm}$$
  avec $P = \mathrm{clip}(\text{goals} - \text{np\_goals},\; 0,\; \text{goals})$, et $Q = 0.78(P + \text{pen\_missed})$ si couvert (ou `xG − npxG` couvert sans second facteur `0,78`, masqué si incomplet).
- **Gardiens (biais xGOT soustrait à l'intérieur de la somme pondérée)** :
  $$L_{\text{GK},pm} = 0.75 \cdot \mathrm{clip}\!\left(\sum_{s \in \text{tirs cadrés}} \tilde c_s^{\text{SV}}\big(\text{xGOT}_s - \mathbb{1}_{\text{but}_s} - \hat\beta_{cs}\big),\; -3\,t_m,\; +3\,t_m\right)$$
  où $\hat\beta_{cs} = \sum_{cs}(\text{xGOT} - \text{but}) / (n_{cs} + 75)$ sur les matchs de ligue domestique.

**Lissage bayésien en deux vitesses (P0-7, spécifique à Score Vega)** : on sépare exactement $L_{\text{out}} = X + Y$ pour protéger le taux par 90 min contre les séries chanceuses de finition sans étouffer la création fiable :
- **Part processus fiable $X$** : $X = 0.50\,\text{npxG} + 0.55\,\text{xA} + 0.55(\text{PW} - \text{PC})$ (centré par **poste seul**, jamais par l'écart d'équipe $\text{Elo}_{\text{own}} - \text{Elo}_{\text{opp}}$) → prior léger **$N_X = 6$ matchs (`540 min`)**.
- **Part exécution bruitée $Y$** : $Y = 0.75(\text{npG} - \text{npxG}) + 0.25(A - \text{xA}) + (P - Q) - 0.65\,\text{OG}$ → prior fort **$N_Y = 35$ matchs (`3 150 min`)**, calibré par split-half.
- **Taux lissé par 90 min** :
  $$\hat r_{L,pr} = \frac{\sum \omega_m X^\circ_{pm}}{\sum \omega_m \tilde t_{pm} + N_X} + \frac{\sum \omega_m Y^\circ_{pm}}{\sum \omega_m \tilde t_{pm} + N_Y}$$
  *(Sur une saison pleine de 3 000+ min, un buteur conserve ~85 % de sa création $X$ et ~50 % de sa surperformance pure $Y$ ; une série chanceuse de 500 min est ramenée proprement vers la moyenne.)*
- **Gardien (prior en tirs cadrés subis)** : $\hat r_{\text{GK}} = \bar s_{\text{ref}} \cdot \frac{\sum \omega_m L_{\text{GK},pm}}{\sum \omega_m \tilde c\,\text{SoT}_{pm} + n_0}$ avec $n_0 = (13\,291 / 90)\,\bar s_{\text{ref}}$ (~`517` tirs cadrés à `3,5` SoT/90, calculé directement depuis le $\bar s_{\text{ref}}$ gelé de la référence).

### B. Bloc 2 — Jeu hors-buts (log-rate conjugué sur la fenêtre $N + w_{N-1}\cdot(N-1)$)

Chaque composante est comparée à son attente pré-match ($\Delta^* = \mathrm{clip}((\text{Elo}_{\text{own}} - \text{Elo}_{\text{opp}} + h_m)/400,\; -1.5,\; +1.5)$ sur l'Elo natif, niveau de ligue — plus rythme de passes adverse et défense à 3 pour la défense) sur les sommes pondérées par $\omega_m^{\text{SV}}$ (sans $\tau$ !), puis standardisée par `(poste, bloc, composante)` avec dés-atténuation Empirical Bayes ($\tau_c = \sqrt{\mathrm{Var}(r_c)/\max(\bar k_c, 0.05)}$), z-score composante borné `±4,0`, lissage corrélé inter-postes (`shrunk`), et bloc final borné **`±3,0 SD`** (**`±2,0 SD`** pour la défense, identique au Ballon d'Or v3) :

- **Volume** : $r_c = \log\!\big((X_\omega + \alpha) / (H_\omega + \alpha)\big)$ · **Conditionnel** : $r_c = (M_\omega - H_{m,\omega}) / (T_\omega + \alpha)$.
- **Composition des blocs de jeu** :
  - **Progression (`progression`)** :
    - *Standard* : `progressive_passes` (`30 %`), `passes_into_final_third` (`25 %`), `progressive_carries` (`25 %`), `dribbles_succeeded / total` (`20 %`).
    - *Latéraux (`FB` — profil Nuno Mendes / Hakimi)* : **`progressive_carries` (`35 %`)**, **`dribbles_succeeded` en volume (`20 %`)**, `passes_into_final_third` (`20 %`), `progressive_passes` (`15 %`), **`touches_opp_box` (`10 %`)**.
  - **Défense (`defence`)** : 9 indicateurs à poids égaux (`tackles`, `interceptions`, `recoveries`, `clearances`, `shot_blocks`, `duels_won/attempted`, `aerials_won/total`, `−dribbled_past`, `−errors_led_to_goal`).
  - **Rétention (`retention`)** : `accurate_passes / total` (`50 %`), `−dispossessed` (`25 %`), `touches` (`25 %`).
  - **Gardiens secondaires** : `distribution` (`accurate_passes` 50 %, `long_balls_accurate` 50 %), `aerial` (`high_claims` 70 %, `punches` 30 %), `depth` (`sweeper_actions` 100 %). **Si un bloc secondaire est absent, il est imputé à `0,0` sans jamais re-scaler le poids des arrêts de `60 %` à `100 %`** (préserve un écart-type strictement identique entre gardiens couverts et non couverts).

### C. Grille complète des 9 postes & parité exacte des écarts-types (P0-5 / P0-6)

| Poste | Bloc 1 — Ledger ($\pi_{r,L}$) | Progression ($\pi_{r,\text{prg}}$) | Défense ($\pi_{r,\text{def}}$) | Rétention ($\pi_{r,\text{ret}}$) |
|---|---:|---:|---:|---:|
| **Avant-centre (`CF`)** | **`80 %`** | `10 %` | `5 %` | `5 %` |
| **Ailier (`W`)** | **`80 %`** | `10 %` | `5 %` | `5 %` |
| **Milieu offensif (`AM`)** | **`55 %`** | `25 %` | `10 %` | `10 %` |
| **Milieu latéral (`WM`)** | **`55 %`** | `20 %` | `12,5 %` | `12,5 %` |
| **Latéral (`FB`)** | **`35 %`** | **`30 %`** | **`25 %`** | **`10 %`** |
| **Milieu central (`CM`)** | **`35 %`** | `25 %` | `20 %` | `20 %` |
| **Milieu défensif (`DM`)** | **`20 %`** | `20 %` | `40 %` | `20 %` |
| **Défenseur central (`CB`)** | **`10 %`** | `15 %` | `55 %` | `20 %` |
| **Gardien (`GK`)** | **`60 %`** *(arrêts `xGOT`)* | `20 %` relance | `10 %` aérien | `10 %` profondeur |

Pour chaque poste $r$, on combine le ledger standardisé par son écart-type de référence $h_r^{\text{SV}}$ avec les blocs de jeu, puis on divise par l'écart-type composite $\sqrt{w_r^\top R_r w_r}$ mesuré sur l'année finie de référence :
$$Q_{pr} = \frac{9.1}{\sqrt{w_r^\top R_r w_r}} \left[\pi_{r,L}\,\frac{\hat r_{L,pr}}{h_r^{\text{SV}}} + \sum_b \pi_{rb}\,B_{prb}\right]$$

- **Effet clé** : supprime le biais structurel de **`+9 points`** en faveur des avant-centres (`√Σw² = 0,81` vs `0,51` pour les milieux centraux) — les **9 postes partagent exactement la même dispersion de `9,1` Elo/SD** avant traduction de compétition $\tau_{cs}$ !
- Après recentrage par poste, on applique la traduction asymétrique $\tau_{cs}$ sur l'excès positif par compétition (jamais sur le négatif), puis on agrège sur les postes acquis pour obtenir `blocks_p`.

---

## 4. A priori club allégé, titularisation et sélections nationales

1. **Éligibilité & sélections nationales** : `linked`, `club_prior`, `start_share` et la couverture gardien (`≥ 50 %` de minutes couvertes en `goals_prevented`) s'appuient sur les matchs de club. Les matchs de sélection nationale alimentent pleinement `blocks_p` (avec leur vrai Elo de plateau international). Un joueur qui ne dispute que des matchs de sélection (club hors ligue mesurée) reste non classé (score calculé, `club_p = 0`, `starts_p = 0`).
2. **Contexte club allégé (`PSI = 5,0`)**, pondéré par la fraction de minutes en club $f_{\text{club},p} = M_{\text{club}} / M_{\text{total}}$ :
   $$\text{club}_p = f_{\text{club},p} \cdot 5.0 \cdot \Big(\text{league\_c} + w(\text{league\_c}, \text{dom\_c}) \cdot \text{dom\_c}\Big)$$
   - Dominance positive ($\text{dom\_c} > 0$) gâtée linéairement de **`0,25`** ($\text{league\_elo} \le 1400$) à **`0,85`** ($\text{league\_elo} \ge 1700$). Dominance négative toujours à **`0,85`**.
3. **A priori de titularisation (`start_share_prior`)** :
   $$\text{starts}_p = f_{\text{club},p} \cdot \mathrm{clip}\!\left(2.0 \cdot \big(\Phi^{-1}(\mathrm{clip}(\text{share}_p,\; 0.05,\; 0.95)) - \bar z_{\text{poste}}\big),\; -2.5,\; +2.5\right)$$
   Centré par poste (`0,0` si inconnu).

---

## 5. Niveau total, conversion sur 100 et invariants de test

$$\text{level}_p = \text{blocks}_p + \text{starts}_p + \text{club}_p, \qquad \text{Score Vega}_p = \frac{100}{1 + 10^{-(\text{level}_p - \text{SCORE\_ANCHOR}) / \text{SCALE}}}$$

- **Calibration gelée** : `SCORE_ANCHOR = 0.0`, et `SCALE` calibré une fois sur le backtest `v11` (pour que `P99_ref ↦ ~90/100`, puis gelé avec les références `μ_r, h_r, R_r`) afin qu'un score de `75/100` conserve exactement la même signification d'une saison à l'autre.
- **Tests bloquants obligatoires** :
  1. Même ligne statistique en MLS vs Premier League ⇒ ratio d'excès positif exactement égal à **`0,56`** quel que soit le nombre de minutes (zéro annulation de $\tau$).
  2. $\mathbb{E}[L_{\text{shots}}] = 0.50\,\tilde c\,\text{xG}$ dans chaque état de score pour un finisseur moyen.
  3. Écart-type de `blocks` égal entre les 9 postes à **`±2 %`** près (zéro biais attaquant).
  4. Gardiens avec et sans stats secondaires ⇒ même écart-type (imputation `0,0`, zéro re-scaling `60 → 100 %`).
  5. Transition au 1er août ($w_{N-1}(\varphi) = 1 - 0.7\varphi$) : aucun décrochage supérieur à `1` point entre le 31 juillet et le 1er août.
