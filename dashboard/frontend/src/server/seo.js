import { pages } from "../../../shared/pages.js";
import { DEFAULT_LANGUAGE, LANGUAGE_META, localeOf, normalizeLanguage } from "../i18n/config.js";
import { BRAND_NAME, BRAND_SHARE_IMAGE, SITE_URL } from "../brand-config.js";
import { regionName } from "../i18n/region-names.js";
import { nationalFlagCode, nationalTeamLabel } from "../services/national-flags.js";

export { SITE_URL };
const SHARE_IMAGE = BRAND_SHARE_IMAGE;

const SEO_COPY = Object.freeze({
  fr: {
    playerDesc: "Classements, notes Vega, profils et statistiques détaillées des joueurs de football.",
    clubDesc: "Analyses, Power Ranking, style de jeu, effectifs et statistiques des clubs européens.",
    matchDesc: "Calendrier, scores, expected goals (xG), probabilités et notes individuelles des matchs.",
    playerStats: (name, season) => `${name} — Stats ${season}`,
    playerFallback: (name) => `${name} — Joueur`,
    clubStats: (name, season) => `${name} — Analyse & stats ${season}`,
    clubFallback: (name) => `${name} — Club`,
    vegaGrade: (g) => `Score Vega ${g}`,
    matches: (n) => `${n} matchs`,
    goals: (n) => `${n} buts`,
    assists: (n) => `${n} passes décisives`,
    inSeason: (stat, season) => `${stat} en ${season}`,
    wdl: (w, d, l, pts) => `${w}V ${d}N ${l}D (${pts} pts)`,
    goalsRecord: (gf, ga) => `${gf} buts marqués, ${ga} encaissés`,
    scoreLabel: (h, a) => `Score ${h}–${a}`,
    matchDate: (date) => `Match du ${date}`,
    matchFooter: "Statistiques complètes, tirs et notes Vega",
  },
  en: {
    playerDesc: "Rankings, Vega grades, profiles and detailed football player statistics.",
    clubDesc: "Analysis, Power Ranking, playing style, squads and European club statistics.",
    matchDesc: "Schedule, scores, expected goals (xG), win probabilities and match player grades.",
    playerStats: (name, season) => `${name} — ${season} stats`,
    playerFallback: (name) => `${name} — Player`,
    clubStats: (name, season) => `${name} — ${season} analysis & stats`,
    clubFallback: (name) => `${name} — Club`,
    vegaGrade: (g) => `Vega Score ${g}`,
    matches: (n) => `${n} matches`,
    goals: (n) => `${n} goals`,
    assists: (n) => `${n} assists`,
    inSeason: (stat, season) => `${stat} in ${season}`,
    wdl: (w, d, l, pts) => `${w}W ${d}D ${l}L (${pts} pts)`,
    goalsRecord: (gf, ga) => `${gf} goals scored, ${ga} conceded`,
    scoreLabel: (h, a) => `Score ${h}–${a}`,
    matchDate: (date) => `Match on ${date}`,
    matchFooter: "Full statistics, shot map and Vega grades",
  },
  es: {
    playerDesc: "Rankings, notas Vega, perfiles y estadísticas detalladas de futbolistas.",
    clubDesc: "Análisis, Power Ranking, estilo de juego, plantillas y estadísticas de clubes europeos.",
    matchDesc: "Calendario, resultados, goles esperados (xG), probabilidades y notas individuales.",
    playerStats: (name, season) => `${name} — Estadísticas ${season}`,
    playerFallback: (name) => `${name} — Jugador`,
    clubStats: (name, season) => `${name} — Análisis y estadísticas ${season}`,
    clubFallback: (name) => `${name} — Club`,
    vegaGrade: (g) => `Puntuación Vega ${g}`,
    matches: (n) => `${n} partidos`,
    goals: (n) => `${n} goles`,
    assists: (n) => `${n} asistencias`,
    inSeason: (stat, season) => `${stat} en ${season}`,
    wdl: (w, d, l, pts) => `${w}V ${d}E ${l}D (${pts} pts)`,
    goalsRecord: (gf, ga) => `${gf} goles a favor, ${ga} en contra`,
    scoreLabel: (h, a) => `Resultado ${h}–${a}`,
    matchDate: (date) => `Partido del ${date}`,
    matchFooter: "Estadísticas completas, tiros y notas Vega",
  },
  de: {
    playerDesc: "Rankings, Vega-Noten, Profile und detaillierte Fußballspieler-Statistiken.",
    clubDesc: "Analysen, Power Ranking, Spielstil, Kader und Statistiken europäischer Klubs.",
    matchDesc: "Spielplan, Ergebnisse, Expected Goals (xG), Wahrscheinlichkeiten und Spielernoten.",
    playerStats: (name, season) => `${name} — Statistiken ${season}`,
    playerFallback: (name) => `${name} — Spieler`,
    clubStats: (name, season) => `${name} — Analyse & Statistiken ${season}`,
    clubFallback: (name) => `${name} — Klub`,
    vegaGrade: (g) => `Vega-Wert ${g}`,
    matches: (n) => `${n} Spiele`,
    goals: (n) => `${n} Tore`,
    assists: (n) => `${n} Vorlagen`,
    inSeason: (stat, season) => `${stat} in ${season}`,
    wdl: (w, d, l, pts) => `${w}S ${d}U ${l}N (${pts} Pkt.)`,
    goalsRecord: (gf, ga) => `${gf} Tore erzielt, ${ga} Gegentore`,
    scoreLabel: (h, a) => `Ergebnis ${h}–${a}`,
    matchDate: (date) => `Spiel am ${date}`,
    matchFooter: "Vollständige Statistiken, Schüsse und Vega-Noten",
  },
  it: {
    playerDesc: "Classifiche, voti Vega, profili e statistiche dettagliate dei calciatori.",
    clubDesc: "Analisi, Power Ranking, stile di gioco, rose e statistiche dei club europei.",
    matchDesc: "Calendario, risultati, expected goals (xG), probabilità e voti individuali.",
    playerStats: (name, season) => `${name} — Statistiche ${season}`,
    playerFallback: (name) => `${name} — Giocatore`,
    clubStats: (name, season) => `${name} — Analisi e statistiche ${season}`,
    clubFallback: (name) => `${name} — Club`,
    vegaGrade: (g) => `Punteggio Vega ${g}`,
    matches: (n) => `${n} partite`,
    goals: (n) => `${n} gol`,
    assists: (n) => `${n} assist`,
    inSeason: (stat, season) => `${stat} nel ${season}`,
    wdl: (w, d, l, pts) => `${w}V ${d}P ${l}S (${pts} pt)`,
    goalsRecord: (gf, ga) => `${gf} gol fatti, ${ga} subiti`,
    scoreLabel: (h, a) => `Risultato ${h}–${a}`,
    matchDate: (date) => `Partita del ${date}`,
    matchFooter: "Statistiche complete, tiri e voti Vega",
  },
  nl: {
    playerDesc: "Ranglijsten, Vega-cijfers, profielen en uitgebreide spelersstatistieken.",
    clubDesc: "Analyses, Power Ranking, speelstijl, selecties en statistieken van Europese clubs.",
    matchDesc: "Programma, uitslagen, expected goals (xG), kansen en individuele wedstrijdcijfers.",
    playerStats: (name, season) => `${name} — Statistieken ${season}`,
    playerFallback: (name) => `${name} — Speler`,
    clubStats: (name, season) => `${name} — Analyse & statistieken ${season}`,
    clubFallback: (name) => `${name} — Club`,
    vegaGrade: (g) => `Vega-score ${g}`,
    matches: (n) => `${n} wedstrijden`,
    goals: (n) => `${n} doelpunten`,
    assists: (n) => `${n} assists`,
    inSeason: (stat, season) => `${stat} in ${season}`,
    wdl: (w, d, l, pts) => `${w}W ${d}G ${l}V (${pts} pnt)`,
    goalsRecord: (gf, ga) => `${gf} doelpunten voor, ${ga} tegen`,
    scoreLabel: (h, a) => `Stand ${h}–${a}`,
    matchDate: (date) => `Wedstrijd op ${date}`,
    matchFooter: "Volledige statistieken, schoten en Vega-cijfers",
  },
  pt: {
    playerDesc: "Rankings, notas Vega, perfis e estatísticas detalhadas de jogadores de futebol.",
    clubDesc: "Análises, Power Ranking, estilo de jogo, elencos e estatísticas de clubes europeus.",
    matchDesc: "Calendário, placares, gols esperados (xG), probabilidades e notas individuais.",
    playerStats: (name, season) => `${name} — Estatísticas ${season}`,
    playerFallback: (name) => `${name} — Jogador`,
    clubStats: (name, season) => `${name} — Análise e estatísticas ${season}`,
    clubFallback: (name) => `${name} — Clube`,
    vegaGrade: (g) => `Pontuação Vega ${g}`,
    matches: (n) => `${n} jogos`,
    goals: (n) => `${n} gols`,
    assists: (n) => `${n} assistências`,
    inSeason: (stat, season) => `${stat} em ${season}`,
    wdl: (w, d, l, pts) => `${w}V ${d}E ${l}D (${pts} pts)`,
    goalsRecord: (gf, ga) => `${gf} gols pró, ${ga} contra`,
    scoreLabel: (h, a) => `Placar ${h}–${a}`,
    matchDate: (date) => `Jogo em ${date}`,
    matchFooter: "Estatísticas completas, finalizações e notas Vega",
  },
  ru: {
    playerDesc: "Рейтинги, оценки Vega, профили и подробная статистика футболистов.",
    clubDesc: "Аналитика, рейтинг силы, стиль игры, составы и статистика европейских клубов.",
    matchDesc: "Календарь, счета, ожидаемые голы (xG), вероятности и индивидуальные оценки матчей.",
    playerStats: (name, season) => `${name} — статистика ${season}`,
    playerFallback: (name) => `${name} — Игрок`,
    clubStats: (name, season) => `${name} — анализ и статистика ${season}`,
    clubFallback: (name) => `${name} — Клуб`,
    vegaGrade: (g) => `Балл Vega ${g}`,
    matches: (n) => `${n} матчей`,
    goals: (n) => `${n} голов`,
    assists: (n) => `${n} передач`,
    inSeason: (stat, season) => `${stat} в ${season}`,
    wdl: (w, d, l, pts) => `${w}В ${d}Н ${l}П (${pts} очк.)`,
    goalsRecord: (gf, ga) => `${gf} забито, ${ga} пропущено`,
    scoreLabel: (h, a) => `Счёт ${h}–${a}`,
    matchDate: (date) => `Матч ${date}`,
    matchFooter: "Полная статистика, удары и оценки Vega",
  },
});

