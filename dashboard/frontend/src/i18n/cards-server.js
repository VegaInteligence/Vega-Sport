// Server-only 8-language labels for Satori OG & report cards (#111 / VI-62).
// Imported ONLY by server routes (/api/og, /api/rapport/image) and src/server/{og,report}-cards.jsx:
// 0 bytes added to client JS chunks.
import { DEFAULT_LANGUAGE, LANG_COOKIE, SUPPORTED_LANGUAGES, localeOf, normalizeLanguage } from "./config.js";
import { formatOrdinal } from "./engine.js";

const CARDS = Object.freeze({
  fr: {
    playerKicker: "JOUEUR",
    clubKicker: "CLUB",
    matchKicker: "MATCH",
    playerFallback: "Joueur",
    clubFallback: "Club",
    matchFallback: "Match",
    finished: "TERMINÉ",
    upcoming: "À venir",
    round: "Journée {round}",
    home: "Domicile",
    away: "Extérieur",
    vegaScore: "Score Vega",
    matchGrade: "Note /10",
    vegaGrade: "Note /10",
    scoreIndex: "Indice {score} · #{rank} Europe",
    rankEurope: "#{rank} Europe",
    currentSeason: "Saison en cours",
    season: "Saison",
    goals: "Buts",
    assists: "Passes décisives",
    matchesShort: "{count} m.",
    matchesLong: "{count} matchs",
    minPlayed: "{count} min jouées",
    powerRanking: "Power Ranking",
    vegaRanking: "Classement Vega",
    recordWdl: "Bilan V-N-D",
    goalsForAgainst: "Buts pour / contre",
    allComps: "Toutes compétitions",
    xgLabel: "Expected Goals (xG)",
    chanceQuality: "Qualité des occasions",
    competition: "Compétition",
    venueDate: "Lieu / Date",
    vegaAnalysis: "Analyse Vega",
    dataAsOf: "{n}/6 · données au {date}",
    reportTitles: {
      player: ["Le joueur", "La saison en chiffres", "Profil par phase de jeu", "Match par match", "Valeur marchande", "Ses meilleurs matchs"],
      club: ["Le club", "La forme", "xG pour et contre", "Les meilleurs joueurs", "La fin de saison", "À venir"],
      match: ["Le match", "Les statistiques", "Probabilité de victoire", "Les meilleures notes", "Avant le match", "Le joueur du match"],
    },
    bestMatchGrade: "La meilleure note Vega du match",
    noMatchGrades: "Pas de notes pour ce match.",
  },
  en: {
    playerKicker: "PLAYER",
    clubKicker: "CLUB",
    matchKicker: "MATCH",
    playerFallback: "Player",
    clubFallback: "Club",
    matchFallback: "Match",
    finished: "FULL TIME",
    upcoming: "Upcoming",
    round: "Matchday {round}",
    home: "Home",
    away: "Away",
    vegaScore: "Vega Score",
    matchGrade: "Rating /10",
    vegaGrade: "Rating /10",
    scoreIndex: "Score {score} · #{rank} Europe",
    rankEurope: "#{rank} Europe",
    currentSeason: "Current season",
    season: "Season",
    goals: "Goals",
    assists: "Assists",
    matchesShort: "{count} m.",
    matchesLong: "{count} matches",
    minPlayed: "{count} min played",
    powerRanking: "Power Ranking",
    vegaRanking: "Vega Ranking",
    recordWdl: "W-D-L Record",
    goalsForAgainst: "Goals For / Against",
    allComps: "All competitions",
    xgLabel: "Expected Goals (xG)",
    chanceQuality: "Chance quality",
    competition: "Competition",
    venueDate: "Venue / Date",
    vegaAnalysis: "Vega Analysis",
    dataAsOf: "{n}/6 · data as of {date}",
    reportTitles: {
      player: ["The player", "Season in numbers", "Profile by phase of play", "Match by match", "Market value", "Best matches"],
      club: ["The club", "Form", "xG for and against", "Top players", "End of season", "Upcoming"],
      match: ["The match", "Statistics", "Win probability", "Top grades", "Pre-match", "Player of the match"],
    },
    bestMatchGrade: "Highest Vega grade of the match",
    noMatchGrades: "No grades available for this match.",
  },
  es: {
    playerKicker: "JUGADOR",
    clubKicker: "CLUB",
    matchKicker: "PARTIDO",
    playerFallback: "Jugador",
    clubFallback: "Club",
    matchFallback: "Partido",
    finished: "FINALIZADO",
    upcoming: "Próximo",
    round: "Jornada {round}",
    home: "Local",
    away: "Visitante",
    vegaScore: "Puntuación Vega",
    matchGrade: "Nota /10",
    vegaGrade: "Nota /10",
    scoreIndex: "Índice {score} · #{rank} Europa",
    rankEurope: "#{rank} Europa",
    currentSeason: "Temporada actual",
    season: "Temporada",
    goals: "Goles",
    assists: "Asistencias",
    matchesShort: "{count} p.",
    matchesLong: "{count} partidos",
    minPlayed: "{count} min jugados",
    powerRanking: "Power Ranking",
    vegaRanking: "Ranking Vega",
    recordWdl: "Balance V-E-D",
    goalsForAgainst: "Goles a favor / contra",
    allComps: "Todas las competiciones",
    xgLabel: "Goles esperados (xG)",
    chanceQuality: "Calidad de ocasiones",
    competition: "Competición",
    venueDate: "Estadio / Fecha",
    vegaAnalysis: "Análisis Vega",
    dataAsOf: "{n}/6 · datos al {date}",
    reportTitles: {
      player: ["El jugador", "La temporada en cifras", "Perfil por fase de juego", "Partido a partido", "Valor de mercado", "Sus mejores partidos"],
      club: ["El club", "La forma", "xG a favor y en contra", "Los mejores jugadores", "Final de temporada", "Próximos partidos"],
      match: ["El partido", "Estadísticas", "Probabilidad de victoria", "Las mejores notas", "Antes del partido", "Jugador del partido"],
    },
    bestMatchGrade: "Mejor nota Vega del partido",
    noMatchGrades: "No hay notas para este partido.",
  },
  de: {
    playerKicker: "SPIELER",
    clubKicker: "KLUB",
    matchKicker: "SPIEL",
    playerFallback: "Spieler",
    clubFallback: "Klub",
    matchFallback: "Spiel",
    finished: "BEENDET",
    upcoming: "Anstehend",
    round: "Spieltag {round}",
    home: "Heim",
    away: "Auswärts",
    vegaScore: "Vega-Wert",
    matchGrade: "Note /10",
    vegaGrade: "Note /10",
    scoreIndex: "Wert {score} · #{rank} Europa",
    rankEurope: "#{rank} Europa",
    currentSeason: "Laufende Saison",
    season: "Saison",
    goals: "Tore",
    assists: "Vorlagen",
    matchesShort: "{count} Sp.",
    matchesLong: "{count} Spiele",
    minPlayed: "{count} Min. gespielt",
    powerRanking: "Power Ranking",
    vegaRanking: "Vega-Ranking",
    recordWdl: "Bilanz S-U-N",
    goalsForAgainst: "Tore / Gegentore",
    allComps: "Alle Wettbewerbe",
    xgLabel: "Expected Goals (xG)",
    chanceQuality: "Chancenqualität",
    competition: "Wettbewerb",
    venueDate: "Stadion / Datum",
    vegaAnalysis: "Vega-Analyse",
    dataAsOf: "{n}/6 · Stand {date}",
    reportTitles: {
      player: ["Der Spieler", "Die Saison in Zahlen", "Profil nach Spielphase", "Spiel für Spiel", "Marktwert", "Beste Spiele"],
      club: ["Der Klub", "Die Form", "xG für und gegen", "Die besten Spieler", "Saisonendspurt", "Anstehend"],
      match: ["Das Spiel", "Statistiken", "Siegwahrscheinlichkeit", "Die besten Noten", "Vor dem Spiel", "Spieler des Spiels"],
    },
    bestMatchGrade: "Beste Vega-Note des Spiels",
    noMatchGrades: "Keine Noten für dieses Spiel.",
  },
  it: {
    playerKicker: "GIOCATORE",
    clubKicker: "CLUB",
    matchKicker: "PARTITA",
    playerFallback: "Giocatore",
    clubFallback: "Club",
    matchFallback: "Partita",
    finished: "TERMINATA",
    upcoming: "In programma",
    round: "Giornata {round}",
    home: "Casa",
    away: "Trasferta",
    vegaScore: "Punteggio Vega",
    matchGrade: "Voto /10",
    vegaGrade: "Voto /10",
    scoreIndex: "Indice {score} · #{rank} Europa",
    rankEurope: "#{rank} Europa",
    currentSeason: "Stagione in corso",
    season: "Stagione",
    goals: "Gol",
    assists: "Assist",
    matchesShort: "{count} p.",
    matchesLong: "{count} partite",
    minPlayed: "{count} min giocati",
    powerRanking: "Power Ranking",
    vegaRanking: "Ranking Vega",
    recordWdl: "Bilancio V-P-S",
    goalsForAgainst: "Gol fatti / subiti",
    allComps: "Tutte le competizioni",
    xgLabel: "Gol attesi (xG)",
    chanceQuality: "Qualità occasioni",
    competition: "Competizione",
    venueDate: "Stadio / Data",
    vegaAnalysis: "Analisi Vega",
    dataAsOf: "{n}/6 · dati al {date}",
    reportTitles: {
      player: ["Il giocatore", "La stagione in cifre", "Profilo per fase di gioco", "Partita per partita", "Valore di mercato", "Le migliori partite"],
      club: ["Il club", "La forma", "xG a favore e contro", "I migliori giocatori", "Finale di stagione", "In programma"],
      match: ["La partita", "Statistiche", "Probabilità di vittoria", "I voti migliori", "Prima della partita", "Migliore in campo"],
    },
    bestMatchGrade: "Miglior voto Vega della partita",
    noMatchGrades: "Nessun voto per questa partita.",
  },
  nl: {
    playerKicker: "SPELER",
    clubKicker: "CLUB",
    matchKicker: "WEDSTRIJD",
    playerFallback: "Speler",
    clubFallback: "Club",
    matchFallback: "Wedstrijd",
    finished: "AFGELOPEN",
    upcoming: "Komend",
    round: "Speelronde {round}",
    home: "Thuis",
    away: "Uit",
    vegaScore: "Vega-score",
    matchGrade: "Cijfer /10",
    vegaGrade: "Cijfer /10",
    scoreIndex: "Score {score} · #{rank} Europa",
    rankEurope: "#{rank} Europa",
    currentSeason: "Huidig seizoen",
    season: "Seizoen",
    goals: "Doelpunten",
    assists: "Assists",
    matchesShort: "{count} w.",
    matchesLong: "{count} wedstrijden",
    minPlayed: "{count} min gespeeld",
    powerRanking: "Power Ranking",
    vegaRanking: "Vega-ranglijst",
    recordWdl: "Balans W-G-V",
    goalsForAgainst: "Doelpunten voor / tegen",
    allComps: "Alle competities",
    xgLabel: "Expected Goals (xG)",
    chanceQuality: "Kanskwaliteit",
    competition: "Competitie",
    venueDate: "Stadion / Datum",
    vegaAnalysis: "Vega-analyse",
    dataAsOf: "{n}/6 · gegevens op {date}",
    reportTitles: {
      player: ["De speler", "Het seizoen in cijfers", "Profiel per spelfase", "Wedstrijd per wedstrijd", "Marktwaarde", "Beste wedstrijden"],
      club: ["De club", "De vorm", "xG voor en tegen", "De beste spelers", "Seizoensslot", "Komend"],
      match: ["De wedstrijd", "Statistieken", "Winstkans", "Hoogste cijfers", "Voor de wedstrijd", "Speler van de wedstrijd"],
    },
    bestMatchGrade: "Hoogste Vega-cijfer van de wedstrijd",
    noMatchGrades: "Geen cijfers voor deze wedstrijd.",
  },
  pt: {
    playerKicker: "JOGADOR",
    clubKicker: "CLUBE",
    matchKicker: "JOGO",
    playerFallback: "Jogador",
    clubFallback: "Clube",
    matchFallback: "Jogo",
    finished: "ENCERRADO",
    upcoming: "Em breve",
    round: "Rodada {round}",
    home: "Casa",
    away: "Fora",
    vegaScore: "Pontuação Vega",
    matchGrade: "Nota /10",
    vegaGrade: "Nota /10",
    scoreIndex: "Índice {score} · #{rank} Europa",
    rankEurope: "#{rank} Europa",
    currentSeason: "Temporada atual",
    season: "Temporada",
    goals: "Gols",
    assists: "Assistências",
    matchesShort: "{count} j.",
    matchesLong: "{count} jogos",
    minPlayed: "{count} min jogados",
    powerRanking: "Power Ranking",
    vegaRanking: "Ranking Vega",
    recordWdl: "Campanha V-E-D",
    goalsForAgainst: "Gols pró / contra",
    allComps: "Todas as competições",
    xgLabel: "Gols esperados (xG)",
    chanceQuality: "Qualidade das chances",
    competition: "Competição",
    venueDate: "Estádio / Data",
    vegaAnalysis: "Análise Vega",
    dataAsOf: "{n}/6 · dados em {date}",
    reportTitles: {
      player: ["O jogador", "A temporada em números", "Perfil por fase de jogo", "Jogo a jogo", "Valor de mercado", "Melhores jogos"],
      club: ["O clube", "A fase", "xG a favor e contra", "Melhores jogadores", "Reta final", "Próximos jogos"],
      match: ["O jogo", "Estatísticas", "Probabilidade de vitória", "Maiores notas", "Pré-jogo", "Melhor em campo"],
    },
    bestMatchGrade: "Maior nota Vega do jogo",
    noMatchGrades: "Sem notas para este jogo.",
  },
  ru: {
    playerKicker: "ИГРОК",
    clubKicker: "КЛУБ",
    matchKicker: "МАТЧ",
    playerFallback: "Игрок",
    clubFallback: "Клуб",
    matchFallback: "Матч",
    finished: "ЗАВЕРШЁН",
    upcoming: "Предстоит",
    round: "{round}-й тур",
    home: "Хозяева",
    away: "Гости",
    vegaScore: "Балл Vega",
    matchGrade: "Оценка /10",
    vegaGrade: "Оценка /10",
    scoreIndex: "Балл {score} · #{rank} Европа",
    rankEurope: "#{rank} Европа",
    currentSeason: "Текущий сезон",
    season: "Сезон",
    goals: "Голы",
    assists: "Голевые передачи",
    matchesShort: "{count} м.",
    matchesLong: "{count} матчей",
    minPlayed: "{count} мин на поле",
    powerRanking: "Рейтинг силы",
    vegaRanking: "Рейтинг Vega",
    recordWdl: "Баланс В-Н-П",
    goalsForAgainst: "Голы заб. / проп.",
    allComps: "Все турниры",
    xgLabel: "Ожидаемые голы (xG)",
    chanceQuality: "Качество моментов",
    competition: "Турнир",
    venueDate: "Стадион / Дата",
    vegaAnalysis: "Анализ Vega",
    dataAsOf: "{n}/6 · данные на {date}",
    reportTitles: {
      player: ["Игрок", "Сезон в цифрах", "Профиль по фазам игры", "Матч за матчем", "Рыночная стоимость", "Лучшие матчи"],
      club: ["Клуб", "Форма", "xG за и против", "Лучшие игроки", "Концовка сезона", "Ближайшие матчи"],
      match: ["Матч", "Статистика", "Вероятность победы", "Лучшие оценки", "До матча", "Игрок матча"],
    },
    bestMatchGrade: "Лучшая оценка Vega в матче",
    noMatchGrades: "Нет оценок для этого матча.",
  },
});

