// Zero-bloat country & confederation localization (#111 / VI-62).
// Uses the site's region-name table (via formatRegionName, GH #443) for ISO-3166-1 countries and a compact 8-language
// override map for FIFA home nations and continental confederations. Never imported by backend/Dockerfile.
import { DEFAULT_LANGUAGE, normalizeLanguage } from "./config.js";
import { formatRegionName } from "./engine.js";
import { competitionCountry, competitionCountryLabel } from "../services/competition-selector.js";

/** FIFA / UEFA / competition-selector 3-letter codes -> ISO-3166-1 alpha-2. */
const CODE_TO_ISO2 = Object.freeze({
  ARG: "AR",
  AUS: "AU",
  AUT: "AT",
  BEL: "BE",
  BOL: "BO",
  BRA: "BR",
  CAN: "CA",
  CHI: "CL",
  CHN: "CN",
  COL: "CO",
  CRO: "HR",
  CYP: "CY",
  CZE: "CZ",
  DEN: "DK",
  DEU: "DE",
  ECU: "EC",
  EGY: "EG",
  ESP: "ES",
  FIN: "FI",
  FRA: "FR",
  GBR: "GB",
  GER: "DE",
  GRE: "GR",
  IND: "IN",
  IRE: "IE",
  IRL: "IE",
  ISL: "IS",
  ISR: "IL",
  ITA: "IT",
  JPN: "JP",
  KAZ: "KZ",
  KOR: "KR",
  KSA: "SA",
  LVA: "LV",
  MAR: "MA",
  MEX: "MX",
  NED: "NL",
  NLD: "NL",
  NOR: "NO",
  NZL: "NZ",
  PAR: "PY",
  PER: "PE",
  POL: "PL",
  POR: "PT",
  QAT: "QA",
  ROU: "RO",
  RSA: "ZA",
  RUS: "RU",
  SEN: "SN",
  SRB: "RS",
  SUI: "CH",
  SVK: "SK",
  SVN: "SI",
  SWE: "SE",
  THA: "TH",
  TUN: "TN",
  TUR: "TR",
  UAE: "AE",
  UKR: "UA",
  URU: "UY",
  USA: "US",
  VEN: "VE",
  ALG: "DZ",
  CIV: "CI",
  NGA: "NG",
  BUL: "BG",
  HUN: "HU",
  BIH: "BA",
  MKD: "MK",
  ALB: "AL",
  MNE: "ME",
  GEO: "GE",
  ARM: "AM",
  AZE: "AZ",
  BLR: "BY",
  EST: "EE",
  LTU: "LT",
  LUX: "LU",
  MLT: "MT",
  MDA: "MD",
  KOS: "XK",
  CRC: "CR",
  HON: "HN",
  PAN: "PA",
  JAM: "JM",
});

/** Non-ISO football territories & confederations in all 8 languages. */
const SPECIAL_REGIONS = Object.freeze({
  ENG: {
    fr: "Angleterre",
    en: "England",
    es: "Inglaterra",
    de: "England",
    it: "Inghilterra",
    nl: "Engeland",
    pt: "Inglaterra",
    ru: "Англия",
  },
  SCO: {
    fr: "Écosse",
    en: "Scotland",
    es: "Escocia",
    de: "Schottland",
    it: "Scozia",
    nl: "Schotland",
    pt: "Escócia",
    ru: "Шотландия",
  },
  WAL: {
    fr: "Pays de Galles",
    en: "Wales",
    es: "Gales",
    de: "Wales",
    it: "Galles",
    nl: "Wales",
    pt: "País de Gales",
    ru: "Уэльс",
  },
  NIR: {
    fr: "Irlande du Nord",
    en: "Northern Ireland",
    es: "Irlanda del Norte",
    de: "Nordirland",
    it: "Irlanda del Nord",
    nl: "Noord-Ierland",
    pt: "Irlanda do Norte",
    ru: "Северная Ирландия",
  },
  UEFA: {
    fr: "Europe",
    en: "Europe",
    es: "Europa",
    de: "Europa",
    it: "Europa",
    nl: "Europa",
    pt: "Europa",
    ru: "Европа",
  },
  INT: {
    fr: "International",
    en: "International",
    es: "Internacional",
    de: "International",
    it: "Internazionale",
    nl: "Internationaal",
    pt: "Internacional",
    ru: "Международный",
  },
  WORLD: {
    fr: "Monde",
    en: "World",
    es: "Mundo",
    de: "Welt",
    it: "Mondo",
    nl: "Wereld",
    pt: "Mundo",
    ru: "Мир",
  },
  CONMEBOL: {
    fr: "Amérique du Sud",
    en: "South America",
    es: "Sudamérica",
    de: "Südamerika",
    it: "Sudamerica",
    nl: "Zuid-Amerika",
    pt: "América do Sul",
    ru: "Южная Америка",
  },
  CONCACAF: {
    fr: "Amérique du Nord et centrale",
    en: "North & Central America",
    es: "Norte y Centroamérica",
    de: "Nord- und Mittelamerika",
    it: "Nord e Centro America",
    nl: "Noord- en Midden-Amerika",
    pt: "América do Norte e Central",
    ru: "Северная и Центральная Америка",
  },
  CAF: {
    fr: "Afrique",
    en: "Africa",
    es: "África",
    de: "Afrika",
    it: "Africa",
    nl: "Afrika",
    pt: "África",
    ru: "Африка",
  },
  AFC: {
    fr: "Asie",
    en: "Asia",
    es: "Asia",
    de: "Asien",
    it: "Asia",
    nl: "Azië",
    pt: "Ásia",
    ru: "Азия",
  },
  OFC: {
    fr: "Océanie",
    en: "Oceania",
    es: "Oceanía",
    de: "Ozeanien",
    it: "Oceania",
    nl: "Oceanië",
    pt: "Oceania",
    ru: "Океания",
  },
});