const SECTIONS = {
  player: {
    path: "/joueurs",
    title: "Joueurs",
    titles: {
      fr: "Joueurs",
      en: "Players",
      es: "Jugadores",
      de: "Spieler",
      it: "Giocatori",
      nl: "Spelers",
      pt: "Jogadores",
      ru: "Игроки",
    },
    descKey: "playerDesc",
  },
  club: {
    path: "/clubs",
    title: "Clubs",
    titles: {
      fr: "Clubs",
      en: "Clubs",
      es: "Clubes",
      de: "Klubs",
      it: "Club",
      nl: "Clubs",
      pt: "Clubes",
      ru: "Клубы",
    },
    descKey: "clubDesc",
  },
  match: {
    path: "/matchs",
    title: "Calendrier",
    titles: {
      fr: "Calendrier",
      en: "Calendar",
      es: "Calendario",
      de: "Kalender",
      it: "Calendario",
      nl: "Kalender",
      pt: "Calendário",
      ru: "Календарь",
    },
    descKey: "matchDesc",
  },
};

const LEGAL_PATHS = [
  "/confidentialite",
  "/conditions-utilisation",
  "/conditions-generales-de-vente",
];

const EXCLUDED_SITEMAP_PATHS = new Set(["/calendrier", "/rapport"]);

