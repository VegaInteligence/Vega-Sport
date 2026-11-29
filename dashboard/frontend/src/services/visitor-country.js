import { VISITOR_COUNTRY_KEY } from "./competition-standings.js";

const VISITOR_COUNTRY_AT_KEY = `${VISITOR_COUNTRY_KEY}.at`;
const TTL_MS = 7 * 24 * 60 * 60 * 1000;
const ISO2 = /^[A-Z]{2}$/;
let inflight = null;

export function readCachedVisitorCountry(now = Date.now()) {
  try {
    const raw = window.localStorage.getItem(VISITOR_COUNTRY_KEY);
    if (!ISO2.test(raw || "")) return { country: null, fresh: false };
    const at = Number(window.localStorage.getItem(VISITOR_COUNTRY_AT_KEY));
    const fresh = Number.isFinite(at) && at > 0 && now - at < TTL_MS;
    return { country: raw, fresh };
  } catch {
    return { country: null, fresh: false };
  }
}

export function writeCachedVisitorCountry(country, now = Date.now()) {
  if (!ISO2.test(country || "")) return;
  try {
    window.localStorage.setItem(VISITOR_COUNTRY_KEY, country);
    window.localStorage.setItem(VISITOR_COUNTRY_AT_KEY, String(now));
  } catch {}
}

export function fetchVisitorCountry({ signal, fetcher = fetch, timeoutMs = 2500 } = {}) {
  const cached = readCachedVisitorCountry();
  if (cached.country && cached.fresh) return Promise.resolve(cached.country);
  if (inflight && fetcher === fetch) return inflight;
  const controller = new AbortController();
  const onAbort = () => controller.abort();
  signal?.addEventListener?.("abort", onAbort, { once: true });
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  const run = fetcher("/api/visitor-country", { cache: "no-store", signal: controller.signal })
    .then((response) => (response.ok ? response.json() : {}))
    .then((body) => {
      const country = ISO2.test(body?.country || "") ? body.country : null;
      if (country) writeCachedVisitorCountry(country);
      return country;
    })
    .catch(() => null)
    .finally(() => {
      clearTimeout(timer);
      signal?.removeEventListener?.("abort", onAbort);
      if (inflight === run) inflight = null;
    });
  if (fetcher === fetch) inflight = run;
  return run;
}
