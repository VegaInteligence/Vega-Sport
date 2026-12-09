# Note du match v2 — Note individuelle d'un joueur sur un match (`agg.player_match_grades`)

> **Objet** : attribuer une **note sur 100** à la performance d'un joueur sur **un match précis seul** (`50` = match médian ordinaire du poste), en unifiant la Note du match sur le **même moteur football à 9 postes** que **[Score Vega v11](01-score-vega.md)**, **[Ballon d'Or v3](02-ballon-dor.md)** et **[Joueur de la saison](03-joueur-de-la-saison.md)** — en remplacement de l'ancien moteur `v8` (`power.OUTFIELD_BLOCKS` à 6 rôles et `-big_chances_missed`).
>
> **Code cible** : `backend/vega/power.py` (`match_contribution`, `block_covariances`, `grade_references`, `match_index`) et `backend/vega/arrival_grades.py` (notation immédiate dès réception des stats du match), stocké dans `agg.player_match_grades`, `agg.player_grade_editions`, `agg.player_block_cov`. *(Audité à 3 voix : Astra 6.2 + Fable 5.2 + Antigravity.)*

---

## 1. Principes fondamentaux (ce que la note mesure — et ne mesure pas)

- **Un seul match, sans réputation ni niveau de ligue** : la note mesure uniquement ce que le joueur a produit dans ce match par rapport à ce qui est attendu de son poste face à cet adversaire ($\Delta^*$ pré-match).
  - **Zéro `league_translation`**, **zéro `club_prior`**, **zéro `a_m` d'enjeu de compétition** : un attaquant de Ligue 2 ou d'un promu qui met un triplé dans son match obtient une note d'exception ce jour-là (typiquement **`80–85/100`** ; noter que `92/100` correspond à $z = 4.24$, soit ~1 match sur 90 000 !).
- **Échelle universelle `50 = ordinaire`** : grâce à la transformation normale par quantiles sur les matchs complets ($\ge 60$ min) de la dernière année terminée, un gardien, un défenseur central et un avant-centre partagent les mêmes seuils (`> 70` ≈ top `7,1 %` des matchs complets du poste, `< 30` ≈ bas `7,1 %`).
- **Parité temps réel stricte (`arrival_grades.py` ≡ passe horaire)** : le poids de momentum est verrouillé à **`c̃ ≡ 1,0`**, les entrées (Elo pré-match, rôle du match, version de références) sont figées par ligne, et `first_z` n'est gelé qu'une fois la couverture match complète pour l'édition (`player_stats = 'ok'` post-`restore_zeros`, plus `advanced_players` résolu sur les éditions qui publient `core.player_match_advanced`).

---

## 2. Moteur unifié à 9 postes sur un match seul

### A. Passage de 6 rôles `v8` à 9 postes unifiés
- Les 4 postes offensifs sont séparés : `centre_forward`, `attacking_midfielder`, `winger`, `wide_midfielder`, `central_midfielder`, `defensive_midfielder`, `full_back`, `centre_back`, `goalkeeper`.
- Affectation déterministe issue du **slot du match** (`level.judge`), stockée sur la ligne `agg.player_match_grades.role` (jamais réécrite rétroactivement par le rôle majoritaire de saison). *(Dépendance : mettre à jour `SLOT_ROLES` dans `rounds.py` pour inclure `attacking_midfielder` et `wide_midfielder`.)*

