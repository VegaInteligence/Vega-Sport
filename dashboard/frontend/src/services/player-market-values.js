import { json } from './resources.js';
import { activeLocale } from "../i18n/engine.js";

export const playerMarketValuesKey = (id) => `player-market-values:${id}`;

/** Whether the backing API serves market value history. */
export const servesMarketValues = (manifest) =>
  manifest?.capabilities?.marketValues === true;
/** What the page holds without the read: what its 404 gave, an unavailable history. */
export const MARKET_VALUES_UNSERVED = Object.freeze({
  error: 'Historique de valeur indisponible.',
});

export async function loadPlayerMarketValues(id, { signal } = {}) {
  const body = await json(`/api/player-market-values?id=${encodeURIComponent(id)}`, { signal });
  const data = body?.data;
  if (data?.currency !== 'EUR' || data?.source !== 'Transfermarkt' || !Array.isArray(data.history))
    throw new Error('Historique de valeur indisponible.');
  const history = data.history.filter((row) =>
    /^\d{4}-\d{2}-\d{2}$/.test(row?.date || '') &&
    !Number.isNaN(Date.parse(`${row.date}T00:00:00Z`)) &&
    new Date(`${row.date}T00:00:00Z`).toISOString().slice(0, 10) === row.date &&
    typeof row.valueEur === 'number' && Number.isFinite(row.valueEur) && row.valueEur >= 0,
  ).sort((a, b) => a.date.localeCompare(b.date));
  return { ...data, history };
}

const euroFormats = new Map();
const millionsFormats = new Map();
function getEuroFormat(locale) {
  let fmt = euroFormats.get(locale);
  if (!fmt) {
    fmt = new Intl.NumberFormat(locale, {
      style: "currency",
      currency: "EUR",
      maximumFractionDigits: 0,
    });
    euroFormats.set(locale, fmt);
  }
  return fmt;
}
function getMillionsFormat(locale) {
  let fmt = millionsFormats.get(locale);
  if (!fmt) {
    fmt = new Intl.NumberFormat(locale, { maximumFractionDigits: 3 });
    millionsFormats.set(locale, fmt);
  }
  return fmt;
}

export const marketValue = (value, locale = activeLocale()) =>
  value < 1_000_000
    ? getEuroFormat(locale).format(value)
    : `${getMillionsFormat(locale).format(value / 1_000_000)} M€`;

export const marketDate = (value) => {
  const [year, month, day] = value.split('-');
  return `${day}/${month}/${year}`;
};

export function latestMarketEstimate(history, publishedValue) {
  const latest = history?.at(-1);
  return latest
    ? { amount: marketValue(latest.valueEur), updated: marketDate(latest.date) }
    : publishedValue;
}
