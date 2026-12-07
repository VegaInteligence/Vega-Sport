// Ultra-lightweight registry for route-only UI message packs (account, auth, onboarding, fantasy; OPT-5B).
// Fetches /i18n/extra/<lang>.json in the browser (0 bytes in client JS chunks for non-FR locales),
// mirroring details-registry.js, while keeping Node ESM test compatibility.
import { DEFAULT_LANGUAGE, normalizeLanguage } from "./config.js";
import { loadExtraPack } from "./messages-loader.js";

const cache = new Map();
const inflight = new Map();
const listeners = new Set();
let fallbackExtra = null;
let extraActive = false;

function notify() {
  for (const listener of listeners) {
    try {
      listener();
    } catch {}
  }
}

export function subscribeExtra(listener) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function markExtraConsumer() {
  extraActive = true;
}

export function hasExtraConsumer() {
  return extraActive || fallbackExtra !== null || cache.size > 0;
}

/** Called synchronously at module load by extra-client.js on route-only chunks. */
export function registerFallbackExtra(dict, { silent = false } = {}) {
  if (!dict || typeof dict !== "object") return;
  extraActive = true;
  if (fallbackExtra === dict) return;
  fallbackExtra = dict;
  cache.set(DEFAULT_LANGUAGE, dict);
  if (!silent) notify();
}

export function getCachedExtra(lang) {
  const code = normalizeLanguage(lang) || DEFAULT_LANGUAGE;
  if (code === DEFAULT_LANGUAGE) return fallbackExtra || cache.get(DEFAULT_LANGUAGE) || null;
  return cache.get(code) || null;
}

export function seedExtraMessages(lang, data, { silent = false } = {}) {
  const code = normalizeLanguage(lang) || DEFAULT_LANGUAGE;
  if (!data || typeof data !== "object") return;
  extraActive = true;
  if (code === DEFAULT_LANGUAGE) {
    registerFallbackExtra(data, { silent });
    return;
  }
  if (cache.get(code) === data) return;
  cache.set(code, data);
  if (!silent) notify();
}

export async function loadExtraMessages(lang) {
  const code = normalizeLanguage(lang) || DEFAULT_LANGUAGE;
  extraActive = true;
  if (code === DEFAULT_LANGUAGE && fallbackExtra) return fallbackExtra;
  if (cache.has(code)) return cache.get(code);
  if (inflight.has(code)) return inflight.get(code);

  const promise = Promise.resolve(loadExtraPack(code))
    .then((data) => {
      if (data && typeof data === "object") {
        if (code === DEFAULT_LANGUAGE) registerFallbackExtra(data);
        else {
          cache.set(code, data);
          notify();
        }
        return data;
      }
      return fallbackExtra || {};
    })
    .catch(() => fallbackExtra || {})
    .finally(() => {
      inflight.delete(code);
    });
  inflight.set(code, promise);
  return promise;
}