function ogUrl(kind, id, season, lang = DEFAULT_LANGUAGE) {
  const params = new URLSearchParams({ kind, id });
  if (season) params.set("season", season);
  if (lang && lang !== DEFAULT_LANGUAGE) params.set("lang", lang);
  return `/api/og?${params.toString()}`;
}

function playerDescription(seo, copy) {
  const parts = [];
  if (seo.position) parts.push(seo.position);
  if (seo.club) parts.push(seo.club);
  if (seo.powerScore != null) parts.push(copy.vegaGrade(Math.round(seo.powerScore)));
  if (seo.matches != null) {
    const statParts = [copy.matches(seo.matches)];
    if (seo.goals != null) statParts.push(copy.goals(seo.goals));
    if (seo.assists != null) statParts.push(copy.assists(seo.assists));
    const stat = statParts.join(", ");
    parts.push(seo.season ? copy.inSeason(stat, seo.season) : stat);
  }
  return parts.length ? `${parts.join(" · ")}.` : copy.playerDesc;
}

function clubDescription(seo, copy) {
  const parts = [];
  if (seo.league) parts.push(seo.league);
  if (seo.played) parts.push(copy.wdl(seo.wins, seo.draws, seo.losses, seo.points));
  if (seo.played) parts.push(copy.goalsRecord(seo.goalsFor, seo.goalsAgainst));
  if (seo.power != null) {
    parts.push(
      seo.powerRank != null ? `Power Ranking #${seo.powerRank} (${seo.power})` : `Power ${seo.power}`,
    );
  }
  return parts.length ? `${parts.join(" · ")}.` : copy.clubDesc;
}

