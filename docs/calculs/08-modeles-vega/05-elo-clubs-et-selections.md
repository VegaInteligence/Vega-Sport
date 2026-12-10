# Elo des clubs et des sélections (`agg.team_elo`)

> **Objet** : maintenir en continu une force **Elo** pré-match et post-match pour chaque **club** et chaque **équipe nationale** du monde, sur une échelle où `400` points d'écart correspondent à un rapport de chances de `10` contre `1` sur les **points attendus** ($E = P(V) + \tfrac{1}{2}P(N)$). Cet Elo alimente les attentes pré-match ($\Delta_{\text{Elo}}$), la difficulté adversaire ($\text{opp}_m$), l'a priori club de **[Score Vega v11](01-score-vega.md)**, les pronostics de match, et le niveau des **[championnats](06-elo-championnats.md)**.
>
> **Code de référence** : `backend/vega/power.py` (`elo_updates`, `nation_updates`, `elo_passes`, `refresh_elo`), stocké dans `agg.team_elo` et `agg.team_power`. *(Audité à 3 voix : Astra 6.2 + Fable 5.2 + Antigravity.)*

---

## 1. Univers séparés, matchs lus et déduplication

- **Deux graphes disjoints** : les **clubs** et les **sélections nationales** ne se rencontrent jamais ; ils sont déroulés en deux passes dédiées (`elo_updates` pour les clubs ; `nation_updates` pour les sélections). Les clubs féminins forment également un graphe séparé (voir [Elo des championnats](06-elo-championnats.md)).
- **Périmètre des matchs** :
  - **Clubs** : toutes les compétitions officielles (PitchAPI, Opta, open-matchday, coupes nationales et continentales UEFA/CONMEBOL/CONCACAF/CAF/AFC, Coupe du Monde des Clubs).
  - **Sélections** : tous les matchs internationaux FIFA A reconnus (**amicaux inclus au poids `0,50`** dans le calcul de l'Elo sélections, tandis que **Score Vega v11 et Ballon d'Or v3 restent strictement limités aux compétitions officielles hors amicaux**).
  - **Exclus** : matchs club vs sélection, tournois non-FIFA (`CONIFA`, `Island Games`, etc.), archives pré-ère live, équipes « à déterminer ».
