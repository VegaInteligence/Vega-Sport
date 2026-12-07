/**
 * Worldwide multi-country fantasy football provider registry and ID normalizers.
 *
 * Pure module: covers major official & community fantasy football leagues across
 * Europe, the Americas, the Middle East, and Asia-Pacific (from USA to France,
 * Spain, England, Germany, Italy, Portugal, Brazil, Argentina, Mexico, Saudi
 * Arabia, Norway, Sweden, etc.).
 *
 * Two integration modes:
 *  - "live_api": public unauthenticated upstream APIs (FPL, Cartola FC, Liga Portugal
 *    Fantasy, Saudi Pro League Fantasy, Fantasy Eliteserien, Fantasy Allsvenskan,
 *    public Fantrax leagues) synced server-side via /api/fantasy/sync.
 *  - "squad_import": platforms whose user rosters sit behind private logins (MLS
 *    Fantasy, MPG, LaLiga Fantasy, Biwenger, Bundesliga Fantasy, Kickbase,
 *    Fantacalcio, Scorito, UCL Fantasy, Gran DT, Liga MX, etc.) supported via live
 *    Vega player search & bulk roster paste-import (/api/fantasy/resolve).
 */

export const FANTASY_REGIONS = Object.freeze([
  "all",
  "live",
  "europe",
  "americas",
  "world",
]);

/** Canonicalizes ISO-3 / legacy codes to Vega's 3-letter football country codes. */
const COUNTRY_ALIASES = Object.freeze({
  DEU: "GER",
  NLD: "NED",
  PRT: "POR",
  GBR: "ENG",
  UK: "ENG",
  SAU: "KSA",
  DNK: "DEN",
  CHE: "SUI",
  GRC: "GRE",
  HRV: "CRO",
  ARE: "UAE",
  ZAF: "RSA",
  CHL: "CHI",
  PRY: "PAR",
  URY: "URU",
  IRE: "IRL",
  EUR: "UEFA",
});

export function normalizeFantasyCountry(code) {
  if (typeof code !== "string") return "";
  const upper = code.trim().toUpperCase();
  if (!upper) return "";
  return COUNTRY_ALIASES[upper] || upper;
}

const HANDLE_RE = /^[A-Za-z0-9._-]{2,64}$/;
const NUMERIC_RE = /^[1-9]\d{0,9}$/;
const FANTRAX_RE = /^[A-Za-z0-9._:-]{4,96}$/;