function matchDescription(seo, copy) {
  const parts = [];
  if (seo.league) parts.push(seo.round ? `${seo.league} · ${seo.round}` : seo.league);
  if (seo.homeScore != null && seo.awayScore != null) {
    parts.push(copy.scoreLabel(seo.homeScore, seo.awayScore));
  } else if (seo.date) {
    parts.push(copy.matchDate(seo.date));
  }
  if (seo.homeXg != null && seo.awayXg != null) {
    parts.push(`xG ${seo.homeXg}–${seo.awayXg}`);
  }
  parts.push(copy.matchFooter);
  return `${parts.join(" · ")}.`;
}

export function entityMetadata(kind, id, entityReady, lang = DEFAULT_LANGUAGE) {
  const code = normalizeLanguage(lang) || DEFAULT_LANGUAGE;
  const copy = SEO_COPY[code] || SEO_COPY.fr;
  const ogLocale = LANGUAGE_META[code]?.ogLocale || "fr_FR";
  const section = SECTIONS[kind];
  const localizedTitle = section.titles?.[code] || section.title;
  const sectionDesc = copy[section.descKey];
  if (!id || !entityReady?.seo) {
    const canonical = id ? `${section.path}?id=${encodeURIComponent(id)}` : section.path;
    return {
      title: localizedTitle,
      description: sectionDesc,
      alternates: { canonical },
      openGraph: {
        title: `${localizedTitle} — ${BRAND_NAME}`,
        description: sectionDesc,
        locale: ogLocale,
        url: canonical,
        images: [{ url: SHARE_IMAGE, width: 1200, height: 630, alt: BRAND_NAME }],
      },
      twitter: {
        card: "summary_large_image",
        title: `${localizedTitle} — ${BRAND_NAME}`,
        description: sectionDesc,
        images: [SHARE_IMAGE],
      },
    };
  }

  const { seo, season } = entityReady;
  const canonical = `${section.path}?id=${encodeURIComponent(id)}`;
  const image = ogUrl(kind, id, season, code);
  let title;
  let description;

  if (kind === "player") {
    title = season ? copy.playerStats(seo.name, season) : copy.playerFallback(seo.name);
    description = playerDescription(seo, copy);
  } else if (kind === "club") {
    title = season ? copy.clubStats(seo.name, season) : copy.clubFallback(seo.name);
    description = clubDescription(seo, copy);
  } else {
    const score =
      seo.homeScore != null && seo.awayScore != null
        ? `${seo.homeName} ${seo.homeScore}–${seo.awayScore} ${seo.awayName}`
        : `${seo.homeName} – ${seo.awayName}`;
    title = seo.league ? `${score} — ${seo.league}` : score;
    description = matchDescription(seo, copy);
  }

  const fullTitle = `${title} — ${BRAND_NAME}`;
  return {
    title,
    description,
    alternates: { canonical },
    openGraph: {
      type: "website",
      locale: ogLocale,
      siteName: BRAND_NAME,
      title: fullTitle,
      description,
      url: canonical,
      images: [{ url: image, width: 1200, height: 630, alt: title }],
    },
    twitter: {
      card: "summary_large_image",
      title: fullTitle,
      description,
      images: [image],
    },
  };
}