- **Déduplication inter-sources** : un match entre les mêmes équipes canoniques à `±3` jours est candidat à la déduplication uniquement après vérification de l'orientation domicile/extérieur, du score, de l'édition et du tour/manche (empêche d'avaler un vrai aller-retour ou double confrontation en 72 h).
- **Convention de résultat** : temps réglementaire + prolongations (`home_score` / `away_score` post-ET) ; une séance de **tirs au but compte comme un nul (`0,5`)**. *(Note sur le protocole `v2` : les prolongations ne fournissent jamais de multiplicateur de marge de buts ; prérequis BDD : vérifier que `home_score_90` / `away_score_90` — ou un indicateur de prolongations issu de `core.match_events` — sont bien alimentés sur PitchAPI et Opta, pas uniquement sur `open-cups`.)*

---

## 2. Elo des clubs (`club-elo-v1` → `club-elo-v2` actif en production)

### A. Socle `v1` et activation `club-elo-v2`
Avant le match entre domicile $A$ et extérieur $B$ ($c = \ln(10)/400$) :
$$E_A = \frac{1}{1 + 10^{(R_B - R_A - h_m)/400}}, \qquad E_A = P(V_A) + \tfrac{1}{2}P(N), \qquad h_m = \begin{cases} 0 & \text{terrain neutre} \\ 60 & \text{sinon} \end{cases}$$
Après le match, avec $r_A \in \{1,\; 0.5,\; 0\}$ et $K = 20$ :
$$R_A \leftarrow R_A + K\,I_m\,(r_A - E_A), \qquad R_B \leftarrow R_B - K\,I_m\,(r_A - E_A)$$
- **Point d'entrée d'un club** : jamais `1500` arbitraire, mais le **`entry_level` $\ell_j$ de son championnat d'entrée** (issu de [Elo des championnats](06-elo-championnats.md), éventuellement ajusté de $-\delta_{\text{promo}} \approx -50$ pour un club nouvellement apparu en tant que promu).
- **Enjeu $I_m = \text{prestige} \times \text{tour}$** : `1,00` championnat/coupe nationale · `1,04` Conference · `1,08` Europa/Sudamericana · `1,10` CdM Clubs · `1,15` LDC/Libertadores/CONCACAF/CAF · tours : KO `1,05`, demie `1,10`, finale `1,15` (soit `1,15² = 1,3225` en finale de LDC — déjà validé out-of-sample en **score de Brier** : `0,1659 → 0,1655`).

### B. Cinq évolutions candidates `club-elo-v2` *(strictement soumises à validation out-of-sample rolling-origin)*

> **Garde-fou d'audit (P0)** : tout changement de `club-elo-v2` ou de ses constantes calibrées (`CLUB_MARGIN_LAM = 0.5`, `CLUB_MARGIN_A = -1.7686`, `CLUB_MARGIN_B = 0.6031` ajustés par moindres carrés non linéaires, `POOLED_HOME_PRIOR = 250`) décale l'ensemble des $\Delta_{\text{Elo}}$ historiques ; il impose donc un **bump atomique** `(elo_version, params, α/β, grade_refs)` — assuré en base par la table dédiée `agg.club_elo_runs` (migration `-- vega:online` `226_club_elo_runs.sql`, dont le tuple complet `(version, margin_lam, margin_a, margin_b, pooled_home_prior)` est comparé par `worker.elo_due()` et `power.stale_rankings()`) — et une vérification que la moyenne PL / Top 5 reste à `±5` Elo (ou ré-ancrage de `1780`). *(À plus long terme, le successeur recherche identifié pour remplacer Elo clubs + pronostics de match est le modèle d'état continu `Vega-MatchNet v2 / CT-THSSM` validé sur `Vega-Prediction`.)*

1. **Multiplicateur de marge de buts borné ET normalisé à espérance nulle *(P0)*** :
   - **Pourquoi le `G(Δg)` brut est biaisé** : un multiplicateur brut $G \ge 1$ sans normalisation (a) gonfle silencieusement $K_{\text{eff}}$ (`20 → ~22,8`), et (b) introduit un **biais systématique de sur-notation des favoris** ($\mathbb{E}[G(r - E) \mid x] = \mathrm{Cov}(G, r \mid x) > 0$, environ `+25` Elo à l'équilibre pour les favoris en club et `+80` Elo pour les favoris de sélections face aux petites nations !).
   - **Rejet explicite du facteur FiveThirtyEight `2.2 / (0.001·(R_w - R_l) + 2.2)`** : il présente un pôle à `-2200`, explose hyperboliquement sur les upsets (`×1,83` à `-1000`), et sur-corrige d'un facteur `~3×` les marges du football (calibré sur la NFL).
   - **Formule propre retenue pour les deux univers (clubs ET sélections)** :
     $$G_\lambda(\Delta g) = \big[\log_2\!\big(1 + \min(|\Delta g|,\; 5)\big)\big]^\lambda$$
     *(pour $\lambda = 0.5$ : `1,00 · 1,26 · 1,41 · 1,52 · 1,61`, plafonné à 5 buts d'écart — remplace aussi la formule non plafonnée `(11 + Δg)/8` des sélections qui donnait `3,125` sur un `14–0` !)*
     $$W_m = \begin{cases} 1.0 & \text{si nul, prolongations (120 min) ou tirs au but} \\ \dfrac{G_\lambda(\Delta g)}{\bar g_\lambda(x_m)} & \text{si match décisif en 90 min} \end{cases}$$
     où $x_m = R_{\text{vainqueur}} - R_{\text{perdant}} + s_m h_m$ est l'avantage Elo pré-match du **vainqueur** ($s_m = +1$ si le club domicile gagne, $s_m = -1$ si le club extérieur gagne), et la normale conditionnelle est paramétrée strictement au-dessus de `1` (puisque $G_\lambda(\Delta g) \ge 1$ sur tout match décisif) :
     $$\bar g_\lambda(x) = \mathbb{E}_{\text{train}}[G_\lambda \mid \text{décisif}, x] = 1 + \exp\!\big(a + b\,\mathrm{clip}(x, -800, +800)/400\big)$$
     *(Contrairement à $g_0 e^{\eta x / 400}$ qui passe sous `1,0` sur les gros upsets $x < 0$ et réintroduit un biais pro-upset, $1 + e^{a + bx/400} > 1$ tend proprement vers `1,0` quand $x \to -\infty$. Ajusté chronologiquement, par construction $\mathbb{E}[W(r - E) \mid d] = \mathbb{E}[r - E \mid d]$ : zéro biais et $K_{\text{eff}} \equiv K$.)*
   - **Optimisation jointe** : grille $(K, \lambda) \in \{16\ldots 24\} \times \{0, \tfrac{1}{4}, \tfrac{1}{2}, \tfrac{3}{4}, 1\}$ comparée séparément à `club-elo-v1` et `nations-elo-v1`. *(Option prolongations : une fois `home_score_90` / `away_score_90` vérifiés sur PitchAPI + Opta, tester également $r = 0.75$ pour une victoire en prolongations avec $W_m = 1$.)*
2. **Régression inter-saisons strictement conservative (`γ = 0` par défaut)** :
   - **Rejet du rappel vers $\ell_{\text{div } N}$ issu de `league_model`** : circulaire et non conservatif (injecterait `+29` Elo par été en Premier League et retirerait `-25` Elo en Championship !).
   - Si testé en `v2`, tester uniquement des variantes **à somme strictement nulle** déclenchées par club au premier match après la plus longue coupure inter-saisons de sa ligue ($\ge 21$ jours — gère nativement les ligues calendaires MLS/Brésil et les tours préliminaires de juillet) :
     - **Variante A** : rappel des participants vers la **moyenne réelle de fin de saison des membres de la division $N$** : $R_i \leftarrow R_i + \gamma(\bar R_{\text{div } N,\text{fin}} - R_i)$ (ou cohorte de clubs conservés seuls avec $\gamma = 0$ pour promus/relégués).
     - **Variante B (boost de $K$ de début de saison)** : $K_m = K(1 + \kappa_0\,2^{-(n_h + n_a)/10})$, 100 % conservatif et sans aucun a priori arbitraire sur les promus.
   - Valider à la fois sur les 10 premières journées **et** sur la saison complète (promus/relégués rapportés séparément).
3. **Avantage du terrain $h_m$ avec pooling partiel** :
   - Utiliser un indicateur de terrain réel $h_m = H_g (v_h - v_a)$ (détection de l'hôte étendue hors Coupe du Monde, gérant terrains neutres et hôtes désignés à l'extérieur).
   - Tester jusqu'à 8 groupes `(confédération × domestique/continental)` lissés vers la moyenne globale $\hat H_g = (n_g \tilde H_g + 1500 \bar H)/(n_g + 1500)$ (gelés par année sportive) contre la référence globale `60`.
4. **Signal hybride Résultat / xG strictement à somme nulle** :
   - Sur les matchs couverts en `xG`, tester un signal hybride continu dans l'équation de mise à jour (repli `100 %` résultat discret si `xG` absent ; la colonne `agg.team_elo.result` conserve strictement le résultat officiel discret `1 / 0,5 / 0` pour les bilans V/N/D) :
     $$r_A^{\text{hyb}} = (1 - \alpha_{\text{xG}})\,r_A + \alpha_{\text{xG}}\,\sigma\!\Big(\beta_{\text{xG}}\,\mathrm{clip}\big(\text{xG}_A - \text{xG}_B,\; -3.0,\; +3.0\big)\Big)$$
     avec $\sigma(u) = 1 / (1 + e^{-u})$, grille $\alpha_{\text{xG}} \in \{0.00,\; 0.20,\; 0.30,\; 0.35\}$ et $\beta_{\text{xG}}$ calibré par vraisemblance sur la fenêtre d'entraînement (`~0,7–1,0`).
   - Par antisymétrie ($\sigma(-u) = 1 - \sigma(u)$), **$r_A^{\text{hyb}} + r_B^{\text{hyb}} \equiv 1$ strictement** (zéro dérive de masse Elo) : amortit les victoires « hold-up » (`1–0` sur `0,4 xG` vs `2,8 xG`) tout en laissant `65–80 %` du poids au résultat réel.
5. **Décomposition Attaque ($A_i$) & Défense ($D_i$) par club** :
   - Maintenir en parallèle de l'Elo global deux indices régularisés en continu par club (Elo/Poisson sur buts + `xG`, ajustés à l'adversaire et au terrain, soumis au même protocole rolling-origin).
   - Double débouché : (i) classements dédiés **Attaque / Défense** côté site, et (ii) centrage du Ledger offensif des modèles joueurs ([Score Vega v11](01-score-vega.md), [Ballon d'Or v3](02-ballon-dor.md), [Note du match v2](04-note-du-match.md)) sur la **force défensive adverse $D_{\text{opp}}$** plutôt que sur le seul Elo global $\text{Elo}_{\text{opp}}$ (distingue un club offensif perméable d'un bloc défensif hermétique à Elo global égal — activation conditionnée au backtest comparatif).

---

## 3. Elo des sélections nationales (`nations-elo-v1` → `v2`)

- **Base actuelle (`v1`, depuis le `2021-07-01`)** : graines FIFA `2021-02-18` centrées sur `1500` (`1500 + p - p̄`), $K_n = 30$, $h_n = 60$ (`0` sur terrain neutre), marge `(11 + Δg)/8` (non plafonnée), poids de classe (`CdM 1,30 · Euro/Copa/CAN/Asie/Gold 1,20 · Nations League 1,05 · Qualifs 1,00 · Mineurs 0,75 · Amicaux 0,50`), classement mondial actif sur `2` ans et provisoire sous `8` matchs sur `4` ans.
- **Améliorations `nations-elo-v2` (à backtester contre `v1`)** :
  1. Remplacer la marge non plafonnée `(11 + Δg)/8` par la famille bornée et normalisée $G_{\lambda_n}(\Delta g)/\bar g_{\lambda_n}(x)$ ($\lambda_n \approx 0.75$–$0.8$, plafond 5 buts) pour supprimer les ~`+80` Elo de biais pro-UEFA/AFC sur les matchs contre les petites nations.
  2. Ré-estimer $h_n$ empiriquement sur les matchs non neutres de sélections (vraisemblablement `75–95`, plus élevé qu'en clubs).
  3. Lors d'un replay historique propre, démarrer sur l'édition FIFA **`2021-05-27`** (départ `2021-05-28`, avant l'Euro 2020 et la Copa América 2021 plutôt que de couper ces tournois au 1er juillet).
  4. **Détecteur de dérive inter-confédérations (via l'ancre d'effectif $Q_n$ de §4)** : les sélections disputant ~95 % de leurs matchs dans leur propre confédération entre deux Coupes du Monde, auditer trimestriellement l'écart moyen par confédération $\bar R_{\text{conf}} - \bar R_{\text{pont}}(\bar Q_{\text{conf}})$ (UEFA, CONMEBOL, CAF, AFC, CONCACAF, OFC) pour détecter toute dérive structurelle d'échelle avant qu'elle ne biaise les pronostics ou le pont de §4.

---

## 4. Pont d'échelle Clubs ↔ Sélections *(VERROUILLÉ — pour Score Vega v11 & Ballon d'Or v3)*

Les clubs et sélections n'ayant aucun match commun, **les joueurs sont l'unique monnaie commune identifiée** entre les deux graphes. On verrouille le **pont hybride calibré par la composition d'effectif (Option C)** :

1. **Calibration annuelle gelée par l'Elo moyen des clubs de l'effectif** :
   - Pour chaque sélection nationale $n$ dont $\ge 60\,\%$ des minutes jouées sur les 24 derniers mois proviennent de joueurs évoluant dans un club à Elo mesuré :
     $$Q_n = \frac{\sum_p m_{p,n}\,R_{\text{club}}(p)}{\sum_p m_{p,n}}$$
   - Régression linéaire pondérée (WLS, refittée une fois par an et **gelée pour toute l'année sportive**) :
     $$\tilde R(R_{\text{nat}}) = a_{\text{nat}} + b_{\text{nat}} \cdot (R_{\text{nat}} - 1500)$$
     *(Garde-fous de cohérence vérifiés au fit WLS : $b_{\text{nat}} \in [0.35,\; 0.95]$, $a_{\text{nat}} \in [1350,\; 1700]$, Top 5 mondial ponté entre `1 800` et `2 000`, moyenne du plateau Coupe du Monde entre `1 680` et `1 780`, rang FIFA $\ge 150$ sous `1 432`. **Repli déterministe si couverture insuffisante** : $1750 + 0.50(R_{\text{nat}} - 1900) \equiv 1550 + 0.50(R_{\text{nat}} - 1500)$, soit Espagne `2 120 → 1 860`, France `2 050 → 1 825`, Maroc `1 850 → 1 725`, Saint-Marin `900 → 1 250` — ne jamais utiliser une pente `0,90` qui projetterait une sélection au-dessus des meilleurs clubs mondiaux à `2 058` Elo !)*
2. **Traduction de match $\tau_m$ et multiplicateur adversaire $\text{opp}_m$** :
   - Pour tout **tournoi final ou division homogène** (Coupe du Monde, Euro, Copa América, CAN, Coupe d'Asie, Gold Cup, et **chaque ligue A/B/C/D séparée** de la Nations League — ainsi que les coupes continentales clubs / CdM des Clubs 32 éq. sur leur Elo club natif), on gèle avant le coup d'envoi du tournoi le plateau $P_E$ = **moyenne $\tilde R$ non pondérée des participants déclarés** *(le nombre de matchs par équipe n'est pas connu avant le coup d'envoi d'un tournoi KO)*.
   - Pour les **qualifications** et tournois mineurs hétérogènes (où la France `1 960` croise Saint-Marin `1 150`), aucun plateau n'existe : **$P_E = -\infty$**.
   - Pour un joueur affrontant un adversaire d'Elo ponté $\tilde R_{\text{opp}}$ (ou $\text{Elo}_{\text{opp}}$ en coupe continentale clubs), on protège le plateau contre les écarts extrêmes (`> 150` Elo sous le plateau, ex. Auckland City `1 250` en CdM des Clubs 32 équipes) :
     $$\rho_m = \min\!\Big(1780,\; \max\!\big(\tilde R_{\text{opp}},\; \min(P_E,\; \tilde R_{\text{opp}} + 150)\big)\Big), \qquad \tau_m = \max\!\left(0.35,\; \exp\!\left(-\left(\frac{[1780 - \rho_m]_+}{340}\right)^2\right)\right)$$
     $$\text{opp}_m^{\text{SV}} = \mathrm{clip}\!\left(1 + \frac{\tilde R_{\text{opp}} - \rho_m}{2000},\; 0.90,\; 1.10\right) \quad (\text{BO v3 : } [0.95,\; 1.05])$$
3. **Garanties exactes sur les cas tests** :
   - **Demi-finale Euro Espagne–France** ($\tilde R_{\text{opp}} \approx 1960$, $P_E \approx 1790$) $\Rightarrow$ $\rho_m = 1780$, **`τ = 1,000`**, `opp_m = 1,09` (pleine valeur élite).
   - **Qualification France 7–0 Saint-Marin** ($P_E = -\infty$, $\tilde R_{\text{opp}} \approx 1150$) $\Rightarrow$ pour un joueur français **`τ = 0,350`** (plancher absolu) ; pour le gardien de Saint-Marin face à la France ($\tilde R_{\text{opp}} \approx 1960$) **`τ = 1,000`**, `opp_m = 1,09` (arrêter des tirs d'élite vaut bien une difficulté élite !).
   - **Poule CdM Argentine–Arabie Saoudite** ($P_E \approx 1740$, $\tilde R_{\text{opp}} \approx 1560$) $\Rightarrow$ $\rho_m = 1710$, $\tau \approx 0,958$, `opp_m = 0,925` (cohérent avec un match de LDC contre un petit poucet).
   - **CdM des Clubs Bayern–Auckland City** ($P_E \approx 1700$, $\text{Elo}_{\text{opp}} \approx 1250$) $\Rightarrow$ $\rho_m = 1400$, **`τ = 0,350`** (un `10–0` contre un club océanien amateur ne reçoit jamais le plateau `~0,95` de la phase de groupes !).
   - **Nations League Ligue A vs Ligue D** : plateau distinct par division (`~1 840 → τ = 1,00` en Ligue A vs `~1 300 → τ = 0,35` en Ligue D).
4. **Séparation stricte avec $\Delta_{\text{Elo}}$** : les attentes intra-match ($\Delta^* = \mathrm{clip}((R_{\text{own}} - R_{\text{opp}} + h_m)/400,\; -1.5,\; +1.5)$) restent sur l'**Elo natif des sélections** (jamais ponté) ; le pont sert uniquement à $\tau_m$ et $\text{opp}_m$.

---

## 5. Score sur 100 d'un club et d'une sélection (`outOf100`)

Utilisé sur `/api/rankings/power?kind=clubs` (et `/api/rankings/leagues`) avec l'ancre fixe **`R_ref = 1500`** (`FIXED_ELO_ANCHOR = 1500` dans `rankings.mjs`) sur chaque univers natif versionné :
$$\text{Score}_{/100} = \frac{100}{1 + 10^{-(R - 1500)/400}}$$
Interprétation exacte : **points attendus sur 100 matchs sur terrain neutre contre une équipe de référence à `1 500` Elo** (une victoire = `1`, un nul = `0,5`, une défaite = `0` — et non une probabilité brute de victoire sans nuls). Si l'origine d'un univers se déplace de $b$, sa référence `R_ref` doit se déplacer du même $b$.
