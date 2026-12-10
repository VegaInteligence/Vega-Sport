import { DEFAULT_LANGUAGE, LANGUAGE_META, normalizeLanguage } from "../i18n/config.js";
import { BRAND_NAME, BRAND_SHARE_IMAGE } from "../brand-config.js";
import { localizeCompetitionCountry, localizeCountry } from "../i18n/countries.js";
import { regionName } from "../i18n/region-names.js";
import { WORLD_CUP_ID, findCompetition, mergeCupCatalog } from "../services/cup-catalog.js";
import { isPastTeam, nationalFlagCode, nationalTeamLabel } from "../services/national-flags.js";
import { SPORTSCORE_LEAGUES } from "../services/sportscore-standings.js";

/* A competition's and a nation's own page (/competitions?id=, /nations?id=): until 10 December 2026 they were
 * served the directory's title and canonical, so an engine kept none of them (tests/seo-listing-pages.test.mjs).
 * A module of its own: only the server's routes and the sitemap read it (seo.js also serves pages' own code). */
const SHARE_IMAGE = BRAND_SHARE_IMAGE;

// `table`: where the page asks for a standings table; `plain`: every other competition (a cup, a super cup,
// friendlies, a national teams' tournament): no table and no clubs are promised.
const LISTING_COPY = Object.freeze({
  fr: {
    tableTitle: (n) => `${n} — Classement, matchs et résultats`,
    tableDesc: (n) => `${n} : classement, calendrier, résultats et clubs, saison par saison.`,
    plainTitle: (n) => `${n} — Matchs et résultats`,
    plainDesc: (n) => `${n} : calendrier et résultats, saison par saison.`,
    nationTitle: (n) => `${n} — Équipe nationale : matchs et résultats`,
    nationDesc: (n) => `${n} : matchs, résultats, classement Elo et parcours en compétition de la sélection nationale.`,
  },
  en: {
    tableTitle: (n) => `${n} — Standings, fixtures and results`,
    tableDesc: (n) => `${n}: standings, fixtures, results and clubs, season by season.`,
    plainTitle: (n) => `${n} — Fixtures and results`,
    plainDesc: (n) => `${n}: fixtures and results, season by season.`,
    nationTitle: (n) => `${n} — National team: fixtures and results`,
    nationDesc: (n) => `${n}: national team fixtures, results, Elo ranking and tournament runs.`,
  },
  es: {
    tableTitle: (n) => `${n} — Clasificación, partidos y resultados`,
    tableDesc: (n) => `${n}: clasificación, calendario, resultados y clubes, temporada a temporada.`,
    plainTitle: (n) => `${n} — Partidos y resultados`,
    plainDesc: (n) => `${n}: calendario y resultados, temporada a temporada.`,
    nationTitle: (n) => `${n} — Selección nacional: partidos y resultados`,
    nationDesc: (n) => `${n}: partidos, resultados, clasificación Elo y trayectoria en torneos de la selección.`,
  },
  de: {
    tableTitle: (n) => `${n} — Tabelle, Spiele und Ergebnisse`,
    tableDesc: (n) => `${n}: Tabelle, Spielplan, Ergebnisse und Klubs, Saison für Saison.`,
    plainTitle: (n) => `${n} — Spiele und Ergebnisse`,
    plainDesc: (n) => `${n}: Spielplan und Ergebnisse, Saison für Saison.`,
    nationTitle: (n) => `${n} — Nationalmannschaft: Spiele und Ergebnisse`,
    nationDesc: (n) => `${n}: Spiele, Ergebnisse, Elo-Rang und Turnierverläufe der Nationalmannschaft.`,
  },
  it: {
    tableTitle: (n) => `${n} — Classifica, partite e risultati`,
    tableDesc: (n) => `${n}: classifica, calendario, risultati e club, stagione per stagione.`,
    plainTitle: (n) => `${n} — Partite e risultati`,
    plainDesc: (n) => `${n}: calendario e risultati, stagione per stagione.`,
    nationTitle: (n) => `${n} — Nazionale: partite e risultati`,
    nationDesc: (n) => `${n}: partite, risultati, classifica Elo e percorso nei tornei della nazionale.`,
  },
  nl: {
    tableTitle: (n) => `${n} — Stand, wedstrijden en uitslagen`,
    tableDesc: (n) => `${n}: stand, speelschema, uitslagen en clubs, seizoen na seizoen.`,
    plainTitle: (n) => `${n} — Wedstrijden en uitslagen`,
    plainDesc: (n) => `${n}: speelschema en uitslagen, seizoen na seizoen.`,
    nationTitle: (n) => `${n} — Nationaal elftal: wedstrijden en uitslagen`,
    nationDesc: (n) => `${n}: wedstrijden, uitslagen, Elo-ranglijst en toernooiverloop van het nationale elftal.`,
  },
  pt: {
    tableTitle: (n) => `${n} — Classificação, jogos e resultados`,
    tableDesc: (n) => `${n}: classificação, calendário, resultados e clubes, temporada a temporada.`,
    plainTitle: (n) => `${n} — Jogos e resultados`,
    plainDesc: (n) => `${n}: calendário e resultados, temporada a temporada.`,
    nationTitle: (n) => `${n} — Seleção nacional: jogos e resultados`,
    nationDesc: (n) => `${n}: jogos, resultados, ranking Elo e percurso em torneios da seleção.`,
  },
  ru: {
    tableTitle: (n) => `${n} — таблица, матчи и результаты`,
    tableDesc: (n) => `${n}: таблица, календарь, результаты и клубы по сезонам.`,
    plainTitle: (n) => `${n} — матчи и результаты`,
    plainDesc: (n) => `${n}: календарь и результаты по сезонам.`,
    nationTitle: (n) => `${n} — сборная: матчи и результаты`,
    nationDesc: (n) => `${n}: матчи, результаты, рейтинг Эло и выступления сборной на турнирах.`,
  },
});
const LISTINGS = Object.freeze({ competitions: "/competitions", nations: "/nations" });