### B. Bloc 1 — Ledger centré et standardisé en écarts-types du poste *(P0)*
Soit $t = m/90$, le contexte pré-match borné $\Delta^* = \mathrm{clip}\!\big((R_{\text{own}}^- - R_{\text{opp}}^- + h_m)/400,\; -1.5,\; +1.5\big)$ (sur l'Elo natif du match, avec $h_m = 0$ sur terrain neutre), et $M_k \in \{0, 1\}$ le masque de couverture exact de chaque terme :

1. **Verrouillage `c̃_s^note ≡ 1,0`** *(P0 parité `arrival_grades.py`)* : aucun bonus de momentum ni décote de garbage time sur la note descriptive d'un match seul. Ainsi $\sum_s (0.50\,\mathbb{1}_{\text{but}_s} + 0.10\,\text{xG}_s) \equiv 0.50\,\text{npG} + 0.10\,\text{npxG}$ : l'arrivée décalée de `core.shots` après `core.player_match_stats` ne provoque **aucune dérive de note** (`0,0` point d'écart).
2. **Termes comptables bruts** (tirs au but exclus ; CSC exclus des tirs subis par le gardien ; `own_goals` et `penalties_conceded` retirés de `_discipline_penalty` pour zéro double comptage ; `-big_chances_missed` supprimé) :
   - **Champ (positif-monotone en $\text{xG}$ et en buts — identique à `01` et `02`)** :
     $$L_{\text{out}} = \big(0.50\,\text{npG} + 0.10\,\text{npxG}\big) + \big(0.25\,A + 0.30\,\text{xA}\big) + (P - Q) + 0.55(\text{PW} - \text{PC}) - 0.65\,\text{OG}$$
     *(Un attaquant se créant `1,80 xG` sans marquer reste strictement au-dessus d'un attaquant invisible à `0,00 xG`, tout en restant nettement sous un buteur. Terme penalty $P - Q$ évalué uniquement si buts sur penalty et tentatives/ratés sont conjointement connus, afin qu'un penalty marqué ne vaille jamais `+1,00` au lieu de `+0,22`.)*
   - **Gardien** *(repli agrégé exact inclus pour parité `arrival_grades`)* :
     $$L_{\text{GK}} = 0.75 \cdot \mathrm{clip}\!\Big(\text{xGOT}_{\text{faced}} - (\text{GC} - \text{OG}_{\text{on\_pitch}}) - \hat\beta_{cs}\cdot\text{SoT}_{\text{faced}},\; -3\sqrt{t},\; +3\sqrt{t}\Big)$$
     - Borne en **$\pm 3\sqrt{t}$** (constante `~3,6 σ` à toute durée, unifiée avec `01` et `02`, évitant d'écraser un gardien entré à la 75e qui fait 2 parades décisives).
     - **CSC sur le terrain (`OG_on_pitch`)** : exclure uniquement les buts contre son camp encaissés pendant la présence effective de ce gardien (`[minute_entrée, minute_sortie]` via `core.match_events`, égal à `OG_team` si un seul gardien dispute le match) — évite de créditer un CSC à un gardien déjà sorti ou pas encore entré.
     - **Repli penalty `xGOT`** : sur un tir `situation = 'penalty'` avec `xgot IS NULL`, imputer **`xgot_s = 0,78`** (évite de facturer `-0,75` au lieu de `-0,17` sur un penalty encaissé).
     - **Contrat `SoT_faced` (colonne absente de `core.player_match_stats`)** : compter les tirs cadrés sur ce gardien dans `core.shots` (hors `period = 'penalties'`, `is_own_goal = true` et `is_saved_off_line = true`) ; en l'absence de `core.shots`, repli `saves + max(0, goals_conceded - og_on_pitch)`.
     - Un match **couvert** sans aucun tir cadré subi (`saves = 0` et `goals_conceded = 0`) donne exactement **`0,0`** (distinct d'un flux `xGOT` manquant).
3. **Centrage complet par terme couvert et standardisation en unités-SD 90 min** *(P0)* :
   - Pour chaque terme non centré $k \in \{\text{npxG}, A, \text{xA}, \text{PW}, \text{PC}, \text{OG}\}$, on ajuste une attente pré-match log-linéaire (incluant un indicateur remplaçant $\gamma_k \mathbb{1}_{\text{sub}}$ car les entrants produisent ~20 % plus par minute — et à terme conditionnable sur la force défensive adverse $D_{\text{opp}}$ dès validation de [Elo v2 §2.B](05-elo-clubs-et-selections.md#2-elo-des-clubs-club-elo-v1--protocole-candidat-v2)) :
     $$\lambda_{k,r}(\Delta^*, \text{sub}) = \exp(\alpha_{k,r} + \beta_{k,r}\Delta^* + \gamma_k \mathbb{1}_{\text{sub}})$$
     $$\mu_{L,r}(t, \Delta^*, \text{sub}) = t \cdot \Big[0.60\,M_{\text{shots}}\lambda_{\text{npxG}} + 0.25\,M_A\lambda_A + 0.30\,M_{\text{xA}}\lambda_{\text{xA}} + 0.55(M_{\text{PW}}\lambda_{\text{PW}} - M_{\text{PC}}\lambda_{\text{PC}}) - 0.65\,M_{\text{OG}}\lambda_{\text{OG}}\Big]$$
     *(Si un terme est `NULL`, on masque conjointement le terme observé **et** son attente ; $(P - Q)$ et $L_{\text{GK}}$ sont déjà d'espérance nulle.)*
   - **Standardisation à variance proportionnelle au temps $t$** (ne **jamais** diviser par $\sqrt{t}$, ce qui multiplierait un but à 15 min par $\sqrt{6}$) :
     $$B_L^* = \frac{L - \mu_{L,r}(t, \Delta^*, \text{sub})}{s_{L,r}}, \qquad s_{L,r}^2 = \mathrm{Var}_{\text{ref}}\!\left(\frac{L - \mu_{L,r}}{\sqrt{t}}\right)$$
     *(Ainsi $\mathrm{Var}(B_L^* \mid t) = t$ pour chaque poste — un but de défenseur central ou un arrêt de gardien pèse exactement le poids prévu par la grille !)*

### C. Bloc 2 — Jeu hors-buts sur 1 match (`progression`, `defence`, `retention` / GK secondaires)
- **Mêmes indicateurs et pondérations par poste que [Score Vega v11 §3.B](01-score-vega.md#3-moteur-football-unifié-bloc-1-ledger-en-deux-vitesses--bloc-2-jeu)** : `progression` intégrant **`xt_total` + `xg_buildup`** (de `core.player_match_advanced`, strictement orthogonaux au Ledger) avec valeur nette de dribble pour `W`/`AM`/`WM`, profil `FB` Mendes/Hakimi et repli natif **`line_breaking_passes`** lorsque `core.player_match_advanced` est absent (préserve la couverture immédiate sur les éditions PitchAPI seules) ; `defence` pondérée par poste + `challenge_rate = tackles / (tackles + dribbled_past)` ; `retention` ajustée à la difficulté de passe (`long_balls_total`, `crosses`) et conditionnée aux `touches` (+ `was_fouled`).
- **Transformation exacte à moyenne `0` et variance contrôlée (`v_min = 0,25` + cap composante `±4,0` + `softcap(2,5 ; 4,0)` symétrique par bloc)** *(P0)* :
  - **Volume** (avec $e = t\,\lambda_{j,r}(\Delta^*, \text{sub})$, $A(x) = 2\sqrt{x + 3/8}$, espérance exacte $a(e) = \mathbb{E}_{\text{Pois}(e)}[A(X)]$ et variance exacte $v(e) = 4(e + 3/8) - a(e)^2$ précalculées dans une petite table gelée — jamais le naïf $2\sqrt{e + 3/8}$ qui introduit un biais de concavité de `-0,13` !) :
    $$D_j = \mathrm{clip}\!\left(\sqrt{t}\,\frac{A(x) - a(e)}{\sqrt{\max(v(e),\; 0.25)}},\; -4.0,\; +4.0\right)$$
    *(Le plancher explicite **`v_min = 0,25`** + le cap composante **`±4,0`** empêchent les événements ultra-rares d'exploser la note : pour `errors_led_to_goal` à $e = 0,005$, $v(e) = 0,0063$ donnerait `-14,1 SD` brut contre **`-2,23 SD`** avec `v_min = 0,25`. Pour les indicateurs courants où $v(e) \ge 0,25$, chaque indicateur a moyenne `0` et écart-type exact `√t` = `0,408 / 0,527 / 0,707 / 1,000` à 15/25/45/90 min ; pour les indicateurs ultra-rares où $v(e) < 0,25$, la variance est volontairement amortie sous `t` pour bloquer les outliers d'événement unique.)*
  - **Conditionnel** (`accurate_passes`, `duels`, `aerials`, `long_balls`) : $D_j = \mathrm{clip}\!\big((M - H_m) / s_{\text{cond},r,90},\; -4.0,\; +4.0\big)$ (0 tentative $\Rightarrow 0,0$).
  - **Normalisation par bloc unitaire à $t = 1$ & compression douce symétrique** : chaque bloc combinant des indicateurs $a_j$ est divisé par sa propre variance de référence $\sqrt{a^\top \Gamma_{r,b} a}$ afin que **chaque bloc $B_b^*$ ait $\mathrm{Var}(B_b^* \mid t = 1) = 1$**, puis passé dans la **compression douce symétrique `softcap(2,5 ; 4,0)`** (identique sur `progression`, `defence`, `retention` et blocs GK, alignée avec `01`, `02` et `03` — supprime le plafond de verre `±2,0 SD` qui bridait les matchs défensifs d'exception des `CB`/`DM`) avant combinaison BLP.
- **Grille unifiée des 9 postes** (strictement identique à Score Vega v11 & Ballon d'Or v3) :
  - `CF` / `W` : `80 %` Ledger · `10 %` Prog · `5 %` Déf · `5 %` Rét *(à 80 % Ledger, les paliers par nombre de buts restent visibles : 0 but/passe $\le 57$, 1 but `57–70`, doublé `70–79`, triplé `79–84` ; le jeu hors-buts et xG/xA départagent finement au sein de chaque palier)*
  - `AM` : `55 %` Ledger · `25 %` Prog · `10 %` Déf · `10 %` Rét
  - `WM` : `55 %` Ledger · `20 %` Prog · `12,5 %` Déf · `12,5 %` Rét
  - `FB` : `35 %` Ledger · `30 %` Prog · `25 %` Déf · `10 %` Rét
  - `CM` : `35 %` Ledger · `25 %` Prog · `20 %` Déf · `20 %` Rét
  - `DM` : `20 %` Ledger · `20 %` Prog · `40 %` Déf · `20 %` Rét
  - `CB` : `10 %` Ledger · `15 %` Prog · `55 %` Déf · `20 %` Rét
  - `GK` : `60 %` Arrêts (`xGOT`) · `20 %` Relance · `10 %` Aérien · `10 %` Profondeur.

### D. Règle unique sans inflation pour les blocs manquants *(résout la contradiction §2.C vs §2.D)*
On remplace la renormalisation amplificatrice $\sqrt{v_{\text{full}}/v_{\text{obs}}}$ (qui multipliait un `CB` sans stats défensives par **`6,1×`** !) par la **meilleure prédiction linéaire (BLP / MMSE)** sans aucune inflation de variance :
$$C_0 = \Big(w_M + \Sigma_{r,MM}^{-1}\Sigma_{r,MU} w_U\Big)^\top B_M^*$$
- **Gardiens** : politique explicite $\Sigma_{\text{GK},UM} := 0$ $\Rightarrow$ **imputation exacte à `0,0` des blocs secondaires absents, jamais de re-scaling `60 → 100 %`** ! (Exige une observation `shot_stopping` valide, y compris `0` tir cadré vérifié.)
- **Seuil de publication de couverture ($R_M^2$)** :
  $$R_M^2 = \frac{\mathrm{Var}(C_0)}{w_r^\top \Sigma_r w_r} \ge 0.50$$
  On publie la note officielle uniquement si $R_M^2 \ge 0.50$ (un match `Ledger seul` reste publiable pour `CF` `0,98`, `AM` `0,79`, `GK` `0,86`, mais **non publié** pour `CB` `0,03`, `DM` `0,14`, `FB` `0,43`, `CM` `0,46`).
- **Dispersion de compétition $\kappa_{r,c}$** : estimée **strictement sur les matchs à couverture complète** (empêche une ligue pauvre en stats de ré-inflater artificiellement la variance via $s_{r,c}$ !).

---

## 3. Alignement des entrées en jeu, quantiles, discipline et Note moyenne

### A. Alignement de médiane pour les entrées en jeu asymétriques *(P0)*
Sur les postes offensifs très asymétriques (`CF`, `W`), la médiane à 90 min est négative ($m_r(1) \approx -0.76$ SD car ~65 % des matchs n'ont ni but ni passe) ; sans correction, une entrée anodine de 15 min où rien ne se passe se retrouve **au-dessus** du groupe 0-but des titulaires et reçoit **`56/100`** !
- **Correction exacte par courbe médiane 1-D gelée par poste** :
  $$C_{\text{adj}} = C_0 - \hat m_r(t) + \hat m_r(1)$$
  *(Identité exacte à $t = 1$ ; une entrée anodine de 15 min atterrit autour de **`50/100`**, et un but marqué en 15 min obtient **`~61–62/100`**, au même niveau qu'un but de titulaire !)*

### B. Courbe normale par quantiles (`grade_references` / `match_index`)
1. Sur les matchs complets ($\ge 60$ min, couverture complète) de la dernière année terminée de référence, on poole les deux premiers moments par `(poste, compétition)` avec $a = n / (n + 300)$ :
   $$\mu_* = a\mu_{r,c} + (1 - a)\mu_r, \qquad s_*^2 = a(s_{r,c}^2 + \mu_{r,c}^2) + (1 - a)(s_r^2 + \mu_r^2) - \mu_*^2$$
   et on stocke 2 001 quantiles de $z_1 = (C_{\text{adj}} - \mu_*) / s_*$ (plus la taille de référence $n_r$ ; au-delà de P0,5 / P99,5, extension linéaire par la dernière pente intérieure plutôt que vers un unique maximum bruité).
2. Transformation en score normal par rang moyen déterministe (aucun bruit aléatoire), plafonnée à $[0.5/n_r,\; 1 - 0.5/n_r]$ :
   $$z_0 = \Phi^{-1}(p(z_1))$$

### C. Pénalité disciplinaire post-quantile et dépendante de la minute *(P1)*
Appliquée **après** la transformation en quantiles (afin qu'un carton rouge coûte exactement le même nombre de `z` à un `CF` qu'à un `CB`, au lieu de faire chuter un `CF` de `-2,2 z` à travers le bloc dense `0 but` !) et **modulée par le temps restant** ($T \in \{90, 120\}$, non cumulé entre 2e jaune et rouge) :
- **Minute d'expulsion $m$** : lue **explicitement dans `core.match_events.minute`** (`event_type = 'red_card'`, bornée à `[1, T]`) — **jamais approximée par `minutes_played` pour un remplaçant** (un entrant à la 75e expulsé à la 80e a `minutes_played = 5`, ce qui lui infligerait à tort une pénalité d'expulsion à la 5e minute !). Repli `minutes_played` autorisé uniquement pour un **titulaire** si `core.match_events` est absent.
$$z_{\text{final}} = \mathrm{clip}\!\big(z_0 - \delta(m),\; -4.5,\; +4.5\big)$$
- **Carton rouge direct** : $\delta_{\text{red}}(m) = 0.45 + 0.95\,(1 - m/T)$ *(moyenne `~0,75` ; rouge à la 10e $\Rightarrow -1,29\,z$, donc visible même sous 20 min via $|z| \ge 1,0$ ; rouge à la 89e $\Rightarrow -0,46\,z$).*
- **Deuxième jaune** : $\delta_{2\text{Y}}(m) = 0.33 + 0.70\,(1 - m/T)$ *(moyenne `~0,55`).*
- **Note finale affichée** :
  $$\text{Note du match} = \frac{100}{1 + 10^{-z_{\text{final}} / 4}}$$

### D. Parité `arrival_grades.py`, prérequis BDD, seuils d'affichage et Note moyenne de saison
- **Garde-fous de parité temps réel** :
  1. **Condition de gel de `first_z`** : vérifier **`core.match_coverage.player_stats = 'ok'`** (et exécuter `restore_zeros` avant le test — **jamais** `xg IS NOT NULL` brut, qui reste `NULL` sur ~48 % des lignes PitchAPI sans tir !). De plus, comme `xt_total`, `xg_buildup`, `progressive_passes` et `progressive_carries` proviennent de `core.player_match_advanced`, sur toute édition couverte par `advanced_players`, publier la note en provisoire sans geler `first_z` tant que `core.match_coverage.advanced_players NOT IN ('ok', 'unavailable')` (empêche toute dérive entre la notation à l'arrivée et la passe horaire).
  2. **Migration additive sur `agg.player_match_grades` & versionnement honnête** : persister `elo_own_pre`, `elo_opp_pre`, `role`, `ref_version` et `engine_version` sur la ligne : un recalcul historique d'Elo ou le basculement d'année de référence ne réécrit jamais rétroactivement les notes publiées d'une saison passée. Le champ `engine_version` doit refléter exactement le moteur réellement exécuté (`"match-grade-v1"` tant que le pipeline live tourne sur `match_contribution` / `match_index`, et `"match-grade-v2"` uniquement une fois le moteur 9 postes Anscombe + BLP branché en production).
- **Affichage d'une entrée en jeu** : affichée si `minutes ≥ 20`, ou si `minutes < 20` et $|z_{\text{final}}| \ge 1,0$.
- **Note moyenne de match sur la saison** *(indicateur descriptif de fiche joueur, explicitement libellé **« Note moyenne »** et jamais classé à côté de [Joueur de la saison](03-joueur-de-la-saison.md))* :
  - Moyenne pondérée par les minutes des $z_{\text{final}}$ sur les matchs de **`20` minutes ou plus** : $\bar z = \sum m_i z_i / \sum m_i$, $\text{Note moyenne} = 100 / (1 + 10^{-\bar z / 4})$.
  - Seuils conservés : `≥ 60 min` pour Meilleur joueur du match / Équipe de la journée / Joueur de la semaine ; **`Σ minutes ≥ 450` ($\sum t_i \ge 5$)** pour les listes de l'annuaire (remplace `≥ 5 matchs` qui laissait passer 5 entrées de 20 min = 100 min) ; `max(450, arrondi(0,4 × minutes max))` pour les meneurs de l'accueil.

### E. Calculs d'affichage dérivés (rang, forme récente, couleurs)
- **Rang dans le match** : `1 + #{notes affichées du match avec z > z_joueur}` sur le nombre de notes affichées (`matchGradeRank` côté site & SQL `performance.mjs` / `rankings.mjs`).
- **Forme récente** : 10 derniers matchs notés, ligne de référence = note du $\bar z$ moyen de ces matchs (un but ou une passe décisive inconnus s'affichent `—`, un zéro observé `0`).
- **Paliers de couleur (`gradeTone`)** : `≥ 70` ($z \ge 1,47$, top ~`7 %`) · `60–70` (~`17 %`) · `40–60` (match ordinaire) · `30–40` (~`17 %`) · `< 30` (bas ~`7 %`).
- **Filtre « Note Vega minimale »** : porte sur la note moyenne de saison (majorité des joueurs entre `40` et `65`).