const EXTRA_COPY = Object.freeze({
  // [fr, en, es, de, it, nl, pt (pt-BR), ru]
  ageYears: ["{age} ans", "{age} yrs", "{age} años", "{age} J.", "{age} anni", "{age} jaar", "{age} anos", "{age} лет"],
  contractUntil: [
    "Sous contrat jusqu'en {year}",
    "Under contract until {year}",
    "Con contrato hasta {year}",
    "Vertrag bis {year}",
    "Sotto contratto fino al {year}",
    "Contract tot {year}",
    "Contrato até {year}",
    "Контракт до {year}",
  ],
  seasonVegaScore: [
    "Score Vega de la saison",
    "Season Vega Score",
    "Puntuación Vega de la temporada",
    "Vega-Saisonscore",
    "Punteggio Vega stagionale",
    "Vega-seizoensscore",
    "Pontuação Vega da temporada",
    "Рейтинг Vega за сезон",
  ],
  rankVegaAndPos: [
    "{rank} au classement Vega · {roleRank} à son poste{prov}",
    "{rank} in Vega ranking · {roleRank} at position{prov}",
    "{rank} en el ranking Vega · {roleRank} en su puesto{prov}",
    "{rank} im Vega-Ranking · {roleRank} auf seiner Position{prov}",
    "{rank} nel ranking Vega · {roleRank} nel ruolo{prov}",
    "{rank} op de Vega-ranglijst · {roleRank} op positie{prov}",
    "{rank} no ranking Vega · {roleRank} na posição{prov}",
    "{rank} в рейтинге Vega · {roleRank} на позиции{prov}",
  ],
  provisionalSuffix: [" (provisoire)", " (provisional)", " (provisional)", " (vorläufig)", " (provvisorio)", " (voorlopig)", " (provisório)", " (предвар.)"],
  unrankedYet: ["Pas encore classé", "Not yet ranked", "Aún sin clasificar", "Noch nicht gelistet", "Non ancora classificato", "Nog niet gerangschikt", "Ainda não ranqueado", "Ещё не в рейтинге"],
  matchesLabel: ["Matchs", "Matches", "Partidos", "Spiele", "Partite", "Wedstrijden", "Jogos", "Матчи"],
  minutesLabel: ["Minutes", "Minutes", "Minutos", "Minuten", "Minuti", "Minuten", "Minutos", "Минуты"],
  minUnit: ["min", "min", "min", "Min.", "min", "min", "min", "мин"],
  per90Min: ["/ 90 min", "/ 90 min", "/ 90 min", "/ 90 Min.", "/ 90 min", "/ 90 min", "/ 90 min", "/ 90 мин"],
  shotsOnTargetPair: ["Tirs (cadrés)", "Shots (on target)", "Tiros (a puerta)", "Schüsse (aufs Tor)", "Tiri (in porta)", "Schoten (op doel)", "Finalizações (no alvo)", "Удары (в створ)"],
  rolePercentileSub: [
    "Centile parmi les {count} joueurs classés à son poste",
    "Percentile among {count} ranked players at this position",
    "Percentil entre los {count} jugadores clasificados en su puesto",
    "Perzentil unter {count} bewerteten Spielern auf dieser Position",
    "Percentile tra i {count} giocatori classificati nel ruolo",
    "Percentiel onder {count} spelers op deze positie",
    "Percentil entre {count} jogadores ranqueados na posição",
    "Перцентиль среди {count} игроков на этой позиции",
  ],
  percentileSuffix: [
    "{ordinal} centile",
    "{ordinal} percentile",
    "percentil {value}",
    "{ordinal} Perzentil",
    "{value}° percentile",
    "{value}e percentiel",
    "percentil {value}",
    "{value}-й перцентиль",
  ],
  profileUnavailable: ["Profil indisponible pour cette saison.", "Profile unavailable for this season.", "Perfil no disponible para esta temporada.", "Profil für diese Saison nicht verfügbar.", "Profilo non disponibile per questa stagione.", "Profiel niet beschikbaar voor dit seizoen.", "Perfil indisponível nesta temporada.", "Профиль недоступен для этого сезона."],
  last10Sub: [
    "Note Vega sur 100 de ses dix derniers matchs (50 = un match ordinaire à son poste)",
    "Vega grade out of 100 over last ten matches (50 = average for the position)",
    "Nota Vega sobre 100 en sus últimos diez partidos (50 = partido medio en su puesto)",
    "Vega-Note von 100 aus den letzten zehn Spielen (50 = Durchschnitt auf der Position)",
    "Voto Vega su 100 delle ultime dieci partite (50 = gara nella media del ruolo)",
    "Vega-cijfer op 100 over de laatste tien wedstrijden (50 = gemiddeld voor de positie)",
    "Nota Vega de 0 a 100 nos últimos dez jogos (50 = jogo médio na posição)",
    "Оценка Vega из 100 за последние 10 матчей (50 = средний уровень на позиции)",
  ],
  noGradedSeason: ["Aucun match noté cette saison.", "No graded matches this season.", "Sin partidos puntuados esta temporada.", "Keine bewerteten Spiele in dieser Saison.", "Nessuna partita valutata in questa stagione.", "Geen beoordeelde wedstrijden dit seizoen.", "Nenhum jogo avaliado nesta temporada.", "Нет оценённых матчей в этом сезоне."],
  noValuation: ["Aucune estimation disponible.", "No valuation available.", "Sin valoraciones disponibles.", "Keine Marktwertschätzung verfügbar.", "Nessuna valutazione disponibile.", "Geen schatting beschikbaar.", "Nenhuma estimativa disponível.", "Нет доступных оценок."],
  valuationsSince: [
    "{count} estimations depuis {year}",
    "{count} valuations since {year}",
    "{count} valoraciones desde {year}",
    "{count} Schätzungen seit {year}",
    "{count} valutazioni dal {year}",
    "{count} schattingen sinds {year}",
    "{count} estimativas desde {year}",
    "Оценок с {year} г.: {count}",
  ],
  best3Sub: [
    "Ses trois meilleures notes Vega de la saison",
    "Three highest Vega grades of the season",
    "Sus tres mejores notas Vega de la temporada",
    "Die drei besten Vega-Noten der Saison",
    "I tre migliori voti Vega della stagione",
    "De drie hoogste Vega-cijfers van het seizoen",
    "As três maiores notas Vega da temporada",
    "Три лучшие оценки Vega в этом сезоне",
  ],
  vsWord: ["contre", "vs", "contra", "gegen", "contro", "tegen", "contra", "против"],
  atWord: ["à", "at", "en", "bei", "a", "bij", "fora vs", "в гостях у"],
  goalsShort: ["{count} b.", "{count} g.", "{count} g.", "{count} T.", "{count} gol", "{count} d.", "{count} g.", "{count} гол."],
  assistsShort: ["{count} p.d.", "{count} ast.", "{count} asist.", "{count} V.", "{count} ast.", "{count} ast.", "{count} assist.", "{count} пас."],
  shotsShort: ["{count} tirs", "{count} shots", "{count} tiros", "{count} Schüsse", "{count} tiri", "{count} schoten", "{count} fin.", "{count} уд."],
  moneyM: ["M€", "M€", "M€", "Mio. €", "M€", "M€", "M€", "млн €"],
  moneyK: ["k€", "k€", "k€", "Tsd. €", "k€", "k€", "k€", "тыс. €"],
  maxLabel: ["max", "max", "máx.", "Max.", "max", "max", "máx.", "макс."],
  clubLeagueRank: [
    "{rank} de {league} · {pts} pts",
    "{rank} in {league} · {pts} pts",
    "{rank} de {league} · {pts} pts",
    "{rank} in {league} · {pts} Pkt.",
    "{rank} in {league} · {pts} pt",
    "{rank} in {league} · {pts} pnt",
    "{rank} em {league} · {pts} pts",
    "{rank} в {league} · {pts} очк.",
  ],
  clubDefaultLeague: ["son championnat", "league", "su liga", "der Liga", "campionato", "de competitie", "sua liga", "чемпионате"],
  clubVegaScore: ["Score Vega du club", "Club Vega Score", "Puntuación Vega del club", "Vega-Klubscore", "Punteggio Vega del club", "Vega-clubscore", "Pontuação Vega do clube", "Рейтинг Vega клуба"],
  clubPowerLine: [
    "{rank} au {ranking} · Elo {elo} ({delta})",
    "{rank} in {ranking} · Elo {elo} ({delta})",
    "{rank} en el {ranking} · Elo {elo} ({delta})",
    "{rank} im {ranking} · Elo {elo} ({delta})",
    "{rank} nel {ranking} · Elo {elo} ({delta})",
    "{rank} in de {ranking} · Elo {elo} ({delta})",
    "{rank} no {ranking} · Elo {elo} ({delta})",
    "{rank} в «{ranking}» · Elo {elo} ({delta})",
  ],
  clubOutsideTop200: ["Hors des 200 premiers clubs", "Outside top 200 clubs", "Fuera de los 200 mejores clubes", "Außerhalb der Top 200 Klubs", "Fuori dai primi 200 club", "Buiten de top 200 clubs", "Fora dos 200 melhores clubes", "Вне топ-200 клубов"],
  xgFor: ["xG pour", "xG for", "xG a favor", "xG für", "xG a favore", "xG voor", "xG a favor", "xG за"],
  xgAgainst: ["xG contre", "xG against", "xG en contra", "xG gegen", "xG contro", "xG tegen", "xG contra", "xG против"],
  notEnoughGraded: ["Pas encore assez de matchs notés.", "Not enough graded matches yet.", "Aún no hay suficientes partidos puntuados.", "Noch nicht genug bewertete Spiele.", "Non ci sono ancora abbastanza partite valutate.", "Nog niet genoeg beoordeelde wedstrijden.", "Ainda não há jogos avaliados suficientes.", "Недостаточно оценённых матчей."],
  noProjection: ["Pas de projection pour ce championnat.", "No projection for this league.", "Sin proyección para esta liga.", "Keine Prognose für diese Liga.", "Nessuna proiezione per questo campionato.", "Geen prognose voor deze competitie.", "Sem projeção para esta liga.", "Нет прогноза для этого турнира."],
  simsSub: [
    "{league} · {replays} fins de saison simulées après {played} journées",
    "{league} · {replays} simulated season endings after {played} matchdays",
    "{league} · {replays} finales de temporada simulados tras {played} jornadas",
    "{league} · {replays} simulierte Saisonenden nach {played} Spieltagen",
    "{league} · {replays} finali di stagione simulati dopo {played} giornate",
    "{league} · {replays} gesimuleerde seizoenseinden na {played} speelronden",
    "{league} · {replays} finais de temporada simulados após {played} rodadas",
    "{league} · {replays} симуляций концовки после {played} туров",
  ],
  projectedPoints: ["Points projetés", "Projected points", "Puntos proyectados", "Prognostizierte Punkte", "Punti previsti", "Verwachte punten", "Pontos projetados", "Прогноз очков"],
  ptsRankSub: ["{points} pts, #{position}", "{points} pts, #{position}", "{points} pts, #{position}", "{points} Pkt., #{position}", "{points} pt, #{position}", "{points} pnt, #{position}", "{points} pts, #{position}", "{points} очк., #{position}"],
  champion: ["Champion", "Champion", "Campeón", "Meister", "Campione", "Kampioen", "Campeão", "Чемпион"],
  top4: ["Top 4", "Top 4", "Top 4", "Top 4", "Top 4", "Top 4", "Top 4", "Топ-4"],
  relegation: ["Relégation", "Relegation", "Descenso", "Abstieg", "Retrocessione", "Degradatie", "Rebaixamento", "Вылет"],
  bottom3: ["les trois dernières places", "bottom three places", "las tres últimas plazas", "die letzten drei Plätze", "ultimi tre posti", "onderste drie plaatsen", "três últimas posições", "три последних места"],
  winLabel: ["Victoire", "Win", "Victoria", "Sieg", "Vittoria", "Winst", "Vitória", "Победа"],
  drawLabel: ["Nul", "Draw", "Empate", "Remis", "Pareggio", "Gelijk", "Empate", "Ничья"],
  lossLabel: ["Défaite", "Loss", "Derrota", "Niederlage", "Sconfitta", "Verlies", "Derrota", "Поражение"],
  noForecastYet: ["Pronostic pas encore publié", "Forecast not yet published", "Pronóstico aún no publicado", "Prognose noch nicht veröffentlicht", "Pronostico non ancora pubblicato", "Voorspelling nog niet gepubliceerd", "Prognóstico ainda não publicado", "Прогноз ещё не опубликован"],
  noScheduledMatches: ["Aucun match programmé.", "No scheduled matches.", "No hay partidos programados.", "Keine angesetzten Spiele.", "Nessuna partita in programma.", "Geen geplande wedstrijden.", "Nenhum jogo agendado.", "Нет запланированных матчей."],
  statsUnavailable: ["Statistiques indisponibles.", "Statistics unavailable.", "Estadísticas no disponibles.", "Statistiken nicht verfügbar.", "Statistiche non disponibili.", "Statistieken niet beschikbaar.", "Estatísticas indisponíveis.", "Статистика недоступна."],
  timelineUnavailable: ["Courbe indisponible pour ce match.", "Timeline unavailable for this match.", "Curva no disponible para este partido.", "Verlauf für dieses Spiel nicht verfügbar.", "Curva non disponibile per questa partita.", "Verloop niet beschikbaar voor deze wedstrijd.", "Curva indisponível para este jogo.", "График недоступен для этого матча."],
  winProbSub: [
    "Chances de victoire de chaque équipe minute par minute, modèle en direct de Vega",
    "Minute-by-minute win probability for each team, Vega live model",
    "Probabilidad de victoria minuto a minuto, modelo en directo de Vega",
    "Siegwahrscheinlichkeit Minute für Minute, Vega-Live-Modell",
    "Probabilità di vittoria minuto per minuto, modello live di Vega",
    "Winstkans per minuut voor elk team, Vega live-model",
    "Chance de vitória minuto a minuto, modelo ao vivo da Vega",
    "Вероятность победы каждой команды по минутам, live-модель Vega",
  ],
  dashedGoals: ["pointillés : les buts", "dashed lines: goals", "líneas punteadas: goles", "gestrichelt: Tore", "tratteggio: gol", "stippellijnen: doelpunten", "tracejado: gols", "пунктир: голы"],
  noMatchForecast: ["Pas de pronostic pour ce match.", "No forecast for this match.", "Sin pronóstico para este partido.", "Keine Prognose für dieses Spiel.", "Nessun pronostico per questa partita.", "Geen voorspelling voor deze wedstrijd.", "Sem prognóstico para este jogo.", "Нет прогноза на этот матч."],
});

