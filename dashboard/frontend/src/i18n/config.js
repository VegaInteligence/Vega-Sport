// Single source of truth for Vega-Sport's 8 supported languages (#111 / VI-62).
export const SUPPORTED_LANGUAGES = Object.freeze([
  "fr",
  "en",
  "es",
  "de",
  "it",
  "nl",
  "pt",
  "ru",
]);

export const DEFAULT_LANGUAGE = "fr";
export const UNMAPPED_IP_FALLBACK_LANGUAGE = "en";
export const LANG_COOKIE = "vega.lang";
export const LANG_STORAGE_KEY = "statarena.language";
// Written by the proxy for 5 minutes, next to a page served in the cookie's language, when the browser asks for
// another of the 8: the page reads it to correct a cookie nobody chose (languageToAdopt).
export const LANG_ASK_COOKIE = "vega.lang.ask";
export const LANG_HEADER = "x-vega-lang";
export const LANG_SOURCE_HEADER = "x-vega-lang-source";
export const LANG_EVENT = "vega:language";

export const LANGUAGE_META = Object.freeze({
  fr: Object.freeze({ code: "fr", locale: "fr-FR", ogLocale: "fr_FR", native: "Français" }),
  en: Object.freeze({ code: "en", locale: "en-GB", ogLocale: "en_GB", native: "English" }),
  es: Object.freeze({ code: "es", locale: "es-ES", ogLocale: "es_ES", native: "Español" }),
  de: Object.freeze({ code: "de", locale: "de-DE", ogLocale: "de_DE", native: "Deutsch" }),
  it: Object.freeze({ code: "it", locale: "it-IT", ogLocale: "it_IT", native: "Italiano" }),
  nl: Object.freeze({ code: "nl", locale: "nl-NL", ogLocale: "nl_NL", native: "Nederlands" }),
  pt: Object.freeze({ code: "pt", locale: "pt-BR", ogLocale: "pt_BR", native: "Português (Brasil)" }),
  ru: Object.freeze({ code: "ru", locale: "ru-RU", ogLocale: "ru_RU", native: "Русский" }),
});

const SUPPORTED_SET = new Set(SUPPORTED_LANGUAGES);

/** Normalizes a language tag ("pt-BR", "FR", "ru_RU") to one of the 8 supported codes, or null. */
export function normalizeLanguage(value) {
  if (typeof value !== "string") return null;
  const base = value.trim().toLowerCase().split(/[-_]/)[0];
  return SUPPORTED_SET.has(base) ? base : null;
}

/** ISO-3166-1 alpha-2 country -> primary supported language. Countries absent here fall back to EN. */
const COUNTRY_LANGUAGE = Object.freeze({
  // French
  FR: "fr", MC: "fr", LU: "fr", GP: "fr", MQ: "fr", GF: "fr", RE: "fr", YT: "fr",
  NC: "fr", PF: "fr", WF: "fr", PM: "fr", BL: "fr", MF: "fr",
  SN: "fr", CI: "fr", CM: "fr", ML: "fr", BF: "fr", NE: "fr", TG: "fr", BJ: "fr",
  GA: "fr", CG: "fr", CD: "fr", TD: "fr", CF: "fr", GN: "fr", MG: "fr", HT: "fr",
  MA: "fr", DZ: "fr", TN: "fr", MR: "fr", KM: "fr", DJ: "fr", BI: "fr", RW: "fr",
  // Spanish
  ES: "es", AR: "es", MX: "es", CO: "es", CL: "es", PE: "es", VE: "es", EC: "es",
  UY: "es", PY: "es", BO: "es", CR: "es", PA: "es", DO: "es", GT: "es", HN: "es",
  SV: "es", NI: "es", CU: "es", PR: "es", GQ: "es",
  // Portuguese (pt-BR variant)
  BR: "pt", PT: "pt", AO: "pt", MZ: "pt", CV: "pt", GW: "pt", ST: "pt", TL: "pt",
  // German
  DE: "de", AT: "de", LI: "de",
  // Italian
  IT: "it", SM: "it", VA: "it",
  // Dutch
  NL: "nl", SR: "nl", AW: "nl", CW: "nl", SX: "nl",
  // Russian
  RU: "ru", BY: "ru", KZ: "ru", KG: "ru",
  // English
  GB: "en", US: "en", IE: "en", AU: "en", NZ: "en", ZA: "en", NG: "en", GH: "en",
  KE: "en", JM: "en", TT: "en", BB: "en", SG: "en", IN: "en", PH: "en", MT: "en",
});

/** Multilingual countries tie-broken by Accept-Language when possible (first element = default). */
const MULTILINGUAL_COUNTRIES = Object.freeze({
  BE: ["fr", "nl", "de"],
  CH: ["de", "fr", "it"],
  CA: ["en", "fr"],
});