// What football calls a country the region table names by its capital (« Congo - Kinshasa »).
const NATION_NAMES = Object.freeze({
  cd: { en: "DR Congo", es: "RD Congo", de: "DR Kongo", it: "RD Congo", nl: "DR Congo", pt: "RD Congo", ru: "ДР Конго" },
});

/** A national team's name in the page's language: the base names it in English (« Spain ») or French (« Italie »).
 *  A team of the past keeps its own name (its flag's code is its successor's: West Germany is not « Germany »);
 *  the home nations have the site's own names (their code is not a region's). */
function nationDisplayName(name, lang) {
  if (lang === "fr") return nationalTeamLabel(name) || name;
  if (isPastTeam(name)) return name;
  const code = nationalFlagCode(name);
  if (typeof code !== "string") return name;
  if (NATION_NAMES[code]?.[lang]) return NATION_NAMES[code][lang];
  if (code.startsWith("gb-")) return localizeCountry(code, lang) || name;
  return (/^[a-z]{2}$/i.test(code) && regionName(code.toUpperCase(), lang)) || name;
}

/** The competitions a page can open, assembled as the page assembles them (src/views/CompetitionsPage.jsx): the
 *  ones the season holds, the cups the cup index answers to, the World Cup. `named`: the manifest's own list.
 *  `complete`: whether an id absent from `list` is proved unknown: not while the cup index could not be read.
 *  A manifest that gives no chunks for the season cannot tell which it holds: every competition it names stays.
 *  Null when the manifest names none (it could not be read). */
function openCatalogue(manifest, season, cupIndexes = {}) {
  const named = Array.isArray(manifest?.competitions) ? manifest.competitions.filter((item) => item?.id) : [];
  if (!named.length) return null;
  const chunks = manifest.seasons?.find?.((item) => item?.id === season)?.chunks;
  const held = Array.isArray(chunks) && chunks.length ? new Set(chunks.map((chunk) => chunk?.leagueId)) : null;
  const worker = cupIndexes?.worker;
  const index = worker?.competitions?.length ? worker : cupIndexes?.supplemental;
  const cupsRead = Array.isArray(index?.competitions);
  const list = mergeCupCatalog(held ? named.filter((item) => held.has(item.id)) : named, cupsRead ? index : null, worker?.native);
  return { list, named, complete: held ? cupsRead : true };
}

const bootstrapCatalogue = (bootstrap) =>
  openCatalogue(bootstrap?.resources?.manifest, bootstrap?.state?.season, {
    worker: bootstrap?.resources?.["cup-worker-index"],
    supplemental: bootstrap?.resources?.["supplemental-cup-index"],
  });

const bootstrapNations = (bootstrap) => {
  const list = bootstrap?.resources?.[`nations:${bootstrap?.state?.season}`]?.nations;
  return Array.isArray(list) && list.length > 0 ? list : null;
};