const CARD_POSITIONS = Object.freeze({
  "avant-centre": ["Avant-centre", "Centre-forward", "Delantero centro", "Mittelstürmer", "Centravanti", "Spits", "Centroavante", "Центрфорвард"],
  ailier: ["Ailier", "Winger", "Extremo", "Flügelspieler", "Ala", "Buitenspeler", "Ponta", "Вингер"],
  "ailier / milieu offensif": ["Ailier / milieu offensif", "Winger / Attacking mid", "Extremo / Mediapunta", "Flügel / Off. Mittelfeld", "Ala / Trequartista", "Buitenspeler / Aanv. middenvelder", "Ponta / Meia-atacante", "Вингер / АПЗ"],
  "milieu offensif": ["Milieu offensif", "Attacking midfielder", "Mediapunta", "Offensives Mittelfeld", "Trequartista", "Aanvallende middenvelder", "Meia-atacante", "Атакующий полузащитник"],
  "milieu central": ["Milieu central", "Central midfielder", "Centrocampista", "Zentrales Mittelfeld", "Centrocampista", "Centrale middenvelder", "Meio-campista", "Центральный полузащитник"],
  "milieu défensif": ["Milieu défensif", "Defensive midfielder", "Pivote", "Defensives Mittelfeld", "Mediano", "Verdedigende middenvelder", "Volante", "Опорный полузащитник"],
  "défenseur central": ["Défenseur central", "Centre-back", "Defensa central", "Innenverteidiger", "Difensore centrale", "Centrale verdediger", "Zagueiro", "Центральный защитник"],
  latéral: ["Latéral", "Full-back", "Lateral", "Außenverteidiger", "Terzino", "Back", "Lateral", "Крайний защитник"],
  "latéral / piston": ["Latéral / piston", "Full-back / Wing-back", "Lateral / Carrilero", "Außenverteidiger / Schienenspieler", "Terzino / Esterno", "Back / Wingback", "Lateral / Ala", "Крайний защитник"],
  gardien: ["Gardien", "Goalkeeper", "Portero", "Torwart", "Portiere", "Doelman", "Goleiro", "Вратарь"],
  "gardien de but": ["Gardien de but", "Goalkeeper", "Portero", "Torwart", "Portiere", "Doelman", "Goleiro", "Вратарь"],
  attaquant: ["Attaquant", "Forward", "Delantero", "Stürmer", "Attaccante", "Aanvaller", "Atacante", "Нападающий"],
  milieu: ["Milieu", "Midfielder", "Centrocampista", "Mittelfeldspieler", "Centrocampista", "Middenvelder", "Meio-campista", "Полузащитник"],
  défenseur: ["Défenseur", "Defender", "Defensa", "Verteidiger", "Difensore", "Verdediger", "Defensor", "Защитник"],
  centre_forward: ["Avant-centre", "Centre-forward", "Delantero centro", "Mittelstürmer", "Centravanti", "Spits", "Centroavante", "Центрфорвард"],
  winger: ["Ailier", "Winger", "Extremo", "Flügelspieler", "Ala", "Buitenspeler", "Ponta", "Вингер"],
  attacking_midfielder: ["Milieu offensif", "Attacking midfielder", "Mediapunta", "Offensives Mittelfeld", "Trequartista", "Aanvallende middenvelder", "Meia-atacante", "Атакующий полузащитник"],
  central_midfielder: ["Milieu central", "Central midfielder", "Centrocampista", "Zentrales Mittelfeld", "Centrocampista", "Centrale middenvelder", "Meio-campista", "Центральный полузащитник"],
  defensive_midfielder: ["Milieu défensif", "Defensive midfielder", "Pivote", "Defensives Mittelfeld", "Mediano", "Verdedigende middenvelder", "Volante", "Опорный полузащитник"],
  centre_back: ["Défenseur central", "Centre-back", "Defensa central", "Innenverteidiger", "Difensore centrale", "Centrale verdediger", "Zagueiro", "Центральный защитник"],
  full_back: ["Latéral", "Full-back", "Lateral", "Außenverteidiger", "Terzino", "Back", "Lateral", "Крайний защитник"],
  goalkeeper: ["Gardien", "Goalkeeper", "Portero", "Torwart", "Portiere", "Doelman", "Goleiro", "Вратарь"],
  forward: ["Attaquant", "Forward", "Delantero", "Stürmer", "Attaccante", "Aanvaller", "Atacante", "Нападающий"],
  midfielder: ["Milieu", "Midfielder", "Centrocampista", "Mittelfeldspieler", "Centrocampista", "Middenvelder", "Meio-campista", "Полузащитник"],
  defender: ["Défenseur", "Defender", "Defensa", "Verteidiger", "Difensore", "Verdediger", "Defensor", "Защитник"],
});

