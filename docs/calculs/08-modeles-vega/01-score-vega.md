# Score Vega v11 — Note globale de niveau du joueur (`score-vega-v11`)

> **Objet** : attribuer une **note globale de niveau sur 100** reflétant la qualité réelle d'un joueur par 90 minutes à son poste, sur **toutes les compétitions officielles qu'il dispute** (clubs et équipes nationales).
>
> **Moteur unifié avec le Ballon d'Or v3** : **Score Vega v11** et **[Ballon d'Or v3](02-ballon-dor.md)** partagent **une seule et même implémentation du moteur football** (même ledger buts/passes/arrêts, mêmes blocs de jeu log-rate, mêmes poids des 9 postes incluant les profils buteur et latéral explosif, même courbe de traduction de championnat et même périmètre clubs + sélections).
>
> Ils ne diffèrent que par leur finalité :
> - **Score Vega v11** = *Quel est le vrai niveau actuel du joueur par 90 min ?* (fenêtre glissante continue sur 24 mois à décroissance exponentielle $H = 240$ jours, taux par 90 min lissé en deux vitesses contre les petits échantillons, enjeux couperets doux, filtre garbage time, a priori club léger `PSI = 5,0`, zéro trophée).
> - **Ballon d'Or v3** = *Qui a fait la meilleure saison cette année ?* (saison $N$ uniquement, volume cumulé sans lissage du ledger, pleins enjeux couperets + momentum de fin de match, `env_bonus = 0`, `60 %` Individuel + `30 %` Trophées acquis + `10 %` Fair-play).
>
> **Code de référence** : `backend/vega/level.py` (`LEVEL_VERSION = "score-vega-v11"`), servi par `/api/rankings/level` (`agg.player_level`, `agg.player_level_positions`, `agg.player_level_cells`, `agg.level_runs`).

---

## 1. Périmètre, calendrier, univers et fenêtre temporelle

- **Matchs lus** : **toutes les compétitions officielles terminées** (clubs + équipes nationales seniors : championnats, Ligue des Champions, Europa/Conference, Coupe du Monde des Clubs, coupes nationales, Coupe du Monde, Euro, Copa América, CAN, Nations League, qualifications officielles à $a_m = 1.00$). Les matchs amicaux sont exclus.
- **Fenêtre glissante continue sans aucune rupture au 1er août** *(corrige la chute nocturne `0,3 → 0,0` et le classement vide du 1er août)* :
  - Chaque match d'ancienneté $d_m \in [0, 730]$ jours (mesurée à la date de coup d'envoi officielle) reçoit un poids exponentiel lisse de demi-vie **$H = 240$ jours** avec amortisseur cosinus continu entre `545` et `730` jours :
    $$w_{\text{temps}}(m) = 2^{-d_m / 240} \cdot \begin{cases} 1 & d_m \le 545 \\ \tfrac{1}{2}\big(1 + \cos(\pi\,(d_m - 545)/185)\big) & 545 < d_m < 730 \\ 0 & d_m \ge 730 \end{cases}$$
    *(Poids exacts : `0 j = 1,000` · `90 j = 0,771` · `180 j = 0,595` · `365 j = 0,348` · `545 j = 0,207` · `730 j = 0,000`. L'écart entre le 31 juillet et le 1er août vaut **`< 0,02` pt** au lieu de `−6,4` pts, et les ligues calendaires MLS / Brasileirão / Nordiques sont traitées exactement comme les ligues européennes. Date d'ancre : date UTC courante pour la saison en cours, ancre figée au **31 juillet $N+1$** pour toute saison archivée afin de préserver un historique déterministe.)*
  - Les sommes suffisantes brutes pondérées par $w_{\text{temps}}(m)$ sont cumulées **avant** tout logarithme ou prior. **Éligibilité glissante** : un joueur est classé dès qu'il compte au moins **`450` minutes officielles sur les 365 derniers jours glissants** (aucun classement vide au 1er août ; un joueur blessé toute l'année s'efface progressivement).
- **Univers séparés** : football masculin (`men`) et féminin (`women`) centrés et classés indépendamment.
- **9 postes** : avant-centre (`centre_forward`), milieu offensif (`attacking_midfielder`), ailier (`winger`), milieu latéral (`wide_midfielder`), milieu central (`central_midfielder`), milieu défensif (`defensive_midfielder`), latéral (`full_back`), défenseur central (`centre_back`), gardien (`goalkeeper`).
- **Polyvalence** : chaque match est affecté à un poste déterministe (100 % des minutes et événements sans double comptage). Un joueur est jugé à son poste principal (plus grand volume de minutes pondérées par $w_{\text{temps}}$) plus tout poste secondaire atteignant **`450` minutes pondérées** (`ACQUIRED_MINUTES = 450`), avec partage corrélé $\rho$ entre postes acquis. Le score affiché en tête est la moyenne pondérée par les minutes sur les postes acquis.

