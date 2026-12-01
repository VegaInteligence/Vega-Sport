// On-demand static JSON glossary loader (#111 / VI-62).
// Serves /i18n/glossary/<lang>.json from public/ with 0 bytes added to client JS chunks.
import { useEffect, useState } from "react";
import { DEFAULT_LANGUAGE, normalizeLanguage } from "./config.js";

const cache = new Map();
const inflight = new Map();

export function getCachedGlossary(lang) {
  const code = normalizeLanguage(lang) || DEFAULT_LANGUAGE;
  if (code === DEFAULT_LANGUAGE) return null;
  return cache.get(code) || null;
}

export async function loadGlossary(lang) {
  const code = normalizeLanguage(lang) || DEFAULT_LANGUAGE;
  if (code === DEFAULT_LANGUAGE) return null;
  if (cache.has(code)) return cache.get(code);
  if (typeof fetch !== "function" || typeof window === "undefined") return null;
  if (inflight.has(code)) return inflight.get(code);
  const promise = fetch(`/i18n/glossary/${code}.json`, { credentials: "same-origin" })
    .then((res) => (res.ok ? res.json() : null))
    .then((data) => {
      if (data && typeof data === "object" && data.terms) {
        cache.set(code, data);
        return data;
      }
      return null;
    })
    .catch(() => null)
    .finally(() => {
      inflight.delete(code);
    });
  inflight.set(code, promise);
  return promise;
}

export function useGlossary(lang) {
  const code = normalizeLanguage(lang) || DEFAULT_LANGUAGE;
  const [entry, setEntry] = useState(() => ({
    lang: code,
    data: getCachedGlossary(code),
  }));

  useEffect(() => {
    if (code === DEFAULT_LANGUAGE) {
      setEntry((prev) => (prev.lang === code && prev.data === null ? prev : { lang: code, data: null }));
      return undefined;
    }
    const existing = getCachedGlossary(code);
    if (existing) {
      setEntry((prev) => (prev.lang === code && prev.data === existing ? prev : { lang: code, data: existing }));
      return undefined;
    }
    // Clear any prior language's dictionary immediately so slow or failed loads
    // fall back cleanly to default copy instead of displaying a stale language.
    setEntry((prev) => (prev.lang === code && prev.data === null ? prev : { lang: code, data: null }));
    let alive = true;
    loadGlossary(code).then((loaded) => {
      if (alive) {
        setEntry((prev) => (prev.lang === code && prev.data === loaded ? prev : { lang: code, data: loaded }));
      }
    });
    return () => {
      alive = false;
    };
  }, [code]);

  return code === DEFAULT_LANGUAGE || entry.lang !== code ? null : entry.data;
}
