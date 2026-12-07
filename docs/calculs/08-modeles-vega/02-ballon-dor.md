# Ballon d'Or v3 — Course rétrospective de la saison (`vega-award-v3`)

> **Objet** : mesurer **qui a réalisé la meilleure saison sur une année Ballon d'Or donnée** (1er août → 31 juillet, **clubs + sélections nationales**), selon les trois critères officiels de l'Article 4 de France Football.
>
> **Moteur unifié avec le Score Vega v11** : le **Ballon d'Or v3** et le **[Score Vega v11](01-score-vega.md)** reposent sur **une seule et même implémentation du moteur football** (même ledger buts/passes/arrêts, mêmes blocs de jeu log-rate, mêmes poids des 9 postes, même traduction de compétition et même périmètre clubs + sélections).
>
> | Dimension | **Score Vega v11** *(note globale de niveau)* | **Ballon d'Or v3** *(course de la saison)* |
> |---|---|---|
> | **Moteur football** | Ledger buts/passes/arrêts + blocs de jeu log-rate + 9 postes (`CF/W 80/20`, `WM`, profil `FB` Mendes/Hakimi) | **Identique** |
> | **Compétitions** | Toutes compétitions officielles (clubs + sélections ; amicaux exclus) | **Identique** |
> | **Fenêtre** | Saison $N$ (`1,0`) + Saison $N-1$ ($w_{N-1}(\varphi) = 1 - 0.7\varphi \to 0.3$) | **Saison $N$ uniquement** (`0,0` de $N-1$) |
> | **Taux vs Volume** | **Taux par 90 min** (lissé en deux vitesses $X/Y$) | **Volume cumulé** (ledger non lissé, blocs jeu régularisés `180 min`) |
> | **Enjeux & Momentum** | Enjeux doux (`1,25×` quart LDC, `1,50×` finale) + filtre garbage time (`0,60×`) | **Pleins enjeux** (`1,35×` 8e, `1,65×` quart, `2,50×` finale LDC, `2,75×` finale CdM) + **momentum fin de match** (`0,50×` → `1,40×`) |
> | **A priori club / titulaire** | Léger (`PSI = 5,0` + `start_share ±2,5`) | **`0`** (`env_bonus = 0`, le collectif passe par `C*`) |
> | **Trophées & Fair-play** | Aucun (`100 %` niveau individuel) | **`60 %` Individuel + `30 %` Trophées acquis + `10 %` Fair-play** |
>
> **Code de référence** : `backend/vega/award.py` (`AWARD_VERSION = "vega-award-v3"`), alimenté par `backend/vega/power.py` & `backend/vega/level.py`, servi par `/api/rankings/award` (`backend/api/src/routes/rankings.mjs`, tables `agg.player_award`, `agg.player_award_honours`, `agg.award_runs`).

---

## 1. Formule globale (Article 4 France Football)

