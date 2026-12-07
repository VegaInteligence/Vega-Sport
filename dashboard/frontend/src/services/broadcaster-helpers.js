/**
 * Lightweight broadcast country & match-eligibility helpers (OPT-5B).
 *
 * Extracted from `broadcasters.js` (~55 KiB) so hooks and finished-match pages
 * never bundle the 35-country TV rights registry unless an upcoming/live match
 * actually renders the lazy-loaded broadcaster UI.
 */

/** Canonical 3-letter country code aliases (ISO-2, ISO-3, and legacy variants -> Vega code). */
export const COUNTRY_ALIASES = Object.freeze({
  AR: "ARG",
  AT: "AUT",
  AU: "AUS",
  BE: "BEL",
  BR: "BRA",
  CA: "CAN",
  CH: "SUI",
  CL: "CHI",
  CN: "CHN",
  CO: "COL",
  CZ: "CZE",
  DE: "GER",
  DK: "DEN",
  DZ: "ALG",
  EG: "EGY",
  ES: "ESP",
  FI: "FIN",
  FR: "FRA",
  GB: "GBR",
  GR: "GRE",
  HR: "CRO",
  IE: "IRL",
  IL: "ISR",
  IN: "IND",
  IT: "ITA",
  JP: "JPN",
  KR: "KOR",
  MA: "MAR",
  MX: "MEX",
  NL: "NED",
  NO: "NOR",
  PL: "POL",
  PT: "POR",
  QA: "QAT",
  RO: "ROU",
  RS: "SRB",
  RU: "RUS",
  SA: "KSA",
  SE: "SWE",
  SK: "SVK",
  TN: "TUN",
  TR: "TUR",
  UA: "UKR",
  UK: "GBR",
  US: "USA",
  AE: "UAE",
  ZA: "RSA",
  ARE: "UAE",
  CHE: "SUI",
  CHL: "CHI",
  DEU: "GER",
  DNK: "DEN",
  DZA: "ALG",
  ENG: "GBR",
  GRC: "GRE",
  HRV: "CRO",
  IRE: "IRL",
  NLD: "NED",
  PRT: "POR",
  SAU: "KSA",
  SCO: "GBR",
  WAL: "GBR",
  ZAF: "RSA",
});

/** Country fallback by UI language when neither preference nor edge geo header is set. */
export const LANGUAGE_DEFAULT_COUNTRY = Object.freeze({
  fr: "FRA",
  en: "GBR",
  es: "ESP",
  de: "GER",
  it: "ITA",
  nl: "NED",
  pt: "POR",
  ru: "RUS",
});

/** Flag-icons codes for countries selectable in the broadcaster country menu. */
export const BROADCAST_COUNTRY_FLAGS = Object.freeze({
  ALG: "dz",
  ARG: "ar",
  AUS: "au",
  AUT: "at",
  BEL: "be",
  BRA: "br",
  CAN: "ca",
  COL: "co",
  CRO: "hr",
  CZE: "cz",
  DEN: "dk",
  EGY: "eg",
  ESP: "es",
  FIN: "fi",
  FRA: "fr",
  GBR: "gb",
  GER: "de",
  GRE: "gr",
  IND: "in",
  IRL: "ie",
  ITA: "it",
  JPN: "jp",
  KOR: "kr",
  KSA: "sa",
  MAR: "ma",
  MEX: "mx",
  NED: "nl",
  NOR: "no",
  POL: "pl",
  POR: "pt",
  QAT: "qa",
  ROU: "ro",
  RSA: "za",
  RUS: "ru",
  SRB: "rs",
  SUI: "ch",
  SWE: "se",
  TUN: "tn",
  TUR: "tr",
  UAE: "ae",
  UKR: "ua",
  USA: "us",
});

/** Normalize ISO-2 / ISO-3 / legacy country code to a supported broadcast Vega code. */
export function normalizeBroadcastCountry(code) {
  if (typeof code !== "string") return null;
  const raw = code.trim().toUpperCase();
  if (!raw || raw === "NONE" || raw === "XX" || raw === "T1") return null;
  const mapped = COUNTRY_ALIASES[raw] || raw;
  return Object.hasOwn(BROADCAST_COUNTRY_FLAGS, mapped) ? mapped : null;
}

/** True when a match is upcoming or live and therefore eligible for TV broadcast info. */
export function isBroadcastEligibleMatch(
  match,
  { upcoming = false, running = false, inPlayNoCore = false, isFinishedStatus = false } = {},
) {
  if (!match || isFinishedStatus) return false;
  if (upcoming || running || inPlayNoCore) return true;
  const status = String(match.status || "").toLowerCase();
  return status === "scheduled" || status === "in_play" || status === "live";
}