function parseAcceptLanguages(header) {
  if (typeof header !== "string" || !header.trim()) return [];
  return header
    .split(",")
    .map((part) => {
      const [rawTag, ...params] = part.trim().split(";");
      const qParam = params.find((p) => p.trim().toLowerCase().startsWith("q="));
      const q = qParam ? Number.parseFloat(qParam.trim().slice(2)) : 1;
      return { lang: normalizeLanguage(rawTag), q: Number.isFinite(q) ? q : 0 };
    })
    .filter((entry) => entry.lang && entry.q > 0)
    .sort((a, b) => b.q - a.q)
    .map((entry) => entry.lang);
}

/** The first of the 8 languages a browser asks for: its Accept-Language header (ordered by q) or its own list
 *  (navigator.languages, already in order). Null when it names none of them. */
export function browserLanguage(preferences) {
  if (Array.isArray(preferences)) {
    for (const tag of preferences) {
      const lang = normalizeLanguage(tag);
      if (lang) return lang;
    }
    return null;
  }
  return parseAcceptLanguages(preferences)[0] || null;
}

/** The language a page takes in place of its cookie's, or null. Until 10 December 2026 the proxy wrote the cookie
 *  from the address's country alone, for a year; a choice made in the site writes the cookie AND a stored copy
 *  (applyLanguage). So a cookie with nothing stored was never chosen, and the language the browser asks for
 *  (`asked`, the proxy's vega.lang.ask) replaces it. Where nothing can be stored a choice could not be told from
 *  the proxy's cookie, and the cookie is left alone. */
export function languageToAdopt({ asked = null, current = null, stored = null, canStore = false } = {}) {
  if (stored || !canStore) return null;
  const lang = normalizeLanguage(asked);
  return lang && lang !== normalizeLanguage(current) ? lang : null;
}

/** The language a page must come back to once it runs in the browser, or null. A stored choice that is not the
 *  page's language: the choice (its cookie was lost and the proxy wrote another, or none came with the request);
 *  a choice writes the cookie and the stored copy together, so they only differ that way. Nothing stored: the
 *  adoption rule above. */
export function languageCorrection({ current = null, stored = null, asked = null, canStore = false } = {}) {
  if (stored) {
    const choice = normalizeLanguage(stored);
    return choice && choice !== normalizeLanguage(current) ? choice : null;
  }
  return languageToAdopt({ asked, current, stored: null, canStore });
}

/** Resolves an ISO-3166-1 alpha-2 IP country to one of the 8 languages (fallback EN for unmapped countries). */
export function countryToLanguage(ipCountry, acceptLanguage = "") {
  if (typeof ipCountry !== "string") return null;
  const code = ipCountry.trim().toUpperCase();
  if (!/^[A-Z]{2}$/.test(code) || code === "XX" || code === "T1") return null;
  const multi = MULTILINGUAL_COUNTRIES[code];
  if (multi) {
    const preferred = parseAcceptLanguages(acceptLanguage).find((l) => multi.includes(l));
    return preferred || multi[0];
  }
  return COUNTRY_LANGUAGE[code] || UNMAPPED_IP_FALLBACK_LANGUAGE;
}

/**
 * Strict priority order (#111; the browser before the country since 10 December 2026):
 *   1. Signed-in account preference (accountLanguage)
 *   2. Persisted visitor cookie / local choice (cookieLanguage) — preserved across IP/country changes
 *   3. First visit: the browser's own language (acceptLanguage), when it names one of the 8. A French speaker
 *      at a Dutch address reads French. Only where the request is hosted: `hosted` when the caller says so,
 *      else a country header (ipCountry, even one the hosting could not fill). Otherwise, see 5.
 *   4. First visit, browser silent or in another language: IP country mapping (unmapped countries -> EN)
 *   5. Default FR when no IP country header is present (local dev / automated test runs, whatever their browser)
 */
export function resolveLanguage({
  accountLanguage = null,
  cookieLanguage = null,
  ipCountry = null,
  acceptLanguage = "",
  hosted = null,
} = {}) {
  const fromAccount = normalizeLanguage(accountLanguage);
  if (fromAccount) return fromAccount;
  const fromCookie = normalizeLanguage(cookieLanguage);
  if (fromCookie) return fromCookie;
  // `hosted`: said by the caller (the proxy knows the hosting's own request id), else read from the country header.
  const isHosted = typeof hosted === "boolean" ? hosted : typeof ipCountry === "string" && ipCountry.trim() !== "";
  const fromBrowser = isHosted ? browserLanguage(acceptLanguage) : null;
  if (fromBrowser) return fromBrowser;
  const fromIp = countryToLanguage(ipCountry, acceptLanguage);
  if (fromIp) return fromIp;
  return DEFAULT_LANGUAGE;
}

export function localeOf(lang) {
  return LANGUAGE_META[normalizeLanguage(lang) || DEFAULT_LANGUAGE].locale;
}
