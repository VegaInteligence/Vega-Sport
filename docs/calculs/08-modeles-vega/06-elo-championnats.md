# Elo des championnats — Niveaux de ligues (`agg.league_levels` & `agg.league_level_seasons`)

> **Objet** : estimer sur une **échelle Elo commune** le niveau structurel et l'incertitude de chaque championnat du monde, afin que :
> 1. chaque nouveau club démarre son Elo au vrai niveau de sa ligue d'entrée (`entry_level`),
> 2. chaque championnat dispose d'un niveau courant exact (`level`) et d'un historique par saison (`league_level_seasons`) pour alimenter `league_translation` (**[Score Vega v11](01-score-vega.md)**, **[Ballon d'Or v3](02-ballon-dor.md)**), `league_factor` (trophées domestiques) et `dom_club_weight`,
> 3. chaque championnat porte un statut honnête **mesuré** vs **provisoire** (avec incertitude `se_j` réaliste).
>
> **Code de référence** : `backend/vega/power.py` (`level_pass`, `league_model`, `move_evidence`, `league_moves`, `league_seasons`), stocké dans `agg.league_levels`, `agg.league_level_seasons`, `agg.league_moves`, `agg.league_move_sets`. *(Audité à 3 voix : Astra 6.2 + Fable 5.2 + Antigravity.)*

---

## 1. Trois grandeurs de ligue strictement distinctes *(P0 — hotfix immédiat `v4.1`)*

L'audit a mis au jour un bug concret en production (`power.py:1283`) : `agg.league_levels.level` appelle aujourd'hui `league_means(strengths, leagues)`, qui moyenne l'Elo **actuel** des clubs groupés par leur **ligue de première saison** (`home_leagues`). Pour la Premier League, ~7 clubs de la cohorte 2021 jouent désormais en divisions inférieures, tirant artificiellement `agg.league_levels.level` de **`~−35` Elo** (soit `~−6 %` sur `league_translation` dans la zone de pente !).

On sépare définitivement les **trois grandeurs** :

| Grandeur | Définition mathématique exacte | Usage exclusif |
|---|---|---|
| **`entry_level`** ($\ell_j$) | Graine structurelle d'un club faisant ses débuts dans la ligue $j$ | Initialiser un nouveau club à son premier match |
| **`agg.league_levels.level`** ($L_j(u)$) | Moyenne Elo à la date $u$ des **membres domestiques actuels** de la ligue $j$ : $\|M_j(u)\|^{-1}\sum_{i \in M_j(u)} R_i(u)$ | Affichage courant de la ligue & contexte daté en cours de saison |
| **`agg.league_level_seasons.level`** ($L_{j,s}^{\text{end}}$ / $L_{j,s}^{\text{open}}$) | Moyenne Elo des **participants réels de la saison $s$** (en fin de saison pour l'historique ; à l'ouverture pour éviter toute fuite dans `move_evidence` ou en cours de saison) | `league_translation`, `league_factor`, `dom_club_weight`, `move_evidence` |

*(Action immédiate indépendante de `v5` : corriger `agg.league_levels.level` pour lire les membres de la saison en cours $L_j(u)$, exclure explicitement les coupes domestiques et de la ligue — `Taça da Liga`, `Coppa Italia`, `FA Cup`, `Coupe de France`, etc. via un garde-fou dédié `is_non_league_competition`, même lorsque `core.competitions.kind IS NULL` — de `agg.league_levels` et `/api/rankings/leagues`, et corriger la variance signée de l'a priori de division en $|t - u|\,\tau_b^2$ via des incréments adjacents indépendants $\ell_{t+1} - \ell_t \sim \mathcal{N}(-b, \tau_b^2)$.)*

### Une saison qui vient de commencer (10 décembre 2026)

Les « membres actuels » $M_j(u)$ sont les clubs qui ont joué la dernière saison du championnat dans la base. Tant que cette saison ne compte que ses premiers matchs, ces clubs ne sont pas le championnat : lu sur son match d'ouverture, un championnat de 20 clubs dont les deux premiers s'affrontent passait de 1 807,5 à 1 942,5 (+135 Elo) le temps d'une journée, et la ligne de la saison dans `agg.league_level_seasons`, que le Score Vega lit en premier, portait la même valeur.

La dernière saison d'un championnat ne vaut pour lui qu'une fois **ouverte** (`power.season_is_open`) :

- les clubs vus dans cette saison sont au moins 75 % de ceux de la saison précédente du championnat dans la base (`SEASON_OPEN_SHARE`) ;
- ou ils ont joué en moyenne 4 matchs de championnat chacun (`SEASON_OPEN_MATCHES`), pour un championnat réduit de plus d'un quart, qui n'atteindrait jamais la part.

Jusque-là, `agg.league_levels.level` est la moyenne des clubs de la saison précédente, à leur Elo du moment, et la ligne de la nouvelle saison dans `agg.league_level_seasons` porte ce même niveau (sans `opening_level`). Dès l'ouverture, ce sont les clubs de la nouvelle saison : un relégué sort, un promu entre. Les saisons antérieures sont écrites telles quelles, quel que soit leur nombre de clubs, et un championnat qui n'a qu'une saison dans la base se lit sur les clubs vus.

Mesuré sur `/api/rankings/leagues` le 10 décembre 2026 (77 championnats servis) : deux étaient lus sur 2 clubs, NB I (2026/2027, 2 clubs contre 12 en 2025/2026) et Irish Premier (2025/2026, 2 clubs contre 10 en 2023/2024, la saison 2024/2025 manquant dans la base). Cas d'échec : `docs/FAILURE_MODES_LOT0_SCHEMA_AND_LEAGUE_V41.md` L0-8 ; preuves : `docs/calculs/09-audit-2026-11/evidence/league-level-season-start/`.

---

## 2. Base prouvée (`League Levels v4`) et diagnostic du biais de `level_pass()`

En `v4`, le système Newton-Gauss combine trois sources :
1. **Matchs inter-ligues (`level_pass`)** : $g_a \mathrel{+}= I_m(r - E)c$, $\Lambda_{aa} \mathrel{+}= I_m E(1 - E)c^2$, divisés par la dispersion $\varphi \approx 0.73$.
2. **Transferts (`move_evidence`)** : $y = c_{\text{après}} - (\alpha + \rho c_{\text{avant}}) \sim \mathcal{N}(-\kappa^*(\ell_b - \ell_a)/400,\; s^2/n_{ab} + \tau_u^2)$ sur années terminées.
3. **A priori hiérarchique** : écarts de division dans le pays + moyenne partagée de confédération intégrée analytiquement (Sherman–Morrison).

**Limites structurelles identifiées sur `v4` *(P0)*** :
- **Jacobien figé et faux estimand** : `level_pass()` suppose $\partial R_h / \partial \ell_{l(h)} = +1$ sur tous les matchs, alors que la sensibilité d'un club à sa graine initiale décroît comme $\prod(1 - K I c E(1 - E)) \approx 0.9735^n$ (`0,36` après 38 matchs inter-ligues, `0,07` après 100 !). En plus, `v4` compte les matchs domestiques d'un promu contre sa nouvelle ligue comme de l'évidence inter-ligues. L'information $\Lambda_{\text{matchs}}$ croît donc linéairement au lieu de saturer (surestimée jusqu'à `~10×` sur les matchs européens récents), ce qui fait tendre `se_j → 0` à tort et sous-pondère les transferts et l'a priori !
- **Un scalaire $\varphi_{\text{eff}}$ ne peut pas réparer un biais qui dépend du temps et de la connectivité**, et propager le jacobien exact des graines 2021 (Option A) résout le bon gradient mais pour le **mauvais estimand** (des graines 2021 dont les matchs 2026 n'informent plus la valeur !). *(Option A reste utile **une seule fois en oracle de diagnostic** pour mesurer exactement la surestimation de $\Lambda_{\text{v4}}$.)*

---

## 3. Architecture cible `League Levels v5`

### A. Cœur du modèle : filtre d'espace d'états sur les modes communs courants *(P0)*
On remplace la passe Newton sur les graines 2021 par le **filtre de Kalman / Newton séquentiel sur les niveaux de ligue courants**, en décomposant exactement la force de chaque club en niveau de sa ligue **courante** plus écart intra-ligue :
$$R_i = \ell_{j(i,s)} + u_i \qquad \left(\sum_{i \in j} u_i = 0\right)$$

1. **Match domestique ($a = b = j$) — étape club uniquement** :
   $$u_h \leftarrow u_h + \Delta R, \qquad u_a \leftarrow u_a - \Delta R, \qquad \Delta R = K I_m W_m (r - E)$$
   *(La contrainte $\sum_{i \in j} u_i = 0$ est automatiquement conservée ; $\ell_j$ ne bouge pas sur un match intra-ligue.)*
2. **Match inter-ligues courant ($a \neq b$) — Kalman sur $\ell$ + projection zéro-somme sur $u$ (zéro double comptage)** *(P0)* :
   - **Jamais de $G(\Delta g)$ dans le score ni la matrice d'information des ligues** : un poids dépendant du résultat brise la moyenne nulle du score et traite un 5–0 comme plusieurs résultats binaires indépendants.
   - **Étape ligue (vraisemblance pure sans $W_m$ ni $I_m$)** : avec $d = e_a - e_b$, $\delta = r - E$, $v = E(1 - E)$, et dispersion $\varphi$ estimée **uniquement sur les matchs inter-ligues** (`~0,80–0,85` car les prolongations réduisent les nuls) :
     $$S = c^2 v^2 d^\top P d + \varphi\,v, \qquad \Delta\ell = \frac{P d \cdot c v}{S}\,\delta, \qquad \ell \leftarrow \ell + \Delta\ell, \qquad P \leftarrow P - \frac{P d d^\top P \cdot c^2 v^2}{S}$$
   - **Étape club résiduelle projetée à somme nulle dans chaque ligue** : le choc résiduel du club domicile $h \in a$ vaut $\delta u_h = \Delta R - \Delta\ell_a$ (et $\delta u_a = -\Delta R - \Delta\ell_b$ pour $a' \in b$), projeté immédiatement pour maintenir **en permanence** $\sum_{k \in a} u_k = \sum_{k \in b} u_k = 0$ :
     $$u_h \leftarrow u_h + \delta u_h, \quad \forall k \in a:\; u_k \leftarrow u_k - \frac{\delta u_h}{n_a}$$
     *(et symétriquement sur $b$). Garantit que les chocs inter-ligues (et leur facteur $W_m = G(\Delta g)$) ne sont **jamais** réinjectés une deuxième fois dans $\ell$ lors du passage de saison.*
3. **Transition inter-saisons (promus/relégués conservatifs exacts + dérive)** *(P0)* :
   - Ne **jamais** appliquer un simple $\ell' = T\ell$ qui traiterait les 3 promus de Championship comme la moyenne du Championship (`1 610`) et les 3 relégués comme la moyenne de Premier League (`1 826`), ce qui ferait perdre artificiellement **`−32,4` Elo par été** à la Premier League !
   - Former l'effectif réel $M_j(s+1)$ de la nouvelle saison en conservant le vrai Elo de fin de saison $R_i = \ell_{k(i)} + u_i$ de chaque club issu de son ancienne ligue $k(i)$ (un club sans historique entre à $\ell_{j,\text{entry}}$ ou $\ell_j - \delta_{\text{promo}}$), puis calculer la nouvelle moyenne de ligue et recentrer les écarts :
     $$\ell_j' = \frac{1}{|M_j|}\sum_{i \in M_j} (\ell_{k(i)} + u_i) = (T\ell)_j + \underbrace{\frac{1}{|M_j|}\sum_{i \in M_j} u_i}_{\bar u_{M_j}^{\text{nouveau}}}, \qquad u_i' = \ell_{k(i)} + u_i - \ell_j'$$
     *(Conservation exacte $R_i' = \ell_j' + u_i' \equiv R_i$ pour chaque club, $\sum_{i \in M_j} u_i' = 0$, et zéro chute artificielle de la PL.)*
   - Propagation de la covariance $P$ (matrice de renouvellement $T_{jk}$ + incertitude de renouvellement + dérive temporelle $q \approx 10$–$15$ Elo/saison ajustée par log-vraisemblance prédictive) :
     $$P' = T P T^\top + \mathrm{diag}\!\left(\frac{k_j\,\sigma_u^2}{n_j^2}\right) + q^2 I \qquad \left(\sigma_u^2 \approx \frac{K\varphi}{2c} \approx 36^2\right)$$
4. **Mise à jour annuelle par transferts (`league_moves`)** :
   - Initialisé par la même covariance a priori hiérarchique $P_0$ (écarts de division $|t - u|\tau_b^2$ + moyenne partagée de confédération Sherman–Morrison).
   - Mise à jour linéaire de Kalman sur chaque paire observée en fin d'année terminée : $H = -(\kappa^*/400)(e_b - e_a)^\top$, bruit $R = s^2/n_{ab} + \tau_u^2$.
5. **Origine gelée et incertitude honnête** :
   - **Vecteur d'origine gelé** $a^\top \ell = L_0$ ($a^\top \mathbf{1} = 1$, figé par édition de modèle — ne jamais ré-élire dynamiquement la cohorte `se < 25`, ce qui peut déplacer toutes les traductions absolues sans changer un seul pronostic !).
   - **Incertitude courante** : $\text{se}_j = \sqrt{(e_j - a)^\top P (e_j - a)}$ (se stabilise naturellement vers `~15` Elo pour une ligue à ~150 matchs européens/an, ne tombe jamais faussement à `0` !).
   - **Hystérésis mesuré / provisoire** : `mesuré` si $\text{se}_j \le 45$ Elo (conservé jusqu'à `52` Elo) **ET** relié par des données (matchs ou transferts) au graphe de référence — une ligue purement a priori reste toujours provisoire.
   - **Critères d'acceptation `v5`** : log-loss inter-ligues out-of-sample $\le 0.6466$, couverture empirique `±2 SE` dans `93–97 %`, pente transferts dans `1,00 ± 0,15`.

### B. Migration anti-circulaire de `league_moves` de `v8` vers `v11` *(P0, prérequis GH `#467`)*
- **Métrique de séjour non traduite et non lissée** :
  - Séjours en ligue domestique seule sur années terminées, joueurs de champ uniquement (`≥ 600` min avant transfert ; tester `≥ 450` min après transfert pour limiter le biais de survie).
  - Taux brut par 90 min issu du moteur football unifié **en sommes linéaires en temps** ($C_{pm}$ = Ledger centré + déviations linéaires brutes des blocs jeu, **JAMAIS** le score match-seul post-Anscombe en $\sqrt{t}$ de [Note du match v2](04-note-du-match.md), dont la division par $\sum t_m$ introduirait un biais `1/√t` sur les entrées en jeu !) : **sans `league_translation`, sans `club_prior`, sans `opp_m`, sans `a_m`, et SANS lissage $N_X / N_Y$** (le bruit est déjà compté dans $s^2/n_{ab}$, et le lissage atténuerait inégalement les séjours avant/après !).
  - **Zéro circularité garantie** : sous `v5` ($R_i = \ell_{j(i,s)} + u_i$), le $\Delta_{\text{Elo}}$ intra-ligue vaut exactement $(u_h - u_a)/400$, **strictement invariant à $\ell_j$ par construction** ($\partial u_S / \partial \ell \equiv 0$). *(Pendant une transition `v4.1`, utiliser soit un mini-Elo indépendant initialisé à `1500` pour les attentes des stints, soit basculer directement sur la décomposition `v5`.)*
- **Centrage `(ligue, saison, poste)` leave-player-out + courbe d'âge** *(P1)* :
  $$c_S = \frac{\sum_{m \in S} C_{pm}}{\sum_{m \in S} t_m} - \bar c_{-p,\; (j,s,r)}, \qquad \text{stayers : } c' = \alpha_r + \rho_r c + \gamma_1(\text{âge} - 27) + \gamma_2(\text{âge} - 27)^2$$
  - Compare des séjours de **même poste** (un ailier reconverti latéral ne crée plus de faux écart de ligue) ; moyenne de cellule lissée avec $n_0 \approx 20$.
  - La **courbe d'âge quadratique** corrige le biais classique des transferts (les jeunes qui montent en PL progressent avec l'âge ; les vétérans qui partent en MLS/Arabie Saoudite déclinent — sans contrôle d'âge, la MLS/Saudi sont sur-estimées !).
  - Prédicteur d'écart de ligue pris à l'**ouverture** de chaque saison : $D_i = L_{b,s_{\text{après}}}^{\text{open}} - L_{a,s_{\text{avant}}}^{\text{open}}$.
- **Ré-estimation et double porte de validation** :
  1. Ré-estimer $\rho_r, \kappa^*, \tau_u$ hors échantillon (tester si $\kappa^*$ diffère entre blocs offensifs et défensifs).
  2. **Gate RMS standardisé `≤ 1,3`** défini rigoureusement sur contrastes held-out matchs-seuls vs transferts-seuls : $\sqrt{\mathrm{mean}\big(d_p^2 / \widehat{\mathrm{Var}}(d_p)\big)} \le 1.3$ avec $d_p = \hat D_p^{\text{match}} - \hat D_p^{\text{move}}$.
  3. **Test de cohérence de forme additive ↔ multiplicative** : vérifier sur les mêmes transferts que $c_{\text{après}}^+ \approx \rho\,c_{\text{avant}}^+ \cdot [\tau(\ell_a)/\tau(\ell_b)]^\eta$ donne $\eta = 1.0 \pm 0.2$.

---

## 4. Univers féminin et harmonisation des deux courbes aval

### A. Univers féminin séparé *(P0 — migration SQL additive requise)*
- Remplacer la constante en dur `WOMEN = frozenset({"l_1SGwQT"})` par des **métadonnées typées genre/compétition** : ajouter `is_women` / `gender` sur `core.competitions` et `core.teams` (colonnes absentes aujourd'hui de `001_core.sql`, avec backfill des éditions existantes ; fusions d'équipes strictement cloisonnées par genre).
- Exclure tous les matchs féminins de $\varphi, h$, des transferts et des classements masculins.
- **Jauge propre ancrée à `1 780`** (jamais `1 500` sur l'axe masculin, qui infligeait mécaniquement $\tau(1500) = 0,508$ à la D1 Arkema !) :
  $$L_{j,w}^{\text{courbe}} = 1780 + (L_{j,w} - L_w^{\text{réf}})$$
  avec référence féminine nommée, `Elo_max` domestique féminin séparé, et statut **provisoire** tant que la couverture inter-ligues (UWCL, WSL, Liga F, Frauen-Bundesliga + transferts féminins) n'identifie pas les écarts entre championnats féminins.

### B. Courbes aval (`league_translation` vs `facteur_rivaux`) — valeurs exactes
- **`league_translation`** (`1780 / 340`, plancher `0,35` atteint à `1 431,6` Elo) : lit la moyenne Elo de la ligue ($L_{j,s}$) et pondère uniquement les performances individuelles positives (*Score Vega v11* & *Ballon d'Or v3* `I`).
- **`facteur_rivaux` (trophées domestiques — remplace la moyenne globale de ligue pour `C*`)** : afin de refléter la **difficulté réelle à remporter le titre** dans les championnats polarisés (où le PSG ou le Bayern dominent leurs poursuivants) tout en récompensant automatiquement un outsider qui les détrône, on évalue la moyenne Elo des **3 meilleurs adversaires du club dans sa ligue** ($E_{\text{rivaux}}(i, j, s) = \text{moyenne Elo des 3 meilleurs clubs de } M_{j,s} \setminus \{i\}$) avec échelle `240` et référence gelée $E_{\text{rivaux},\max}$ (ex. PL `~1 920` Elo) :
  $$\text{facteur\_rivaux}(i, j, s) = \exp\!\left(-\left(\frac{\max(0,\; E_{\text{rivaux},\max} - E_{\text{rivaux}}(i, j, s))}{240}\right)^2\right)$$
  *(Exemples illustratifs à $E_{\text{rivaux},\max} = 1\,920$ : PL `1,000 → 0,50` · LaLiga `0,984 → 0,49` · Serie A `0,869 → 0,43` · Bundesliga Bayern `0,746 → 0,37` vs outsider battant le Bayern `0,895 → 0,45` · Ligue 1 PSG `0,605 → 0,30` vs outsider battant le PSG `0,811 → 0,41`.)*
- **Tableau de référence `league_translation` (et ancien `league_factor` global à `Elo_max = 1 826`, conservé à titre de comparaison)** :

| Elo de ligue ($L_{j,s}$) | `league_translation` (individuel $+$) | `league_factor` global (réf. `v2.2`) |
|---:|---:|---:|
| `1 826` *(PL)* | `1,000` | `1,000` |
| `1 770` *(Top 4 — haut)* | `0,999` | `0,947` |
| `1 730` *(Top 4 — médian)* | `0,979` | `0,852` |
| `1 710` *(Top 4 — bas)* | `0,958` | `0,792` |
| `1 682` *(Ligue 1)* | `0,920` | `0,698` |
| `1 610` *(Championship)* | `0,779` | `0,445` |
| `1 540` | `0,608` | `0,242` |
| `1 521` *(MLS ex.)* | `0,560` | `0,199` |
| `≤ 1 431,6` | `0,350` *(plancher)* | `≤ 0,067` |

- **Incertitude sur la courbe (option propre `v5`)** : pour les ligues encore incertaines (`se_j` proche de `45`), évaluer la moyenne a posteriori $\bar\tau_j = \int \tau(\ell)\,\mathcal{N}(\ell;\,\hat\ell_j, \text{se}_j^2)\,d\ell$ par quadrature de Gauss-Hermite à 7 points afin d'éviter le biais de Jensen près du seuil mesuré.