const CARD_PHASES = Object.freeze({
  finition: ["Finition", "Finishing", "Definición", "Abschluss", "Finalizzazione", "Afwerking", "Finalização", "Завершение"],
  création: ["Création", "Creation", "Creación", "Kreation", "Creazione", "Creatie", "Criação", "Созидание"],
  progression: ["Progression", "Progression", "Progresión", "Progression", "Progressione", "Progressie", "Progressão", "Продвижение"],
  défense: ["Défense", "Defending", "Defensa", "Verteidigung", "Difesa", "Verdediging", "Defesa", "Оборона"],
  conservation: ["Conservation", "Ball retention", "Conservación", "Ballbehauptung", "Conservazione", "Balbehoud", "Retenção de bola", "Владение мячом"],
  "sécurité de balle": ["Sécurité de balle", "Ball security", "Seguridad de balón", "Ballsicherheit", "Sicurezza palla", "Balvastheid", "Segurança com a bola", "Надёжность с мячом"],
  passe: ["Passe", "Passing", "Pase", "Passspiel", "Passaggi", "Passing", "Passe", "Пасы"],
  gardien: ["Gardien", "Goalkeeping", "Portería", "Torwartspiel", "Portiere", "Keepen", "Goleiro", "Игра вратаря"],
  arrêts: ["Arrêts", "Shot-stopping", "Paradas", "Paraden", "Parate", "Reddingen", "Defesas", "Сейвы"],
  "jeu aérien": ["Jeu aérien", "Aerial play", "Juego aéreo", "Kopfballspiel", "Gioco aereo", "Luchtduels", "Jogo aéreo", "Игра в воздухе"],
  "appels en profondeur": ["Appels en profondeur", "Runs in behind", "Desmarques en profundidad", "Tiefenläufe", "Attacco alla profondità", "Diepgang", "Movimentação em profundidade", "Открывания за спину"],
  relance: ["Relance", "Distribution", "Salida de balón", "Spieleröffnung", "Impostazione", "Spelhervatting", "Reposição", "Ввод мяча"],
  construction: ["Construction", "Build-up", "Construcción", "Spielaufbau", "Costruzione", "Opbouw", "Construção", "Построение атак"],
  percussion: ["Percussion", "Ball carrying", "Desborde", "Dribbling", "Strappi", "Dribbelen", "Condução", "Обыгрыш"],
  "présence offensive": ["Présence offensive", "Box presence", "Presencia ofensiva", "Offensivpräsenz", "Presenza offensiva", "Aanvallende dreiging", "Presença ofensiva", "Активность в атаке"],
  récupération: ["Récupération", "Ball recovery", "Recuperación", "Balleroberung", "Recupero palla", "Balverovering", "Recuperação", "Отбор и перехваты"],
  "défense de surface": ["Défense de surface", "Box defending", "Defensa de área", "Strafraumverteidigung", "Difesa d'area", "Strafschopgebied", "Defesa de área", "Оборона в штрафной"],
});

