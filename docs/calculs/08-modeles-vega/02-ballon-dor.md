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

### B. Poids de match ($d_m$), difficulté ($\tau_{cs}$) & suppression d'`env_bonus`

- **`env_bonus = 0`** : aucune prime gratuite liée au niveau du club pour une performance neutre (`0,0`).
- **Poids d'enjeu et d'adversaire** (sans $\tau$, afin d'éviter toute annulation dans les taux log-rate et toute remise sur les performances négatives) :
  $$d_m = a_m \cdot \mathrm{clip}\!\left(1 + \frac{\text{Elo}_{\text{opp}} - \overline{\text{Elo}}_c}{2000},\; 0.95,\; 1.05\right)$$
- **Traduction de compétition asymétrique ($\tau_{cs}$)** :
  $$\tau(\text{elo}_{cs}) = \max\!\left(0.35,\; \exp\!\left(-\left(\frac{\max(0,\; 1780 - \text{elo}_{cs})}{340}\right)^2\right)\right)$$
  - Premier League (`1 826`) → **`1,000`** · Bundesliga / LaLiga / Serie A (`~1 700–1 720`) → **`~0,946–0,962`** · Ligue 1 (`~1 682`) → **`~0,920`** · Belgique / Pays-Bas (`1 555–1 570`) → **`0,645–0,683`** · MLS (`1 521`) → **`0,557`** · Qatar / Slovaquie (`≤ 1 431,6`) → **`0,350`**.
  - Sur les championnats domestiques **et les coupes nationales**, $\text{elo}_{cs}$ lit la moyenne Elo des **membres réels de la saison** du championnat national ($L_{j,s}$, [Elo des championnats](06-elo-championnats.md)) : un indicateur explicite `is_international` distingue les compétitions internationales (ne **jamais** l'inférer depuis `stakes > 1.0`, ce qui ferait contourner la décote de ligue faible en demi-finale/finale de coupe nationale !). Sur les coupes continentales (LDC, Europa, CdM Clubs), il utilise le plateau de la phase ; sur les **sélections nationales**, il applique le **[pont hybride Clubs ↔ Sélections](05-elo-clubs-et-selections.md#4-pont-déchelle-clubs--sélections-verrouillé--pour-score-vega-v11--ballon-dor-v3)** calibré par effectif ($\rho_m = \max(P_E, \min(\tilde R_{\text{opp}}, 1780))$, $P_E = -\infty$ en qualifications). Les attentes de blocs hors-buts utilisent $\Delta^*$ natif borné `±1,5`.
  - **Application par compétition** : $\tau_{cs}$ multiplie **uniquement l'excès positif agrégé par compétition** ($\tau_{cs}\max(\text{excès}_{cs}, 0) + \min(\text{excès}_{cs}, 0)$). Un excès négatif en ligue mineure n'est jamais pardonné, et un joueur disputant à la fois la MLS (`0,56`) et la Coupe du Monde (`1,00`) conserve exactement le facteur de chaque compétition sans biais de bruit match-à-match.

### C. Momentum / Leverage ($\tilde c_s$, tir par tir via `core.shots`)

Appliqué **symétriquement aux tirs de champ (couple `(but, xG)`) et aux arrêts de gardien (`xGOT − but − β`)**, uniquement lorsque la timeline officielle des buts et `core.shots` reproduit exactement le score final du match (buts contre son camp inclus, tirs au but exclus ; sinon repli propre à `1,00`).

L'écart au score $|\Delta^-|$ est évalué **immédiatement avant le tir** — et sur un match retour d'un tour **aller-retour explicitement typé (`tie_format = two_leg`)**, il intègre le score officiel de la manche aller ($\Delta^- = \Delta_{\text{aller}} + \Delta_{\text{retour}}^-$) :

| Contexte pré-tir (`[0,60)`, `[60,75)`, `[75,fin+prolong.]`) | Brut `c_s` |
|---|---:|
| Score serré (`|écart| ≤ 1`) avant la 60e minute | `1,00×` |
| Score serré (`|écart| ≤ 1`) de la 60e à la 74e minute | **`1,20×`** |
| **Score serré (`|écart| ≤ 1`) à partir de la 75e minute ou prolongations** | **`1,40×`** |
| Écart intermédiaire (`|écart| = 2`) | `1,00×` |
| Match déjà plié (`|écart| ≥ 3`, ex. 4-0) | **`0,50×`** |

- **Normalisation de couverture (P0-3)** : $\tilde c_s = c_s / \bar c$ ($\bar c$ = moyenne pondérée par xG de $c_s$ sur les tirs couverts de la saison), supprimant le biais d'environ `+6 %` entre compétitions couvertes par `core.shots` et compétitions en repli.

### D. Bloc 1 — Ledger « Buts, Passes & Arrêts » (additif match par match)

Chaque composante est centrée par poste sur les matchs couverts (toute composante non couverte = `0` sans pénalité ; tirs au but exclus ; CSC exclus des tirs subis par le gardien) :

- **Tirs dans le jeu (couple entier pondéré par $\tilde c_s$)** :
  $$L_{\text{shots},pm} = \sum_{s \in \text{tirs NP}} \tilde c_s \cdot \big(0.75\,\mathbb{1}_{\text{but}_s} - 0.25\,\text{xG}_s\big)$$
  *(Repli match si `core.shots` absent : $0.75\,\text{npG} - 0.25\,\text{npxG}$ ; si `npxG` est `NULL` avec `npG` présent, imputer $0.10 \times \text{tirs}$.)*
- **Passes décisives & création attendue** (au poids $c = 1$, jamais de passeur deviné à la minute) :
  $$L_{\text{ast},pm} = 0.25\,A_{pm} + 0.30\,\text{xA}_{pm}$$
  *(Sur un caviar offrant un tap-in `0,80 xG`, le passeur reçoit `+0,49` contre `+0,55` au buteur — quasi 50/50 ; sur une passe banale à 2m suivie d'une frappe de 30m `0,04 xG`, il reçoit `+0,26` contre `+0,74` au buteur.)*
- **Penalties & événements rares** (masquage strict par terme si couverture incomplète ; jamais de `pen_missed = NULL` forcé à `0`) :
  $$L_{\text{pen},pm} = (P_{pm} - Q_{pm}) + 0.55(\text{PW}_{pm} - \text{PC}_{pm}) - 0.65\,\text{OG}_{pm}$$
  avec $P = \mathrm{clip}(\text{goals} - \text{np\_goals},\; 0,\; \text{goals})$, $Q = 0.78(P + \text{pen\_missed})$ si couvert (ou `xG − npxG` couvert sans second facteur `0,78`, masqué si incomplet).
- **Gardiens (biais xGOT soustrait à l'intérieur de la somme pondérée)** :
  $$L_{\text{GK},pm} = 0.75 \cdot \mathrm{clip}\!\left(\sum_{s \in \text{tirs cadrés}} \tilde c_s\big(\text{xGOT}_s - \mathbb{1}_{\text{but}_s} - \hat\beta_{cs}\big),\; -3\,t_m,\; +3\,t_m\right)$$

### E. Bloc 2 — Jeu hors-buts & Grille complète des 9 postes

Pour les blocs `{progression, defence, retention}` (et `{distribution, aerial, depth}` pour les gardiens), les comptes observés et attendus de la **seule saison $N$** sont pondérés par $d_m$ (sans $\tau$) :
$$\ell_{pj} = \log\!\left(\frac{\sum_m d_m x_{pjm} + a_j}{\sum_m d_m e_{qjm} + a_j}\right)$$
avec un a priori léger $a_j$ égal à l'attente sur **`180` minutes** (2 matchs ordinaires), standardisé par poste et borné à **`±3,0 SD`** (**`±2,0 SD`** en défense, identique à *Score Vega v11*).
- **Exposition couverte** : chaque bloc de jeu $B_{prb}$ est multiplié uniquement par l'**exposition couverte** $W_{pr,b}$ (3 matchs couverts ne peuvent jamais gagner le volume d'une saison entière).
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

Pour chaque poste $r$ joué par le joueur (avec $h_r^{\text{BO}}$ mesuré sur la saison finie de référence à $D_0 = 30$ matchs de 90 min, afin que la table des poids ci-dessus soit strictement respectée à chaque poste) :
$$V_{pr} = 9.1 \left[\pi_{r,L}\,\frac{U_{pr}}{h_r^{\text{BO}}} + \sum_b \pi_{rb}\,W_{pr,b}\,B_{prb}\right]$$
*(avec la traduction asymétrique $\tau_{cs}$ appliquée par compétition sur les excès positifs de $U_{pr}$ et de $B_{prb}$).*

### F. Parité exacte des 9 postes (`J_p` stationnaire) & conversion en `I*` (`/60`)

1. Sur l'année finie de référence ($D_0 = 30$ matchs ordinaires de 90 min), on mesure pour **chacun des 9 postes** :
   - La moyenne par 90 min $\mu_r$ et l'échelle haute **P95** $s_{r,95}(D_0) = \big(Q_{0.95}(R_r \mid D_0) - \mu_r\big) / 1.644854$ (sur les joueurs de référence avec $n_{\text{eff}} \in [0.8 D_0, 1.2 D_0]$).
   - Le paramètre de bruit **composite** $\lambda_r$ mesuré empiriquement sur le score composite $R_r = V_{pr}/W_{pr}$ de ce poste (par corrélation split-half / ANOVA — et non hardcodé à `13 291` pour un GK à 60/40).

2. À la date courante $t$, pour chaque poste $r$, on calcule sur la cohorte de référence courante $C_t$ :
   - L'exposition effective par joueur $n_{\text{eff},pr} = (\sum d_m t_m)^2 / (\sum d_m^2 t_m)$, la moyenne de volume du poste $\bar N_{r,t} = \mathrm{mean}_{C_t}(W_{pr})$ et la moyenne effective $\bar n_{r,t} = \max(3.0,\; \mathrm{mean}_{C_t}(n_{\text{eff},pr}))$.
   - L'échelle de taux ajustée au stade de la saison et l'indice cumulé stationnaire (P0-8) :
     $$S_r(t) = s_{r,95}(D_0) \cdot \sqrt{\frac{1 + \lambda_r / (90\,\bar n_{r,t})}{1 + \lambda_r / (90\,D_0)}}, \qquad J_p = \sum_{r:\, W_{pr} > 0} \frac{W_{pr}}{\bar N_{r,t}} \cdot \frac{V_{pr}/W_{pr} - \mu_r}{S_r(t)}$$
   - **Double bénéfice exact** :
     - Neutralise l'écart naturel de minutes entre postes (gardiens/CB qui jouent `30–40 %` de minutes en plus que les attaquants remplacés à la 75e) tout en préservant intégralement la linéarité en minutes au sein d'un poste (jouer 1,5× plus de minutes = 1,5× plus de $J_p$).
     - Maintient $J_p$ **stationnaire entre décembre et juin**, ce qui permet d'utiliser directement les moments $(\mu_I, \sigma_I)$ **gelés** de la saison finie de référence (`z_I = (J_p - μ_I) / σ_I`) sans rejouer les journées historiques !
   - **Linéaire au-dessus du P95** : les saisons historiques hors normes conservent tout leur écart.

3. **Conversion en `I*` (`/60`)** :
   $$I_p^* = \frac{1}{1 + \exp\!\left(-(z_{I,p} - 3.5) / 1.0\right)}$$
   - `z_I = 0,0` → **`1,8 / 60`** · `z_I = 2,0` → **`10,9 / 60`** · `z_I = 3,5` → **`30,0 / 60`** · `z_I = 4,5` → **`43,9 / 60`** · `z_I = 5,5` → **`52,8 / 60`** · `z_I = 6,5` → **`57,1 / 60`**.

---

## 3. Critère 2 — Collectif & Palmarès `C*` (jusqu'à `30 pts`)

$$C_p^* = 1 - \exp(-H_p), \qquad H_p = \sum_e \text{share}_{p,e} \cdot \text{valeur}_e$$

### A. Valeurs des compétitions (grille v2.2 verrouillée)

| Compétition | Valeur max (`vainqueur` / `#1`) |
|---|---:|
| **Coupe du Monde** | **`1,00`** |
| **Ligue des Champions** | **`0,78`** |
| **Euro** | **`0,75`** |
| **Copa América** | **`0,55`** |
| **Championnat domestique** *(Top division)* | **`0,50 × facteur_ligue`** |
| **Europa League** | **`0,42`** |
| **Coupe du Monde des Clubs** *(format 32 équipes, saison ≥ 2024/25)* | **`0,36`** |
| **CAN (`AFCON`)** | **`0,35`** |
| **Copa Libertadores** | **`0,32`** |
| **Coupe d'Asie / Gold Cup** | **`0,22` / `0,20`** |
| **Conference League** | **`0,20`** |
| **CAF Champions League / AFC Champions League Elite** | **`0,16`** |
| **UEFA Nations League** | **`0,15`** |
| **Copa Sudamericana / CONCACAF Champions / CWC historique** | **`0,14` / `0,12` / `0,12`** |
| **Coupe nationale** | **`0,10 × facteur_ligue`** |
| **Supercoupes, qualifications, matchs amicaux** | **`0,00`** *(exclus)* |

- **Facteur de championnat** : $\exp(-(\max(0, \text{Elo}_{\max} - \text{Elo}_{\text{ligue}}) / 240)^2)$ (`Elo_max` gelé sur la meilleure 1re division masculine).
- **Rangs en championnat** : `#1 = 100 %` · `#2 = 40 %` · `#3 = 20 %` · `#4 = 10 %` · `#5+ = 0 %`.
- **Stades en coupes / tournois** : Vainqueur `100 %` · Finale `60 %` · Demie `40 %` · Quart `25 %` · Huitième `15 %` *(le stade le plus profond atteint remplace les précédents ; une seule ligne par joueur, équipe et édition)*.
- **Bonus individuel *back-to-back*** : **`+15 %`** sur un trophée international/continental remporté si le **même joueur** avait déjà gagné l'**édition précédente** de cette même famille canonique (`share > 0`, couvrant ainsi la LDC annuelle comme la Coupe du Monde / Euro / Copa América quadriennales).
  - **Contrat d'invalidation (`prev_won_run_id`)** : chaque run publié stocke l'identifiant (ou digest des vainqueurs) du dernier run publié des saisons antérieures ayant alimenté `prev_won` ; `due()`, `stale()` et `upgradeable()` comparent cette dépendance au dernier run publié de la saison précédente afin que toute publication tardive ou correction du palmarès de $N-1$ déclenche automatiquement le recalcul de la saison $N$.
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

---

## 5. Invariants & tests bloquants obligatoires

1. **Anti-Cubarsí** : tester la frontière (`z_I = 0, H = 2,5` ≈ `34,3/100` vs `z_I = 3,6..4,5, H = 0` = `36,5..48,9/100`).
2. **Hiérarchie des enjeux** : sur $a_m$ seul, 8e de LDC (`1,35×`) strictement supérieur à une finale de coupe nationale (`1,15×`).
3. **Zéro point gratuit & non-annulation de $\tau$** : performance neutre `0` dans un club à `1 800 Elo` = exactement `0` ; un joueur MLS conserve exactement son ratio `0,56` sur ses excès positifs MLS tout en gardant `1,00` en Coupe du Monde.
4. **Parité exacte décembre & juin** : $\mathrm{SD}(J \mid \text{poste})$ égal entre les 9 postes à **`±5 %`** près en décembre comme en mai ; gardiens avec/sans stats secondaires à écart-type identique.
5. **Zéro trophée fictif en décembre** : tant qu'aucun rang `≤ 4` n'est mathématiquement garanti par `rank_secured(i)`, `C* = 0` sur le championnat.
6. **Synchronisation API / UI** : `backend/api/src/routes/rankings.mjs` lit les paramètres `(3.5, 1.0)` de la courbe `I*` depuis les métadonnées du run (`spreads` / `settings`, avec repli `major >= 3` → `(3.5, 1.0)`), et aucune version interne (`v11`, `v3`, `VOR`) n'est exposée dans l'interface utilisateur.
7. **Coupes nationales, barrages KO & invalidation $N-1$ (revue Codex PR `#466`)** :
   - Une demi-finale ou finale de coupe nationale dans une ligue à `1 400 Elo` conserve strictement $\tau = 0,35$ (`is_international = False`).
   - En LDC, un tour nommé `Knockout round play-offs` (`stage = 'playoff'`) reçoit exactement le même enjeu que `1/16` (`1,15×`), tandis que les tours de qualification restent à `1,00×`.
   - Si le palmarès publié de la saison $N-1$ change après celui de $N$, `due()` / `stale()` marque immédiatement la saison $N$ à recalculer.
