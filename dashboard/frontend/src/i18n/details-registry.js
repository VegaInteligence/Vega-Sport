// Ultra-lightweight client registry for on-demand detail translations (#340 / VI-187).
// Zero static import of details-fr.js or details-client.js so root/home/directory JS bundles stay lean.
import { DEFAULT_LANGUAGE, normalizeLanguage } from "./config.js";

const cache = new Map();
const inflight = new Map();
const listeners = new Set();
let fallbackDetails = null;
let detailsActive = false;

function notify() {
  for (const listener of listeners) {
    try {
      listener();
    } catch {}
  }
}

export function subscribeDetails(listener) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function markDetailsConsumer() {
  detailsActive = true;
}

export function hasDetailsConsumer() {
  return detailsActive || fallbackDetails !== null || cache.size > 0;
}

export function notifyDetailsListeners() {
  notify();
}

/** Called synchronously at module load by details-client.js on detail chunks. */
export function registerFallbackDetails(dict, { silent = false } = {}) {
  if (!dict || typeof dict !== "object") return;
  detailsActive = true;
  if (fallbackDetails === dict) return;
  fallbackDetails = dict;
  cache.set(DEFAULT_LANGUAGE, dict);
  if (!silent) notify();
}

export function getCachedDetails(lang) {
  const code = normalizeLanguage(lang) || DEFAULT_LANGUAGE;
  if (code === DEFAULT_LANGUAGE) return fallbackDetails;
  return cache.get(code) || null;
}

export function seedDetails(lang, data, { silent = false } = {}) {
  const code = normalizeLanguage(lang) || DEFAULT_LANGUAGE;
  if (!data || typeof data !== "object") return;
  detailsActive = true;
  if (code === DEFAULT_LANGUAGE) {
    registerFallbackDetails(data, { silent });
    return;
  }
  if (cache.get(code) === data) return;
  cache.set(code, data);
  if (!silent) notify();
}

export async function loadDetails(lang) {
  const code = normalizeLanguage(lang) || DEFAULT_LANGUAGE;
  detailsActive = true;
  if (code === DEFAULT_LANGUAGE) {
    if (fallbackDetails) return fallbackDetails;
    if (inflight.has(code)) return inflight.get(code);
    const promise = import("./details-fr.js")
      .then((mod) => {
        registerFallbackDetails(mod.default);
        return mod.default;
      })
      .catch(() => fallbackDetails || {})
      .finally(() => inflight.delete(code));
    inflight.set(code, promise);
    return promise;
  }
  if (cache.has(code)) return cache.get(code);
  if (typeof fetch !== "function" || typeof window === "undefined") {
    return fallbackDetails || {};
  }
  if (inflight.has(code)) return inflight.get(code);
  const promise = fetch(`/i18n/details/${code}.json`, { credentials: "same-origin" })
    .then((res) => (res.ok ? res.json() : null))
    .then((data) => {
      if (data && typeof data === "object") {
        cache.set(code, data);
        notify();
        return data;
      }
      return fallbackDetails || {};
    })
    .catch(() => fallbackDetails || {})
    .finally(() => {
      inflight.delete(code);
    });
  inflight.set(code, promise);
  return promise;
}

export function translateDetailFrom(details, key, vars) {
  const raw = details?.[key] ?? fallbackDetails?.[key] ?? key;
  if (!vars || typeof raw !== "string") return raw;
  return raw.replace(/\{([a-zA-Z0-9_]+)\}/g, (match, name) =>
    vars[name] === undefined || vars[name] === null ? match : String(vars[name]),
  );
}