const CARD_MATCH_STATS = Object.freeze({
  possession: ["Possession", "Possession", "Posesión", "Ballbesitz", "Possesso", "Balbezit", "Posse de bola", "Владение"],
  "possession (%)": ["Possession (%)", "Possession (%)", "Posesión (%)", "Ballbesitz (%)", "Possesso (%)", "Balbezit (%)", "Posse (%)", "Владение (%)"],
  tirs: ["Tirs", "Shots", "Tiros", "Schüsse", "Tiri", "Schoten", "Finalizações", "Удары"],
  "tirs totaux": ["Tirs totaux", "Total shots", "Tiros totales", "Schüsse gesamt", "Tiri totali", "Totaal schoten", "Finalizações", "Всего ударов"],
  "tirs cadrés": ["Tirs cadrés", "Shots on target", "Tiros a puerta", "Schüsse aufs Tor", "Tiri in porta", "Schoten op doel", "Finalizações no alvo", "Удары в створ"],
  "buts attendus (xg)": ["Buts attendus (xG)", "Expected goals (xG)", "Goles esperados (xG)", "Expected Goals (xG)", "Gol attesi (xG)", "Expected goals (xG)", "Gols esperados (xG)", "Ожидаемые голы (xG)"],
  "buts attendus": ["Buts attendus", "Expected goals", "Goles esperados", "Expected Goals", "Gol attesi", "Expected goals", "Gols esperados", "Ожидаемые голы"],
  "grosses occasions": ["Grosses occasions", "Big chances", "Grandes ocasiones", "Großchancen", "Grandi occasioni", "Grote kansen", "Grandes chances", "Явные моменты"],
  "touches dans la surface": ["Touches dans la surface", "Touches in opp. box", "Toques en el área", "Ballkontakte im Strafraum", "Tocchi in area", "Balcontacten in strafschopgebied", "Toques na área", "Касания в штрафной"],
  corners: ["Corners", "Corners", "Saques de esquina", "Ecken", "Calci d'angolo", "Hoekschoppen", "Escanteios", "Угловые"],
  passes: ["Passes", "Passes", "Pases", "Pässe", "Passaggi", "Passes", "Passes", "Передачи"],
  "passes réussies": ["Passes réussies", "Accurate passes", "Pases precisos", "Genaue Pässe", "Passaggi riusciti", "Nauwkeurige passes", "Passes certos", "Точные передачи"],
  fautes: ["Fautes", "Fouls", "Faltas", "Fouls", "Falli", "Overtredingen", "Faltas", "Фолы"],
  "hors-jeu": ["Hors-jeu", "Offsides", "Fueras de juego", "Abseits", "Fuorigioco", "Buitenspel", "Impedimentos", "Офсайды"],
  arrêts: ["Arrêts", "Saves", "Paradas", "Paraden", "Parate", "Reddingen", "Defesas", "Сейвы"],
  "arrêts du gardien": ["Arrêts du gardien", "Goalkeeper saves", "Paradas del portero", "Torwartparaden", "Parate del portiere", "Reddingen doelman", "Defesas do goleiro", "Сейвы вратаря"],
  "duels gagnés": ["Duels gagnés", "Duels won", "Duelos ganados", "Gewonnene Zweikämpfe", "Duelli vinti", "Gewonnen duels", "Duelos ganhos", "Единоборства"],
  tacles: ["Tacles", "Tackles", "Entradas", "Tacklings", "Contrasti", "Tackles", "Desarmes", "Отборы"],
  interceptions: ["Interceptions", "Interceptions", "Intercepciones", "Abfangaktionen", "Intercetti", "Onderscheppingen", "Interceptações", "Перехваты"],
  "cartons jaunes": ["Cartons jaunes", "Yellow cards", "Tarjetas amarillas", "Gelbe Karten", "Cartellini gialli", "Gele kaarten", "Cartões amarelos", "Жёлтые карточки"],
  "cartons rouges": ["Cartons rouges", "Red cards", "Tarjetas rojas", "Rote Karten", "Cartellini rossi", "Rode kaarten", "Cartões vermelhos", "Красные карточки"],
  "tirs dans la surface": ["Tirs dans la surface", "Shots inside box", "Tiros dentro del área", "Schüsse im Strafraum", "Tiri in area", "Schoten in strafschopgebied", "Finalizações na área", "Удары из штрафной"],
  "tirs hors surface": ["Tirs hors surface", "Shots outside box", "Tiros fuera del área", "Schüsse außerhalb", "Tiri da fuori area", "Schoten buiten strafschopgebied", "Finalizações de fora", "Удары из-за штрафной"],
  "tirs contrés": ["Tirs contrés", "Blocked shots", "Tiros bloqueados", "Geblockte Schüsse", "Tiri bloccati", "Geblokkeerde schoten", "Chutes bloqueados", "Заблокированные удары"],
});