$$\text{Score Ballon d'Or}_p = 100 \times \Big(\underbrace{0.60 \cdot I_p^*}_{\text{Performances individuelles}} + \underbrace{0.30 \cdot C_p^*}_{\text{Collectif \& palmarès}} + \underbrace{0.10 \cdot F_p^*}_{\text{Classe \& fair-play}}\Big)$$

- **Périmètre & clé de cycle** : tous les matchs officiels terminés dont le **coup d'envoi** tombe dans le cycle semi-ouvert `[1er août N, 1er août N+1[` (clubs + équipes nationales seniors ; matchs amicaux exclus ; un trophée appartient au cycle de son match décisif).
- **Éligibilité à la course** : joueurs masculins éligibles (`eligible`), rattachés à un championnat mesuré (`linked`), en première division (`top_division`), et gardiens dont **`goals_prevented` couvre ≥ 50 % des minutes de la seule saison $N$** (aucune fuite de la saison $N-1$). Un joueur évoluant uniquement en sélection sans club de 1re division mesurée n'est pas classé.
- **Zéro fuite de la saison précédente** dans la performance individuelle `I` (la saison précédente n'intervient que pour le bonus individuel *back-to-back* `+15 %` sur un titre international/continental défendu).

---

## 2. Critère 1 — Performances individuelles `I*` (jusqu'à `60 pts`)

Architecture **hybride** :
1. **Bloc 1 (Actions décisives — Buts, Passes, Penalties, Arrêts)** : **additif match par match**, en unités-but réelles, **zéro lissage** — un doublé en finale de LDC garde sa pleine valeur fixe, quel que soit le nombre de buts déjà inscrits en championnat.
2. **Bloc 2 (Jeu hors-buts — Progression, Défense, Rétention / Relance-Aérien-Profondeur GK)** : agrégé **sur la seule saison $N$** en **log-rate régularisé (`180 min` de prior) borné `±3,0` (`±2,0` défense)**, multiplié par l'exposition couverte jouée — empêche les statistiques de passes/touches d'exploser linéairement.

### A. Multiplicateurs d'enjeu par match (`a_m`)

Table dédiée et découplée de `power.PRESTIGE` / `power.STAGE`, couvrant PitchAPI, Opta et open-cups. Une finale de coupe nationale reste **strictement inférieure** à un 8e de finale de Ligue des Champions.

| Compétition | Poules / Tours | Barrages / 1/16 | 1/8 | 1/4 | 1/2 | **Finale** |
|---|---:|---:|---:|---:|---:|---:|
| **Coupe du Monde** | `1,00×` | `1,15×` *(1/16 2026)* | `1,40×` | `1,75×` | `2,15×` | **`2,75×`** |
| **Ligue des Champions** | `1,00×` | `1,15×` *(barrages KO)* | **`1,35×`** | **`1,65×`** | **`2,00×`** | **`2,50×`** |
| **Euro / Copa América** | `1,00×` | — | `1,25×` | `1,55×` | `1,85×` | **`2,30×`** |
| **Europa League / Libertadores / CdM Clubs (32 éq.)** | `1,00×` | `1,05×` | `1,10×` | `1,25×` | `1,45×` | **`1,75×`** |
| **Conference / Nations League / CAN / Asie / Gold Cup** | `1,00×` | `1,00×` | `1,05×` | `1,10×` | `1,25×` | **`1,45×`** |
| **Coupe nationale** | `1,00×` | `1,00×` | `1,00×` | `1,00×` | `1,05×` | **`1,15×`** |
| **Championnat & qualifications** *(incl. 3e place `1,00×`)* | `1,00×` | — | — | — | — | — |

*(Supercoupes : `1,00×` sans prime d'enjeu et `0` en trophées ; matchs amicaux : exclus. Classification des tours : reconnaître explicitement `Knockout round play-offs` et `stage = 'playoff'` au même rang que `1/16` dans `_stake_round()` — `1,15×` en LDC — tout en maintenant l'exclusion des tours de qualification préliminaires à `1,00×`.)*

### B. Poids de match ($d_m$), difficulté ($\tau_g$) & suppression d'`env_bonus`

- **`env_bonus = 0`** : aucune prime gratuite liée au niveau du club pour une performance neutre (`0,0`).
- **Poids d'enjeu et d'adversaire** (sans $\tau$, afin d'éviter toute annulation dans les taux log-rate et toute remise sur les performances négatives) :
  $$d_m = a_m \cdot \mathrm{clip}\!\left(1 + \frac{\text{Elo}_{\text{opp}} - \overline{\text{Elo}}_c}{2000},\; 0.95,\; 1.05\right)$$
- **Traduction de compétition asymétrique ($\tau_g$)** :
  $$\tau(\text{elo}) = \max\!\left(0.35,\; \exp\!\left(-\left(\frac{\max(0,\; 1780 - \text{elo})}{340}\right)^2\right)\right)$$
  - **Repères indicatifs** *(post-hotfix `v4.1`, [Elo des championnats](06-elo-championnats.md))* : Premier League (`1 826`) → **`1,000`** · Bundesliga / LaLiga / Serie A (`~1 710–1 770`) → **`~0,958–0,999`** · Ligue 1 (`~1 682`) → **`0,920`** · Belgique / Pays-Bas (`1 555–1 570`) → **`0,645–0,683`** · MLS (`1 521`) → **`0,560`** · Qatar / Slovaquie (`≤ 1 431,6`) → **`0,350`**.
  - **Source d'Elo & prérequis BDD (`is_international`)** : sur les championnats domestiques **et les coupes nationales**, $\text{elo}$ lit la moyenne Elo des **membres réels de la saison** du championnat national ($L_{j,s}$, [Elo des championnats](06-elo-championnats.md)) via une colonne explicite **`is_international`** sur `core.competitions` (ne **jamais** l'inférer depuis `stakes > 1.0` ni supposer `kind IS NOT NULL`). Sur les coupes continentales (LDC, Europa, CdM Clubs), il utilise le plateau gelé protégé contre les écarts extrêmes $\rho_m = \min(1780,\; \max(\text{Elo}_{\text{opp}},\; \min(P_E,\; \text{Elo}_{\text{opp}} + 150)))$ ; sur les **sélections nationales**, il applique le **[pont hybride Clubs ↔ Sélections](05-elo-clubs-et-selections.md#4-pont-déchelle-clubs--sélections-verrouillé--pour-score-vega-v11--ballon-dor-v3)** ($P_E = -\infty$ en qualifications). Les attentes de blocs hors-buts utilisent $\Delta^*$ natif borné `±1,5`.
  - **Application par groupe de traduction $g$** : mêmes groupes $g$ que [Score Vega v11 §2.D](01-score-vega.md#2-pondération-des-matchs-enjeux-doux-adversaire-garbage-time-traduction-non-annulée) (championnat + coupes nationales du même pays regroupés à $\tau_{j,s}$, coupes continentales/tournois par plateau, qualifications internationales regroupées en 3 bandes de $\tau_m$). $\bar\tau_g$ multiplie **uniquement l'excès positif agrégé du groupe $g$** ($\bar\tau_g\max(\text{excès}_g, 0) + \min(\text{excès}_g, 0)$) : un excès négatif en ligue mineure n'est jamais pardonné, et un joueur disputant la MLS (`0,560`) et la Coupe du Monde (`1,000`) conserve exactement le facteur de chaque strate sans biais de bruit match-à-match ni double lissage.

### C. Momentum / Leverage ($\tilde c_s$, tir par tir via `core.shots` + `core.match_events`)

Appliqué **symétriquement aux tirs de champ (couple `(but, xG)`) et aux arrêts de gardien (`xGOT − but − β`)**, uniquement lorsque la timeline officielle des buts (`core.match_events` + `core.shots`, triée strictement par `(period_order, minute, coalesce(minute_added, 0), shot_no / seq)` afin que `45+3'` ne passe jamais après `46'`) reproduit exactement le score final du match (buts contre son camp inclus, tirs au but exclus ; sinon repli propre à `1,00`).

L'écart au score $|\Delta^-|$ est évalué **immédiatement avant le tir** — et sur un match retour d'un tour **aller-retour explicitement typé (`tie_format = two_leg`)**, il intègre le score officiel de la manche aller ($\Delta^- = \Delta_{\text{aller}} + \Delta_{\text{retour}}^-$). *(Prérequis BDD : `tie_format` et l'appariement déterministe aller/retour — inversion dom/ext, prolongations — n'existent pas encore dans `core.matches` et doivent être ajoutés par migration avant d'activer $\Delta_{\text{aller}}$ ; d'ici là, repli sur le score du match seul.)*

| Contexte pré-tir (`[0,60)`, `[60,75)`, `[75,fin+prolong.]`) | Brut `c_s` |
|---|---:|
| Score serré (`|écart| ≤ 1`) avant la 60e minute | `1,00×` |
| Score serré (`|écart| ≤ 1`) de la 60e à la 74e minute | **`1,20×`** |
| **Score serré (`|écart| ≤ 1`) à partir de la 75e minute ou prolongations** | **`1,40×`** |
| Écart intermédiaire (`|écart| = 2`) | `1,00×` |
| Match déjà plié (`|écart| ≥ 3`, ex. 4-0) | **`0,50×`** |

- **Normalisation de couverture (P0-3)** : $\tilde c_s = c_s / \bar c$ ($\bar c$ = moyenne pondérée par xG de $c_s$ sur les tirs couverts de la saison), supprimant le biais d'environ `+6 %` entre compétitions couvertes par `core.shots` et compétitions en repli.

### D. Bloc 1 — Ledger « Buts, Passes & Arrêts » (additif match par match)

Chaque composante est centrée par **`(poste, Elo_opp − Ē_c)` — adversaire seul, JAMAIS sur $\text{Elo}_{\text{own}}$** — sur les matchs couverts (évite qu'une demi-finale/finale de LDC fermée face à une défense d'élite ne pénalise un attaquant à `2,0–2,5×` face à un joueur éliminé en poules ; toute composante non couverte = `0` sans pénalité ; tirs au but exclus ; CSC encaissés sur le terrain exclus des tirs subis par le gardien) :

- **Tirs dans le jeu (couple entier pondéré par $\tilde c_s$)** :
  $$L_{\text{shots},pm} = \sum_{s \in \text{tirs NP}} \tilde c_s \cdot \big(0.75\,\mathbb{1}_{\text{but}_s} - 0.25\,\text{xG}_s\big)$$
  *(Repli match si `core.shots` absent : $0.75\,\text{npG} - 0.25\,\text{npxG}$ ; si `npxG` est `NULL` avec `npG` présent, imputer $0.10 \times \text{tirs}$.)*
- **Passes décisives & création attendue** (au poids $c = 1$, jamais de passeur deviné à la minute) :
  $$L_{\text{ast},pm} = 0.25\,A_{pm} + 0.30\,\text{xA}_{pm}$$
  *(Sur un caviar offrant un tap-in `0,80 xG`, le passeur reçoit `+0,49` contre `+0,55` au buteur — quasi 50/50 ; sur une passe banale à 2m suivie d'une frappe de 30m `0,04 xG`, il reçoit `+0,26` contre `+0,74` au buteur.)*
- **Penalties & événements rares** (masquage strict par terme si couverture incomplète : jamais de `pen_missed = NULL` forcé à `0`) :
  $$L_{\text{pen},pm} = (P_{pm} - Q_{pm}) + 0.55(\text{PW}_{pm} - \text{PC}_{pm}) - 0.65\,\text{OG}_{pm}$$
  avec $P = \mathrm{clip}(\text{goals} - \text{np\_goals},\; 0,\; \text{goals})$, $Q = 0.78(P + \text{pen\_missed})$ si couvert (ou `xG − npxG` couvert sans second facteur `0,78`, masqué si incomplet).
- **Gardiens (biais xGOT soustrait à l'intérieur de la somme pondérée, borne $\pm 3\sqrt{t_m}$ unifiée avec [Score Vega v11](01-score-vega.md) et [Note du match v2](04-note-du-match.md))** :
  $$L_{\text{GK},pm} = 0.75 \cdot \mathrm{clip}\!\left(\sum_{s \in \text{tirs cadrés}} \tilde c_s\big(\text{xGOT}_s - \mathbb{1}_{\text{but}_s} - \hat\beta_{cs}\big),\; -3\sqrt{t_m},\; +3\sqrt{t_m}\right)$$

### E. Bloc 2 — Jeu hors-buts & Grille complète des 9 postes

Pour les blocs `{progression, defence, retention}` (et `{distribution, aerial, depth}` pour les gardiens), les comptes observés et attendus de la **seule saison $N$** sont pondérés par $d_m$ (sans $\tau$) :
$$\ell_{pj} = \log\!\left(\frac{\sum_m d_m x_{pjm} + a_j}{\sum_m d_m e_{qjm} + a_j}\right)$$
avec un a priori léger $a_j$ égal à l'attente sur **`180` minutes** (2 matchs ordinaires), standardisé par poste et borné à **`±3,0 SD`** (**`±2,0 SD`** en défense, identique à *Score Vega v11*), puis **décomposé exactement par groupe de traduction $g$** via la fonction analytique $\phi(z)$ de [Score Vega v11 §3.B](01-score-vega.md#3-moteur-football-unifié-bloc-1-ledger-en-deux-vitesses--bloc-2-jeu) (et scaling proportionnel si le cap `±3,0`/`±2,0` s'active, de sorte que $\sum_g B_{prb,g}^{\text{cap}} \equiv \mathrm{clip}(B_{prb})$ sans jamais casser le log-rate ni créer de double régularisation).
- **Exposition couverte** : soit $W_{pr} = \sum_m d_m t_m$ l'exposition pondérée totale au poste $r$, et $W_{pr,b}$ l'exposition couverte du bloc $b$ (3 matchs couverts ne peuvent jamais gagner le volume d'une saison entière).
- **Spécificité Latéral (`FB` — profil Nuno Mendes / Hakimi)** : `35 % progressive_carries`, `20 % dribbles_succeeded` (en volume), `20 % passes_into_final_third`, `15 % progressive_passes`, `10 % touches_opp_box`.
- **Gardiens sans stats secondaires** : les blocs secondaires absents sont **imputés à `0,0`** sans jamais re-scaler `60 % → 100 %` (évite une inflation d'écart-type de `+54 %` à `+67 %`).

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
| **Gardien (`GK`)** | **`60 %`** *(arrêts `xGOT` + momentum)* | `20 %` relance | `10 %` aérien | `10 %` profondeur |

Pour chaque poste $r$ joué par le joueur (avec $h_r^{\text{BO}}$ mesuré sur la saison finie de référence à $D_0 = 30$ matchs de 90 min, afin que la table des poids ci-dessus soit strictement respectée à chaque poste), on applique la traduction asymétrique $\bar\tau_g$ groupe par groupe avant sommation :
$$V_{pr,g}^{\text{brut}} = 9.1 \left[\pi_{r,L}\,\frac{U_{pr,g}}{h_r^{\text{BO}}} + \sum_b \pi_{rb}\,W_{pr,b}\,B_{prb,g}^{\text{cap}}\right], \qquad V_{pr} = \sum_g \Big(\bar\tau_g\max(V_{pr,g}^{\text{brut}},\; 0) + \min(V_{pr,g}^{\text{brut}},\; 0)\Big)$$

### F. Parité exacte des 9 postes (`J_p` stationnaire sans subside de minutes) & conversion en `I*` (`/60`)

1. Sur l'année finie de référence ($D_0 = 30$ matchs ordinaires de 90 min), les composantes étant déjà centrées à `0` **avant** traduction $\bar\tau_g$, on mesure pour **chacun des 9 postes** (ancré sur la baseline neutre `0`, sans soustraire une moyenne post-$\tau$ négative qui réintroduirait un subside de minutes) :
   - L'échelle haute **P95** au-dessus du neutre : $s_{r,95}(D_0) = Q_{0.95}(R_r \mid D_0) / 1.644854$ (sur les joueurs de référence avec $n_{\text{eff}} \in [0.8 D_0, 1.2 D_0]$ et $R_r = V_{pr}/W_{pr}$).
   - Le paramètre de bruit **composite** $\lambda_r$ mesuré empiriquement sur le score composite $R_r$ de ce poste (par corrélation split-half / ANOVA — et non hardcodé à `13 291` pour un GK à 60/40).

2. À la date courante $t$, pour chaque poste $r$, on calcule sur la cohorte de référence courante $C_t$ :
   - L'exposition effective par joueur $n_{\text{eff},pr} = (\sum d_m t_m)^2 / (\sum d_m^2 t_m)$, la moyenne de volume du poste $\bar N_{r,t} = \mathrm{mean}_{C_t}(W_{pr})$ et la moyenne effective $\bar n_{r,t} = \max(3.0,\; \mathrm{mean}_{C_t}(n_{\text{eff},pr}))$.
   - L'échelle de taux ajustée au stade de la saison et l'indice cumulé stationnaire (P0-8) :
     $$S_r(t) = s_{r,95}(D_0) \cdot \sqrt{\frac{1 + \lambda_r / (90\,\bar n_{r,t})}{1 + \lambda_r / (90\,D_0)}}, \qquad J_p = \sum_{r:\, W_{pr} > 0} \frac{V_{pr}}{\bar N_{r,t}\,S_r(t)}$$
   - **Triple garantie exacte** :
     - **Zéro subside de minutes** : un joueur strictement neutre ($V_{pr} \equiv 0$) obtient exactement **`J_p = 0,0`** quel que soit son volume de matchs $W_{pr}$.
     - **Parité inter-postes** : neutralise l'écart naturel de minutes entre postes (gardiens/CB qui jouent `30–40 %` de minutes en plus que les attaquants remplacés à la 75e) tout en préservant intégralement la linéarité en minutes au sein d'un poste (jouer 1,5× plus de minutes à même niveau positif = 1,5× plus de $J_p$).
     - **Stationnarité saisonnière** : maintient $J_p$ stationnaire entre décembre et juin, permettant d'utiliser les moments $(\mu_I, \sigma_I)$ **gelés** de la saison finie de référence (`z_I = (J_p - μ_I) / σ_I`) sans rejouer les journées historiques (linéaire au-dessus du P95 : les saisons historiques hors normes conservent tout leur écart).

3. **Conversion en `I*` (`/60`) — calibration obligatoire sur backtest `v3`** :
   $$I_p^* = \frac{1}{1 + \exp\!\left(-(z_{I,p} - c_I) / s_I\right)}$$
   - **Garde-fou de calibration (P0)** : ne pas figer `(c_I, s_I)` a priori avant de mesurer la distribution empirique réelle de `z_I` sur `J_p` `v3`. *(À titre d'alerte : avec l'hypothèse initiale `(3.5, 1.0)`, un candidat Top 15–30 mondial à `z_I = 2,0–3,0` n'afficherait que `18–38/100` sur la bulle Individuel, et un vainqueur réaliste `z_I ≈ 4,0–4,5, H ≈ 1,1–1,4` plafonnerait à `62–68/100`.)*
   - **Critères de gel dans `agg.award_runs.settings`** : choisir `(c_I, s_I)` une fois sur le backtest `v3` afin de satisfaire conjointement (i) la borne **Anti-Cubarsí** (`z_I = 0, H = 2,5` strictement battu par un élite individuel sans trophée), (ii) des sous-scores Individuels lisibles sur la bulle `/100` (`≥ 55–70/100` pour le Top 15–30 mondial), et (iii) un score global vainqueur réaliste dans **`75–88/100`**. `backend/api/src/routes/rankings.mjs` lit toujours `(c_I, s_I)` depuis les métadonnées du run.

---

## 3. Critère 2 — Collectif & Palmarès `C*` (jusqu'à `30 pts`)

$$C_p^* = 1 - \exp(-H_p), \qquad H_p = \sum_e \text{share}_{p,e} \cdot \text{valeur}_e$$

### A. Valeurs des compétitions (grille v3 calibrée)

| Compétition | Valeur max (`vainqueur` / `#1`) | Impact collectif seul (`share = 90 %`, `/30`) |
|---|---:|---:|
| **Coupe du Monde** | **`1,00`** | `17,8 / 30` (`59,3 / 100`) |
| **Ligue des Champions** | **`0,78`** | `15,1 / 30` (`50,4 / 100`) |
| **Euro** | **`0,75`** | `14,7 / 30` (`49,1 / 100`) |
| **Copa América** | **`0,55`** | `11,7 / 30` (`39,0 / 100`) |
| **Championnat domestique** *(Top division : PL `0,50`, Top 4 `~0,40–0,47`, Ligue 1 `0,35`)* | **`0,50 × facteur_ligue`** | `8,1–10,9 / 30` (`26,9–36,2 / 100`) |
| **Coupe du Monde des Clubs** *(format 32 équipes, saison ≥ 2024/25)* | **`0,36`** | `8,3 / 30` (`27,7 / 100`) |
| **CAN (`AFCON`)** | **`0,35`** | `8,1 / 30` (`27,0 / 100`) |
| **Europa League** *(strictement inférieure au Top 5 domestique)* | **`0,32`** | `7,5 / 30` (`25,0 / 100`) |
| **Copa Libertadores** | **`0,32`** | `7,5 / 30` (`25,0 / 100`) |
| **Coupe d'Asie / Gold Cup** | **`0,22` / `0,20`** | `4,9–5,4 / 30` |
| **Conference League** | **`0,20`** | `4,9 / 30` |
| **CAF Champions League / AFC Champions League Elite** | **`0,16`** | `4,0 / 30` |
| **UEFA Nations League** | **`0,15`** | `3,8 / 30` |
| **Copa Sudamericana / CONCACAF Champions / CWC historique** | **`0,14` / `0,12` / `0,12`** | `3,1–3,6 / 30` |
| **Coupe nationale** *(FA Cup `0,120`, Coupe de France `0,084`)* | **`0,12 × facteur_ligue`** | `2,2–3,1 / 30` |
| **Supercoupes, qualifications, matchs amicaux** | **`0,00`** *(exclus)* | `0,0 / 30` |

- **Facteur de championnat** : $\exp(-(\max(0, \text{Elo}_{\max} - \text{Elo}_{\text{ligue}}) / 240)^2)$ (`Elo_max` gelé sur la meilleure 1re division masculine, ex. PL `1 826` ; vérifier le rang exact Liga/Serie A/Bundesliga/Ligue 1 après le hotfix `v4.1` de [Elo des championnats](06-elo-championnats.md)).
- **Rangs en championnat** : `#1 = 100 %` · `#2 = 40 %` · `#3 = 20 %` · `#4 = 10 %` · `#5+ = 0 %`.
- **Stades en coupes / tournois** : Vainqueur `100 %` · Finale `60 %` · Demie `40 %` · Quart `25 %` · **Huitième `10 %`** *(le stade le plus profond atteint remplace les précédents ; une seule ligne par joueur, équipe et édition — un 8e de LDC `0,078` reste ainsi strictement inférieur à une Coupe de France `0,084` ou une FA Cup `0,120`, et un 8e de CdM `0,100` inférieur à une Nations League `0,150`)*.
- **Bonus individuel *back-to-back*** : **`+15 %`** sur un trophée international/continental remporté si le **même joueur** avait déjà gagné l'**édition précédente** de cette même famille canonique (`share > 0`, couvrant ainsi la LDC annuelle en `N−1`, la CAN / Nations League biennales en `N−2`, et la Coupe du Monde / Euro / Copa América / CdM Clubs quadriennales en `N−4`).
  - **Contrat d'invalidation multi-années (`prev_won_digest` / `prev_won_run_ids`)** : chaque run publié stocke la carte `(famille → (season_id, run_id, winners_digest))` de la **dernière édition antérieure publiée pour chaque famille canonique** (pas uniquement la saison `N−1` !) ; `due()`, `stale()` et `upgradeable()` comparent chaque entrée de cette carte au dernier run publié correspondant afin que toute correction tardive du palmarès de `N−1`, `N−2` ou `N−4` déclenche automatiquement le recalcul de la saison $N$.
- **Part du joueur (`share`)** : $\min(1.0,\; \sum \text{minutes\_joueur} / \sum \text{minutes\_équipe})$ aux **minutes ordinaires** (`NATIONAL_PROXY_SHARE = 0.0`).

### B. Règle sur les saisons en cours (`finished = False`) — Acquis uniquement

- **Formule pire-cas exacte (championnats classiques à 3 pts)** :
  $$\text{rank\_secured}(i) = 1 + \#\big\{j \ne i : P_j + 3\,g_j \ge P_i\big\}$$
  où $g_j$ est le nombre réel de matchs restants de l'équipe $j$ (matchs reportés inclus). L'inégalité large `≥` rend le calcul indépendant des critères de départage (différence de buts vs confrontations directes) : il ne peut **jamais** créditer un rang qui pourrait encore être perdu. Si $\text{rank\_secured}(i) \le 4$, le joueur reçoit la valeur de ce rang garanti ; sinon **`0`**.
- **Championnats à split ou play-offs** (Belgique, Écosse, MLS, Liga MX) : non crédités tant que la phase finale n'est pas disputée / validée officiellement (la saison régulière MLS et la MLS Cup portent des identifiants distincts).
- **Coupes / tournois** : les tours (8e, quart, demie, finale, titre) sont crédités dès qu'ils sont effectivement atteints.

---

## 4. Critère 3 — Classe & Fair-play `F*` (jusqu'à `10 pts`)

- Une seule valeur terminale de conduite FIFA par match couvert (`events = 'ok'`, hors banc, doublons/annulations réconciliés) : propre `0`, jaune `1`, double jaune `3`, rouge direct `4`, jaune + rouge direct `5`.
- Taux lissé vers la moyenne du poste $\mu_r$ (`CARD_PRIOR_MINUTES = 900`) : $(90\sum C + 900\mu_r) / (M_{\text{couvert}} + 900)$, inversé, standardisé par poste (`±4 SD`), puis :
  $$F_p^* = \frac{1}{1 + \exp(-z_{F,p} / 1.8)}$$
- **Couverture manquante** (`fair_play_minutes == 0`) : neutre à **`0,50` (`5,0 / 10`)**.
- **Option additive à valider ensemble (issue de PR `#479`, hors baseline symétrique ci-dessus)** : tester une courbe **`F*` asymétrique** qui compresse le bonus d'une saison propre à 0 carton dans **`[0,50 ; 0,58]`** (tie-breaker subtil entre joueurs propres sans qu'un 0-carton ne pèse autant qu'une expulsion) tout en conservant la pleine pénalité disciplinaire vers **`~0,15`** sur cartons rouges répétés.

---

## 5. Invariants & tests bloquants obligatoires

1. **Anti-Cubarsí & lisibilité `I*`** : avec les paramètres `(c_I, s_I)` calibrés sur backtest, un joueur à performance neutre (`z_I = 0`) ayant tout gagné (`H = 2,5`) reste strictement battu par une saison individuelle élite sans trophée (`H = 0`), tout en conservant un sous-score Individuel lisible pour le Top 15–30 mondial.
2. **Hiérarchie des enjeux & des trophées** : sur $a_m$ seul, 8e de LDC (`1,35×`) strictement supérieur à une finale de coupe nationale (`1,15×`) ; sur $C^*$, `PL > Liga/Serie A/Bundesliga > Ligue 1 > Europa League (0,32)` et `FA Cup (0,120) > Coupe de France (0,084) > 8e de LDC (0,078)`.
3. **Zéro point gratuit, zéro subside de minutes & non-annulation de $\tau$** : performance neutre (`V_pr = 0`) dans un club à `1 800 Elo` ⇒ **`J_p = 0,0` exact** quel que soit le nombre de matchs joués ; un joueur MLS conserve exactement son ratio `0,560` sur ses excès positifs MLS tout en gardant `1,000` en Coupe du Monde.
4. **Parité exacte décembre & juin** : $\mathrm{SD}(J \mid \text{poste})$ égal entre les 9 postes à **`±5 %`** près en décembre comme en mai ; gardiens avec/sans stats secondaires à écart-type identique.
5. **Zéro trophée fictif en décembre** : tant qu'aucun rang `≤ 4` n'est mathématiquement garanti par `rank_secured(i)`, `C* = 0` sur le championnat.
6. **Synchronisation API / UI** : `backend/api/src/routes/rankings.mjs` lit les paramètres `(c_I, s_I)` de la courbe `I*` depuis les métadonnées du run (`spreads` / `settings`, jamais codés en dur sans lecture du run), et aucune version interne (`v11`, `v3`, `VOR`) n'est exposée dans l'interface utilisateur.
7. **Coupes nationales, barrages KO & invalidation multi-années (revue Codex PR `#466`)** :
   - Une demi-finale ou finale de coupe nationale dans une ligue à `1 400 Elo` conserve strictement $\tau = 0,35$ (`is_international = False`).
   - En LDC, un tour nommé `Knockout round play-offs` (`stage = 'playoff'`) reçoit exactement le même enjeu que `1/16` (`1,15×`), tandis que les tours de qualification restent à `1,00×`.
   - Si le palmarès publié d'une édition antérieure (`N−1` pour LDC, `N−2` pour CAN/Nations League, `N−4` pour CdM/Euro/Copa) change après le run de la saison $N$, `due()` / `stale()` marque immédiatement la saison $N$ à recalculer.