/* A competition's and a nation's own page (/competitions?id=, /nations?id=): until 10 December 2026 they were
 * served the directory's title and canonical, so an engine kept none of them (tests/seo-listing-pages.test.mjs). */
const LISTING_COPY = Object.freeze({
  fr: {
    competitionTitle: (n) => `${n} — Classement, matchs et résultats`,
    competitionDesc: (n) => `${n} : classement, calendrier, résultats et clubs, saison par saison.`,
    nationTitle: (n) => `${n} — Équipe nationale : matchs et résultats`,
    nationDesc: (n) => `${n} : matchs, résultats, classement Elo et parcours en compétition de la sélection nationale.`,
  },
  en: {
    competitionTitle: (n) => `${n} — Standings, fixtures and results`,
    competitionDesc: (n) => `${n}: standings, fixtures, results and clubs, season by season.`,
    nationTitle: (n) => `${n} — National team: fixtures and results`,
    nationDesc: (n) => `${n}: national team fixtures, results, Elo ranking and tournament runs.`,
  },
  es: {
    competitionTitle: (n) => `${n} — Clasificación, partidos y resultados`,
    competitionDesc: (n) => `${n}: clasificación, calendario, resultados y clubes, temporada a temporada.`,
    nationTitle: (n) => `${n} — Selección nacional: partidos y resultados`,
    nationDesc: (n) => `${n}: partidos, resultados, clasificación Elo y trayectoria en torneos de la selección.`,
  },
  de: {
    competitionTitle: (n) => `${n} — Tabelle, Spiele und Ergebnisse`,
    competitionDesc: (n) => `${n}: Tabelle, Spielplan, Ergebnisse und Klubs, Saison für Saison.`,
    nationTitle: (n) => `${n} — Nationalmannschaft: Spiele und Ergebnisse`,
    nationDesc: (n) => `${n}: Spiele, Ergebnisse, Elo-Rang und Turnierverläufe der Nationalmannschaft.`,
  },
  it: {
    competitionTitle: (n) => `${n} — Classifica, partite e risultati`,
    competitionDesc: (n) => `${n}: classifica, calendario, risultati e club, stagione per stagione.`,
    nationTitle: (n) => `${n} — Nazionale: partite e risultati`,
    nationDesc: (n) => `${n}: partite, risultati, classifica Elo e percorso nei tornei della nazionale.`,
  },
  nl: {
    competitionTitle: (n) => `${n} — Stand, wedstrijden en uitslagen`,
    competitionDesc: (n) => `${n}: stand, speelschema, uitslagen en clubs, seizoen na seizoen.`,
    nationTitle: (n) => `${n} — Nationaal elftal: wedstrijden en uitslagen`,
    nationDesc: (n) => `${n}: wedstrijden, uitslagen, Elo-ranglijst en toernooiverloop van het nationale elftal.`,
  },
  pt: {
    competitionTitle: (n) => `${n} — Classificação, jogos e resultados`,
    competitionDesc: (n) => `${n}: classificação, calendário, resultados e clubes, temporada a temporada.`,
    nationTitle: (n) => `${n} — Seleção nacional: jogos e resultados`,
    nationDesc: (n) => `${n}: jogos, resultados, ranking Elo e percurso em torneios da seleção.`,
  },
  ru: {
    competitionTitle: (n) => `${n} — таблица, матчи и результаты`,
    competitionDesc: (n) => `${n}: таблица, календарь, результаты и клубы по сезонам.`,
    nationTitle: (n) => `${n} — сборная: матчи и результаты`,
    nationDesc: (n) => `${n}: матчи, результаты, рейтинг Эло и выступления сборной на турнирах.`,
  },
});
const LISTINGS = Object.freeze({
  competitions: { path: "/competitions", titleKey: "competitionTitle", descKey: "competitionDesc" },
  nations: { path: "/nations", titleKey: "nationTitle", descKey: "nationDesc" },
});

/** A national team's name in the page's language: the base names it in English (« Spain ») or French (« Italie »). */
function nationDisplayName(name, lang) {
  if (lang === "fr") return nationalTeamLabel(name) || name;
  const code = nationalFlagCode(name);
  return (typeof code === "string" && /^[a-z]{2}$/i.test(code) && regionName(code.toUpperCase(), lang)) || name;
}