const CARD_RESULT_LETTERS = Object.freeze({
  V: ["V", "W", "V", "S", "V", "W", "V", "В"],
  N: ["N", "D", "E", "U", "P", "G", "E", "Н"],
  D: ["D", "L", "D", "N", "S", "V", "D", "П"],
});

const MERGED_CARDS = Object.freeze(
  Object.fromEntries(
    SUPPORTED_LANGUAGES.map((code, idx) => {
      const extra = {};
      for (const [k, tuple] of Object.entries(EXTRA_COPY)) extra[k] = tuple[idx];
      return [code, Object.freeze({ ...CARDS[code], ...extra })];
    }),
  ),
);

function langIndex(lang = DEFAULT_LANGUAGE) {
  const code = normalizeLanguage(lang) || DEFAULT_LANGUAGE;
  const idx = SUPPORTED_LANGUAGES.indexOf(code);
  return idx >= 0 ? idx : 0;
}

export function cardCopy(lang = DEFAULT_LANGUAGE) {
  const code = normalizeLanguage(lang) || DEFAULT_LANGUAGE;
  return MERGED_CARDS[code] || MERGED_CARDS.fr;
}

export function cardOrdinal(value, lang = DEFAULT_LANGUAGE) {
  return formatOrdinal(value, normalizeLanguage(lang) || DEFAULT_LANGUAGE);
}