export const FANTASY_PROVIDERS = Object.freeze([
  // ── England ────────────────────────────────────────────────────────────────
  Object.freeze({
    id: "fpl",
    name: "Fantasy Premier League",
    shortName: "FPL",
    badgeLabel: "FPL",
    country: "ENG",
    region: "europe",
    competition: "Premier League",
    leagueId: "l_4WFCIZ",
    featured: true,
    syncMode: "live_api",
    syncStatus: "ready",
    engine: "pulselive",
    apiBase: "https://fantasy.premierleague.com",
    idKind: "numeric",
    placeholder: "21918",
    urlPattern: /fantasy\.premierleague\.com\/entry\/([1-9]\d{0,9})(?:[/?#]|$)/i,
    idPattern: NUMERIC_RE,
    officialUrl: "https://fantasy.premierleague.com/",
  }),

  // ── United States & North America ──────────────────────────────────────────
  Object.freeze({
    id: "fantrax",
    name: "Fantrax Soccer (MLS / EPL / Serie A)",
    shortName: "Fantrax",
    badgeLabel: "FTX",
    country: "USA",
    region: "americas",
    competition: "MLS · Premier League · Serie A",
    leagueId: "l_0eg6C9",
    featured: false,
    syncMode: "live_api",
    syncStatus: "ready",
    engine: "fantrax",
    apiBase: "https://www.fantrax.com",
    idKind: "handle",
    placeholder: "league-id",
    urlPattern: /fantrax\.com\/fantasy\/league\/([A-Za-z0-9_-]{4,64})(?:[/?#]|$)/i,
    idPattern: FANTRAX_RE,
    officialUrl: "https://www.fantrax.com/",
  }),
  Object.freeze({
    id: "mls_fantasy",
    name: "MLS Fantasy",
    shortName: "MLS Fantasy",
    badgeLabel: "MLS",
    country: "USA",
    region: "americas",
    competition: "MLS",
    leagueId: "l_0eg6C9",
    featured: false,
    syncMode: "squad_import",
    syncStatus: "import",
    engine: "manual",
    apiBase: null,
    idKind: "handle",
    placeholder: "my-mls-xi",
    urlPattern: /fantasy\.mlssoccer\.com\/(?:team|entry)\/([A-Za-z0-9._-]{2,64})(?:[/?#]|$)/i,
    idPattern: HANDLE_RE,
    officialUrl: "https://fantasy.mlssoccer.com/",
  }),
  Object.freeze({
    id: "ligamx_fantasy",
    name: "Liga MX Fantasy",
    shortName: "Liga MX Fantasy",
    badgeLabel: "LMX",
    country: "MEX",
    region: "americas",
    competition: "Liga MX",
    leagueId: "l_3v84VE",
    featured: false,
    syncMode: "squad_import",
    syncStatus: "import",
    engine: "manual",
    apiBase: null,
    idKind: "handle",
    placeholder: "mi-equipo-mx",
    urlPattern: null,
    idPattern: HANDLE_RE,
    officialUrl: "https://ligamx.net/",
  }),
  Object.freeze({
    id: "cpl_fantasy",
    name: "Canadian Premier League Fantasy",
    shortName: "CPL Fantasy",
    badgeLabel: "CPL",
    country: "CAN",
    region: "americas",
    competition: "Premier League",
    leagueId: "l_3UiOcj",
    featured: false,
    syncMode: "squad_import",
    syncStatus: "import",
    engine: "manual",
    apiBase: null,
    idKind: "handle",
    placeholder: "cpl-xi",
    urlPattern: null,
    idPattern: HANDLE_RE,
    officialUrl: "https://canpl.ca/",
  }),

  // ── France ─────────────────────────────────────────────────────────────────
  Object.freeze({
    id: "mpg",
    name: "MPG (Mon Petit Gazon)",
    shortName: "MPG",
    badgeLabel: "MPG",
    country: "FRA",
    region: "europe",
    competition: "Ligue 1",
    leagueId: "l_3FJFUl",
    featured: false,
    syncMode: "squad_import",
    syncStatus: "import",
    engine: "manual",
    apiBase: null,
    idKind: "handle",
    placeholder: "league-code",
    urlPattern: /mpg\.football\/(?:league|team)\/([A-Za-z0-9._-]{2,64})(?:[/?#]|$)/i,
    idPattern: HANDLE_RE,
    officialUrl: "https://mpg.football/",
  }),

  // ── Spain ──────────────────────────────────────────────────────────────────
  Object.freeze({
    id: "laliga_fantasy",
    name: "LaLiga Fantasy",
    shortName: "LaLiga Fantasy",
    badgeLabel: "LLF",
    country: "ESP",
    region: "europe",
    competition: "LaLiga",
    leagueId: "l_0ErfuF",
    featured: false,
    syncMode: "squad_import",
    syncStatus: "import",
    engine: "manual",
    apiBase: null,
    idKind: "handle",
    placeholder: "manager-id",
    urlPattern: null,
    idPattern: HANDLE_RE,
    officialUrl: "https://www.laliga.com/en-GB/laliga-fantasy",
  }),
  Object.freeze({
    id: "biwenger",
    name: "Biwenger",
    shortName: "Biwenger",
    badgeLabel: "BIW",
    country: "ESP",
    region: "europe",
    competition: "LaLiga",
    leagueId: "l_0ErfuF",
    featured: false,
    syncMode: "squad_import",
    syncStatus: "import",
    engine: "manual",
    apiBase: null,
    idKind: "handle",
    placeholder: "mi-liga",
    urlPattern: /biwenger\.as\.com\/(?:team|league)\/([A-Za-z0-9._-]{2,64})(?:[/?#]|$)/i,
    idPattern: HANDLE_RE,
    officialUrl: "https://biwenger.as.com/",
  }),

  // ── Germany ────────────────────────────────────────────────────────────────
  Object.freeze({
    id: "bundesliga_fantasy",
    name: "Bundesliga Fantasy Manager",
    shortName: "Bundesliga Fantasy",
    badgeLabel: "BLF",
    country: "GER",
    region: "europe",
    competition: "Bundesliga",
    leagueId: "l_1Isor4",
    featured: false,
    syncMode: "squad_import",
    syncStatus: "import",
    engine: "manual",
    apiBase: null,
    idKind: "handle",
    placeholder: "manager-id",
    urlPattern: null,
    idPattern: HANDLE_RE,
    officialUrl: "https://fantasy.bundesliga.com/",
  }),
  Object.freeze({
    id: "kickbase",
    name: "Kickbase",
    shortName: "Kickbase",
    badgeLabel: "KBA",
    country: "GER",
    region: "europe",
    competition: "Bundesliga",
    leagueId: "l_1Isor4",
    featured: false,
    syncMode: "squad_import",
    syncStatus: "import",
    engine: "manual",
    apiBase: null,
    idKind: "handle",
    placeholder: "manager-name",
    urlPattern: null,
    idPattern: HANDLE_RE,
    officialUrl: "https://www.kickbase.com/",
  }),

  // ── Italy ──────────────────────────────────────────────────────────────────
  Object.freeze({
    id: "fantacalcio",
    name: "Fantacalcio",
    shortName: "Fantacalcio",
    badgeLabel: "FNT",
    country: "ITA",
    region: "europe",
    competition: "Serie A",
    leagueId: "l_0ALvwF",
    featured: false,
    syncMode: "squad_import",
    syncStatus: "import",
    engine: "manual",
    apiBase: null,
    idKind: "handle",
    placeholder: "team-id",
    urlPattern: null,
    idPattern: HANDLE_RE,
    officialUrl: "https://www.fantacalcio.it/",
  }),

  // ── Portugal (Live API) ────────────────────────────────────────────────────
  Object.freeze({
    id: "liga_portugal_fantasy",
    name: "Liga Portugal Fantasy",
    shortName: "Liga Portugal",
    badgeLabel: "LPT",
    country: "POR",
    region: "europe",
    competition: "Liga Portugal",
    leagueId: "l_4QexZg",
    featured: false,
    syncMode: "live_api",
    syncStatus: "ready",
    engine: "pulselive",
    apiBase: "https://fantasy.ligaportugal.pt",
    idKind: "numeric",
    placeholder: "1024",
    urlPattern: /fantasy\.ligaportugal\.pt\/entry\/([1-9]\d{0,9})(?:[/?#]|$)/i,
    idPattern: NUMERIC_RE,
    officialUrl: "https://fantasy.ligaportugal.pt/",
  }),

  // ── Netherlands ────────────────────────────────────────────────────────────
  Object.freeze({
    id: "eredivisie_fantasy",
    name: "Scorito / Eredivisie Fantasy",
    shortName: "Eredivisie Fantasy",
    badgeLabel: "ERE",
    country: "NED",
    region: "europe",
    competition: "Eredivisie",
    leagueId: "l_4H43wr",
    featured: false,
    syncMode: "squad_import",
    syncStatus: "import",
    engine: "manual",
    apiBase: null,
    idKind: "handle",
    placeholder: "team-id",
    urlPattern: null,
    idPattern: HANDLE_RE,
    officialUrl: "https://www.scorito.com/",
  }),

  // ── UEFA Europe ────────────────────────────────────────────────────────────
  Object.freeze({
    id: "ucl_fantasy",
    name: "UEFA Champions League Fantasy",
    shortName: "UCL Fantasy",
    badgeLabel: "UCL",
    country: "UEFA",
    region: "europe",
    competition: "Champions League",
    leagueId: "l_0bfbkO",
    featured: false,
    syncMode: "squad_import",
    syncStatus: "import",
    engine: "manual",
    apiBase: null,
    idKind: "handle",
    placeholder: "team-id",
    urlPattern: null,
    idPattern: HANDLE_RE,
    officialUrl: "https://gaming.uefa.com/",
  }),

  // ── South America (Brazil Live API + Argentina + Colombia) ─────────────────
  Object.freeze({
    id: "cartola",
    name: "Cartola FC",
    shortName: "Cartola FC",
    badgeLabel: "CAR",
    country: "BRA",
    region: "americas",
    competition: "Brasileirão",
    leagueId: "l_1D8Xrl",
    featured: false,
    syncMode: "live_api",
    syncStatus: "ready",
    engine: "cartola",
    apiBase: "https://api.cartolafc.globo.com",
    idKind: "slug",
    placeholder: "meu-time-fc",
    urlPattern: /cartola\.globo\.com\/(?:#\/)?time\/([A-Za-z0-9._-]{2,64})(?:[/?#]|$)/i,
    idPattern: HANDLE_RE,
    officialUrl: "https://cartola.globo.com/",
  }),
  Object.freeze({
    id: "gran_dt",
    name: "Gran DT",
    shortName: "Gran DT",
    badgeLabel: "GDT",
    country: "ARG",
    region: "americas",
    competition: "Liga Profesional",
    leagueId: "l_45VZuL",
    featured: false,
    syncMode: "squad_import",
    syncStatus: "import",
    engine: "manual",
    apiBase: null,
    idKind: "handle",
    placeholder: "mi-equipo-dt",
    urlPattern: null,
    idPattern: HANDLE_RE,
    officialUrl: "https://www.grandt.clarin.com/",
  }),
  Object.freeze({
    id: "colombia_fantasy",
    name: "Liga BetPlay Fantasy",
    shortName: "BetPlay Fantasy",
    badgeLabel: "COL",
    country: "COL",
    region: "americas",
    competition: "Primera A",
    leagueId: "l_1xXulJ",
    featured: false,
    syncMode: "squad_import",
    syncStatus: "import",
    engine: "manual",
    apiBase: null,
    idKind: "handle",
    placeholder: "mi-equipo",
    urlPattern: null,
    idPattern: HANDLE_RE,
    officialUrl: "https://dimayor.com.co/",
  }),

  // ── Nordic & Rest of Europe (Norway & Sweden Live API + BE/SCO/TUR/DEN/POL/SUI/AUT/GRE)
  Object.freeze({
    id: "eliteserien_fantasy",
    name: "Fantasy Eliteserien",
    shortName: "Eliteserien",
    badgeLabel: "ELI",
    country: "NOR",
    region: "europe",
    competition: "Eliteserien",
    leagueId: "l_0uqFK8",
    featured: false,
    syncMode: "live_api",
    syncStatus: "ready",
    engine: "pulselive",
    apiBase: "https://fantasy.eliteserien.no",
    idKind: "numeric",
    placeholder: "1024",
    urlPattern: /fantasy\.eliteserien\.no\/entry\/([1-9]\d{0,9})(?:[/?#]|$)/i,
    idPattern: NUMERIC_RE,
    officialUrl: "https://fantasy.eliteserien.no/",
  }),
  Object.freeze({
    id: "allsvenskan_fantasy",
    name: "Fantasy Allsvenskan",
    shortName: "Allsvenskan",
    badgeLabel: "ALL",
    country: "SWE",
    region: "europe",
    competition: "Allsvenskan",
    leagueId: "l_v0000259",
    featured: false,
    syncMode: "live_api",
    syncStatus: "ready",
    engine: "pulselive",
    apiBase: "https://fantasy.allsvenskan.se",
    idKind: "numeric",
    placeholder: "1024",
    urlPattern: /fantasy\.allsvenskan\.se\/entry\/([1-9]\d{0,9})(?:[/?#]|$)/i,
    idPattern: NUMERIC_RE,
    officialUrl: "https://fantasy.allsvenskan.se/",
  }),
  Object.freeze({
    id: "jpl_fantasy",
    name: "Jupiler Pro League Fantasy",
    shortName: "JPL Fantasy",
    badgeLabel: "JPL",
    country: "BEL",
    region: "europe",
    competition: "First Division A",
    leagueId: "l_2L6d1F",
    featured: false,
    syncMode: "squad_import",
    syncStatus: "import",
    engine: "manual",
    apiBase: null,
    idKind: "handle",
    placeholder: "team-id",
    urlPattern: null,
    idPattern: HANDLE_RE,
    officialUrl: "https://fantasy.proleague.be/",
  }),
  Object.freeze({
    id: "spfl_fantasy",
    name: "Fantasy Football Scotland",
    shortName: "Scotland Fantasy",
    badgeLabel: "SCO",
    country: "SCO",
    region: "europe",
    competition: "Premiership",
    leagueId: "l_1LMdEO",
    featured: false,
    syncMode: "squad_import",
    syncStatus: "import",
    engine: "manual",
    apiBase: null,
    idKind: "handle",
    placeholder: "team-id",
    urlPattern: null,
    idPattern: HANDLE_RE,
    officialUrl: "https://fantasyfootballscotland.com/",
  }),
  Object.freeze({
    id: "superlig_fantasy",
    name: "Süper Lig Fantasy",
    shortName: "Süper Lig",
    badgeLabel: "TSL",
    country: "TUR",
    region: "europe",
    competition: "Super Lig",
    leagueId: "l_0S1uaf",
    featured: false,
    syncMode: "squad_import",
    syncStatus: "import",
    engine: "manual",
    apiBase: null,
    idKind: "handle",
    placeholder: "takim-id",
    urlPattern: null,
    idPattern: HANDLE_RE,
    officialUrl: "https://www.tff.org/",
  }),
  Object.freeze({
    id: "holdet_dk",
    name: "Holdet / Superliga Manager",
    shortName: "Holdet DK",
    badgeLabel: "DEN",
    country: "DEN",
    region: "europe",
    competition: "Superligaen",
    leagueId: "l_49Zmno",
    featured: false,
    syncMode: "squad_import",
    syncStatus: "import",
    engine: "manual",
    apiBase: null,
    idKind: "handle",
    placeholder: "hold-id",
    urlPattern: null,
    idPattern: HANDLE_RE,
    officialUrl: "https://www.holdet.dk/",
  }),
  Object.freeze({
    id: "ekstraklasa_fantasy",
    name: "Fantasy Ekstraklasa",
    shortName: "Ekstraklasa",
    badgeLabel: "EKS",
    country: "POL",
    region: "europe",
    competition: "Ekstraklasa",
    leagueId: "l_214sqK",
    featured: false,
    syncMode: "squad_import",
    syncStatus: "import",
    engine: "manual",
    apiBase: null,
    idKind: "handle",
    placeholder: "team-id",
    urlPattern: null,
    idPattern: HANDLE_RE,
    officialUrl: "https://fantasy.ekstraklasa.tv/",
  }),
  Object.freeze({
    id: "sfl_fantasy",
    name: "Swiss Super League Fantasy",
    shortName: "Super League CH",
    badgeLabel: "SUI",
    country: "SUI",
    region: "europe",
    competition: "Super League",
    leagueId: "l_4d6Bwl",
    featured: false,
    syncMode: "squad_import",
    syncStatus: "import",
    engine: "manual",
    apiBase: null,
    idKind: "handle",
    placeholder: "team-id",
    urlPattern: null,
    idPattern: HANDLE_RE,
    officialUrl: "https://www.sfl.ch/",
  }),
  Object.freeze({
    id: "at_bundesliga_fantasy",
    name: "ADMIRAL Bundesliga Fantasy",
    shortName: "Bundesliga AT",
    badgeLabel: "AUT",
    country: "AUT",
    region: "europe",
    competition: "Bundesliga",
    leagueId: "l_3zsMpo",
    featured: false,
    syncMode: "squad_import",
    syncStatus: "import",
    engine: "manual",
    apiBase: null,
    idKind: "handle",
    placeholder: "team-id",
    urlPattern: null,
    idPattern: HANDLE_RE,
    officialUrl: "https://www.bundesliga.at/",
  }),
  Object.freeze({
    id: "greece_fantasy",
    name: "Super League Greece Fantasy",
    shortName: "Super League GR",
    badgeLabel: "GRE",
    country: "GRE",
    region: "europe",
    competition: "Super League 1",
    leagueId: "l_3xwVF2",
    featured: false,
    syncMode: "squad_import",
    syncStatus: "import",
    engine: "manual",
    apiBase: null,
    idKind: "handle",
    placeholder: "team-id",
    urlPattern: null,
    idPattern: HANDLE_RE,
    officialUrl: "https://www.slgr.gr/",
  }),

  // ── Middle East & Asia-Pacific (Saudi Live API + Australia) ────────────────
  Object.freeze({
    id: "spl_fantasy",
    name: "Saudi Pro League Fantasy",
    shortName: "SPL Fantasy",
    badgeLabel: "SPL",
    country: "KSA",
    region: "world",
    competition: "Saudi Pro League",
    leagueId: "l_0Lpz1f",
    featured: false,
    syncMode: "live_api",
    syncStatus: "ready",
    engine: "pulselive",
    apiBase: "https://fantasy.spl.com.sa",
    idKind: "numeric",
    placeholder: "1024",
    urlPattern: /fantasy\.spl\.com\.sa\/entry\/([1-9]\d{0,9})(?:[/?#]|$)/i,
    idPattern: NUMERIC_RE,
    officialUrl: "https://fantasy.spl.com.sa/",
  }),
  Object.freeze({
    id: "aleague_fantasy",
    name: "A-League Fantasy",
    shortName: "A-League Fantasy",
    badgeLabel: "ALM",
    country: "AUS",
    region: "world",
    competition: "A-League",
    leagueId: "l_4MPd7x",
    featured: false,
    syncMode: "squad_import",
    syncStatus: "import",
    engine: "manual",
    apiBase: null,
    idKind: "handle",
    placeholder: "team-id",
    urlPattern: null,
    idPattern: HANDLE_RE,
    officialUrl: "https://aleagues.com.au/",
  }),
]);

export const FANTASY_BY_ID = Object.freeze(
  Object.fromEntries(FANTASY_PROVIDERS.map((provider) => [provider.id, provider])),
);

const LANG_TO_COUNTRY = Object.freeze({
  fr: "FRA",
  es: "ESP",
  de: "GER",
  it: "ITA",
  nl: "NED",
  pt: "BRA",
  en: "USA",
  ru: "UEFA",
});

/**
 * Parses and validates user input (raw ID or pasted profile/league URL) for a fantasy provider.
 * Returns { ok: true, id } or { ok: false, reason: "unknown_provider" | "empty" | "invalid" }.
 */
export function parseFantasyInput(providerId, raw) {
  const provider = FANTASY_BY_ID[providerId];
  if (!provider) return { ok: false, reason: "unknown_provider" };
  if (typeof raw !== "string" && typeof raw !== "number") return { ok: false, reason: "empty" };
  const trimmed = String(raw).trim();
  if (!trimmed) return { ok: false, reason: "empty" };

  let candidate = trimmed;
  if (provider.urlPattern) {
    const match = provider.urlPattern.exec(trimmed);
    if (match) candidate = match[1];
  }
  candidate = candidate.replace(/^[#@]+/, "").trim();

  if (provider.idKind === "numeric") {
    candidate = candidate.replace(/\s+/g, "");
  }
  if (!provider.idPattern.test(candidate)) return { ok: false, reason: "invalid" };
  return { ok: true, id: candidate };
}

/**
 * Normalises a map of { [providerId]: teamId } into a canonical key-ordered object, or null when empty.
 * Unknown providers or invalid identifiers are silently dropped. Never throws.
 */
export function cleanFantasyLinks(raw) {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const out = {};
  let count = 0;
  for (const provider of FANTASY_PROVIDERS) {
    if (!Object.hasOwn(raw, provider.id)) continue;
    const value = raw[provider.id];
    const parsed = parseFantasyInput(provider.id, typeof value === "object" && value ? value.teamId : value);
    if (parsed.ok) {
      out[provider.id] = parsed.id;
      count += 1;
    }
  }
  return count > 0 ? out : null;
}

/**
 * Secondary (non-FPL) providers ordered with:
 *  1. User's country (or language fallback) match first
 *  2. Linked providers (when `linked` map is passed)
 *  3. Live API-sync providers before manual/import providers
 */
export function orderedSecondaryFantasyProviders({ country = "", lang = "fr", linked = null } = {}) {
  const normalizedCountry = normalizeFantasyCountry(country);
  const preferredCountry =
    /^[A-Z]{3,4}$/.test(normalizedCountry)
      ? normalizedCountry
      : LANG_TO_COUNTRY[lang] || "UEFA";
  const secondary = FANTASY_PROVIDERS.filter((provider) => !provider.featured);
  return [...secondary].sort((a, b) => {
    const aMatch = a.country === preferredCountry ? 1 : 0;
    const bMatch = b.country === preferredCountry ? 1 : 0;
    if (aMatch !== bMatch) return bMatch - aMatch;
    if (linked) {
      const aLinked = linked[a.id] ? 1 : 0;
      const bLinked = linked[b.id] ? 1 : 0;
      if (aLinked !== bLinked) return bLinked - aLinked;
    }
    const aReady = a.syncMode === "live_api" ? 1 : 0;
    const bReady = b.syncMode === "live_api" ? 1 : 0;
    if (aReady !== bReady) return bReady - aReady;
    return 0;
  });
}

/** Filters secondary providers by region tab ("all" | "live" | "europe" | "americas" | "world") and search query. */
export function filterFantasyProviders(providers, { region = "all", query = "", countryName = null } = {}) {
  const needle = String(query || "")
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase()
    .trim();
  return providers.filter((provider) => {
    if (region === "live" && provider.syncMode !== "live_api") return false;
    if (region !== "all" && region !== "live" && provider.region !== region) return false;
    if (!needle) return true;
    const localized = typeof countryName === "function" ? countryName(provider.country) : "";
    const haystack = [
      provider.name,
      provider.shortName,
      provider.badgeLabel,
      provider.competition,
      provider.country,
      localized,
    ]
      .join(" ")
      .normalize("NFD")
      .replace(/[\u0300-\u036f]/g, "")
      .toLowerCase();
    return haystack.includes(needle);
  });
}