// The manifest's own entry for an id, else the catalogue's (a cup the index names).
const namedCompetition = (catalogue, found) =>
  catalogue.named.find((item) => item.id === found.id || item.id === found.canonicalId) || found;

/** The manifest's competitions a page can open, for the sitemap; every one it names while that cannot be told. */
export function sitemapCompetitions(manifest, season, cupIndexes = {}) {
  const catalogue = openCatalogue(manifest, season, cupIndexes);
  if (!catalogue) return [];
  if (!catalogue.complete) return catalogue.named;
  return catalogue.named.filter((item) => findCompetition(catalogue.list, item.id));
}

/** The name the catalogue gives an id: the directory's bootstrap holds the competitions (manifest, cup index)
 *  and the season's nations. Null when the page cannot open the id, or the catalogue could not be read. */
export function listingName(kind, id, bootstrap) {
  if (!id || !bootstrap?.resources) return null;
  if (kind === "competitions") {
    const catalogue = bootstrapCatalogue(bootstrap);
    const found = catalogue && findCompetition(catalogue.list, id);
    // The name the page draws (its catalogue's entry: « Coupe du monde », a cup's own label), not the manifest's.
    return found ? found.name || namedCompetition(catalogue, found).name || null : null;
  }
  if (kind === "nations") return bootstrapNations(bootstrap)?.find((item) => item?.id === id)?.name || null;
  return null;
}

/** What the title may say of a competition: `standings` where the page asks for a table, and `qualifier`, its
 *  country in the page's language when another competition of the catalogue has the same name. */
export function listingDetails(kind, id, bootstrap, lang = DEFAULT_LANGUAGE) {
  const none = { standings: false, qualifier: null };
  if (kind !== "competitions" || !id) return none;
  const catalogue = bootstrapCatalogue(bootstrap);
  const found = catalogue && findCompetition(catalogue.list, id);
  if (!found) return none;
  const own = namedCompetition(catalogue, found);
  const fold = (value) => String(value || "").trim().toLocaleLowerCase("en");
  // Another country's competition of the same name (three « Premier League »). The same cup under two sources
  // (the collected one and its archive) is one competition, and one without a country has nothing to add.
  const shared =
    Boolean(own.country) &&
    catalogue.list.some((item) => {
      const other = namedCompetition(catalogue, item);
      return other !== own && fold(other.name) === fold(own.name) && Boolean(other.country) && other.country !== own.country;
    });
  const code = normalizeLanguage(lang) || DEFAULT_LANGUAGE;
  return {
    // The World Cup is in the table's map for its groups: the page shows a bracket and groups, and no clubs.
    standings: own.id !== WORLD_CUP_ID && Boolean(SPORTSCORE_LEAGUES[own.id]),
    qualifier: (shared && localizeCompetitionCountry(own, code)) || null,
  };
}

/** The canonical address of /competitions?id= or /nations?id=: its own, unless the catalogue was read and does
 *  not hold the id (then the directory's). A catalogue that could not be read (the API slow when the page was
 *  made) says nothing about the id: the page must not be declared a copy of the directory for that. */
export function listingCanonical(kind, id, bootstrap) {
  const path = LISTINGS[kind];
  if (!path) return null;
  if (!id) return path;
  const own = `${path}?id=${encodeURIComponent(id)}`;
  if (kind === "competitions") {
    const catalogue = bootstrapCatalogue(bootstrap);
    return catalogue?.complete && !findCompetition(catalogue.list, id) ? path : own;
  }
  const nations = bootstrapNations(bootstrap);
  return nations && !nations.some((item) => item?.id === id) ? path : own;
}

/** A competition's or a nation's own metadata; null without a name (the route then answers the directory's).
 *  `details`: listingDetails' answer for a competition. */
export function listingMetadata(kind, id, name, lang = DEFAULT_LANGUAGE, details = {}) {
  const path = LISTINGS[kind];
  if (!path || !id || !name) return null;
  const code = normalizeLanguage(lang) || DEFAULT_LANGUAGE;
  const copy = LISTING_COPY[code] || LISTING_COPY.fr;
  const variant = kind === "nations" ? "nation" : details?.standings ? "table" : "plain";
  const shown =
    kind === "nations" ? nationDisplayName(name, code) : details?.qualifier ? `${name} (${details.qualifier})` : name;
  const title = copy[`${variant}Title`](shown);
  const description = copy[`${variant}Desc`](shown);
  const canonical = `${path}?id=${encodeURIComponent(id)}`;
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