export function cardPosition(raw, lang = DEFAULT_LANGUAGE) {
  if (!raw) return "";
  const entry = CARD_POSITIONS[String(raw).trim().toLowerCase()];
  return entry ? entry[langIndex(lang)] : raw;
}

export function cardPhase(raw, lang = DEFAULT_LANGUAGE) {
  if (!raw) return "";
  const entry = CARD_PHASES[String(raw).trim().toLowerCase()];
  return entry ? entry[langIndex(lang)] : raw;
}

export function cardMatchStat(raw, lang = DEFAULT_LANGUAGE) {
  if (!raw) return "";
  const entry = CARD_MATCH_STATS[String(raw).trim().toLowerCase()];
  return entry ? entry[langIndex(lang)] : raw;
}

export function cardResultLetter(raw, lang = DEFAULT_LANGUAGE) {
  const entry = CARD_RESULT_LETTERS[raw];
  return entry ? entry[langIndex(lang)] : raw || "?";
}

export function cardFormat(template, vars = {}) {
  return String(template || "").replace(/\{([a-zA-Z0-9_]+)\}/g, (match, key) =>
    vars[key] == null ? match : String(vars[key]),
  );
}

export function cardNumber(value, digits = 0, lang = DEFAULT_LANGUAGE) {
  if (value == null || Number.isNaN(Number(value))) return "—";
  return Number(value)
    .toLocaleString(localeOf(lang), {
      minimumFractionDigits: digits,
      maximumFractionDigits: digits,
    })
    .replace(/[\u00a0\u2009\u202f]/g, " ");
}

