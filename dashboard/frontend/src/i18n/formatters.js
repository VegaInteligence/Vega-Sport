// Pure locale formatting & visitor timezone helpers (OPT-1A / OPT-2B).
// Zero imports of detail dictionaries so non-detail chunks stay lean.
import { useEffect, useState } from "react";
import { DEFAULT_LANGUAGE, normalizeLanguage } from "./config.js";

export const DEFAULT_TIME_ZONE = "Europe/Paris";

export const normalizeSpaces = (value) =>
  String(value ?? "").replace(/[\u00a0\u2009\u202f]/g, " ");

const numberFormatCache = new Map();
function getNumberFormatter(locale, minDigits, maxDigits = minDigits) {
  const key = `${locale}:${minDigits}:${maxDigits}`;
  let fmt = numberFormatCache.get(key);
  if (!fmt) {
    fmt = new Intl.NumberFormat(locale, {
      minimumFractionDigits: minDigits,
      maximumFractionDigits: maxDigits,
    });
    numberFormatCache.set(key, fmt);
  }
  return fmt;
}

export function formatNumberCached(value, locale = "fr-FR", minDigits = 0, maxDigits = minDigits) {
  return normalizeSpaces(getNumberFormatter(locale, minDigits, maxDigits).format(Number(value)));
}

export function formatLocalizedNumber(value, decimals = 0, locale = "fr-FR", { signed = false, unit = "" } = {}) {
  if (value == null || Number.isNaN(Number(value))) return "—";
  const num = Number(value);
  const text = formatNumberCached(num, locale, decimals, decimals);
  const sign = signed && num > 0 ? "+" : "";
  if (!unit) return `${sign}${text}`;
  const cleanUnit = unit.trim();
  const sep = cleanUnit === "%" && !locale.startsWith("fr") ? "" : " ";
  return `${sign}${text}${sep}${cleanUnit}`;
}

const dateFormatCache = new Map();
export function getDateFormatter(locale, options) {
  const key = `${locale}|${options?.year ?? ""}|${options?.month ?? ""}|${options?.day ?? ""}|${options?.weekday ?? ""}|${options?.hour ?? ""}|${options?.minute ?? ""}|${options?.timeZone ?? ""}`;
  let fmt = dateFormatCache.get(key);
  if (!fmt) {
    fmt = new Intl.DateTimeFormat(locale, options);
    dateFormatCache.set(key, fmt);
  }
  return fmt;
}

let cachedVisitorTz = null;
export function visitorTimeZone() {
  if (typeof window === "undefined") return DEFAULT_TIME_ZONE;
  if (cachedVisitorTz) return cachedVisitorTz;
  try {
    const tz = Intl.DateTimeFormat().resolvedOptions().timeZone;
    if (typeof tz === "string" && tz.length > 0 && tz.length <= 64) {
      new Intl.DateTimeFormat("en-GB", { timeZone: tz });
      cachedVisitorTz = tz;
      return tz;
    }
  } catch {}
  cachedVisitorTz = DEFAULT_TIME_ZONE;
  return DEFAULT_TIME_ZONE;
}

/**
 * Hydration-safe visitor timezone: returns Europe/Paris during SSR and initial hydration,
 * then updates to the visitor's browser timezone on mount (no extra render for Europe/Paris).
 */
export function useVisitorTimeZone() {
  const [timeZone, setTimeZone] = useState(DEFAULT_TIME_ZONE);
  useEffect(() => {
    const resolved = visitorTimeZone();
    if (resolved !== DEFAULT_TIME_ZONE) setTimeZone(resolved);
  }, []);
  return timeZone;
}

export function formatClock(value, locale = "fr-FR", timeZone = DEFAULT_TIME_ZONE) {
  const dateObj = value instanceof Date ? value : new Date(value);
  if (Number.isNaN(dateObj.getTime())) return "";
  return normalizeSpaces(
    getDateFormatter(locale, { hour: "2-digit", minute: "2-digit", timeZone }).format(dateObj),
  );
}

export function formatLocalizedDate(
  value,
  locale = "fr-FR",
  options = { day: "numeric", month: "short", timeZone: DEFAULT_TIME_ZONE },
) {
  if (!value) return "";
  const dateObj =
    value instanceof Date
      ? value
      : new Date(typeof value === "string" && !value.includes("T") ? `${value}T12:00:00Z` : value);
  if (Number.isNaN(dateObj.getTime())) return "";
  return normalizeSpaces(getDateFormatter(locale, options).format(dateObj));
}

export function formatShortDate(value, locale = "fr-FR", timeZone = DEFAULT_TIME_ZONE) {
  return (
    formatLocalizedDate(value, locale, {
      day: "numeric",
      month: "short",
      year: "numeric",
      timeZone,
    }) || "—"
  );
}

export function formatShortIsoDate(iso, locale = "fr-FR") {
  if (!iso) return "—";
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(iso));
  if (!m) return String(iso);
  return formatLocalizedDate(
    new Date(Date.UTC(+m[1], +m[2] - 1, +m[3])),
    locale,
    { day: "2-digit", month: "short", year: "numeric", timeZone: "UTC" },
  );
}

export function formatDayMonthIso(iso, locale = "fr-FR") {
  if (!iso) return "";
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(iso));
  if (!m) return String(iso);
  return formatLocalizedDate(
    new Date(Date.UTC(+m[1], +m[2] - 1, +m[3])),
    locale,
    { day: "2-digit", month: "2-digit", timeZone: "UTC" },
  );
}

const RESULT_LETTER = Object.freeze({
  fr: { V: "V", N: "N", D: "D" },
  en: { V: "W", N: "D", D: "L" },
  es: { V: "V", N: "E", D: "D" },
  de: { V: "S", N: "U", D: "N" },
  it: { V: "V", N: "P", D: "S" },
  nl: { V: "W", N: "G", D: "V" },
  pt: { V: "V", N: "E", D: "D" },
  ru: { V: "В", N: "Н", D: "П" },
});

export function localizeResultLetter(code, lang = DEFAULT_LANGUAGE) {
  const normalized = normalizeLanguage(lang) || DEFAULT_LANGUAGE;
  return RESULT_LETTER[normalized]?.[code] || code;
}
