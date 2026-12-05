// Lightweight zero-dependency i18n runtime (#111 / VI-62).
// Works identically in Next.js SSR, React client components, server routes, and raw Node ESM tests.
// Non-French catalogs are loaded on demand via dynamic import() to keep the base JS bundle lean.
import { DEFAULT_LANGUAGE, LANGUAGE_META, localeOf, normalizeLanguage } from "./config.js";
import frMessages from "./messages/fr.js";

const LOADERS = {
  fr: () => Promise.resolve(frMessages),
  en: () => import("./messages/en.js").then((m) => m.default),
  es: () => import("./messages/es.js").then((m) => m.default),
  de: () => import("./messages/de.js").then((m) => m.default),
  it: () => import("./messages/it.js").then((m) => m.default),
  nl: () => import("./messages/nl.js").then((m) => m.default),
  pt: () => import("./messages/pt.js").then((m) => m.default),
  ru: () => import("./messages/ru.js").then((m) => m.default),
};

const cache = new Map([["fr", frMessages]]);
let activeLanguage = DEFAULT_LANGUAGE;
let activeMessages = frMessages;
const listeners = new Set();

export function getActiveLanguage() {
  return activeLanguage;
}

export function activeLocale() {
  return localeOf(activeLanguage);
}
globalThis.__vegaActiveLocale = activeLocale;

export function getActiveMessages() {
  return activeMessages;
}

export function setActiveLocale(lang, messages) {
  const normalized = normalizeLanguage(lang) || DEFAULT_LANGUAGE;
  activeLanguage = normalized;
  if (messages && typeof messages === "object") {
    cache.set(normalized, messages);
    activeMessages = messages;
  } else {
    activeMessages = cache.get(normalized) || frMessages;
  }
  for (const listener of listeners) {
    try {
      listener(activeLanguage, activeMessages);
    } catch {}
  }
}

export function subscribeActiveLanguage(listener) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export async function loadMessages(lang) {
  const normalized = normalizeLanguage(lang) || DEFAULT_LANGUAGE;
  if (cache.has(normalized)) return cache.get(normalized);
  const loaded = await LOADERS[normalized]();
  cache.set(normalized, loaded);
  return loaded;
}

export function translate(messages, key, vars) {
  const dict = messages || activeMessages || frMessages;
  const raw = dict[key] ?? frMessages[key] ?? key;
  if (!vars || typeof raw !== "string") return raw;
  return raw.replace(/\{([a-zA-Z0-9_]+)\}/g, (match, name) =>
    vars[name] === undefined || vars[name] === null ? match : String(vars[name]),
  );
}

export function t(key, vars) {
  return translate(activeMessages, key, vars);
}

const numberFormatters = new Map();
function numberFormatKey(locale, options) {
  if (!options) return locale;
  return `${locale}|${options.style ?? ""}|${options.currency ?? ""}|${options.notation ?? ""}|${options.signDisplay ?? ""}|${options.useGrouping ?? ""}|${options.minimumFractionDigits ?? ""}|${options.maximumFractionDigits ?? ""}|${options.minimumIntegerDigits ?? ""}`;
}
export function formatLocaleNumber(value, lang = activeLanguage, options = {}) {
  const num = Number(value);
  if (!Number.isFinite(num)) return "—";
  const locale = localeOf(lang);
  const key = numberFormatKey(locale, options);
  let fmt = numberFormatters.get(key);
  if (!fmt) {
    fmt = new Intl.NumberFormat(locale, options);
    numberFormatters.set(key, fmt);
  }
  return fmt.format(num);
}

export function formatLocalePercent(value, lang = activeLanguage, digits = 1) {
  const num = Number(value);
  if (!Number.isFinite(num)) return "—";
  return formatLocaleNumber(num / 100, lang, {
    style: "percent",
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

const dateFormatters = new Map();
function dateFormatKey(locale, options) {
  if (!options) return locale;
  return `${locale}|${options.year ?? ""}|${options.month ?? ""}|${options.day ?? ""}|${options.weekday ?? ""}|${options.hour ?? ""}|${options.minute ?? ""}|${options.timeZone ?? ""}`;
}
export function formatLocaleDate(
  value,
  lang = activeLanguage,
  options = { day: "numeric", month: "short", year: "numeric", timeZone: "Europe/Paris" },
) {
  if (!value || Number.isNaN(Date.parse(value))) return "—";
  const locale = localeOf(lang);
  const key = dateFormatKey(locale, options);
  let fmt = dateFormatters.get(key);
  if (!fmt) {
    fmt = new Intl.DateTimeFormat(locale, options);
    dateFormatters.set(key, fmt);
  }
  return fmt.format(new Date(typeof value === "string" && !value.includes("T") ? `${value}T12:00:00Z` : value));
}

const regionFormatters = new Map();
export function formatRegionName(iso2, lang = activeLanguage) {
  if (typeof iso2 !== "string" || !/^[A-Za-z]{2}$/.test(iso2.trim())) return "";
  const locale = localeOf(lang);
  let fmt = regionFormatters.get(locale);
  if (!fmt && typeof Intl.DisplayNames === "function") {
    fmt = new Intl.DisplayNames([locale], { type: "region" });
    regionFormatters.set(locale, fmt);
  }
  try {
    return fmt?.of(iso2.trim().toUpperCase()) || iso2.toUpperCase();
  } catch {
    return iso2.toUpperCase();
  }
}

export function languageMeta(lang = activeLanguage) {
  return LANGUAGE_META[normalizeLanguage(lang) || DEFAULT_LANGUAGE];
}

export function pluralKey(base, count) {
  return count === 1 ? `${base}_one` : `${base}_other`;
}

/** Locale-aware ordinal (1er/2e, 1st/2nd/3rd/4th, 1º, 1., 1e, 1-е). */
export function formatOrdinal(value, lang = activeLanguage) {
  const n = Number(value);
  if (!Number.isFinite(n)) return "";
  const code = normalizeLanguage(lang) || DEFAULT_LANGUAGE;
  if (code === "fr") return n === 1 ? "1er" : `${n}e`;
  if (code === "en") {
    const mod100 = Math.abs(n) % 100;
    if (mod100 >= 11 && mod100 <= 13) return `${n}th`;
    const mod10 = Math.abs(n) % 10;
    return `${n}${mod10 === 1 ? "st" : mod10 === 2 ? "nd" : mod10 === 3 ? "rd" : "th"}`;
  }
  if (code === "de") return `${n}.`;
  if (code === "nl") return `${n}e`;
  if (code === "ru") return `${n}-е`;
  return `${n}º`;
}
