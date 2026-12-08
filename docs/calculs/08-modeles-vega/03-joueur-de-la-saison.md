# Joueur de la saison d'une compétition — Moteur Score Vega v11 restreint à une compétition

> **Objet** : classer les joueurs au sein **d'une seule compétition-saison donnée** (ex. Ligue 1 `2026/27`, Premier League `2026/27`, Ligue des Champions `2026/27`, Coupe du Monde `2026`, Euro `2028`) en reprenant **exactement le moteur football à 9 postes de [Score Vega v11](01-score-vega.md)**, mais en ne lisant **strictement que les matchs de cette compétition et rien d'autre**.
>
> **La famille unifiée des 3 classements joueurs Vega** :
> 1. **[Score Vega v11](01-score-vega.md)** : note globale de niveau par 90 min sur **toutes les compétitions** (clubs + sélections, fenêtre glissante continue 24 mois $H = 240$ j, a priori club léger `PSI = 5,0`).
> 2. **[Ballon d'Or v3](02-ballon-dor.md)** : course mondiale rétrospective sur **une saison** (clubs + sélections, volume cumulé, pleins enjeux + momentum, `60 %` Individuel + `30 %` Trophées acquis + `10 %` Fair-play).
> 3. **Joueur de la saison d'une compétition** *(ce document — audité à 3 voix Astra 6.2 + Fable 5.2 + Antigravity)* : **moteur Score Vega v11 isolé sur une seule édition** $E$ (zéro autre compétition, zéro saison passée $N-1$, zéro a priori club ni titularisation).
>
> **Code cible** : `backend/vega/rounds.py` (`agg.round_season_race`, servi par les pages Compétition / Journées) — `season_race_enriched()` publie honnêtement `engine_version = "season-race-v8"` tant que le chemin live s'appuie sur `agg.player_match_grades.z`, tandis que `engine_version = "season-race-v11"` est strictement réservé au moteur isolé `season_race_v11()`. *(L'Équipe de la journée `agg.round_teams` reste sur la performance ponctuelle de la journée via [Note du match v2](04-note-du-match.md).)*

---

## 1. Périmètre strict, formats supportés et éligibilité