/** The name the catalogue gives an id: the directory's bootstrap holds the competitions (manifest) and the
 *  season's nations. Null when it holds neither. */
export function listingName(kind, id, bootstrap) {
  if (!id || !bootstrap?.resources) return null;
  if (kind === "competitions") {
    return bootstrap.resources.manifest?.competitions?.find((item) => item?.id === id)?.name || null;
  }
  if (kind === "nations") {
    const data = bootstrap.resources[`nations:${bootstrap.state?.season}`];
    return data?.nations?.find((item) => item?.id === id)?.name || null;
  }
  return null;
}

/** The catalogue's list for a kind, as the directory's bootstrap holds it; null when it could not be read. */
function listingCatalogue(kind, bootstrap) {
  const list =
    kind === "competitions"
      ? bootstrap?.resources?.manifest?.competitions
      : kind === "nations"
        ? bootstrap?.resources?.[`nations:${bootstrap?.state?.season}`]?.nations
        : null;
  return Array.isArray(list) && list.length > 0 ? list : null;
}

/** The canonical address of /competitions?id= or /nations?id=: its own, unless the catalogue was read and does
 *  not hold the id (then the directory's). A catalogue that could not be read (the API slow when the page was
 *  made) says nothing about the id: the page must not be declared a copy of the directory for that. */
export function listingCanonical(kind, id, bootstrap) {
  const listing = LISTINGS[kind];
  if (!listing) return null;
  if (!id) return listing.path;
  const catalogue = listingCatalogue(kind, bootstrap);
  if (catalogue && !catalogue.some((item) => item?.id === id)) return listing.path;
  return `${listing.path}?id=${encodeURIComponent(id)}`;
}

/** A competition's or a nation's own metadata; null without a name (the route then answers the directory's). */
export function listingMetadata(kind, id, name, lang = DEFAULT_LANGUAGE) {
  const listing = LISTINGS[kind];
  if (!listing || !id || !name) return null;
  const code = normalizeLanguage(lang) || DEFAULT_LANGUAGE;
  const copy = LISTING_COPY[code] || LISTING_COPY.fr;
  const shown = kind === "nations" ? nationDisplayName(name, code) : name;
  const title = copy[listing.titleKey](shown);
  const description = copy[listing.descKey](shown);
  const canonical = `${listing.path}?id=${encodeURIComponent(id)}`;
  const fullTitle = `${title} — ${BRAND_NAME}`;
  return {
    title,
    description,
    alternates: { canonical },
    openGraph: {
      type: "website",
      locale: LANGUAGE_META[code]?.ogLocale || "fr_FR",
      siteName: BRAND_NAME,
      title: fullTitle,
      description,
      url: canonical,
      images: [{ url: SHARE_IMAGE, width: 1200, height: 630, alt: BRAND_NAME }],
    },
    twitter: { card: "summary_large_image", title: fullTitle, description, images: [SHARE_IMAGE] },
  };
}

export function entityJsonLd(kind, id, entityReady) {
  if (!id || !entityReady?.seo) return null;
  const { seo } = entityReady;
  const section = SECTIONS[kind];
  const url = `${SITE_URL}${section.path}?id=${encodeURIComponent(id)}`;

  if (kind === "player") {
    return {
      "@context": "https://schema.org",
      "@type": "Person",
      name: seo.name,
      url,
      ...(seo.position ? { jobTitle: seo.position } : {}),
      ...(seo.imageUrl ? { image: seo.imageUrl } : {}),
      ...(seo.club
        ? {
            memberOf: {
              "@type": "SportsTeam",
              name: seo.club,
              sport: "Football",
            },
          }
        : {}),
    };
  }

  if (kind === "club") {
    return {
      "@context": "https://schema.org",
      "@type": "SportsTeam",
      name: seo.name,
      sport: "Football",
      url,
      ...(seo.imageUrl ? { logo: seo.imageUrl } : {}),
      ...(seo.league
        ? {
            memberOf: {
              "@type": "SportsOrganization",
              name: seo.league,
            },
          }
        : {}),
    };
  }

  const name =
    seo.homeScore != null && seo.awayScore != null
      ? `${seo.homeName} ${seo.homeScore}–${seo.awayScore} ${seo.awayName}`
      : `${seo.homeName} – ${seo.awayName}`;
  const startDate = seo.time
    ? seo.time.includes("T")
      ? seo.time
      : seo.date
        ? `${seo.date}T${seo.time}`
        : seo.time
    : seo.date || null;
  return {
    "@context": "https://schema.org",
    "@type": "SportsEvent",
    name,
    sport: "Football",
    url,
    ...(startDate ? { startDate } : {}),
    homeTeam: { "@type": "SportsTeam", name: seo.homeName, sport: "Football" },
    awayTeam: { "@type": "SportsTeam", name: seo.awayName, sport: "Football" },
    ...(seo.stadium
      ? {
          location: {
            "@type": "StadiumOrArena",
            name: seo.stadium,
          },
        }
      : {}),
  };
}

