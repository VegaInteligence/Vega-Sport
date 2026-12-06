/**
 * Server-only catalog of Vega Sport's notations, ratings, metrics, and abbreviations (/wiki).
 * Imported exclusively by server modules (`src/i18n/wiki-server.js`, `src/views/WikiPage.jsx`)
 * so zero bytes are added to client JS chunks on other routes.
 */

export const WIKI_CATEGORY_ORDER = Object.freeze([
  "vega",
  "expected",
  "attack",
  "passing",
  "defense",
  "keeper_physical",
  "conventions",
]);

/**
 * Curated terms & notations across Vega Sport.
 * Every entry provides full French (`fr`) and English (`en`) prose plus multilingual `aliases`
 * so queries work whether typed in French, English, or shorthand notation.
 */
export const WIKI_ENTRIES = Object.freeze([
  /* ================================================= 1. NOTES & CLASSEMENTS VEGA */
  {
    id: "score-vega",
    category: "vega",
    notation: "0–100",
    aliases: [
      "score vega",
      "vega score",
      "indice vega",
      "niveau actuel",
      "power ranking joueur",
      "player level",
      "score-vega",
      "classement vega",
      "niveau joueur",
    ],
    related: ["note-vega", "ballon-dor", "elo-vega", "niveau-championnat"],
    fr: {
      title: "Score Vega",
      summary:
        "Niveau global d’un joueur sur 100, utilisé dans le Power Ranking et sur sa fiche. Il combine sa production sur le terrain (finition, création, progression, conservation et défense, ou buts évités pour un gardien), sa part de titularisations et le niveau de son club.",
      howToRead:
        "100 correspond au sommet de la saison ; en début d’exercice, la saison précédente compte encore pour moitié afin de stabiliser le niveau.",
      where: "Power Ranking · Fiche joueur · Annuaire joueurs",
    },
    en: {
      title: "Vega Score",
      summary:
        "A player’s overall level out of 100, used in the Power Ranking and on player profiles. It combines on-pitch output across five blocks (finishing, creation, progression, ball retention and defending — or goals prevented for goalkeepers), starting share and club strength.",
      howToRead:
        "100 marks the top of the season; early in a campaign, the previous season still carries half weight to smooth out small samples.",
      where: "Power Ranking · Player profile · Players directory",
    },
  },
  {
    id: "note-vega",
    category: "vega",
    notation: "0–10",
    aliases: [
      "note vega",
      "note /10",
      "note du match",
      "note / match",
      "note de saison",
      "match grade",
      "vega grade",
      "rating",
      "note",
      "forme recente",
    ],
    related: ["score-vega", "centile", "ballon-dor"],
    fr: {
      title: "Note Vega (Note /10)",
      summary:
        "Note individuelle sur 10 évaluant la performance d’un joueur sur un match seul, par rapport à ce qui est attendu à son poste face à cet adversaire — indépendamment du statut de son club. En saison, c’est la moyenne pondérée par les minutes sur ses matchs de 20 minutes ou plus.",
      howToRead:
        "5,0 correspond à un match ordinaire du poste · ≥ 7,0 aux ~7 % meilleurs matchs complets · < 3,0 aux ~7 % moins bons. Affichée dès 20 minutes jouées (ou en dessous lors d’une entrée exceptionnelle).",
      where: "Fiche match · Fiche joueur · Accueil (Joueur de la semaine)",
    },
    en: {
      title: "Vega Grade (Rating /10)",
      summary:
        "Individual match rating out of 10 measuring what a player produced in that match alone relative to positional expectations against that opponent — regardless of club prestige. Across a season, it is the minutes-weighted mean over appearances of 20 minutes or more.",
      howToRead:
        "5.0 is an ordinary match for the role · ≥ 7.0 marks roughly the top 7% of full appearances · < 3.0 the bottom 7%. Shown from 20 minutes played (or sooner for standout cameos).",
      where: "Match page · Player profile · Overview (Player of the week)",
    },
  },
  {
    id: "ballon-dor",
    category: "vega",
    notation: "60 · 30 · 10 %",
    aliases: [
      "ballon d'or",
      "ballon dor",
      "course au ballon d'or",
      "score saison",
      "score de la saison",
      "trophee saison",
      "award",
      "palmares collectif",
      "fair-play",
    ],
    related: ["score-vega", "note-vega", "revelations"],
    fr: {
      title: "Course au Ballon d’Or (Score saison)",
      summary:
        "Classement sur 100 dédié à la saison en cours seule (du 1er août au 31 juillet), réunissant les 30 meilleurs joueurs des clubs de première division sur trois critères : performances individuelles pondérées par l’enjeu (60 %), palmarès et tours atteints (30 %), classe et fair-play via les cartons (10 %).",
      howToRead:
        "Contrairement au Score Vega du Power Ranking, l’année précédente n’entre pas en compte et les matchs à fort enjeu (Ligue des champions, phases finales, sélections) pèsent davantage.",
      where: "Classement Ballon d’Or · Accueil",
    },
    en: {
      title: "Ballon d’Or Race (Season Score)",
      summary:
        "A 0–100 ranking dedicated to the single season alone (August 1 to July 31), bringing together the top 30 top-flight players across three criteria: stake-weighted individual performance (60%), collective honours and knockout rounds reached (30%), and fair play from cards (10%).",
      howToRead:
        "Unlike the Power Ranking Vega Score, the prior season carries no weight and high-stakes matches (Champions League, knockouts, internationals) count more.",
      where: "Ballon d’Or Ranking · Overview",
    },
  },
  {
    id: "elo-vega",
    category: "vega",
    notation: "Elo",
    aliases: [
      "elo",
      "elo vega",
      "classement elo",
      "club elo",
      "nation elo",
      "variation elo",
      "resultats - attendus",
      "res - att",
    ],
    related: ["force-club", "niveau-championnat", "probabilites-cote-juste"],
    fr: {
      title: "Elo Vega",
      summary:
        "Mesure continue de la force d’un club ou d’une sélection nationale issue de l’ensemble de ses rencontres officielles. L’Elo progresse lorsqu’une équipe bat un adversaire mieux classé (ou s’impose largement) et recule en cas de contre-performance.",
      howToRead:
        "Plus l’écart d’Elo entre deux équipes est grand, plus la favorite est attendue pour gagner. La variation indiquée mesure l’évolution depuis le début de la saison.",
      where: "Power Ranking · Nations · Fiche club · Pronostics",
    },
    en: {
      title: "Vega Elo",
      summary:
        "Continuous strength rating for clubs and national teams derived from all official matches. Elo rises when a team beats stronger opposition (or wins convincingly) and drops after an upset.",
      howToRead:
        "A wider Elo gap implies a higher expected win probability for the favourite. Variation shows the change since the start of the season.",
      where: "Power Ranking · Nations · Club profile · Match forecasts",
    },
  },
  {
    id: "force-club",
    category: "vega",
    notation: "0–100",
    aliases: [
      "force club",
      "club strength",
      "power ranking clubs",
      "score club",
      "power club",
    ],
    related: ["elo-vega", "indice-vega-club", "niveau-championnat"],
    fr: {
      title: "Force Club",
      summary:
        "Traduction sur 100 de l’Elo Vega d’un club : elle représente sa probabilité estimée de battre un club moyen des premières divisions mesurées sur terrain neutre (un match nul comptant pour moitié).",
      howToRead:
        "50 situe le club dans la moyenne des premières divisions ; au-dessus de 80, il fait partie de l’élite continentale.",
      where: "Power Ranking (Clubs) · Fiche club · Rapport club",
    },
    en: {
      title: "Club Strength",
      summary:
        "A 0–100 expression of a club’s Vega Elo: its estimated chance of beating an average top-flight club on neutral ground (with a draw counting as half a win).",
      howToRead:
        "50 sits at the top-division average; scores above 80 place a club among the continental elite.",
      where: "Power Ranking (Clubs) · Club profile · Club report",
    },
  },
  {
    id: "indice-vega-club",
    category: "vega",
    notation: "0–100",
    aliases: [
      "indice vega club",
      "profil tactique",
      "club index",
      "tactical profile",
      "phases de jeu",
      "attaque controle pressing",
    ],
    related: ["force-club", "centile", "field-tilt", "ppda"],
    fr: {
      title: "Indice Vega club & profil tactique",
      summary:
        "Synthèse sur 100 du jeu produit par un club, obtenue par la moyenne de ses centiles sur cinq grandes phases : attaque, contrôle, pressing et duels, coups de pied arrêtés, finition et gardien.",
      howToRead:
        "Toujours lu par rapport au référentiel choisi (son championnat ou le pool européen) : il décrit comment le club domine ses matchs, en complément de sa Force Club (Elo).",
      where: "Fiche club (Profil & Style)",
    },
    en: {
      title: "Club Vega Index & Tactical Profile",
      summary:
        "A 0–100 summary of a club’s statistical profile, averaging its percentiles across five phases of play: attack, control, pressing & duels, set pieces, and finishing & goalkeeping.",
      howToRead:
        "Always read relative to its benchmark (domestic league or European pool): it captures how the club plays, complementing its Elo-based Club Strength.",
      where: "Club profile (Profile & Style)",
    },
  },
  {
    id: "indice-vega-role",
    category: "vega",
    notation: "0–100",
    aliases: [
      "indice vega par role",
      "profil par role",
      "scores par competence",
      "presence offensive",
      "percussion",
      "recuperation",
      "construction",
      "defense de surface",
      "radar",
      "pizza",
      "role index",
    ],
    related: ["centile", "score-vega", "projection"],
    fr: {
      title: "Indice Vega par rôle & profil statistique",
      summary:
        "Positionne un joueur sur 100 dans chaque rôle tactique de son poste (présence offensive, percussion, création, construction, récupération, défense de surface…) à partir des statistiques par 90 minutes pondérées pour ce rôle.",
      howToRead:
        "Permet d’identifier le style d’un joueur (ex. milieu créateur plutôt que récupérateur) et ses points forts / points faibles face aux pairs du même poste.",
      where: "Fiche joueur (Vue d’ensemble & Scouting)",
    },
    en: {
      title: "Role Vega Index & Statistical Profile",
      summary:
        "Scores a player out of 100 in each tactical role of their position (box presence, ball carrying, creation, build-up, ball winning, box defending…) using role-weighted per-90 percentiles.",
      howToRead:
        "Highlights how a player contributes (e.g. creator vs ball winner) along with their highest and lowest positional strengths.",
      where: "Player profile (Overview & Scouting)",
    },
  },
  {
    id: "centile",
    category: "vega",
    notation: "0–99",
    aliases: [
      "centile",
      "centiles",
      "centile au poste",
      "percentile",
      "moyenne des centiles",
      "cohorte",
      "pairs",
      "mediane / 90",
      "position dans la cohorte",
    ],
    related: ["par-90", "indice-vega-role", "absent-non-zero"],
    fr: {
      title: "Centile (Centile au poste)",
      summary:
        "Part des joueurs comparables (même poste, ou clubs du même référentiel) qu’un joueur dépasse sur une statistique donnée. Les valeurs inversées (ballons perdus, fautes, PPDA) sont orientées pour que 99 reste toujours le meilleur.",
      howToRead:
        "Un centile de 90 signifie qu’il fait mieux que 90 % de ses pairs ; 50 correspond à la médiane. Un centile n’est calculé que si l’échantillon est fiable (≥ 450 min et ≥ 30 pairs pour les joueurs, ≥ 5 pairs pour les clubs).",
      where: "Fiche joueur · Comparateur · Fiche club",
    },
    en: {
      title: "Percentile (Positional Percentile)",
      summary:
        "Share of comparable peers (same position, or clubs in the same benchmark) that a player or club outperforms on a given metric. Lower-is-better stats (turnovers, fouls, PPDA) are inverted so 99 is always best.",
      howToRead:
        "A percentile of 90 means outperforming 90% of peers; 50 is the median. Computed only when sample thresholds hold (≥ 450 minutes and ≥ 30 peers for players, ≥ 5 peers for clubs).",
      where: "Player profile · Comparison · Club profile",
    },
  },
  {
    id: "niveau-championnat",
    category: "vega",
    notation: "Elo ligue",
    aliases: [
      "niveau du championnat",
      "league strength",
      "league level",
      "echelle commune",
      "referentiel",
      "pool europeen",
    ],
    related: ["score-vega", "elo-vega", "projection"],
    fr: {
      title: "Niveau du championnat",
      summary:
        "Force moyenne des clubs d’un championnat placée sur une échelle commune à toutes les compétitions, calibrée par les rencontres internationales et les joueurs ayant changé de ligue.",
      howToRead:
        "Sert à ajuster le Score Vega et les comparaisons inter-championnats : une même production statistique pèse davantage dans une ligue plus relevée.",
      where: "Compétitions · Power Ranking · Fiche joueur",
    },
    en: {
      title: "League Strength",
      summary:
        "Average strength of a league’s clubs placed on a single cross-league scale, anchored by international fixtures and players transferring between leagues.",
      howToRead:
        "Adjusts Vega Scores and cross-league scouting: identical raw output carries more weight in a stronger division.",
      where: "Competitions · Power Ranking · Player profile",
    },
  },
  {
    id: "rang-provisoire",
    category: "vega",
    notation: "Statut",
    aliases: [
      "rang provisoire",
      "provisional rank",
      "peu de minutes",
      "donnees gardien partielles",
      "non classe",
    ],
    related: ["score-vega", "revelations", "absent-non-zero"],
    fr: {
      title: "Rang provisoire",
      summary:
        "Indicateur signalant qu’un joueur dispose bien d’un Score Vega estimé, mais ne remplit pas encore tous les critères d’un classement définitif (temps de jeu limité, championnat partiellement mesuré, apparitions en sélection seule ou données gardien incomplètes).",
      howToRead:
        "La raison précise s’affiche en regard du joueur : son score reste informatif, avec une incertitude plus grande qu’un titulaire établi.",
      where: "Power Ranking (Joueurs) · Fiche joueur",
    },
    en: {
      title: "Provisional Rank",
      summary:
        "Flag indicating that a player has an estimated Vega Score but does not yet meet full ranking criteria (limited minutes, partially calibrated league, national-team appearances only, or partial goalkeeper data).",
      howToRead:
        "The specific reason is shown beside the player: the score remains informative, with wider uncertainty than an established starter.",
      where: "Power Ranking (Players) · Player profile",
    },
  },
  {
    id: "revelations",
    category: "vega",
    notation: "U23",
    aliases: [
      "revelations",
      "breakouts",
      "devant",
      "jeunes",
      "u23",
      "pepite",
    ],
    related: ["ballon-dor", "score-vega", "rang-provisoire"],
    fr: {
      title: "Révélations",
      summary:
        "Sélection de joueurs de moins de 23 ans qui n’ont pas encore assez de minutes pour figurer au classement complet ni disputé une saison entière comme titulaires auparavant, mais dont le rendement par 90 minutes dépasse déjà celui de la plupart des titulaires de leur poste.",
      howToRead:
        "La colonne « Devant » indique le pourcentage de titulaires établis du même poste que le joueur surpasse déjà au rendement par 90 minutes.",
      where: "Classement Ballon d’Or (section Révélations)",
    },
    en: {
      title: "Breakouts",
      summary:
        "Under-23 players who have not yet logged enough minutes to enter the main ranking — nor been full-season starters previously — yet already outperform most established starters at their position on a per-90 basis.",
      howToRead:
        "The “Ahead” column shows the share of established positional starters they already surpass per 90 minutes.",
      where: "Ballon d’Or Ranking (Breakouts section)",
    },
  },
  {
    id: "projection",
    category: "vega",
    notation: "Simulation",
    aliases: [
      "projection",
      "pts projetes",
      "compatibilite",
      "fin de saison",
      "chances de titre",
      "remplacant",
      "similaires",
      "players similar",
    ],
    related: ["elo-vega", "probabilites-cote-juste", "niveau-championnat"],
    fr: {
      title: "Projections & compatibilité",
      summary:
        "En compétition, simule la fin d’un championnat ou d’une coupe à partir des forces d’équipes pour estimer les points projetés et probabilités de titre, d’Europe ou de relégation. Sur une fiche joueur, situe son niveau face aux titulaires d’autres clubs et championnats.",
      howToRead:
        "Les probabilités additionnent toujours 100 % sur les issues possibles et se mettent à jour après chaque journée terminée.",
      where: "Compétitions (Projection) · Fiche joueur (Projection / Remplaçant)",
    },
    en: {
      title: "Projections & Fit",
      summary:
        "In competitions, simulates the remainder of a league or knockout tournament using team strengths to estimate projected points and title, European or relegation odds. On player profiles, benchmarks a player against starters across other clubs and leagues.",
      howToRead:
        "Outcome probabilities sum to 100% and update automatically after every completed matchday.",
      where: "Competitions (Projection) · Player profile (Projection / Replacement)",
    },
  },

  /* ================================================= 2. MÉTRIQUES ATTENDUES */
  {
    id: "xg",
    category: "expected",
    notation: "xG",
    aliases: [
      "xg",
      "expected goals",
      "buts attendus",
      "buts esperes",
      "xg cumules",
      "carte des tirs",
      "shot map",
    ],
    related: ["npxg", "xgot", "xa", "xpts", "finition-delta"],
    fr: {
      title: "xG · Buts attendus",
      summary:
        "Expected Goals : probabilité (entre 0 et 1) qu’un tir devienne un but selon sa distance, son angle, la partie du corps et le contexte de l’action. Additionnés sur un match ou une saison, les xG mesurent le nombre de buts qu’un joueur moyen aurait marqués avec les mêmes occasions.",
      howToRead:
        "Un penalty vaut environ 0,76–0,79 xG ; une frappe de 25 mètres dans l’axe autour de 0,03–0,05 xG. Sur une carte des tirs, la taille du cercle est proportionnelle au xG.",
      where: "Partout : Accueil · Fiche match · Fiche club · Fiche joueur",
    },
    en: {
      title: "xG · Expected Goals",
      summary:
        "Probability (between 0 and 1) that a shot results in a goal based on distance, angle, body part and assist context. Summed over a match or season, xG shows how many goals an average finisher would score from the same chances.",
      howToRead:
        "A penalty is worth roughly 0.76–0.79 xG; a 25-metre strike roughly 0.03–0.05 xG. On shot maps, circle size scales with each shot’s xG.",
      where: "Site-wide: Overview · Match · Club · Player pages",
    },
  },
  {
    id: "npxg",
    category: "expected",
    notation: "npxG",
    aliases: [
      "npxg",
      "xg hors penalty",
      "non-penalty xg",
      "non penalty expected goals",
      "hors penalty",
    ],
    related: ["xg", "xg-jeu-ouvert-cpa", "xg-par-tir"],
    fr: {
      title: "npxG · xG hors penalty",
      summary:
        "Buts attendus en excluant les penalties. Permet d’évaluer le volume réel d’occasions obtenues par un joueur ou un club dans le jeu et sur coups de pied arrêtés classiques, sans gonflement lié au statut de tireur attitré.",
      howToRead:
        "Idéal pour comparer deux attaquants quand l’un tire les penalties de son équipe et l’autre non.",
      where: "Fiche joueur · Annuaire joueurs · Fiche club",
    },
    en: {
      title: "npxG · Non-Penalty Expected Goals",
      summary:
        "Expected goals excluding penalty kicks. Isolates the actual scoring threat generated in open play and standard set pieces without inflating designated penalty takers.",
      howToRead:
        "Best suited to comparing forwards when only one takes penalties for their club.",
      where: "Player profile · Players directory · Club profile",
    },
  },
  {
    id: "xgot",
    category: "expected",
    notation: "xGOT",
    aliases: [
      "xgot",
      "psxg",
      "post-shot xg",
      "xg cadres",
      "xgot subis",
      "xgot faced",
      "expected goals on target",
    ],
    related: ["xg", "qualite-frappe", "buts-evites"],
    fr: {
      title: "xGOT · xG cadrés (Post-shot xG)",
      summary:
        "Expected Goals on Target : valeur d’un tir mesurée après la frappe, en intégrant l’endroit précis où le ballon arrive dans la cage (lucarne, ras du poteau ou centre). Un tir non cadré ou contré vaut 0 xGOT.",
      howToRead:
        "Mesure à la fois la qualité de placement du tireur (xGOT − xG) et la difficulté réelle des tirs subis par le gardien (xGOT subis).",
      where: "Fiche joueur · Fiche club · Statistiques gardien",
    },
    en: {
      title: "xGOT · Expected Goals on Target",
      summary:
        "Post-shot value of an on-target attempt, incorporating where the ball is placed inside the goal mouth (top corner vs straight at the keeper). Off-target or blocked shots have 0 xGOT.",
      howToRead:
        "Evaluates both shot placement skill for attackers (xGOT − xG) and the difficulty of shots faced by goalkeepers (xGOT faced).",
      where: "Player profile · Club profile · Goalkeeper stats",
    },
  },
  {
    id: "xa",
    category: "expected",
    notation: "xA",
    aliases: [
      "xa",
      "expected assists",
      "passes decisives attendues",
      "passes attendues",
      "creation",
    ],
    related: ["xg", "xg-plus-xa", "occasions-crees"],
    fr: {
      title: "xA · Passes décisives attendues",
      summary:
        "Expected Assists : valeur des occasions créées par les passes d’un joueur, autrement dit le nombre de passes décisives qu’il « mérite » selon la dangerosité des tirs offerts à ses coéquipiers, qu’ils soient convertis ou non.",
      howToRead:
        "Beaucoup plus stable que les passes décisives brutes pour mesurer la créativité d’un joueur, car il ne dépend pas de la maladresse ou de la réussite du receveur.",
      where: "Fiche joueur · Annuaire joueurs · Fiche match",
    },
    en: {
      title: "xA · Expected Assists",
      summary:
        "Expected Assists: likelihood that a completed pass becomes a goal assist based on the quality of the resulting chance, whether or not the teammate finishes it.",
      howToRead:
        "Far more stable than raw assists for assessing playmaking because it is unaffected by teammates’ finishing streaks.",
      where: "Player profile · Players directory · Match page",
    },
  },
  {
    id: "xg-plus-xa",
    category: "expected",
    notation: "xG + xA",
    aliases: ["xg + xa", "xg+xa", "xg xa", "contribution offensive attendue", "expected goal involvement"],
    related: ["xg", "xa", "min-par-but-pd"],
    fr: {
      title: "xG + xA",
      summary:
        "Somme des buts attendus (xG) et des passes décisives attendues (xA) d’un joueur. Synthétise son implication offensive attendue totale, à la fois comme finisseur et comme créateur.",
      howToRead:
        "Ramené par 90 minutes, un total xG + xA / 90 supérieur à 0,70 caractérise généralement un joueur offensif très influent.",
      where: "Annuaire joueurs · Comparateur · Fiche joueur",
    },
    en: {
      title: "xG + xA",
      summary:
        "Sum of a player’s Expected Goals (xG) and Expected Assists (xA), capturing combined expected attacking output as both finisher and creator.",
      howToRead:
        "Read per 90 minutes, values above 0.70 xG + xA / 90 typically denote a high-impact attacking contributor.",
      where: "Players directory · Comparison · Player profile",
    },
  },
  {
    id: "xpts",
    category: "expected",
    notation: "xPts",
    aliases: [
      "xpts",
      "expected points",
      "points attendus",
      "rang aux xpts",
      "ecart points",
      "points - xpts",
      "xpts / match",
      "xpts / m",
    ],
    related: ["xg", "xg-pour-contre", "finition-delta"],
    fr: {
      title: "xPts · Points attendus",
      summary:
        "Expected Points : espérance de points (entre 0 et 3 par match) que les occasions créées et concédées par les deux équipes laissaient espérer. Permet de dresser le classement virtuel « au mérite » des occasions (Rang aux xPts).",
      howToRead:
        "L’écart (Points réels − xPts) est positif quand un club récolte plus de points que le contenu de ses matchs ne le suggérait (efficacité, gardien ou réussite), négatif dans le cas inverse.",
      where: "Fiche club · Classements & comparaisons clubs",
    },
    en: {
      title: "xPts · Expected Points",
      summary:
        "Expected Points: average points (0 to 3 per match) implied by the shot quality created and conceded by both sides. Used to build the underlying performance table (xPts rank).",
      howToRead:
        "A positive gap (Actual Points − xPts) means the club earned more points than its chances suggested (finishing, goalkeeping or luck); negative means underperformance.",
      where: "Club profile · Club standings & tables",
    },
  },
  {
    id: "xg-pour-contre",
    category: "expected",
    notation: "xG / xGA",
    aliases: [
      "xg pour",
      "xg contre",
      "xga",
      "xg concedes",
      "diff xg",
      "diff. xg / match",
      "xg against",
      "xg difference",
      "xg concedes hors penalty",
    ],
    related: ["xg", "xpts", "field-tilt"],
    fr: {
      title: "xG pour, xG contre & Diff. xG",
      summary:
        "xG pour mesure la somme des occasions créées par une équipe ; xG contre (ou xG concédés / xGA) celle des occasions laissées à ses adversaires. La différence (Diff. xG / match) résume la supériorité d’un club dans le jeu.",
      howToRead:
        "Un différentiel positif durable (ex. +0,8 xG / match) est l’un des meilleurs prédicteurs de la solidité d’un club sur la durée d’une saison.",
      where: "Fiche club · Rapport club · Compétitions",
    },
    en: {
      title: "xG For, xG Against & xG Diff",
      summary:
        "xG For tracks the quality of chances a team creates; xG Against (xG conceded / xGA) tracks chances allowed to opponents. Their difference (xG Diff / match) captures net dominance.",
      howToRead:
        "A sustained positive xG difference (e.g. +0.8 per match) is one of the strongest indicators of long-term team quality.",
      where: "Club profile · Club report · Competitions",
    },
  },
  {
    id: "xg-jeu-ouvert-cpa",
    category: "expected",
    notation: "Jeu / CPA",
    aliases: [
      "xg en jeu ouvert",
      "xg sur coups de pied arretes",
      "xg sur cpa",
      "xg concedes sur cpa",
      "part des cpa dans les xg",
      "coups de pied arretes",
      "open play xg",
      "set piece xg",
      "cpa",
    ],
    related: ["xg", "npxg", "indice-vega-club"],
    fr: {
      title: "xG en jeu ouvert & xG sur CPA",
      summary:
        "Décompose les buts attendus entre actions construites dans le jeu courant (jeu ouvert) et coups de pied arrêtés (CPA : corners, coups francs directs ou indirects, touches longues).",
      howToRead:
        "La part des CPA dans les xG révèle si une attaque repose sur le jeu placé/transition ou tire une force particulière des phases arrêtées.",
      where: "Fiche club (Attaque, Défense & CPA)",
    },
    en: {
      title: "Open-Play xG & Set-Piece xG",
      summary:
        "Splits Expected Goals between fluid attacking sequences (open play) and set pieces (corners, direct or indirect free kicks, long throws).",
      howToRead:
        "Set-piece share of xG shows whether a side relies primarily on open-play creation or derives a major edge from dead-ball routines.",
      where: "Club profile (Attack, Defence & Set pieces)",
    },
  },
  {
    id: "xg-vega",
    category: "expected",
    notation: "xG Vega",
    aliases: ["xg vega", "modele xg vega", "vega xg", "xg calibre"],
    related: ["xg", "probabilites-cote-juste"],
    fr: {
      title: "xG Vega",
      summary:
        "Modèle de buts attendus propre à Vega, calibré sur les tirs collectés et leur contexte (distance, angle, type d’action). Il est calculé en parallèle des xG du fournisseur pour enrichir les analyses et les modèles internes.",
      howToRead:
        "Affiché notamment sur le détail des tirs en fiche match, il se lit sur la même échelle de 0 à 1 que le xG classique.",
      where: "Fiche match (Onglet Tirs & Analyses)",
    },
    en: {
      title: "Vega xG",
      summary:
        "Vega’s in-house Expected Goals model calibrated on shot coordinates and context (distance, angle, play pattern), computed alongside provider xG to power internal analytics and forecasts.",
      howToRead:
        "Displayed on shot breakdowns in match pages and interpreted on the exact same 0–1 probability scale as standard xG.",
      where: "Match page (Shots & Analysis tabs)",
    },
  },
  {
    id: "finition-delta",
    category: "expected",
    notation: "Buts − xG",
    aliases: [
      "finition",
      "buts - xg",
      "ecart buts - xg",
      "efficaces",
      "maladroits",
      "surperformance",
      "finishing",
      "goals minus xg",
      "clinical",
      "wasteful",
    ],
    related: ["xg", "qualite-frappe", "conversion-tirs"],
    fr: {
      title: "Finition (Buts − xG)",
      summary:
        "Différence entre les buts réellement marqués et les buts attendus (xG) sur les mêmes matchs observés. Distingue les finisseurs « Efficaces » (marquent plus que prévu) des « Maladroits » (sous-convertissent leurs occasions).",
      howToRead:
        "Un écart positif (+3,5) signale une très bonne réussite ou un grand réalisme devant le but ; sur un petit échantillon, cet écart tend souvent à se rapprocher de 0 avec le temps.",
      where: "Accueil (Devant le but) · Annuaire joueurs · Fiche club",
    },
    en: {
      title: "Finishing (Goals − xG)",
      summary:
        "Difference between actual goals scored and Expected Goals (xG) across observed matches. Separates clinical finishers (scoring above expectation) from wasteful ones (below expectation).",
      howToRead:
        "Positive values (+3.5) signal strong finishing or a hot streak; over small samples, extreme gaps often regress toward zero.",
      where: "Overview (In front of goal) · Players directory · Club profile",
    },
  },
  {
    id: "qualite-frappe",
    category: "expected",
    notation: "xGOT − xG",
    aliases: [
      "qualite de frappe",
      "xgot - xg",
      "shooting added",
      "shot placement",
      "post-shot minus pre-shot",
    ],
    related: ["xgot", "xg", "finition-delta"],
    fr: {
      title: "Qualité de frappe (xGOT − xG)",
      summary:
        "Valeur ajoutée (ou retirée) par la précision des frappes par rapport à la qualité initiale des occasions. Compare le xG après la frappe (xGOT) au xG avant la frappe (xG).",
      howToRead:
        "Positif : le joueur ou le club cadre et place ses tirs dans les zones difficiles pour le gardien. Négatif : trop de tirs non cadrés ou centrés sur le gardien.",
      where: "Fiche club (Finition & gardien) · Fiche joueur",
    },
    en: {
      title: "Shot Placement (xGOT − xG)",
      summary:
        "Value added (or lost) through execution and placement compared with initial chance quality, comparing post-shot xGOT against pre-shot xG.",
      howToRead:
        "Positive values indicate accurate placement into hard-to-save corners; negative values point to off-target or central finishes.",
      where: "Club profile (Finishing & goalkeeper) · Player profile",
    },
  },

  /* ================================================= 3. ATTAQUE & FINITION */
  {
    id: "tirs-cadres",
    category: "attack",
    notation: "Tirs (cad.)",
    aliases: [
      "tirs",
      "tirs cadres",
      "tirs (cadres)",
      "tirs non cadres",
      "tirs contres",
      "tirs dans la surface",
      "tirs hors surface",
      "precision des tirs",
      "montants touches",
      "shots",
      "shots on target",
    ],
    related: ["xg", "xg-par-tir", "conversion-tirs"],
    fr: {
      title: "Tirs & tirs cadrés",
      summary:
        "Nombre total de tentatives vers le but (cadrées, non cadrées ou contrées). Les tirs cadrés désignent uniquement les frappes qui prenaient le chemin du cadre (buts ou arrêts du gardien ; un poteau ou une barre n’est pas compté cadré).",
      howToRead:
        "La notation « 4 (2) » signifie 4 tirs tentés dont 2 cadrés. La part de tirs dans la surface aide à distinguer les tirs dangereux des frappes lointaines.",
      where: "Fiche match · Fiche joueur · Fiche club",
    },
    en: {
      title: "Shots & Shots on Target",
      summary:
        "Total attempts toward goal (on target, off target or blocked). Shots on target include only efforts headed inside the frame (goals or goalkeeper saves; woodwork does not count as on target).",
      howToRead:
        "Notation such as “4 (2)” means 4 shots attempted with 2 on target. Share of shots inside the box helps distinguish dangerous efforts from speculative long shots.",
      where: "Match page · Player profile · Club profile",
    },
  },
  {
    id: "xg-par-tir",
    category: "attack",
    notation: "xG / tir",
    aliases: [
      "xg par tir",
      "xg / tir",
      "xg per shot",
      "qualite moyenne des occasions",
      "shot quality",
    ],
    related: ["xg", "npxg", "tirs-cadres"],
    fr: {
      title: "xG par tir",
      summary:
        "Valeur attendue moyenne d’un tir (souvent calculée hors penalty). Mesure la qualité moyenne des positions de frappe d’un club ou d’un joueur plutôt que le simple nombre de tirs.",
      howToRead:
        "Au-dessus de 0,13–0,15 xG / tir, l’équipe se crée des situations très proches du but ; en dessous de 0,08, elle frappe souvent de loin ou sous forte opposition.",
      where: "Fiche club (Attaque)",
    },
    en: {
      title: "xG per Shot",
      summary:
        "Average Expected Goals value per attempt (commonly non-penalty), measuring typical shot quality rather than sheer shooting volume.",
      howToRead:
        "Above 0.13–0.15 xG/shot signals high-value close-range chances; below 0.08 indicates frequent long-range or heavily contested efforts.",
      where: "Club profile (Attack)",
    },
  },
  {
    id: "conversion-tirs",
    category: "attack",
    notation: "%",
    aliases: [
      "conversion des tirs",
      "shot conversion",
      "taux de conversion",
      "reussite devant le but",
    ],
    related: ["tirs-cadres", "finition-delta", "xg-par-tir"],
    fr: {
      title: "Conversion des tirs",
      summary:
        "Pourcentage de tirs tentés qui aboutissent à un but, calculé sur l’ensemble des matchs observés (somme des buts divisée par somme des tirs).",
      howToRead:
        "En moyenne autour de 10 % à l’échelle d’un club et de 15 à 20 % pour un avant-centre efficace ; dépend fortement de la qualité des positions de tir.",
      where: "Fiche club (Finition) · Fiche joueur",
    },
    en: {
      title: "Shot Conversion Rate",
      summary:
        "Percentage of attempted shots that result in a goal, calculated as total goals divided by total shots across observed matches.",
      howToRead:
        "Typically hovers around 10% for a club and 15–20% for a clinical striker, strongly influenced by average shot locations.",
      where: "Club profile (Finishing) · Player profile",
    },
  },
  {
    id: "grosses-occasions",
    category: "attack",
    notation: "Occasions",
    aliases: [
      "grosses occasions",
      "grosses occasions creees",
      "grosses occasions manquees",
      "grosses occasions concedees",
      "big chances",
      "big chances created",
      "big chances missed",
    ],
    related: ["xg", "occasions-crees", "finition-delta"],
    fr: {
      title: "Grosses occasions",
      summary:
        "Situations très franches où un joueur est raisonnablement attendu pour marquer (face-à-face avec le gardien, reprise à bout portant, penalty). Suivies en créées, manquées ou concédées.",
      howToRead:
        "Complète le xG : un attaquant qui « manque » beaucoup de grosses occasions est souvent un joueur qui se procure énormément de très bonnes situations.",
      where: "Accueil · Fiche match · Fiche joueur · Fiche club",
    },
    en: {
      title: "Big Chances",
      summary:
        "Clear-cut scoring situations where a player is reasonably expected to score (one-on-ones, close-range uncontested efforts, penalties). Tracked as created, missed or conceded.",
      howToRead:
        "Complements xG: forwards who miss many big chances are often elite at repeatedly getting into high-value positions.",
      where: "Overview · Match page · Player profile · Club profile",
    },
  },
  {
    id: "ballons-surface",
    category: "attack",
    notation: "Surface",
    aliases: [
      "ballons dans la surface",
      "ballons dans la surface adverse",
      "part des ballons dans les surfaces",
      "entrees dans la surface",
      "ballons adverses dans la surface",
      "touches in box",
      "box touches",
    ],
    related: ["field-tilt", "tirs-cadres", "xg"],
    fr: {
      title: "Ballons & entrées dans la surface",
      summary:
        "Nombre de ballons touchés dans la surface de réparation adverse (ou amenés par passe / course). Pour un club, la « part des ballons dans les surfaces » compare ses touches offensives à celles subies dans sa propre surface.",
      howToRead:
        "Un indicateur très fiable de présence offensive pour un ailier ou un avant-centre, et de domination territoriale pour un club.",
      where: "Fiche joueur · Fiche club · Fiche match",
    },
    en: {
      title: "Penalty-Area Touches & Entries",
      summary:
        "Touches taken inside the opposition penalty area (or balls carried/passed into it). For clubs, penalty-area touch share compares touches in the opponent’s box against those conceded in their own.",
      howToRead:
        "A strong indicator of box presence for forwards and wingers, and territorial dominance for clubs.",
      where: "Player profile · Club profile · Match page",
    },
  },
  {
    id: "min-par-but-pd",
    category: "attack",
    notation: "Min / B+PD",
    aliases: [
      "min / b+pd",
      "min. par but ou pd",
      "minutes par but ou passe decisive",
      "buts · pd",
      "b · pd",
      "g+a",
      "decisif",
      "minutes per goal involvement",
    ],
    related: ["xg-plus-xa", "par-90", "abreviations-match"],
    fr: {
      title: "Min. par but ou passe décisive",
      summary:
        "Temps de jeu moyen nécessaire à un joueur pour marquer un but ou délivrer une passe décisive (`minutes jouées / (buts + passes décisives)`).",
      howToRead:
        "Plus ce chiffre est bas, plus le joueur est décisif : autour de 90 minutes signifie en moyenne un but ou une passe décisive par match complet.",
      where: "Fiche joueur · Annuaire joueurs",
    },
    en: {
      title: "Minutes per Goal or Assist",
      summary:
        "Average minutes played for each goal scored or assist delivered (`minutes played / (goals + assists)`).",
      howToRead:
        "The lower the figure, the more decisive the player: around 90 minutes means roughly one goal involvement per full match.",
      where: "Player profile · Players directory",
    },
  },
  {
    id: "sca-gca",
    category: "attack",
    notation: "SCA / GCA",
    aliases: [
      "actions menant a un tir",
      "actions menant a un but",
      "sca",
      "gca",
      "shot creating actions",
      "goal creating actions",
    ],
    related: ["occasions-crees", "xa", "progression"],
    fr: {
      title: "Actions menant à un tir / un but",
      summary:
        "Les deux dernières actions offensives (passe, dribble réussi, faute subie, tir suivi d’un rebond) qui précèdent directement un tir (SCA) ou un but (GCA).",
      howToRead:
        "Valorise les joueurs à l’origine de l’avant-dernière passe ou du dribble décisif, souvent invisibles dans les seules passes décisives.",
      where: "Fiche match (Analyses) · Fiche joueur",
    },
    en: {
      title: "Shot- & Goal-Creating Actions (SCA / GCA)",
      summary:
        "The two offensive actions (pass, successful take-on, foul drawn, shot leading to rebound) directly preceding a shot (SCA) or a goal (GCA).",
      howToRead:
        "Credits pre-assists, line-breaking dribbles and fouls won that raw assists overlook.",
      where: "Match page (Analysis) · Player profile",
    },
  },
  {
    id: "attaques-directes",
    category: "attack",
    notation: "Transitions",
    aliases: [
      "attaques directes",
      "direct attacks",
      "contre-attaques",
      "transitions",
      "jeu vertical",
    ],
    related: ["passes-par-action", "jeu-long"],
    fr: {
      title: "Attaques directes",
      summary:
        "Séquences offensives démarrées dans sa propre moitié de terrain et menées rapidement vers le but adverse en peu de passes, jusqu’à un tir ou une entrée dans la surface.",
      howToRead:
        "Un volume élevé traduit une équipe dangereuse en transition rapide et en contre-attaque.",
      where: "Fiche match (Analyses) · Style club",
    },
    en: {
      title: "Direct Attacks",
      summary:
        "Open-play sequences starting in a team’s own half that progress swiftly toward the opposition goal in few passes, ending in a shot or penalty-area touch.",
      howToRead:
        "High counts indicate a team built to punish opponents in rapid transitions and counter-attacks.",
      where: "Match page (Analysis) · Club style",
    },
  },

  /* ================================================= 4. CRÉATION & JEU DE PASSES */
  {
    id: "occasions-crees",
    category: "passing",
    notation: "Passes clés",
    aliases: [
      "occasions creees",
      "occasions",
      "passes cles",
      "key passes",
      "chances created",
      "passes decisives",
      "assists",
    ],
    related: ["xa", "grosses-occasions", "sca-gca"],
    fr: {
      title: "Occasions créées & passes clés",
      summary:
        "Toute passe réussie directement suivie d’un tir d’un coéquipier (qu’il y ait but ou non). Les passes décisives sont les occasions créées qui finissent au fond des filets.",
      howToRead:
        "À lire avec les xA : un grand nombre d’occasions créées à faible xA reflète souvent des remises pour des frappes lointaines ou des corners.",
      where: "Fiche joueur · Fiche match · Annuaire joueurs",
    },
    en: {
      title: "Chances Created & Key Passes",
      summary:
        "Any completed pass directly followed by a teammate’s shot, regardless of outcome. Assists are the subset of chances created that result in goals.",
      howToRead:
        "Read alongside xA: high chances created with modest xA often reflect layoffs for long shots or corner deliveries.",
      where: "Player profile · Match page · Players directory",
    },
  },
  {
    id: "precision-passes",
    category: "passing",
    notation: "%",
    aliases: [
      "precision des passes",
      "reussite des passes",
      "passes reussies",
      "passes tentees",
      "pass accuracy",
      "pass completion",
      "centres reussis",
    ],
    related: ["passes-dernier-tiers", "jeu-long", "absent-non-zero"],
    fr: {
      title: "Précision des passes",
      summary:
        "Part des passes tentées qui arrivent à un coéquipier, calculée comme le rapport des sommes observées (`100 × Σ passes réussies / Σ passes tentées`) et non comme une moyenne de pourcentages.",
      howToRead:
        "Dépend fortement du poste et de la prise de risque : un défenseur central dépasse souvent 88–92 %, quand un créateur qui tente des passes décisives tourne autour de 75–82 %.",
      where: "Fiche joueur · Fiche club · Fiche match",
    },
    en: {
      title: "Pass Accuracy",
      summary:
        "Share of attempted passes completed to a teammate, computed as a ratio of sums (`100 × Σ completed / Σ attempted`) rather than an average of match percentages.",
      howToRead:
        "Strongly shaped by position and risk: centre-backs often exceed 88–92%, whereas high-risk creators typically sit around 75–82%.",
      where: "Player profile · Club profile · Match page",
    },
  },
  {
    id: "passes-dernier-tiers",
    category: "passing",
    notation: "Tiers off.",
    aliases: [
      "passes dans le dernier tiers",
      "passes dernier tiers",
      "entrees dans le dernier tiers",
      "passes dans le camp adverse",
      "final third passes",
      "final third entries",
    ],
    related: ["field-tilt", "progression", "ballons-surface"],
    fr: {
      title: "Passes & entrées dans le dernier tiers",
      summary:
        "Passes réussies à destination du tiers offensif du terrain adverse, et entrées dans cette zone par passe ou conduite de balle.",
      howToRead:
        "Mesure la capacité d’un milieu ou d’un latéral à alimenter ses attaquants et installer son équipe haut dans le camp adverse.",
      where: "Fiche joueur · Fiche match",
    },
    en: {
      title: "Final-Third Passes & Entries",
      summary:
        "Completed passes reaching the attacking third of the pitch, plus entries into that zone by pass or carry.",
      howToRead:
        "Shows how consistently a midfielder or full-back feeds forwards and pins opposition deep in their own half.",
      where: "Player profile · Match page",
    },
  },
  {
    id: "progression",
    category: "passing",
    notation: "Prog.",
    aliases: [
      "progression",
      "passes vers l'avant",
      "courses vers l'avant",
      "passes qui cassent une ligne",
      "progressive passes",
      "progressive carries",
      "line breaking passes",
    ],
    related: ["passes-dernier-tiers", "dribbles-reussis", "indice-vega-role"],
    fr: {
      title: "Progression (Passes & courses vers l’avant)",
      summary:
        "Passes réussies et courses balle au pied qui font nettement avancer le ballon vers le but adverse — complétées par les passes qui cassent une ligne défensive.",
      howToRead:
        "L’un des cinq blocs clés du Score Vega : distingue les joueurs qui déplacent vraiment le bloc adverse de ceux qui se contentent de passes latérales.",
      where: "Fiche joueur (Profil) · Fiche match (Analyses)",
    },
    en: {
      title: "Progression (Progressive Passes & Carries)",
      summary:
        "Completed passes and ball carries that move play significantly closer to the opposition goal — complemented by line-breaking passes.",
      howToRead:
        "One of the five core blocks of the Vega Score: separates players who break pressure from those who circulate sideways.",
      where: "Player profile · Match page (Analysis)",
    },
  },
  {
    id: "dribbles-reussis",
    category: "passing",
    notation: "Dribbles",
    aliases: [
      "dribbles",
      "dribbles reussis",
      "percussion",
      "take-ons",
      "successful dribbles",
      "elimination",
    ],
    related: ["progression", "securite-balle", "ballons-surface"],
    fr: {
      title: "Dribbles réussis (Percussion)",
      summary:
        "Duels balle au pied où le joueur élimine son adversaire direct tout en conservant la maîtrise du ballon.",
      howToRead:
        "À lire en regard des ballons perdus pour distinguer un dribbleur propre d’un joueur à très haut déchet.",
      where: "Fiche joueur · Annuaire joueurs · Fiche match",
    },
    en: {
      title: "Successful Dribbles (Take-Ons)",
      summary:
        "One-on-one situations on the ball where the player beats their marker while retaining possession.",
      howToRead:
        "Best read alongside dispossessions to separate efficient ball carriers from high-turnover risk-takers.",
      where: "Player profile · Players directory · Match page",
    },
  },
  {
    id: "passes-par-action",
    category: "passing",
    notation: "Passes / séq.",
    aliases: [
      "passes par action",
      "passes per sequence",
      "longueur des sequences",
      "possession",
      "possession moyenne",
      "jeu construit",
    ],
    related: ["jeu-long", "attaques-directes", "field-tilt"],
    fr: {
      title: "Passes par action & possession",
      summary:
        "Nombre moyen de passes enchaînées par une équipe avant de perdre le ballon ou de tenter un tir, lu avec la possession (% du temps avec le ballon).",
      howToRead:
        "Plus ce nombre est élevé, plus le jeu est patient et construit ; un chiffre bas traduit un style vertical ou direct.",
      where: "Fiche match (Analyses) · Fiche club (Contrôle)",
    },
    en: {
      title: "Passes per Sequence & Possession",
      summary:
        "Average number of passes strung together in a possession before losing the ball or shooting, paired with overall possession share (%).",
      howToRead:
        "Higher values point to patient, build-up football; lower values signal a vertical, direct approach.",
      where: "Match page (Analysis) · Club profile (Control)",
    },
  },
  {
    id: "jeu-long",
    category: "passing",
    notation: "% longs",
    aliases: [
      "jeu long",
      "part des longs ballons",
      "passes longues reussies",
      "long balls",
      "long ball share",
      "jeu direct",
    ],
    related: ["passes-par-action", "attaques-directes", "precision-passes"],
    fr: {
      title: "Jeu long (Part des longs ballons)",
      summary:
        "Proportion de longs ballons parmi l’ensemble des passes réussies d’un club (et volume de passes longues réussies pour un joueur ou un gardien).",
      howToRead:
        "Plus la part est haute, plus l’équipe saute le milieu de terrain pour chercher la profondeur ou les seconds ballons.",
      where: "Fiche club (Contrôle) · Fiche match",
    },
    en: {
      title: "Long-Ball Share",
      summary:
        "Proportion of long passes among a club’s completed passes (and volume of accurate long balls for an individual player or goalkeeper).",
      howToRead:
        "A higher share signals a direct team bypassing midfield in search of depth or second balls.",
      where: "Club profile (Control) · Match page",
    },
  },
  {
    id: "securite-balle",
    category: "passing",
    notation: "Conservation",
    aliases: [
      "securite de balle",
      "conservation",
      "ballons perdus",
      "ballons touches",
      "fautes commises",
      "fautes subies",
      "dispossessed",
      "ball retention",
      "touches",
    ],
    related: ["centile", "dribbles-reussis", "score-vega"],
    fr: {
      title: "Sécurité de balle (Conservation)",
      summary:
        "Capacité d’un joueur à protéger le ballon sous pression : regroupe les ballons perdus balle au pied (sur tacle ou pressing) et les fautes commises, ramenés à son volume de jeu.",
      howToRead:
        "Statistique inversée en centile : moins le joueur perd de ballons et commet de fautes, plus son score de sécurité de balle est élevé.",
      where: "Fiche joueur (Compétences & Score Vega)",
    },
    en: {
      title: "Ball Security (Retention)",
      summary:
        "A player’s ability to protect possession under pressure, combining times dispossessed on the ball and fouls committed.",
      howToRead:
        "Inverted in percentiles: fewer turnovers and fouls yield a higher Ball Security score.",
      where: "Player profile (Skill scores & Vega Score)",
    },
  },
  {
    id: "reseaux-zones",
    category: "passing",
    notation: "Cartes",
    aliases: [
      "reseaux de passes",
      "zones d'activite",
      "carte d'activite",
      "heatmap",
      "pass network",
      "profil de jeu",
      "postes occupes",
    ],
    related: ["passes-par-action", "field-tilt", "indice-vega-role"],
    fr: {
      title: "Réseaux de passes & zones d’activité",
      summary:
        "Le réseau de passes représente la position moyenne de chaque titulaire et l’intensité des échanges entre paires de joueurs jusqu’au premier remplacement. La carte d’activité (heatmap) montre les zones du terrain où un joueur ou une équipe a touché le ballon.",
      howToRead:
        "Plus un trait du réseau est épais, plus les deux joueurs combinent ensemble ; l’arrêt au premier changement évite de mélanger deux organisations tactiques différentes.",
      where: "Fiche match (Analyses) · Fiche joueur",
    },
    en: {
      title: "Pass Networks & Heatmaps",
      summary:
        "Pass networks plot each starter’s average touch location and passing links up to the first substitution. Activity heatmaps show where a player or team touched the ball across the pitch.",
      howToRead:
        "Thicker links denote stronger passing connections; stopping at the first substitution keeps the tactical shape clean.",
      where: "Match page (Analysis) · Player profile",
    },
  },

  /* ================================================= 5. DÉFENSE, DUELS & PRESSING */
  {
    id: "ppda",
    category: "defense",
    notation: "PPDA",
    aliases: [
      "ppda",
      "passes adverses par action defensive",
      "passes allowed per defensive action",
      "intensite du pressing",
      "pressing",
    ],
    related: ["pressing-haut-5s", "field-tilt", "actions-defensives"],
    fr: {
      title: "PPDA · Passes adverses par action défensive",
      summary:
        "Passes Allowed Per Defensive Action : nombre moyen de passes laissées à l’adversaire dans sa moitié (ou sa zone de relance) avant d’effectuer une action défensive (tacle, interception, faute).",
      howToRead:
        "Plus le PPDA est bas, plus le pressing est intense : autour de 7–9 traduit un pressing très agressif, au-dessus de 14 un bloc plus bas et attentiste.",
      where: "Fiche club (Pressing & duels) · Fiche match (Analyses)",
    },
    en: {
      title: "PPDA · Passes Allowed per Defensive Action",
      summary:
        "Average number of opposition passes allowed in their build-up half per defensive action attempted (tackles, interceptions, fouls).",
      howToRead:
        "Lower PPDA means fiercer pressing: roughly 7–9 reflects an aggressive high press, while values above 14 indicate a deeper, compact block.",
      where: "Club profile (Pressing & duels) · Match page (Analysis)",
    },
  },
  {
    id: "field-tilt",
    category: "defense",
    notation: "%",
    aliases: [
      "field tilt",
      "territoire",
      "territoire (field tilt)",
      "domination territoriale",
      "part des passes dernier tiers",
    ],
    related: ["passes-dernier-tiers", "ballons-surface", "ppda"],
    fr: {
      title: "Territoire (Field tilt)",
      summary:
        "Part des passes effectuées dans le tiers offensif par les deux équipes qui revient au club. Contrairement à la possession globale, ignore les passes stériles entre défenseurs dans sa propre moitié.",
      howToRead:
        "50 % indique un match territorialement équilibré ; au-dessus de 65 %, le club campe durablement devant la surface adverse.",
      where: "Fiche club (Contrôle)",
    },
    en: {
      title: "Territory (Field Tilt)",
      summary:
        "A club’s share of all attacking-third passes played by both teams. Unlike raw possession, it ignores low-pressure circulation in a team’s own half.",
      howToRead:
        "50% indicates territorial balance; above 65% shows sustained pressure camped around the opposition box.",
      where: "Club profile (Control)",
    },
  },
  {
    id: "actions-defensives",
    category: "defense",
    notation: "Défense",
    aliases: [
      "actions defensives",
      "tacles + interceptions",
      "tacles + interc.",
      "tacles + interceptions (ajuste poss.)",
      "padj",
      "possession adjusted",
      "defensive actions",
      "tirs bloques",
      "degagements",
    ],
    related: ["tacles-interceptions-recuperations", "ppda", "duels-gagnes"],
    fr: {
      title: "Actions défensives (et ajustement possession)",
      summary:
        "Réunit les tacles réussis, interceptions, dégagements et tirs bloqués. Pour les clubs, « tacles + interceptions (ajusté poss.) » corrige ce volume du temps passé sans le ballon.",
      howToRead:
        "L’ajustement par la possession évite de pénaliser un défenseur d’une équipe qui a 65 % du ballon et défend donc moins souvent qu’un promu à 38 %.",
      where: "Fiche joueur · Fiche club · Fiche match",
    },
    en: {
      title: "Defensive Actions (and Possession Adjustment)",
      summary:
        "Combines successful tackles, interceptions, clearances and blocked shots. For clubs, possession-adjusted tackles + interceptions accounts for time spent out of possession.",
      howToRead:
        "Possession adjustment prevents penalising defenders on dominant sides who spend less time defending.",
      where: "Player profile · Club profile · Match page",
    },
  },
  {
    id: "tacles-interceptions-recuperations",
    category: "defense",
    notation: "Récup.",
    aliases: [
      "tacles",
      "interceptions",
      "recuperations",
      "degagements",
      "tirs bloques",
      "sauvetages sur la ligne",
      "tackles",
      "recoveries",
      "clearances",
      "blocks",
    ],
    related: ["actions-defensives", "pressing-haut-5s", "duels-gagnes"],
    fr: {
      title: "Tacles, interceptions & récupérations",
      summary:
        "Trois façons distinctes de reprendre le ballon : le tacle (intervention directe sur le porteur), l’interception (passe adverse coupée) et la récupération (ballon libre ou contré repris à l’adversaire).",
      howToRead:
        "Complétés par les dégagements (éloigner le danger de sa surface) et les tirs bloqués (frappes adverses contrées avant le gardien).",
      where: "Fiche joueur · Annuaire joueurs · Fiche match",
    },
    en: {
      title: "Tackles, Interceptions & Recoveries",
      summary:
        "Three distinct ways to regain possession: tackles (dispossessing the ball carrier), interceptions (cutting out an opposition pass) and recoveries (collecting loose or deflected balls).",
      howToRead:
        "Paired with clearances (clearing danger from the defensive zone) and blocked shots (denying strikes before they reach the keeper).",
      where: "Player profile · Players directory · Match page",
    },
  },
  {
    id: "pressing-haut-5s",
    category: "defense",
    notation: "Pressing",
    aliases: [
      "ballons repris haut",
      "ballons gagnes dans le tiers offensif",
      "repris dans les 5 s",
      "contre-pressing",
      "counterpressing",
      "high turnovers",
      "ballons gagnes au milieu",
      "ballons gagnes dans son tiers",
    ],
    related: ["ppda", "tacles-interceptions-recuperations"],
    fr: {
      title: "Ballons repris haut & contre-pressing (5 s)",
      summary:
        "Mesure où et à quelle vitesse une équipe récupère le ballon : ballons repris près du but adverse (tiers offensif) et ballons regagnés dans les cinq secondes suivant une perte (contre-pressing).",
      howToRead:
        "Un haut volume de récupérations dans le tiers offensif et dans les 5 secondes est la signature d’une équipe qui étouffe les relances adverses.",
      where: "Fiche match (Analyses · Pressing)",
    },
    en: {
      title: "High Turnovers & Counter-Pressing (5s)",
      summary:
        "Tracks where and how quickly a team wins the ball back: recoveries high up the pitch (attacking third) and regains within five seconds of losing possession (counter-pressing).",
      howToRead:
        "High numbers in both metrics are the hallmark of an aggressive pressing side disrupting opposition build-up.",
      where: "Match page (Analysis · Pressing)",
    },
  },
  {
    id: "duels-gagnes",
    category: "defense",
    notation: "Duels %",
    aliases: [
      "duels gagnes",
      "duels perdus",
      "duels au sol gagnes",
      "duels aeriens gagnes",
      "duel rate",
      "aerial duels",
      "ground duels",
    ],
    related: ["actions-defensives", "dribbles-reussis"],
    fr: {
      title: "Duels gagnés (au sol & aériens)",
      summary:
        "Confrontations directes entre deux adversaires pour gagner le ballon, séparées entre duels au sol et duels aériens (de la tête). Exprimés en volume et en pourcentage de réussite.",
      howToRead:
        "Un taux supérieur à 60 % dans les airs est excellent pour un défenseur central ou un avant-centre pivot ; les duels au sol incluent à la fois dribbles et tacles.",
      where: "Fiche joueur · Fiche club · Fiche match",
    },
    en: {
      title: "Duels Won (Ground & Aerial)",
      summary:
        "Direct one-on-one contests for the ball, split into ground duels and aerial duels, shown as both volume and win percentage.",
      howToRead:
        "Above 60% in aerial duels is strong for a centre-back or target striker; ground duels cover both take-ons and tackles.",
      where: "Player profile · Club profile · Match page",
    },
  },
  {
    id: "valeur-actions",
    category: "defense",
    notation: "VAEP / Valeur",
    aliases: [
      "valeur des actions",
      "valeur offensive",
      "valeur defensive",
      "vaep",
      "xt",
      "pv",
      "possession value",
      "expected threat",
      "action value",
    ],
    related: ["xg", "xa", "progression"],
    fr: {
      title: "Valeur des actions (Offensive & défensive)",
      summary:
        "Estime ce que chaque action d’un joueur (passe, course, dribble, interception, dégagement) ajoute aux chances de marquer de son équipe (valeur offensive) et retire aux chances adverses (valeur défensive).",
      howToRead:
        "Inspirée des modèles de possession value (VAEP / xT) : utile pour repérer l’impact discret d’un relayeur ou d’un défenseur entre les deux surfaces.",
      where: "Fiche match (Analyses) · Fiche joueur",
    },
    en: {
      title: "Action Value (Attacking & Defensive)",
      summary:
        "Estimates how much each on-ball action (pass, carry, dribble, interception, clearance) increases a team’s chance of scoring (attacking value) and reduces the opponent’s chance (defensive value).",
      howToRead:
        "Grounded in possession-value models (VAEP / xT): highlights between-the-boxes impact that goals and assists miss.",
      where: "Match page (Analysis) · Player profile",
    },
  },

  /* ================================================= 6. GARDIEN & SUIVI PHYSIQUE */
  {
    id: "buts-evites",
    category: "keeper_physical",
    notation: "PSxG − B",
    aliases: [
      "buts evites",
      "buts evites par le gardien",
      "goals prevented",
      "psxg - ga",
      "gardien",
      "shot stopping",
    ],
    related: ["xgot", "arrets-sorties", "clean-sheets"],
    fr: {
      title: "Buts évités (Gardien)",
      summary:
        "Nombre de buts qu’un gardien a empêchés par rapport à la difficulté des tirs cadrés qu’il a subis (`xGOT subis − buts encaissés`, hors buts contre son camp).",
      howToRead:
        "Positif (+4,2) : le gardien réalise davantage d’arrêts qu’un gardien moyen face aux mêmes tirs. Négatif (−3,1) : il encaisse plus que l’attendu. C’est la mesure centrale du Score Vega des gardiens.",
      where: "Fiche joueur (Gardien) · Fiche club · Fiche match",
    },
    en: {
      title: "Goals Prevented (Goalkeeper)",
      summary:
        "Goals a goalkeeper saved relative to the post-shot quality of on-target efforts faced (`xGOT faced − goals conceded`, excluding own goals).",
      howToRead:
        "Positive (+4.2) means outperforming an average keeper on the same shots; negative (−3.1) means conceding more than expected. Core driver of goalkeepers’ Vega Score.",
      where: "Player profile (Goalkeeper) · Club profile · Match page",
    },
  },
  {
    id: "arrets-sorties",
    category: "keeper_physical",
    notation: "Gardien",
    aliases: [
      "arrets",
      "arrets dans la surface",
      "arrets plonges",
      "sorties hors de la surface",
      "sorties aeriennes",
      "degagements du poing",
      "relances a la main",
      "sweeper",
      "saves",
    ],
    related: ["buts-evites", "clean-sheets", "xgot"],
    fr: {
      title: "Arrêts & sorties du gardien",
      summary:
        "Tirs cadrés stoppés par le gardien (dont arrêts dans la surface et arrêts plongés), complétés par ses interventions proactives : sorties hors de sa surface (gardien libéro / sweeper), sorties aériennes sur centres et dégagements du poing.",
      howToRead:
        "Un volume d’arrêts élevé reflète souvent une défense très sollicitée : il se lit toujours avec les Buts évités pour juger l’efficacité réelle du gardien.",
      where: "Fiche joueur (Gardien) · Fiche match",
    },
    en: {
      title: "Saves & Goalkeeper Actions",
      summary:
        "On-target shots stopped by the goalkeeper (including saves inside the box and diving saves), alongside proactive actions: sweeper clearances outside the box, high claims on crosses and punches.",
      howToRead:
        "High raw save totals often reflect a busy defence: always pair with Goals Prevented to judge true shot-stopping efficiency.",
      where: "Player profile (Goalkeeper) · Match page",
    },
  },
  {
    id: "clean-sheets",
    category: "keeper_physical",
    notation: "Sans enc.",
    aliases: [
      "matchs sans encaisser",
      "sans encaisser",
      "clean sheet",
      "clean sheets",
      "le mur",
      "buts encaisses",
    ],
    related: ["buts-evites", "xg-pour-contre"],
    fr: {
      title: "Matchs sans encaisser (Clean sheets)",
      summary:
        "Nombre ou pourcentage de rencontres terminées sans concéder le moindre but (pour une équipe ou un gardien).",
      howToRead:
        "Mesure la solidité défensive collective autant que celle du gardien ; à croiser avec les xG concédés pour vérifier si la série est durable.",
      where: "Accueil (Le mur) · Fiche club · Fiche joueur",
    },
    en: {
      title: "Clean Sheets",
      summary:
        "Count or percentage of matches completed without conceding a goal (for a team or goalkeeper).",
      howToRead:
        "Reflects collective defensive solidity as much as goalkeeping; cross-check with xG conceded to assess sustainability.",
      where: "Overview (The wall) · Club profile · Player profile",
    },
  },
  {
    id: "suivi-physique",
    category: "keeper_physical",
    notation: "km / 90",
    aliases: [
      "suivi physique",
      "indicateurs physiques",
      "distance parcourue",
      "distance en course",
      "distance en sprint",
      "sprints",
      "distance par allure",
      "high speed running",
      "physical tracking",
    ],
    related: ["vitesse-pointe", "charge-disponibilite", "par-90"],
    fr: {
      title: "Suivi physique (Distance, course & sprints)",
      summary:
        "Données issues du suivi optique des matchs, ramenées par 90 minutes : distance totale parcourue, distance à haute intensité (en course), distance en sprint et nombre de sprints.",
      howToRead:
        "Disponibles sur les compétitions couvertes par le suivi optique ; situées en centiles par rapport aux joueurs du même poste.",
      where: "Fiche joueur (Onglet Physique)",
    },
    en: {
      title: "Physical Tracking (Distance, HSR & Sprints)",
      summary:
        "Optical match-tracking metrics normalised per 90 minutes: total distance covered, high-speed running distance, sprinting distance and sprint count.",
      howToRead:
        "Available in optically tracked competitions and benchmarked in percentiles against positional peers.",
      where: "Player profile (Physical tab)",
    },
  },
  {
    id: "vitesse-pointe",
    category: "keeper_physical",
    notation: "km/h",
    aliases: [
      "vitesse de pointe",
      "vitesse maximale",
      "top speed",
      "peak speed",
      "km/h",
    ],
    related: ["suivi-physique"],
    fr: {
      title: "Vitesse de pointe",
      summary:
        "Vitesse maximale enregistrée par le suivi optique sur un match, ou médiane des pics atteints sur les matchs suivis en vue saison.",
      howToRead:
        "La médiane sur la saison évite qu’une mesure isolée ou un match particulier ne fausse le profil athlétique réel du joueur.",
      where: "Fiche joueur (Onglet Physique)",
    },
    en: {
      title: "Top Speed",
      summary:
        "Peak running speed recorded by optical tracking in a single match, or the median of match peaks across a player’s tracked season appearances.",
      howToRead:
        "Using the season median prevents a single outlier spike from distorting a player’s true athletic profile.",
      where: "Player profile (Physical tab)",
    },
  },
  {
    id: "charge-disponibilite",
    category: "keeper_physical",
    notation: "Charge",
    aliases: [
      "charge de matchs",
      "disponibilite",
      "absences",
      "repos median",
      "enchainements courts",
      "28 derniers jours",
      "d'arret cumule",
      "matchs complets",
      "matchs manques",
      "blessures",
      "workload",
      "availability",
    ],
    related: ["suivi-physique", "par-90"],
    fr: {
      title: "Charge de matchs & disponibilité",
      summary:
        "Suit l’accumulation d’efforts et l’historique médical d’un joueur : minutes sur les 28 derniers jours, repos médian entre deux matchs, enchaînements courts (≤ 3 jours), matchs complets (≥ 90 min) et absences pour blessure ou maladie sur 12 mois.",
      howToRead:
        "Aide à repérer une surcharge récente (beaucoup d’enchaînements courts) ou la fiabilité physique d’un joueur sur la durée.",
      where: "Fiche joueur (Physique & Disponibilité)",
    },
    en: {
      title: "Match Workload & Availability",
      summary:
        "Tracks fixture congestion and injury history: minutes over the last 28 days, median rest days between matches, short turnarounds (≤ 3 days), full matches (≥ 90 min) and 12-month injury/illness absences.",
      howToRead:
        "Helps flag recent fatigue from dense schedules as well as long-term durability.",
      where: "Player profile (Physical & Availability)",
    },
  },

  /* ================================================= 7. PRONOSTICS, CONVENTIONS & ABRÉVIATIONS */
  {
    id: "par-90",
    category: "conventions",
    notation: "/ 90 min",
    aliases: [
      "/90",
      "par 90",
      "par 90 minutes",
      "per 90",
      "p90",
      "par match",
      "valeur / 90",
    ],
    related: ["centile", "absent-non-zero", "min-par-but-pd"],
    fr: {
      title: "Par 90 minutes (/90)",
      summary:
        "Ramène une statistique à l’équivalent d’un match complet (`statistique × 90 / minutes jouées`) afin de comparer équitablement titulaires réguliers et remplaçants.",
      howToRead:
        "Chez Vega, le dénominateur ne prend que les minutes des matchs où cette statistique a été réellement mesurée, sans diluer par les matchs non couverts.",
      where: "Annuaire joueurs · Fiche joueur · Comparateur",
    },
    en: {
      title: "Per 90 Minutes (/90)",
      summary:
        "Scales a statistic to a full 90-minute match (`stat × 90 / minutes played`) so regular starters and rotation players can be compared fairly.",
      howToRead:
        "Vega divides only by minutes from matches where that statistic was actually observed, never diluting by uncovered fixtures.",
      where: "Players directory · Player profile · Comparison",
    },
  },
  {
    id: "absent-non-zero",
    category: "conventions",
    notation: "— ≠ 0",
    aliases: [
      "absent",
      "non renseigne",
      "couverture",
      "matchs renseignes",
      "tiret",
      "fiabilite",
      "missing data",
      "coverage",
    ],
    related: ["par-90", "centile", "rang-provisoire"],
    fr: {
      title: "Absent ≠ zéro (« — ») & couverture",
      summary:
        "Règle fondamentale de Vega : une donnée non collectée sur un match s’affiche « — » et n’est jamais remplacée par 0. Les taux, moyennes et écarts (buts − xG, points − xPts) sont calculés uniquement sur les matchs où tous les termes sont observés.",
      howToRead:
        "La couverture (ex. 24 / 28 matchs renseignés) vous indique sur combien de rencontres une statistique avancée s’appuie réellement.",
      where: "Tout le site (Tableaux, fiches & infobulles)",
    },
    en: {
      title: "Missing ≠ Zero (“—”) & Coverage",
      summary:
        "Core Vega convention: an uncollected value renders as “—” and is never fabricated as 0. Ratios, averages and deltas (Goals − xG, Points − xPts) are computed strictly on matches where all required fields were observed.",
      howToRead:
        "Coverage counts (e.g. 24 / 28 observed matches) show how many appearances back an advanced metric.",
      where: "Site-wide (Tables, profiles & tooltips)",
    },
  },
  {
    id: "probabilites-cote-juste",
    category: "conventions",
    notation: "1 · N · 2",
    aliases: [
      "probabilite de victoire",
      "probabilites",
      "pronostic",
      "cote juste",
      "vega (cote juste)",
      "fair odds",
      "win probability",
      "cotes",
      "bookmakers",
    ],
    related: ["elo-vega", "xg-vega", "projection"],
    fr: {
      title: "Probabilités de match & cote juste Vega",
      summary:
        "Probabilités de victoire domicile, nul et victoire extérieur calculées par Vega avant le coup d’envoi (à partir des forces d’équipes, de l’avantage terrain et des compositions) puis ajustées minute par minute selon le score, le temps restant et les cartons rouges.",
      howToRead:
        "La « cote juste Vega » (`1 / probabilité`) traduit directement la probabilité du modèle en cote décimale, sans aucune marge de bookmaker.",
      where: "Accueil · Calendrier · Fiche match (Avant-match & Direct)",
    },
    en: {
      title: "Match Probabilities & Vega Fair Odds",
      summary:
        "Home win, draw and away win probabilities computed before kick-off (from team strength, home advantage and lineups) and updated minute by minute from scoreline, clock and red cards.",
      howToRead:
        "“Vega fair odds” (`1 / probability`) converts the model’s probability straight into decimal odds with zero bookmaker margin.",
      where: "Overview · Calendar · Match page (Preview & Live)",
    },
  },
  {
    id: "domination-momentum",
    category: "conventions",
    notation: "Momentum",
    aliases: [
      "domination",
      "momentum",
      "temps forts",
      "pression offensive",
      "minute par minute",
    ],
    related: ["probabilites-cote-juste", "xg"],
    fr: {
      title: "Domination (Momentum)",
      summary:
        "Courbe minute par minute de la pression offensive exercée par chaque équipe au fil d’une rencontre, mettant en lumière les séquences de domination prolongées (temps forts sur 5 minutes).",
      howToRead:
        "Complète la courbe des xG cumulés : une équipe peut exercer une forte pression territoriale sans encore avoir trouvé de tir franc.",
      where: "Fiche match (Résumé & Onglet Analyses)",
    },
    en: {
      title: "Momentum (Dominance)",
      summary:
        "Minute-by-minute curve of attacking pressure exerted by each side during a match, highlighting sustained five-minute spells of dominance.",
      howToRead:
        "Complements cumulative xG: a side can exert heavy territorial pressure before carving out a clear shot.",
      where: "Match page (Summary & Analysis tab)",
    },
  },
  {
    id: "etats-de-match",
    category: "conventions",
    notation: "Scénarios",
    aliases: [
      "etats de match",
      "game states",
      "score state",
      "mener",
      "egaliser",
      "reagir",
    ],
    related: ["xpts", "domination-momentum"],
    fr: {
      title: "États de match",
      summary:
        "Analyse du rendement d’un club selon le scénario du score en cours : lorsqu’il mène, à égalité ou lorsqu’il est mené, ainsi que ses buts marqués et encaissés par quart d’heure.",
      howToRead:
        "Permet de distinguer une équipe qui gère sereinement ses avances d’une équipe qui subit en fin de match ou sait renverser les scénarios.",
      where: "Fiche club (États de match & périodes)",
    },
    en: {
      title: "Game States",
      summary:
        "Breaks down a club’s performance by scoreline situation — leading, level or trailing — alongside goals scored and conceded by 15-minute period.",
      howToRead:
        "Distinguishes teams that comfortably protect leads from sides prone to late concessions or comebacks.",
      where: "Club profile (Game states & timing)",
    },
  },
  {
    id: "age-pondere",
    category: "conventions",
    notation: "Effectif",
    aliases: [
      "age pondere",
      "age moyen",
      "minutes des 11 plus utilises",
      "titulaires reconduits",
      "joueurs utilises",
      "profil d'age",
      "minutes-weighted age",
      "squad age",
      "valeur estimee",
      "valeur marchande",
    ],
    related: ["charge-disponibilite"],
    fr: {
      title: "Âge pondéré & stabilité d’effectif",
      summary:
        "L’âge pondéré calcule l’âge moyen d’un club en donnant à chaque joueur un poids proportionnel à ses minutes jouées (bien plus représentatif du onze aligné que l’âge moyen brut de tout l’effectif).",
      howToRead:
        "Lu avec les « titulaires reconduits » (changements moyens d’un match à l’autre) et la part des « minutes des 11 plus utilisés » pour mesurer la rotation du coach.",
      where: "Fiche club (Effectif)",
    },
    en: {
      title: "Minutes-Weighted Age & Squad Continuity",
      summary:
        "Weighted age computes a club’s average age weighted by each player’s minutes played — a far truer picture of the on-pitch XI than raw squad average age.",
      howToRead:
        "Paired with retained starters per match and top-11 minute share to gauge rotation and tactical continuity.",
      where: "Club profile (Squad)",
    },
  },
  {
    id: "coefficient-uefa",
    category: "conventions",
    notation: "UEFA",
    aliases: [
      "coefficient",
      "coefficient uefa",
      "rang europeen",
      "places europeennes",
      "zones europeennes",
      "uefa coefficient",
    ],
    related: ["niveau-championnat", "projection"],
    fr: {
      title: "Coefficient UEFA & zones européennes",
      summary:
        "Points officiels accumulés par les clubs et les fédérations en coupes d’Europe (Ligue des champions, Ligue Europa, Ligue Conférence), utilisés pour fixer le nombre de places européennes par championnat.",
      howToRead:
        "Sur les tableaux de championnat, les bandes colorées matérialisent ces places qualificatives, ainsi que les zones de montée, barrage et relégation.",
      where: "Compétitions (Classement & Légende) · Fiche club",
    },
    en: {
      title: "UEFA Coefficient & Qualification Zones",
      summary:
        "Official points accumulated by clubs and associations in European competitions (Champions League, Europa League, Conference League), determining each league’s European berths.",
      howToRead:
        "Colour bands on league tables highlight those European spots alongside promotion, play-off and relegation zones.",
      where: "Competitions (Standings & Legend) · Club profile",
    },
  },
  {
    id: "abreviations-classement",
    category: "conventions",
    notation: "J · G · N · D",
    aliases: [
      "j",
      "mj",
      "g",
      "v",
      "n",
      "d",
      "bp",
      "bc",
      "diff",
      "diff.",
      "pts",
      "pts / m",
      "v-n-d",
      "bilan",
      "forme",
      "classement",
      "standings abbreviations",
    ],
    related: ["xpts", "abreviations-match"],
    fr: {
      title: "Abréviations de classement (J, G, N, D, BP, BC, Diff., Pts)",
      summary:
        "J ou MJ : matchs joués · G ou V : victoires · N : matchs nuls · D : défaites · BP : buts marqués (pour) · BC : buts encaissés (contre) · Diff. : différence de buts (BP − BC) · Pts : points (3 par victoire, 1 par nul).",
      howToRead:
        "La colonne « Forme » affiche les résultats des derniers matchs du plus ancien (à gauche) au plus récent (à droite) ; « Pts / m » indique la moyenne de points par match.",
      where: "Compétitions · Fiche club · Accueil",
    },
    en: {
      title: "Standings Abbreviations (P, W, D, L, GF, GA, GD, Pts)",
      summary:
        "P / MP: matches played · W: wins · D: draws · L: losses · GF: goals scored · GA: goals conceded · GD: goal difference (GF − GA) · Pts: points (3 for a win, 1 for a draw).",
      howToRead:
        "Form reads chronologically from oldest on the left to most recent on the right; Pts / m gives average points per match.",
      where: "Competitions · Club profile · Overview",
    },
  },
  {
    id: "abreviations-match",
    category: "conventions",
    notation: "B · PD · TAB",
    aliases: [
      "b",
      "pd",
      "min",
      "min.",
      "tit",
      "tit.",
      "cpa",
      "csc",
      "tab",
      "a.p.",
      "ap",
      "mt",
      "pen",
      "match abbreviations",
      "but contre son camp",
      "tirs au but",
      "prolongation",
    ],
    related: ["abreviations-classement", "min-par-but-pd", "xg-jeu-ouvert-cpa"],
    fr: {
      title: "Abréviations joueur & match (B, PD, Min., Tit., CPA, CSC, TAB, a.p.)",
      summary:
        "B : buts · PD : passes décisives · Min. : minutes jouées · Tit. : matchs commencés comme titulaire · CPA : coups de pied arrêtés · CSC : but contre son camp · TAB : tirs au but · a.p. : après prolongation · MT : mi-temps · pen. : penalty.",
      howToRead:
        "Les buts contre son camp (CSC) ne sont jamais comptés dans le total de buts marqués d’un joueur ni dans ses xG.",
      where: "Calendrier · Fiche match · Annuaire & fiches joueurs",
    },
    en: {
      title: "Player & Match Abbreviations (G, A, Min, St, OG, Pens, AET)",
      summary:
        "G: goals · A: assists · Min: minutes played · St: starts · SP: set pieces · OG: own goal · Pens / PSO: penalty shootout · AET: after extra time · HT: half-time · Pen: penalty kick.",
      howToRead:
        "Own goals (OG) are excluded from a player’s personal goals tally and Expected Goals.",
      where: "Calendar · Match page · Players directory & profiles",
    },
  },
]);

export const WIKI_QUICK_QUERIES = Object.freeze({
  fr: ["Score Vega", "Note /10", "xG", "xGOT", "xA", "xPts", "PPDA", "Field tilt", "Elo", "Centile"],
  en: ["Vega Score", "Rating /10", "xG", "xGOT", "xA", "xPts", "PPDA", "Field tilt", "Elo", "Percentile"],
});