export function cardDate(iso, lang = DEFAULT_LANGUAGE) {
  if (!iso || !/^\d{4}-\d{2}-\d{2}/.test(iso)) return iso || cardCopy(lang).upcoming;
  return new Intl.DateTimeFormat(localeOf(lang), {
    day: "numeric",
    month: "short",
    year: "numeric",
    timeZone: "UTC",
  })
    .format(new Date(`${iso.slice(0, 10)}T00:00:00Z`))
    .replace(/[\u00a0\u2009\u202f]/g, " ");
}

export function requestCardLanguage(request) {
  try {
    const params = new URL(request.url).searchParams;
    const fromQuery = normalizeLanguage(params.get("lang"));
    if (fromQuery) return fromQuery;
    const cookieHeader = request.headers?.get?.("cookie") || "";
    const match = cookieHeader.match(new RegExp(`(?:^|;\\s*)${LANG_COOKIE.replace(".", "\\.")}=([^;]+)`));
    const fromCookie = normalizeLanguage(match?.[1]);
    if (fromCookie) return fromCookie;
  } catch {}
  return DEFAULT_LANGUAGE;
}

/**
 * Shared CDN caching is safe ONLY when a valid explicit `?lang=` query parameter makes the
 * response independent of cookies. Otherwise the response can depend on `vega.lang`, so it
 * must stay private and vary on Cookie to prevent cross-language cache reuse.
 */
export function cardCacheHeaders(request) {
  try {
    const fromQuery = normalizeLanguage(new URL(request.url).searchParams.get("lang"));
    if (fromQuery) {
      return {
        "Cache-Control": "public, s-maxage=3600, stale-while-revalidate=86400",
      };
    }
  } catch {}
  return {
    "Cache-Control": "private, max-age=300",
    Vary: "Cookie",
  };
}