const SPECIAL_ALIASES = Object.freeze({
  "INT-2": "UEFA",
  EUR: "UEFA",
  EUROPE: "UEFA",
  FIFA: "INT",
  "GB-ENG": "ENG",
  "GB-SCT": "SCO",
  "GB-WLS": "WAL",
  "GB-NIR": "NIR",
});

/** French country/region labels (normalized lowercase) -> canonical ISO-2 or special key. */
const FRENCH_LABEL_TO_KEY = Object.freeze({
  "afrique du sud": "ZA",
  afrique: "CAF",
  algerie: "DZ",
  allemagne: "DE",
  "amerique du nord et centrale": "CONCACAF",
  "amerique du sud": "CONMEBOL",
  angleterre: "ENG",
  "arabie saoudite": "SA",
  argentine: "AR",
  asie: "AFC",
  australie: "AU",
  autriche: "AT",
  belgique: "BE",
  bolivie: "BO",
  bresil: "BR",
  bulgarie: "BG",
  canada: "CA",
  chili: "CL",
  chine: "CN",
  chypre: "CY",
  colombie: "CO",
  "coree du sud": "KR",
  "cote d'ivoire": "CI",
  croatie: "HR",
  danemark: "DK",
  ecosse: "SCO",
  egypte: "EG",
  "emirats arabes unis": "AE",
  equateur: "EC",
  espagne: "ES",
  "etats-unis": "US",
  europe: "UEFA",
  finlande: "FI",
  france: "FR",
  grece: "GR",
  hongrie: "HU",
  inde: "IN",
  international: "INT",
  irlande: "IE",
  "irlande du nord": "NIR",
  islande: "IS",
  israel: "IL",
  italie: "IT",
  japon: "JP",
  kazakhstan: "KZ",
  lettonie: "LV",
  maroc: "MA",
  mexique: "MX",
  monde: "WORLD",
  nigeria: "NG",
  norvege: "NO",
  "nouvelle-zelande": "NZ",
  oceanie: "OFC",
  paraguay: "PY",
  "pays-bas": "NL",
  "pays de galles": "WAL",
  perou: "PE",
  pologne: "PL",
  portugal: "PT",
  qatar: "QA",
  "republique tcheque": "CZ",
  roumanie: "RO",
  "royaume-uni": "GB",
  russie: "RU",
  senegal: "SN",
  serbie: "RS",
  slovaquie: "SK",
  slovenie: "SI",
  suede: "SE",
  suisse: "CH",
  tchequie: "CZ",
  thailande: "TH",
  tunisie: "TN",
  turquie: "TR",
  ukraine: "UA",
  uruguay: "UY",
  venezuela: "VE",
});

function foldFrench(value) {
  return String(value || "")
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .replace(/[’`]/g, "'")
    .trim()
    .toLowerCase();
}

/**
 * Localizes a FIFA/ISO-3/ISO-2 country code or French country/confederation label into `lang`.
 * Returns `value` unchanged when `lang === "fr"` (for non-code strings) or when unmapped.
 */
export function localizeCountry(value, lang = DEFAULT_LANGUAGE) {
  const raw = String(value || "").trim();
  if (!raw) return "";
  const code = normalizeLanguage(lang) || DEFAULT_LANGUAGE;
  const upper = raw.toUpperCase();

  const specialKey = SPECIAL_ALIASES[upper] || (upper in SPECIAL_REGIONS ? upper : null);
  if (specialKey) {
    return SPECIAL_REGIONS[specialKey][code] || SPECIAL_REGIONS[specialKey].fr;
  }

  if (upper in CODE_TO_ISO2) {
    const iso2 = CODE_TO_ISO2[upper];
    if (code === "fr") {
      // Preserve competition-selector's familiar French names when possible.
      const formatted = formatRegionName(iso2, "fr");
      return formatted || raw;
    }
    return formatRegionName(iso2, code) || raw;
  }

  const folded = foldFrench(raw);
  const mapped = FRENCH_LABEL_TO_KEY[folded];
  if (mapped) {
    if (code === "fr") return raw;
    if (mapped in SPECIAL_REGIONS) {
      return SPECIAL_REGIONS[mapped][code] || raw;
    }
    return formatRegionName(mapped, code) || raw;
  }

  if (/^[A-Z]{2}$/.test(upper)) {
    return formatRegionName(upper, code) || raw;
  }

  return raw;
}

/** Localizes a competition's country/confederation label without touching backend-shared competition-selector.js. */
export function localizeCompetitionCountry(competition, lang = DEFAULT_LANGUAGE) {
  if (!competition) return "";
  const code = normalizeLanguage(lang) || DEFAULT_LANGUAGE;
  const rawLabel = competitionCountryLabel(competition);
  if (code === "fr") return rawLabel;
  const rawCode = competitionCountry(competition);
  if (rawCode) {
    const localized = localizeCountry(rawCode, code);
    if (localized && localized !== rawCode) return localized;
  }
  return localizeCountry(rawLabel, code);
}
