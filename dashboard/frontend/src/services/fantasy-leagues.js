/**
 * Multi-country fantasy football provider registry and ID normalizers.
 *
 * Pure module: validates user-entered team/manager identifiers (including pasted FPL or Cartola URLs),
 * canonicalises stored links for the v1 preferences contract (user-preferences.js), and orders
 * secondary providers by the user's home country or display language.
 */

export const FANTASY_PROVIDERS = Object.freeze([
  Object.freeze({
    id: "fpl",
    name: "Fantasy Premier League",
    shortName: "FPL",
    country: "ENG",
    competition: "Premier League",
    featured: true,
    syncStatus: "ready",
    idKind: "numeric",
    placeholder: "21918",
    urlPattern: /fantasy\.premierleague\.com\/entry\/([1-9]\d{0,9})(?:[/?#]|$)/i,
    idPattern: /^[1-9]\d{0,9}$/,
    officialUrl: "https://fantasy.premierleague.com/",
  }),
  Object.freeze({
    id: "mpg",
    name: "MPG (Mon Petit Gazon)",
    shortName: "MPG",
    country: "FRA",
    competition: "Ligue 1",
    featured: false,
    syncStatus: "planned",
    idKind: "handle",
    placeholder: "league-code",
    urlPattern: null,
    idPattern: /^[A-Za-z0-9._-]{2,64}$/,
    officialUrl: "https://mpg.football/",
  }),
  Object.freeze({
    id: "laliga_fantasy",
    name: "LaLiga Fantasy",
    shortName: "LaLiga Fantasy",
    country: "ESP",
    competition: "LaLiga",
    featured: false,
    syncStatus: "planned",
    idKind: "handle",
    placeholder: "manager-id",
    urlPattern: null,
    idPattern: /^[A-Za-z0-9._-]{2,64}$/,
    officialUrl: "https://www.laliga.com/",
  }),
  Object.freeze({
    id: "bundesliga_fantasy",
    name: "Bundesliga Fantasy Manager",
    shortName: "Bundesliga Fantasy",
    country: "DEU",
    competition: "Bundesliga",
    featured: false,
    syncStatus: "planned",
    idKind: "handle",
    placeholder: "manager-id",
    urlPattern: null,
    idPattern: /^[A-Za-z0-9._-]{2,64}$/,
    officialUrl: "https://fantasy.bundesliga.com/",
  }),
  Object.freeze({
    id: "fantacalcio",
    name: "Fantacalcio",
    shortName: "Fantacalcio",
    country: "ITA",
    competition: "Serie A",
    featured: false,
    syncStatus: "planned",
    idKind: "handle",
    placeholder: "team-id",
    urlPattern: null,
    idPattern: /^[A-Za-z0-9._-]{2,64}$/,
    officialUrl: "https://www.fantacalcio.it/",
  }),
  Object.freeze({
    id: "eredivisie_fantasy",
    name: "Scorito / Eredivisie Fantasy",
    shortName: "Eredivisie Fantasy",
    country: "NLD",
    competition: "Eredivisie",
    featured: false,
    syncStatus: "planned",
    idKind: "handle",
    placeholder: "team-id",
    urlPattern: null,
    idPattern: /^[A-Za-z0-9._-]{2,64}$/,
    officialUrl: "https://www.scorito.com/",
  }),
  Object.freeze({
    id: "ucl_fantasy",
    name: "UEFA Champions League Fantasy",
    shortName: "UCL Fantasy",
    country: "UEFA",
    competition: "Champions League",
    featured: false,
    syncStatus: "planned",
    idKind: "handle",
    placeholder: "team-id",
    urlPattern: null,
    idPattern: /^[A-Za-z0-9._-]{2,64}$/,
    officialUrl: "https://gaming.uefa.com/",
  }),
  Object.freeze({
    id: "cartola",
    name: "Cartola FC",
    shortName: "Cartola FC",
    country: "BRA",
    competition: "Brasileirão",
    featured: false,
    syncStatus: "ready",
    idKind: "slug",
    placeholder: "meu-time-fc",
    urlPattern: /cartola\.globo\.com\/(?:#\/)?time\/([A-Za-z0-9._-]{2,64})(?:[/?#]|$)/i,
    idPattern: /^[A-Za-z0-9._-]{2,64}$/,
    officialUrl: "https://cartola.globo.com/",
  }),
]);

export const FANTASY_BY_ID = Object.freeze(
  Object.fromEntries(FANTASY_PROVIDERS.map((provider) => [provider.id, provider])),
);

const LANG_TO_COUNTRY = Object.freeze({
  fr: "FRA",
  es: "ESP",
  de: "DEU",
  it: "ITA",
  nl: "NLD",
  pt: "BRA",
  en: "UEFA",
  ru: "UEFA",
});

/**
 * Parses and validates user input (raw ID or pasted profile URL) for a fantasy provider.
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

/** Secondary (non-FPL) providers ordered with the user's country/language match first, then API-ready leagues. */
export function orderedSecondaryFantasyProviders({ country = "", lang = "fr" } = {}) {
  const preferredCountry =
    typeof country === "string" && /^[A-Z]{3}$/.test(country)
      ? country
      : LANG_TO_COUNTRY[lang] || "UEFA";
  const secondary = FANTASY_PROVIDERS.filter((provider) => !provider.featured);
  return [...secondary].sort((a, b) => {
    const aMatch = a.country === preferredCountry ? 1 : 0;
    const bMatch = b.country === preferredCountry ? 1 : 0;
    if (aMatch !== bMatch) return bMatch - aMatch;
    const aReady = a.syncStatus === "ready" ? 1 : 0;
    const bReady = b.syncStatus === "ready" ? 1 : 0;
    if (aReady !== bReady) return bReady - aReady;
    return 0;
  });
}