---

## 2. Pondération des matchs (enjeux doux, adversaire, garbage time, traduction non-annulée)

> **Règle d'or anti-annulation (P0-1)** : le poids d'importance d'un match $\omega_m$ porte **uniquement** le poids de saison, l'enjeu couperet et la force relative de l'adversaire — **jamais** `league_translation` ($\tau$). La traduction $\tau$ est appliquée **une seule fois après agrégation par groupe de traduction (à dénominateur de lissage partagé) sur l'excès positif uniquement**, afin qu'elle ne s'annule jamais entre numérateur et dénominateur, ne crée aucun double lissage multi-compétitions et ne pardonne jamais un niveau négatif.

$$\omega_m^{\text{SV}} = w_{\text{temps}}(m) \cdot a_m^{\text{SV}} \cdot \text{opp}_m^{\text{SV}}$$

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

### C. Filtre garbage-time ($c_s^{\text{SV}}$ brut et exposition ajustée $\tilde t_{pm}$, via `core.shots` + `core.match_events`)

- **Match compétitif (`|écart| ≤ 2` avant le tir)** : $c_s^{\text{SV}} = \mathbf{1,00}$ (pas de bonus clutch tardif sur Score Vega).
- **Garbage time (`|écart| ≥ 3`, ex. 5-0)** : $c_s^{\text{SV}} = \mathbf{0,60}$.
- **Pas de division par $\bar c^{\text{SV}}$ dans un modèle de taux (fix double normalisation)** : à la différence du volume cumulé du Ballon d'Or (`02`), Score Vega divise déjà les tirs par l'exposition ajustée $\tilde t_{pm}$. Utiliser **$c_s^{\text{SV}}$ brut** au numérateur avec $\tilde t_{pm}$ au dénominateur garantit une invariance exacte ($\frac{(1 - 0.4 g)\lambda t}{(1 - 0.4 g) t} \equiv \lambda$) et **0,0 % de biais** entre compétitions couvertes ou non couvertes par `core.shots`.
- **Exposition cohérente au dénominateur (P0-4)** : pour les **termes tirs, arrêts et passes décisives officielles pondérés par $c^{\text{SV}}$ uniquement**, les minutes d'exposition sont ajustées de la même fraction :
  $$\tilde t_{pm} = t_{pm} \cdot (1 - 0.4\,g_{pm})$$
  où $g_{pm}$ est la part des minutes effectives du joueur disputées à $|\text{écart}| \ge 3$. Les termes non-événementiels du Ledger (`xA` dans $X$, `PW`, `PC`, `P − Q`, `OG`, qui restent au poids `c = 1`) conservent le **dénominateur plein $t_{pm}$** afin que le garbage time ne gonfle jamais les taux de création.
- **Contrat de timeline BDD** : $g_{pm}$ croise `core.shots` et `core.match_events` (buts, CSC, entrées/sorties de remplaçants, cartons rouges), triés strictement par `(period_order, minute, coalesce(minute_added, 0), shot_no / seq)` afin que `45+3'` ne passe jamais après `46'`. Si la timeline reconstituée ne reproduit pas exactement le score officiel (hors tirs au but), repli propre à $c_s^{\text{SV}} = 1,00$ et $\tilde t_{pm} = t_{pm}$.

### D. Traduction de compétition asymétrique ($\tau_g$, appliquée **après** décomposition à dénominateur partagé)

$$\tau(\text{elo}) = \max\!\left(0.35,\; \exp\!\left(-\left(\frac{\max(0,\; 1780 - \text{elo})}{340}\right)^2\right)\right)$$