export function websiteJsonLd(lang = DEFAULT_LANGUAGE) {
  const code = normalizeLanguage(lang) || DEFAULT_LANGUAGE;
  return {
    "@context": "https://schema.org",
    "@type": "WebSite",
    name: BRAND_NAME,
    url: SITE_URL,
    inLanguage: localeOf(code),
    potentialAction: {
      "@type": "SearchAction",
      target: `${SITE_URL}/joueurs?q={search_term_string}`,
      "query-input": "required name=search_term_string",
    },
  };
}

/** Escape `<` so JSON-LD embedded in `<script type="application/ld+json">` can never close its tag. */
export function safeJsonLd(value) {
  return JSON.stringify(value).replace(/</g, "\\u003c");
}

function normalizeRoutePath(raw) {
  const clean = String(raw || "/").replace(/\/$/, "") || "/";
  return clean;
}

export function buildSitemapEntries({
  baseUrl = SITE_URL,
  clubs = [],
  players = [],
  competitions = [],
  nations = [],
  matches = [],
  now = new Date(),
} = {}) {
  const origin = String(baseUrl).replace(/\/$/, "");
  const seen = new Set();
  const entries = [];
  const push = (pathname, priority, changeFrequency) => {
    const full = pathname === "/" ? `${origin}/` : `${origin}${pathname}`;
    if (seen.has(full)) return;
    seen.add(full);
    entries.push({ url: full, lastModified: now, changeFrequency, priority });
  };

  for (const page of pages) {
    const p = normalizeRoutePath(page.path);
    if (EXCLUDED_SITEMAP_PATHS.has(p)) continue;
    push(p, p === "/" ? 1.0 : 0.8, p === "/" ? "hourly" : "daily");
  }
  push("/wiki", 0.6, "monthly");
  for (const legal of LEGAL_PATHS) {
    push(legal, 0.3, "monthly");
  }
  for (const competition of competitions) {
    const id = competition?.id || competition?.leagueId;
    if (typeof id === "string" && /^l_(?:[A-Za-z0-9]{6}|v\d{7})$/.test(id)) {
      // `?id=` is what the page opens (src/views/CompetitionsPage.jsx); `?league=` is the players' filter.
      push(`/competitions?id=${encodeURIComponent(id)}`, 0.8, "daily");
    }
  }
  for (const club of clubs) {
    const id = club?.id || club?.teamId;
    if (typeof id === "string" && /^t_(?:[A-Za-z0-9]{6}|v\d{7})$/.test(id)) {
      push(`/clubs?id=${encodeURIComponent(id)}`, 0.7, "daily");
    }
  }
  for (const nation of nations) {
    const id = nation?.id || nation?.teamId;
    if (typeof id === "string" && /^t_(?:[A-Za-z0-9]{6}|v\d{7})$/.test(id)) {
      push(`/nations?id=${encodeURIComponent(id)}`, 0.7, "daily");
    }
  }
  for (const player of players) {
    const id = player?.id || player?.playerId;
    if (typeof id === "string" && /^p_(?:[A-Za-z0-9]{6}|v\d{7})$/.test(id)) {
      push(`/joueurs?id=${encodeURIComponent(id)}`, 0.7, "daily");
    }
  }
  for (const match of matches) {
    const id = match?.id || match?.fixture?.id;
    if (typeof id === "string" && /^m_(?:[A-Za-z0-9]{6}|v\d{7})$/.test(id)) {
      push(`/matchs?id=${encodeURIComponent(id)}`, 0.6, "daily");
    }
  }
  return entries;
}