Pour une édition donnée $E$ (`competition_season_id`, clé stricte par édition et **jamais** par année sportive du 1er août — les ligues calendaires comme la MLS ou le Brasileirão restent donc d'un seul tenant) :

### A. Matchs lus et frontière d'isolation
- **Matchs lus** : uniquement les matchs officiels terminés de l'édition $E$ dans les phases incluses ($\mathcal S_{E,v}$) et connus avant la date de coupure $c_k$ du snapshot (`finished_at <= c_k`).
  - **Championnats domestiques** (y compris ligues à play-offs / groupes de championnat : Belgique, Écosse, MLS) : `include_stages` configuré par compétition (remplace l'ancien filtre rigide `stage = 'regular'` de `rounds.py:MATCHES`).
  - **Tournois internationaux / coupes continentales** (LDC, Europa, Conference, Coupe du Monde, Euro, Copa América, CAN) : chemin dédié avec `round_key` identifiant `(stage, leg)`, gestion prolongations / tirs au but (excluant strictement les tirs au but de tous les tirs, buts, penalties et xGOT).
  - **Coupes nationales hétérogènes** (Coupe de France, FA Cup mêlant amateurs et D1 sur 900 pts Elo d'écart) : **hors périmètre `v1`** ($\tau = 1$ et $\text{opp}_m \in [0.90, 1.10]$ y sont faux ; nécessiteraient une règle dédiée en v2).
- **Zéro fuite de performance extérieure** :
  - **Zéro match d'une autre compétition**, **zéro mémoire de saison précédente** ($w_{N-1} = 0$), **zéro a priori club** ($\text{club}_p = 0$), **zéro a priori de titularisation** ($\text{starts}_p = 0$), **zéro trophée collectif**.
  - **Contexte externe déclaré explicitement** : les constantes gelées de modèle ($h_r^{\text{SV}}, \alpha, \beta, \tau_c, R_r$) et l'**Elo pré-match global** (utilisé uniquement comme covariable contextuelle pré-match pour $\text{opp}_m$ et les attentes de blocs hors-buts, jamais comme signal de performance joueur).

### B. Conditions d'éligibilité & règle anti-élimination précoce en tournoi
Pour chaque match officiel effectivement disputé (hors forfaits administratifs), soit $d_m \in \{90, 120\}$ sa durée réelle (temps réglementaire + prolongations, hors tirs au but) et $\ell_{pm}$ les minutes jouées par le joueur :

1. **Inclusion de toutes les minutes dans le score** : **toutes** les apparitions $\ell_{pm} > 0$ entrent dans les numérateurs et dénominateurs du moteur (identique à Score Vega v11 — un but décisif d'un super-sub en 15 min n'est jamais effacé).
2. **Seuil d'apparitions** : au moins **`3` apparitions de `≥ 20` min** ($n_{20,p} \ge 3$) — ou $\min(3, \lceil 0.5\,M_{\text{équipe}} \rceil)$ uniquement sur les éditions de format ultra-court ; aucune récompense si moins de 3 matchs éligibles.
3. **Seuil de temps de jeu (fenêtres d'enregistrement)** :
   $$D_p = \sum_{m \in E} \ell_{pm} \ge 0.50 \cdot A_p^{\text{possible}}, \qquad A_p^{\text{possible}} = \sum_{m \in \mathcal M_{p,E}^{\text{reg}}} d_m$$
   - Pour un joueur resté dans le même club : $A_p^{\text{possible}}$ est la somme des durées réelles $d_m$ des matchs fermés de son club (un match de 120 min compte pour `120`, pas `90`).
   - Pour un **transfert intra-édition** (club $A \to$ club $B$ dans le même championnat) : chaque match compte une seule fois sur la fenêtre d'enregistrement du joueur (club $A$ jusqu'à sa dernière apparition, club $B$ à partir de sa première) ; `team_id` publié = club de sa dernière apparition au snapshot (ou majorité de minutes, documenté).
   - Un arrivant de janvier venant d'un autre championnat (18/38 matchs = `47 %`) reste non éligible au titre de *Joueur de la saison* (règle assumée de récompense de saison entière).
4. **Couverture gardien** : $\sum \ell_{pm,\text{GK}}^{\text{couvert}} / \sum \ell_{pm,\text{GK}} \ge 0.50$ dans l'édition $E$ (un match couvert avec `0` tir cadré subi compte comme couvert à `0,0`, distinct d'un flux `xGOT` manquant).
5. **Garde-fou tournoi à élimination directe (anti-piège « 3 matchs de poules »)** :
   - Dès que le **premier tour à élimination directe commun** est clos (ex. 8es de finale LDC/Euro, 16es/8es CdM), un joueur doit compter au moins **`1` apparition de `≥ 20` min en phase à élimination directe** pour être éligible au palmarès final (les classements de phase de groupes restent publiés comme provisoires avant ce tour).
   - En complément continu dès le premier tour KO, le moteur ajoute un **padding de tours KO manqués** $\text{pad}_T(t)$ (section 2.B).

---

## 2. Moteur de calcul : Score Vega v11 isolé sur $E$

### A. Pondération des matchs & neutralité anti-biais de club
$$\omega_m^{(E)} = a_m^{\text{SV}} \cdot \text{opp}_m^{\text{SV}}, \qquad \text{opp}_m^{\text{SV}} = \mathrm{clip}\!\left(1 + \frac{\text{Elo}_{\text{opp},m^-} - \bar E_{E,0}}{2000},\; 0.90,\; 1.10\right)$$
- **Ancre de plateau gelée ($\bar E_{E,0}$)** : moyenne Elo pré-édition de **tous les participants déclarés** de $E$ (gelée avant la 1re journée — ne dérive jamais vers le haut au fil des éliminations et ne réécrit jamais les matchs passés).
- **Grille d'enjeux complète ($a_m^{\text{SV}}$ — source unique [Score Vega v11 §2.B](01-score-vega.md#2-pondération-des-matchs-enjeux-doux-adversaire-garbage-time-traduction-non-annulée))** :
  - Championnat domestique (phase régulière et play-offs de titre) : **`1,00×`** (play-offs de titre : `1,10×` optionnel selon config d'édition).
  - Compétitions à élimination directe : **exactement la table $a_m^{\text{SV}}$ de [Score Vega v11 §2.B](01-score-vega.md#2-pondération-des-matchs-enjeux-doux-adversaire-garbage-time-traduction-non-annulée)** (poules / phase de ligue `1,00×`, petite finale `1,00×`, barrages KO `Knockout round play-offs` / `stage = 'playoff'` alignés sur `1/16` hors tours de qualification à `1,00×` — soit par ex. en finale : CdM `1,60×`, LDC `1,50×`, Euro / Copa `1,45×`, UEL / Libertadores / CdM Clubs `1,25×`, Conference / Nations League / CAN / Asie / Gold Cup `1,15×`, avec leurs paliers 1/8–1/4–1/2 respectifs). Référencer cette table unique garantit l'identité du Test #1 (`engine ≡ Score Vega v11`).
- **Filtre garbage time** : identique à [Score Vega v11 §2.C](01-score-vega.md#2-pondération-des-matchs-enjeux-doux-adversaire-garbage-time-traduction-non-annulée) : poids **brut** $c^{\text{SV}} \in \{1.00, 0.60\}$ (sans division par $\bar c^{\text{SV}}$) sur les tirs, arrêts et passes décisives officielles (`core.match_events.related_player_id`) couplé au dénominateur $\tilde t_{pm} = t_{pm}(1 - 0.4 g_{pm})$, et dénominateur plein $t_{pm}$ conservé sur les termes non-événementiels (`xA` dans $X$, `PW`, `PC`, `P − Q`, `OG`), avec timeline `core.shots` + `core.match_events` triée par `(period_order, minute, coalesce(minute_added, 0), shot_no / seq)`.
- **Neutralité de $\Delta_{\text{Elo}}$ sans `club_p` & anti-inflation super-sub** *(P0 critique)* :
  - **Ledger $X^\circ$** : formule positif-monotone `0,50 npG + 0,10 npxG` + `0,25 A + 0,30 xA` centrée sur **`(poste, Elo_opp − Ē_{E,0}, 𝟙_sub)` — adversaire seul + indicateur entrant $\gamma_k \mathbb{1}_{\text{sub}}$, JAMAIS sur l'écart d'équipe $\text{Elo}_{\text{own}} - \text{Elo}_{\text{opp}}$** *(et à terme sur la force défensive adverse $D_{\text{opp}}$ dès validation de [Elo v2 §2.B](05-elo-clubs-et-selections.md#2-elo-des-clubs-club-elo-v1--protocole-candidat-v2) : identique à Score Vega v11 et Ballon d'Or v3, évite tout malus sur les attaquants des grands clubs tout en ajustant les défenses affrontées et le `+20 %` par minute des remplaçants)*. Borne gardien `±3√t_m`, `OG_on_pitch` et repli penalty `xgot_s = 0,78` identiques à `01` et `04`.
  - **Blocs hors-buts** (`progression` intégrant `xt_total` + `xg_buildup` de `core.player_match_advanced` avec repli natif `line_breaking_passes`, `defence` pondérée par poste + `challenge_rate`, `retention` ajustée à la difficulté de passe et aux `touches` — même composition anti-biais d'archétypes que [Score Vega v11 §3.B](01-score-vega.md#3-moteur-football-unifié-bloc-1-ledger-en-deux-vitesses--bloc-2-jeu)) : conservent le contexte pré-match $\Delta^* = \mathrm{clip}((\text{Elo}_{\text{own}} - \text{Elo}_{\text{opp}} + h_m)/400,\; -1.5,\; +1.5)$ + indicateur entrant $\gamma_k \mathbb{1}_{\text{sub}}$ (neutralité vérifiée sur terrain neutre : $h_m = 0$ ; écrêtage `±1,5` contre les extrêmes de CdM à 48 équipes).
- **Traduction intra-édition** : $\tau_E = 1,0$ sur toute l'édition (tous les joueurs partagent le même plateau ; les sélections nationales utilisent leur Elo natif pour $\Delta^*$ et $\text{opp}_m$).

### B. Priors unifiés par longueur d'édition ($c_E$), partage multi-postes et padding KO
Pour préserver **exactement** le ratio `6 : 35` de Score Vega v11 et la parité entre les **9 postes** (attaquants, défenseurs et gardiens) quel que soit le format (sans falaise à 20 journées et sans compresser les gardiens à `3,9 %` sur une Coupe du Monde) :

1. **Un seul facteur continu $c_E$ appliqué à TOUS les priors** :
   $$c_E = \min\!\left(1.0,\; \frac{M_{\text{plan},E}}{34}\right)$$
   où $M_{\text{plan},E}$ est le nombre nominal de matchs du parcours complet fixé avant l'édition (`34–38` en ligue $\Rightarrow c_E = 1,00$, verbatim Score Vega v11 ; `15` en LDC $\Rightarrow c_E = 0,441$ ; `8` en CdM 2026 $\Rightarrow c_E = 0,235$).
   - **Tous les priors sont mis à l'échelle par $c_E$** :
     $$N_X^{(E)} = 6\,c_E, \quad N_Y^{(E)} = 35\,c_E, \quad v_0^{(E)} = v_0\,c_E, \quad \alpha_c^{(E)} = c_E\,\alpha_c, \quad \alpha_{\text{cond}}^{(E)} = c_E\,\alpha_{\text{cond}}$$
     avec $v_0$ = prior gardien en unités de variance de Bernoulli pondérée $\sum (c_s^{\text{SV}})^2 p_s(1 - p_s)$ gelé de `v11` (`~45–65` unités de variance, voir [Score Vega v11 §3.A](01-score-vega.md#3-moteur-football-unifié-bloc-1-ledger-en-deux-vitesses--bloc-2-jeu) — remplace l'ancien comptage brut `SoT` biaisé contre les gardiens de grands clubs).
2. **Padding continu des tours KO manqués ($\text{pad}_T(t)$)** *(0 en ligues, y compris ligues à play-offs)* :
   $$\text{pad}_T(t) = \sum_{\substack{\text{tours KO } R \text{ clos à } t \\ T \text{ déjà éliminé avant } R}} \text{legs}_R \cdot a_R^{\text{SV}}$$
   *(Défini par tours KO manqués et non par écart brut de matchs joués : un top-8 de LDC exempté de barrages n'est jamais pénalisé face à un barragiste !)*
   - Les matchs KO manqués par élimination comptent comme des matchs neutres (moyens) dans **tous** les dénominateurs :
     - Ledger $X, Y$ : $+ \text{pad}_T(t)$
     - Blocs volume : $H_{\text{pad}} = \text{pad}_T(t)\,e^{\alpha_0}$ ajouté au numérateur **et** au dénominateur de $\log((X + \alpha^{(E)} + H_{\text{pad}}) / (H + \alpha^{(E)} + H_{\text{pad}}))$
     - Gardien : $+ \text{pad}_T(t)\,\bar v_{90,E}$ unités de variance de Bernoulli ajoutées au dénominateur (où $\bar v_{90,E}$ est la variance moyenne de tirs cadrés par 90 min de l'édition $E$, ou $\bar v_{\text{shot}}\,\bar s_E$ en repli) ; biais $\hat\beta_E$ lissé vers $\hat\beta_{\text{global}}$ avec un prior fort (`2 000` tirs cadrés) pour éviter que le bruit xGOT d'un tournoi de 7 matchs ne déplace tous les gardiens.
3. **Partage du budget de prior entre postes (anti-double lissage des joueurs polyvalents)** :
   Pour un joueur évoluant sur plusieurs postes $r$ avec exposition $n_{pr}$ ($n_p = \sum_r n_{pr}$), chaque poste reçoit sa part proportionnelle du prior total :
   $$N_{k,pr}^{(E)} = \frac{n_{pr}}{n_p}\,\big(c_E N_k + \text{pad}_T(t)\big)$$
   Ainsi un milieu `50 % CM / 50 % DM` conserve exactement le même facteur de rétrécissement $n_p / (n_p + c_E N_k + \text{pad})$ qu'un spécialiste à minutes égales. Pour les blocs de jeu, tout fragment inférieur à $\max(180\text{ min},\; 10\,\%)$ est replié sur le poste adjacent principal.

### C. Parité analytique des écarts-types selon l'exposition ($h_r^E(t), s_c^E(t)$)
Les écarts-types gelés de Score Vega v11 sont calibrés pour 2 saisons ($n_{\text{ref}}$). Pour garantir une **parité exacte des 9 postes à la J5, J19, J38 et en Coupe du Monde** sans ré-estimer de covariances bruitées sur l'édition :
- Soit $n_r^*(t)$ l'exposition médiane des joueurs éligibles du poste $r$ dans l'édition $E$ à la date $t$ (médiane de l'édition si $< 8$ joueurs au poste — **jamais** l'exposition individuelle $n_p$ du joueur, qui annulerait la crédibilité de volume !).
- **Composantes à prior unique (`s_c^E(t)` blocs jeu, `h_GK^E(t)` gardien)** : adaptation analytique exacte depuis les variances gelées de Score Vega v11 :
  $$s_k^E(t) = s_k^{\text{SV}} \cdot \sqrt{\frac{n^*(n^* + N_k) / (n^* + c_E N_k)^2}{n_{\text{ref}} / (n_{\text{ref}} + N_k)}}$$
  (avec $H^* = n^* e^{\alpha_{0c}}$ pour les blocs volume et $V^* = n^* \bar v_{90,E}$ avec $N_{\text{GK}} = v_0$ pour les gardiens).
- **Ledger champ en deux vitesses (`h_r^E(t)` — $N_X = 6$ et $N_Y = 35$)** : comme $X$ et $Y$ portent des priors distincts, il n'existe pas un seul $N_k$. On gèle dans la référence `v11` les trois moments $(\sigma_{X,r}^2, \sigma_{Y,r}^2, \mathrm{Cov}_r(\theta_X, \theta_Y))$ et on évalue la variance composite exacte :
  $$V_L(n;\, c) = \sigma_{X,r}^2\,\frac{n(n + N_X)}{(n + c N_X)^2} + \sigma_{Y,r}^2\,\frac{n(n + N_Y)}{(n + c N_Y)^2} + 2\,\mathrm{Cov}_r(\theta_X, \theta_Y)\,\frac{n^2}{(n + c N_X)(n + c N_Y)}, \qquad h_r^E(t) = h_r^{\text{SV}}\sqrt{\frac{V_L(n^*;\, c_E)}{V_L(n_{\text{ref}};\, 1)}}$$
- **Arbitrage début de saison (`J5`) — parité inter-postes vs crédibilité temporelle** : diviser par $s_k^E(t)$ garantit une parité exacte entre les 9 postes dès la J5, mais amplifie mécaniquement la part bruitée $Y$ (`×2,12`) et les gardiens (`×2,67`) par rapport à la J38, permettant à une série de 5 matchs d'atteindre `80–85/100` en septembre. Pour conserver la parité inter-postes tout en évitant des notes extrêmes trop tôt, appliquer une **rampe de crédibilité temporelle commune aux 9 postes** (ex. $\psi(n^*) = \sqrt{n^* / (n^* + 4)}$ sur $Q_{pr}$, à valider au backtest, ou marquer explicitement la course comme « provisoire » avant `J10`).
- La **compression douce symétrique `softcap(2,5 ; 4,0)`** de [Score Vega v11 §3.B](01-score-vega.md#3-moteur-football-unifié-bloc-1-ledger-en-deux-vitesses--bloc-2-jeu) est appliquée **après** cette mise à l'échelle sur **tous les blocs** (y compris `defence` et le Ledger standardisé), supprimant le plafond de verre `±2,0 SD` sur les `CB`/`DM`.
- **Gardiens sans stats secondaires sur toute une édition** : on continue d'imputer `0,0` match par match (jamais de re-scaling individuel `60 → 100 %`), et si un bloc secondaire GK a `< 50 %` de couverture sur **l'ensemble de l'édition**, on exclut ce bloc du normalisateur d'édition $\sqrt{\tilde w^\top R_{\text{GK}} \tilde w}$ (évite de déflater uniformément tous les gardiens de cette ligue de `~7 %` face aux attaquants).
- **Centrage d'édition doux** : on conserve le zéro de référence global, corrigé d'un facteur d'environnement de tempo/buts lissé ($\kappa_{b,E} = (\sum x + K_b)/(\sum H + K_b)$ avec $K_b = 150$ matchs-équipes) et d'un recentrage par poste fortement lissé ($Q_{pr} \leftarrow Q_{pr} - \frac{W_r}{W_r + 150} m_r$), sans jamais recentrer brutalement sur 15 joueurs à la J4.

---

## 3. Score sur 100, contrat de stockage (`rounds.py`) et reproductibilité

$$\text{level}_p^{(E)} = \sum_r \frac{M_{pr}^{(E)}}{M_p^{(E)}}\,Q_{pr}^{(E)}, \qquad \text{Note Joueur de la Saison}_p^{(E)} = \frac{100}{1 + 10^{-\text{level}_p^{(E)} / \text{SCALE}}}$$
avec **`SCALE` calibré une fois sur le backtest `v11`** et partagé avec [Score Vega v11 §5](01-score-vega.md#5-niveau-total-conversion-sur-100-et-invariants-de-test) *(attention : avec `club_p = 0, starts_p = 0` et un écart-type cible `9,1` Elo, conserver l'ancien `SCALE = 36` plafonne le Top 1 % `+2,33 SD` à **`79,5/100`** et `+3,0 SD` à `85,1/100` — confirmer sur backtest si l'on retient le `SCALE` calibré de `v11` ou une échelle dédiée documentée dans les métadonnées du run)*.

- **Contrat de compatibilité `agg.round_season_race` / `api.round_season_race` *(P0 — migration SQL additive requise)*** :
  - La vue API actuelle convertit la colonne `z` avec `100 / (1 + 10^(-z / 4))`. Écrire `level` directement dans `z` afficherait `+9` comme `99,4` !
  - **Règle obligatoire** : ajouter par migration additive `level`, `score`, `role`, `engine_version`, `ref_version`, `cutoff_at` sur `agg.round_season_race` et exposer la conversion exacte **`z_compat = level / (SCALE / 4)`** (ex. `level / 9` si `SCALE = 36`) tant que des lecteurs consomment l'échelle `4`, ou migrer vue + API conjointement sur `level / SCALE`. Le classement (`rank`, ex-æquo sportifs avec départage déterministe minutes puis `player_id`) se fait **toujours sur `level` non arrondi**.
- **Instantanés reproductibles** : chaque snapshot est identifié de façon immuable par `(competition_season_id, round_key, model_version, publication_revision)` et lit uniquement les matchs finis avant `cutoff_k` (un match reporté joué plus tard crée un amendement et entre au snapshot cumulatif suivant, jamais rétroactivement dans un snapshot *as-published*).
- **Dépendance `agg.round_teams` (`SLOT_ROLES`)** : avant que [Note du match v2](04-note-du-match.md) ne publie les 9 rôles, mettre à jour `SLOT_ROLES` dans `rounds.py` pour couvrir **`attacking_midfielder`** (slot `AM`, repli `CM`) et **`wide_midfielder`** (slot `W`, ou `WB` en défense à 3), avec test unitaire bloquant $\bigcup_s R_s = \{9\text{ rôles}\}$.
- **Tests d'acceptation obligatoires** :
  1. `engine(all_matches, SV_priors, club_p, starts_p) ≡ Score Vega v11` (un seul moteur partagé et même table $a_m^{\text{SV}}$).
  2. Écart-type inter-postes égal entre les 9 rôles à `±5 %` près à `J5`, `J19`, `J38` et en Coupe du Monde (`9,1 · ψ(n*)` si rampe temporelle activée, sinon `9,1`).
  3. Neutralité club : sur un aller-retour équilibré, $\sum_m \mu_X$ identique entre PSG et lanterne rouge à `±1 %`.
  4. Anti-élimination : en CdM, un finaliste à 6 buts / 7 matchs bat un éliminé en poules à 4 buts / 3 matchs.
  5. Compatibilité d'échelle : pour `SCALE` gelé, `level = SCALE / 4` $\Rightarrow$ `z_compat = 1.0` $\Rightarrow$ note affichée **`64,0`**.