- **Repères indicatifs** *(exemples post-hotfix `v4.1`, voir [Elo des championnats](06-elo-championnats.md))* : Premier League (`1 826 Elo`) → **`1,000`** · Bundesliga / LaLiga / Serie A (`~1 710–1 770`) → **`~0,958–0,999`** · Ligue 1 (`~1 682`) → **`0,920`** · Belgique / Pays-Bas (`1 555–1 570`) → **`0,645–0,683`** · MLS (`1 521`) → **`0,560`** · Qatar / Slovaquie (`≤ 1 431,6`) → **`0,350`** (plancher).
- **Source d'Elo & prérequis BDD (`is_international`)** :
  - **Championnats domestiques & coupes nationales** : en championnat, $\text{elo}$ lit la moyenne Elo des **membres réels de la saison** ($L_{j,s}$, [Elo des championnats](06-elo-championnats.md)). Une colonne explicite **`is_international`** (migration additive sur `core.competitions`, `kind` pouvant être `NULL`) sépare strictement les compétitions internationales des coupes nationales : ne **jamais** déduire le caractère international depuis $a_m^{\text{SV}} > 1.0$. En **coupe nationale**, afin qu'un tour contre un club amateur/inférieur (ex. *PSG – Les Herbiers*, *City – club de D4*) ne reçoive jamais le niveau de 1re division tout en conservant le plafond domestique en finale de petite ligue, on applique :
    $$\rho_m^{\text{coupe nat.}} = \min\!\big(L_{j,s},\; \text{Elo}_{\text{opp}} + 150\big)$$
    *(adversaire amateur non classé = `1 200` Elo $\Rightarrow \rho_m = 1\,350 \Rightarrow \tau = \mathbf{0,350}$ ; choc PSG–OM `1 750` $\Rightarrow L_{j,s} = 1\,682 \Rightarrow \tau = \mathbf{0,920}$ ; finale de coupe dans une ligue à `1 400` Elo $\Rightarrow$ reste plafonnée à **`0,350`** !)*
  - **Coupes continentales / CdM des Clubs** : plateau gelé $P_E$ borné face aux adversaires très hétérogènes via $\rho_m = \min\!\big(1780,\; \max(\text{Elo}_{\text{opp}},\; \min(P_E,\; \text{Elo}_{\text{opp}} + 150))\big)$ (un choc Real–Bayern vaut `1,00`, tandis qu'un match contre un club amateur/océanien à `1 250` Elo en CdM des Clubs retombe proprement au plancher `0,35`).
  - **Sélections nationales** : **[pont hybride Clubs ↔ Sélections](05-elo-clubs-et-selections.md#4-pont-déchelle-clubs--sélections-verrouillé--pour-score-vega-v11--ballon-dor-v3)** calibré sur les effectifs ($\rho_m = \min(1780,\; \max(\tilde R_{\text{opp}},\; \min(P_E,\; \tilde R_{\text{opp}} + 150)))$ sur tournois finaux et $P_E = -\infty$ sur qualifications afin qu'un `7–0` contre Saint-Marin reste au plancher `0,35` tandis qu'Espagne–France à l'Euro vaut `1,00`). L'univers féminin utilise sa propre jauge ancrée à `1 780`.
- **Groupes de traduction $g$ (anti-bruit & compatibilité qualifications)** : pour éviter le biais concave de Jensen sur les micro-échantillons (2–3 matchs de coupe) et gérer la variation match-à-match de $\tau_m$ en qualifications, les matchs sont regroupés par **groupe de traduction $g$** : (i) championnat domestique + coupes nationales du même pays (même $\tau_{j,s}$), (ii) chaque coupe continentale / tournoi final homogène (strates de plateau), (iii) qualifications internationales et affiches très hétérogènes regroupées en 3 bandes de $\tau_m$ (`[0,35; 0,55[`, `[0,55; 0,85[`, `[0,85; 1,00]`) pondérées à leur moyenne d'exposition $\bar\tau_g$. Un joueur disputant la MLS ($\tau = 0,560$) et la Coupe du Monde ($\tau = 1,000$) voit son excès positif MLS traduit exactement à **`0,560`** et son excès positif Coupe du Monde à **`1,000`**, sans jamais pardonner un excès négatif ($\tau = 1$ si $\le 0$).

---

## 3. Moteur football unifié (Bloc 1 Ledger en deux vitesses + Bloc 2 Jeu)

### A. Bloc 1 — Ledger « Buts, Passes & Arrêts » (taux par 90 min lissé en deux vitesses)

Même définition exacte du ledger que le Ballon d'Or v3, en unités-but (chaque composante centrée par poste sur les matchs couverts ; toute composante non couverte = `0` sans pénalité ; tirs au but exclus ; CSC exclus des tirs subis par le gardien) :

- **Tirs dans le jeu (couple positif-monotone `(but, xG)` pondéré au poids brut $c_s^{\text{SV}}$)** :
  $$L_{\text{shots},pm} = \sum_{s \in \text{tirs NP}} c_s^{\text{SV}} \cdot \big(0.50\,\mathbb{1}_{\text{but}_s} + 0.10\,\text{xG}_s\big)$$
  *(Strictement croissant en $\text{xG}$ et en buts — supprime le paradoxe de `0.75 npG − 0.25 npxG` qui sanctionnait à `-0,45` un attaquant se créant `1,80 xG` sans marquer face à un joueur invisible à `0,00`. Repli match si `core.shots` absent : $0.50\,\text{npG} + 0.10\,\text{npxG}$ ; si `npxG` est `NULL` avec `npG` présent, imputer $0.10 \times \text{tirs}$.)*
- **Passes décisives officielles & création attendue** (passes décisives pondérées par $c_g^{\text{SV}}$ directement via `core.match_events.related_player_id` sur `event_type = 'goal'` — zéro estimation de passeur, repli `1,0` si `events != 'ok'` ; `xA` au poids `1,0`) :
  $$L_{\text{ast},pm} = 0.25 \sum_{g \in \text{assists}} c_g^{\text{SV}} + 0.30\,\text{xA}_{pm}$$
- **Penalties & événements rares** (masquage strict par terme si couverture incomplète : jamais de `pen_missed = NULL` forcé à `0`) :
  $$L_{\text{pen},pm} = (P_{pm} - Q_{pm}) + 0.55(\text{PW}_{pm} - \text{PC}_{pm}) - 0.65\,\text{OG}_{pm}$$
  avec $P = \mathrm{clip}(\text{goals} - \text{np\_goals},\; 0,\; \text{goals})$, et $Q = 0.78(P + \text{pen\_missed})$ si couvert (ou `xG − npxG` couvert sans second facteur `0,78`, masqué si incomplet).
- **Gardiens (biais xGOT soustrait à l'intérieur de la somme pondérée, borne $\pm 3\sqrt{t_m}$ unifiée avec [Note du match v2](04-note-du-match.md))** :
  $$L_{\text{GK},pm} = 0.75 \cdot \mathrm{clip}\!\left(\sum_{s \in \text{tirs cadrés}} c_s^{\text{SV}}\big(\text{xGOT}_s - \mathbb{1}_{\text{but}_s} - \hat\beta_{cs}\big),\; -3\sqrt{t_m},\; +3\sqrt{t_m}\right)$$
  où $\hat\beta_{cs} = \sum_{cs}(\text{xGOT} - \text{but}) / (n_{cs} + 75)$ sur les matchs de ligue domestique, seuls les CSC encaissés **pendant la présence sur le terrain** de ce gardien ($\text{OG}_{\text{on\_pitch}}$) sont exclus, et un penalty en jeu (`situation = 'penalty'`) sans `xgot` renseigné prend le repli explicite **`xgot_s = 0,78`** (évite de facturer `-0,75` au lieu de `-0,17` sur un penalty encaissé).

**Lissage bayésien en deux vitesses (P0-7, spécifique à Score Vega)** : on sépare exactement $L_{\text{out}} = (X_{\text{shots}} + X_{\text{other}}) + (Y_{\text{ev}} + Y_{\text{other}})$ pour protéger le taux par 90 min contre les séries chanceuses de finition sans étouffer la création fiable ni biaiser les termes non-événementiels :
- **Part processus fiable $X$** : $X_{\text{shots}} = 0.60\sum_s c_s^{\text{SV}}\text{npxG}_s$ (dénominateur $\tilde t_{pm}$) et $X_{\text{other}} = 0.55\,\text{xA} + 0.55(\text{PW} - \text{PC})$ (dénominateur $t_{pm}$), centrés par **`(poste, Elo_opp − Ē_c, 𝟙_sub)` — adversaire seul + indicateur entrant $\gamma_k \mathbb{1}_{\text{sub}}$ issu de [Note du match v2](04-note-du-match.md), JAMAIS sur $\text{Elo}_{\text{own}}$** *(et à terme sur la force défensive adverse $D_{\text{opp}}$ dès validation de la décomposition Attaque/Défense [Elo v2 §2.B](05-elo-clubs-et-selections.md#2-elo-des-clubs-club-elo-v1--protocole-candidat-v2) : supprime à la fois la pénalité de phase KO LDC/CdM et l'inflation `+20 %` par 90 min des super-subs !)* → prior léger **$N_X = 6$ matchs (`540 min`)**.
- **Part exécution bruitée $Y$** : $Y_{\text{ev}} = 0.50\sum_s c_s^{\text{SV}}(\mathbb{1}_{\text{but}_s} - \text{xG}_s) + 0.25\big(\sum_g c_g^{\text{SV}} A_g - (1 - 0.4 g_{pm})\,\text{xA}_{pm}\big)$ (dénominateur $\tilde t_{pm}$, espérance rigoureusement nulle dans chaque état de score !) et $Y_{\text{other}} = (P - Q) - 0.65\,\text{OG}$ (dénominateur $t_{pm}$) → prior fort **$N_Y = 35$ matchs (`3 150 min`)**, calibré par split-half.
- **Taux lissé par 90 min et décomposition exacte par groupe de traduction $g$ (dénominateurs globaux partagés)** :
  $$\hat r_{L,pr,g} = \frac{\sum_{m \in g} \omega_m X^\circ_{\text{shots},pm}}{\sum_{\forall m} \omega_m \tilde t_{pm} + N_X} + \frac{\sum_{m \in g} \omega_m X^\circ_{\text{other},pm}}{\sum_{\forall m} \omega_m t_{pm} + N_X} + \frac{\sum_{m \in g} \omega_m Y^\circ_{\text{ev},pm}}{\sum_{\forall m} \omega_m \tilde t_{pm} + N_Y} + \frac{\sum_{m \in g} \omega_m Y^\circ_{\text{other},pm}}{\sum_{\forall m} \omega_m t_{pm} + N_Y}$$
  *(Propriétés exactes : (i) $\sum_g \hat r_{L,pr,g} \equiv \hat r_{L,pr}$ identiquement — **zéro double lissage** même sur 4 compétitions ; (ii) lorsque $g_{pm} = 0$, $\tilde t_{pm} = t_{pm}$ et $X + Y \equiv (0.50\,\text{npG} + 0.10\,\text{npxG}) + (0.25\,A + 0.30\,\text{xA}) + L_{\text{pen}}$ exactement ; (iii) sur une saison pleine de 3 000+ min, un buteur conserve ~85 % de sa création $X$ et ~50 % de sa surperformance pure $Y$.)*
- **Gardien (prior en information de Fisher pondérée $\sum c_s^{\text{SV}} p_s(1 - p_s)$ — supprime le biais `1,95×` contre les gardiens de grands clubs sans biais de garbage time)** :
  $$\hat r_{\text{GK},g} = \bar v_{90,\text{ref}} \cdot \frac{\sum_{m \in g} \omega_m L_{\text{GK},pm}}{\sum_{\forall m} \omega_m V_{\text{GK},pm} + v_0}, \qquad V_{\text{GK},pm} = \sum_{s \in \text{tirs cadrés}} c_s^{\text{SV}}\,p_s(1 - p_s),\quad p_s = \mathrm{clip}(\text{xGOT}_s,\; 0.02,\; 0.98)$$
  *(En paramétrisation log-odds de compétence gardien, $\mathbb{E}[\text{xGOT}_s - \mathbb{1}_{\text{but}_s}] \approx \theta\,p_s(1 - p_s)$ et $\mathrm{Var} = p_s(1 - p_s)$ : un face-à-face à `0,50 xGOT` porte `8,6×` plus d'information statistique qu'une frappe lointaine à `0,03 xGOT`. Remplace le comptage brut `SoT` / `n_0 = 517` qui sur-rétrécissait de `1,95×` un gardien d'élite type Courtois/Alisson face à un gardien de bas de tableau, pour ramener ce ratio à `~1,21×`. Prior $v_0$ calibré empiriquement en unités de variance par split-half — ordre de grandeur `45–65` unités de variance, $\bar v_{90,\text{ref}} \approx 0,56$ ; repli $V_{\text{GK},pm} = \bar v_{\text{shot}}\,\text{SoT}_{pm}$ avec $\bar v_{\text{shot}} \approx 0,16$ lorsque `core.shots` est absent.)*

### B. Bloc 2 — Jeu hors-buts (log-rate conjugué sur la fenêtre glissante continue)

Chaque composante est comparée à son attente pré-match ($\Delta^* = \mathrm{clip}((\text{Elo}_{\text{own}} - \text{Elo}_{\text{opp}} + h_m)/400,\; -1.5,\; +1.5)$ sur l'Elo natif, indicateur remplaçant $\gamma_k \mathbb{1}_{\text{sub}}$, niveau de ligue — plus rythme de passes adverse et défense à 3 pour la défense) sur les sommes pondérées par $\omega_m^{\text{SV}}$ (sans $\tau$ !), puis standardisée par `(poste, bloc, composante)` avec dés-atténuation Empirical Bayes ($\tau_c = \sqrt{\mathrm{Var}(r_c)/\max(\bar k_c, 0.05)}$), z-score composante borné `±4,0`, lissage corrélé inter-postes (`shrunk`), et **compression douce symétrique `softcap(2,5 ; 4,0)`** appliquée **de façon identique à tous les blocs** (`progression`, `defence`, `retention`, blocs GK et Ledger standardisé) :
$$\mathrm{softcap}(x;\, t=2.5,\, M=4.0) = \begin{cases} x & |x| \le t \\ \operatorname{sign}(x)\left(t + (M - t)\tanh\!\dfrac{|x| - t}{M - t}\right) & |x| > t \end{cases}$$
*(Strictement linéaire `1:1` sur `[-2,5 ; +2,5]` et $C^1$-lisse vers `±4,0` au-delà : supprime le plafond de verre à `±2,0 SD` sur `defence` qui bridait un `CB` générationnel type Van Dijk/Saliba à `2,78 SD` contre `3,63 SD` pour un `CF`, tout en contenant proprement les glitches extrêmes.)*

- **Volume** : $r_c = \log\!\big((X_\omega + \alpha) / (H_\omega + \alpha)\big)$ · **Conditionnel** : $r_c = (M_\omega - H_{m,\omega}) / (T_\omega + \alpha)$.
- **Décomposition exacte par groupe de traduction $g$ (zéro singularité, zéro double lissage)** :
  - *Volume* : avec $z = (X_\omega - H_\omega)/(H_\omega + \alpha)$ et la fonction analytique $\phi(z) = \log(1 + z)/z$ pour $|z| > 10^{-6}$ (et $1 - z/2 + z^2/3$ sinon), on attribue à chaque groupe $g$ :
    $$r_{c,g} = \phi(z)\cdot\frac{X_{\omega,g} - H_{\omega,g}}{H_\omega + \alpha}$$
    *(Identité exacte $\sum_g r_{c,g} \equiv \log((X_\omega + \alpha)/(H_\omega + \alpha)) = r_c$ même si $X_\omega = H_\omega$ avec $+5$ en MLS et $-5$ en CdM !)*
  - *Conditionnel* : déjà linéaire en $g$ au dénominateur global partagé, $r_{c,g} = (M_{\omega,g} - H_{m,\omega,g})/(T_\omega + \alpha)$ ($\sum_g r_{c,g} \equiv r_c$).
  - Lorsque la compression douce `softcap(2,5 ; 4,0)` s'active sur un bloc $B_{prb}$ (ou sur le Ledger standardisé $B_{pr,L}$), chaque part $B_{prb,g}$ est multipliée par le même ratio $\mathrm{softcap}(B_{prb}) / B_{prb}$ afin de conserver $\sum_g B_{prb,g}^{\text{cap}} \equiv \mathrm{softcap}(B_{prb})$.
- **Composition des blocs de jeu (anti-biais d'archétypes *Rodri / Kroos / Pedri / Vitinha / Saliba / Yamal*)** :
  - **Progression (`progression`) — valorise l'avant-dernière passe & la menace créée (`xg_buildup` + `xt_total` de `core.player_match_advanced`)** :
    - *Milieux & centraux (`CM`, `DM`, `CB` — profils Pedri / Vitinha / Kroos / Rodri)* : **`xt_total` (`25 %`)**, **`xg_buildup` (`20 %` — strictement orthogonal au Ledger, exclut tirs et passes décisives)**, `progressive_passes` (`20 %`), `progressive_carries` (`15 %`), `passes_into_final_third` (`10 %`), `dribbles_succeeded / total` (`10 %`).
    - *Offensifs (`W`, `AM`, `WM`, `CF`)* : **`xt_total` (`20 %`)**, **`xg_buildup` (`15 %`)**, `progressive_carries` (`20 %`), `progressive_passes` (`15 %`), `passes_into_final_third` (`10 %`), **valeur nette de dribble `dribbles_succeeded − 0,35 · dribbles_total` (`20 %`)** *(rentable dès `> 35 %` de réussite : ne pénalise plus un dribbleur élite à `4/10` dans la surface face à un joueur passif à `0/0`)*.
    - *Latéraux (`FB` — profil Nuno Mendes / Hakimi)* : **`progressive_carries` (`25 %`)**, **`xt_total` (`20 %`)**, **`dribbles_succeeded` en volume (`15 %`)**, `passes_into_final_third` (`15 %`), `progressive_passes` (`10 %`), `touches_opp_box` (`10 %`), `xg_buildup` (`5 %`).
    - *Repli natif sans `core.player_match_advanced`* : lorsque `core.player_match_advanced` (`xt_total`, `xg_buildup`, `progressive_passes`, `progressive_carries`) est absent sur une édition (PitchAPI seul / temps réel), substituer **`line_breaking_passes`** (présent nativement dans `core.player_match_stats`) et renormaliser proprement les poids sur les indicateurs natifs couverts (`line_breaking_passes`, `passes_into_final_third`, dribbles selon le profil, `touches_opp_box` pour `FB`) sans pénaliser les ligues non couvertes.
  - **Défense (`defence`) — pondérée par poste + résistance aux duels (remplace le `1/9` uniforme qui sur-notait les blocs bas)** :
    - Remplace `−dribbled_past` brut (qui récompensait l'inaction) par le taux conditionnel **`challenge_rate = tackles / (tackles + dribbled_past)`**.
    - *Défenseur central (`CB`)* : `aerials_won/total` (`22 %`), `duels_won/attempted` (`18 %`), `challenge_rate` (`16 %`), `interceptions` (`15 %`), `recoveries` (`10 %`), `tackles` (`7 %`), `clearances` (`5 %`), `shot_blocks` (`4 %`), `−errors_led_to_goal` (`3 %`).
    - *Latéral (`FB`)* : `challenge_rate` (`22 %`), `tackles` (`16 %`), `interceptions` (`16 %`), `duels_won/attempted` (`16 %`), `recoveries` (`14 %`), `aerials_won/total` (`8 %`), `clearances` (`3 %`), `−errors_led_to_goal` (`3 %`), `shot_blocks` (`2 %`).
    - *Milieux (`DM`, `CM`)* : `recoveries` (`22 %`), `interceptions` (`20 %`), `duels_won/attempted` (`18 %`), `challenge_rate` (`18 %`), `tackles` (`12 %`), `aerials_won/total` (`6 %`), `−errors_led_to_goal` (`2 %`), `clearances` (`1 %`), `shot_blocks` (`1 %`).
    - *Offensifs (`CF`, `W`, `AM`, `WM`)* : `recoveries` (`25 %`), `interceptions` (`20 %`), `tackles` (`20 %`), `duels_won/attempted` (`15 %`), `challenge_rate` (`10 %`), `aerials_won/total` (`8 %`), `−errors_led_to_goal` (`2 %`) *(zéro poids sur `clearances` / `shot_blocks`)*.
  - **Rétention (`retention`) — ajustée à la difficulté de passe et au volume de ballons** :
    - `accurate_passes / total` (`50 %`), dont l'attente $H_{m,\omega}$ est **conditionnée sur la difficulté de passe** (`long_balls_total / accurate_passes_total` et `crosses / accurate_passes_total`, déjà dans `core.player_match_stats` : évite de pénaliser les passeurs verticaux type Kroos / Rodri / Trent face aux passes latérales à 5 m).
    - **Sécurité balle conditionnée aux ballons touchés** (`25 %`) : taux conditionnel `1 − dispossessed / max(touches, 1)` avec crédit de résistance au pressing sur `was_fouled` (évite de punir Pedri / Musiala / Yamal qui portent le ballon sous pression).
    - `touches` (`25 %`).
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

Pour chaque poste $r$ et chaque groupe de traduction $g$, on combine la part de ledger standardisée (soumise au même `softcap(2,5 ; 4,0)` symétrique que les blocs de jeu, notée $B_{pr,L,g}^{\text{cap}}$) avec les parts des blocs de jeu, puis on divise par l'écart-type composite $\sqrt{w_r^\top R_r w_r}$ mesuré sur l'année finie de référence :
$$Q_{pr,g} = \frac{9.1}{\sqrt{w_r^\top R_r w_r}} \left[\pi_{r,L}\,B_{pr,L,g}^{\text{cap}} + \sum_b \pi_{rb}\,B_{prb,g}^{\text{cap}}\right], \qquad Q_{pr}^{\text{trad}} = \sum_g \Big(\bar\tau_g\max(Q_{pr,g},\; 0) + \min(Q_{pr,g},\; 0)\Big)$$

- **Effet clé** : supprime le biais structurel de **`+9 points`** en faveur des avant-centres (`√Σw² = 0,81` vs `0,51` pour les milieux centraux) — les **9 postes partagent exactement la même dispersion de `9,1` Elo/SD** avant traduction de compétition $\tau_g$ !
- Lorsque toutes les compétitions valent $\tau = 1,0$, $Q_{pr}^{\text{trad}} \equiv \sum_g Q_{pr,g} = Q_{pr}$ identiquement (zéro perte de shrinkage). On agrège enfin $Q_{pr}^{\text{trad}}$ sur les postes acquis pour obtenir `blocks_p`.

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

- **Calibration gelée** : `SCORE_ANCHOR = 0.0`, et `SCALE` calibré une fois sur le backtest `v11` (pour que `P99_ref ↦ ~90/100`, puis gelé avec les références `μ_r, h_r, R_r` et partagé avec [Joueur de la saison](03-joueur-de-la-saison.md) — noter que réduire `PSI` de `10` à `5` abaisse le P99 vers `~85–86/100` si `SCALE` reste figé à l'ancienne valeur `36`, d'où la calibration obligatoire sur backtest).
- **Pistes additives à backtester après le moteur `v11` de base (propositions issues de PR `#479`, non activées par défaut)** :
  - *Représentation défensive* : après vérification empirique de l'effet de la normalisation composite $9.1/\sqrt{w_r^\top R_r w_r}$ sur la part de `CB`/`DM` dans le Top 30, évaluer si un terme régularisé d'impact défensif d'équipe ajusté Elo (`team_xg_impact`, prior `1 800 min`) dans le bloc `defence` améliore le signal défensif sans réintroduire de biais club.
  - *Disponibilité récente* : vérifier si la décroissance continue $w_{\text{temps}}$ ($H = 240$ j) + le seuil `≥ 450` min sur 365 jours glissants suffisent pour les joueurs longtemps blessés ou si un amortisseur de disponibilité supplémentaire (`availability_prev_weight`) améliore les cas extrêmes.
- **Tests bloquants obligatoires** :
  1. Même ligne statistique en MLS vs Premier League ⇒ ratio d'excès positif exactement égal à **`0,560`** quel que soit le nombre de minutes (zéro annulation de $\tau$).
  2. $\mathbb{E}[L_{\text{shots}}] = 0.60\,c_s^{\text{SV}}\,\text{xG}$ dans chaque état de score pour un finisseur moyen (strictement croissant en $\text{xG}$ : `0g / 1,80 xG > 0g / 0,00 xG`) ; **0,0 % d'écart** entre ligues avec/sans `core.shots` pour un joueur à taux constant, et **zéro inflation garbage-time** sur `xA` / `A`.
  3. Écart-type de `blocks` égal entre les 9 postes à **`±2 %`** près (zéro biais attaquant) et plafond de queue symétrique via `softcap(2,5 ; 4,0)` sur tous les blocs (y compris `defence` et Ledger standardisé).
  4. Gardiens avec et sans stats secondaires ⇒ même écart-type (imputation `0,0`, zéro re-scaling `60 → 100 %`), shrinkage en variance de Bernoulli $V_{\text{GK}}$ sans biais `SoT` contre les clubs dominants, borne `±3√t_m` préservant un gardien entré en cours de match, et repli `xgot_s = 0,78` sur penalty si `xgot IS NULL`.
  5. Continuité quotidienne ($w_{\text{temps}}$ exponentielle $H = 240$ j, taper `545–730` j) : **écart `< 0,1` pt** entre le 31 juillet et le 1er août (zéro falaise et zéro classement vide au 1er août).
  6. Décomposition partagée $\sum_g Q_{pr,g} \equiv Q_{pr}$ à $\tau = 1$ (zéro double lissage multi-compétitions), et match de coupe nationale contre club amateur (`PSG – Les Herbiers`, `Elo_opp = 1 200`) strictement plafonné à **`τ = 0,350`**.
  7. **Intégration live bout-en-bout (`read() → people_of() → levels()`)** : `league_elo` et ses seaux par championnat + contexte saison précédente (`PREVIOUS_WEIGHT = 0,5`) doivent être propagés jusqu'à `levels()` (avec jauge féminine ancrée à `1 780` pour `universe == "women"` sans jamais polluer par `own_elo`, et décalage latéral `-1,05` appliqué après $\tau$ afin que le score affiché égale exactement la moyenne pondérée des postes) ; en production `level.py` applique actuellement cette approximation $\bar\tau$ pondérée par minutes avant le branchement complet par groupe $g$, et à plus long terme les blocs hors-buts et xG ont vocation à être promus vers les modèles appris de recherche (`Vega-LEM v3` / `PLR xG`).
