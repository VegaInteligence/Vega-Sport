import { VISITOR_COUNTRY_KEY } from "./competition-standings.js";

const VISITOR_COUNTRY_AT_KEY = `${VISITOR_COUNTRY_KEY}.at`;
const TTL_MS = 7 * 24 * 60 * 60 * 1000;
const ISO2 = /^[A-Z]{2}$/;
const inflightByFetcher = new WeakMap();

function waitWithSignal(promise, signal) {
  if (!signal) return promise;
  if (signal.aborted) return Promise.resolve(null);
  return new Promise((resolve) => {
    const onAbort = () => resolve(null);
    signal.addEventListener?.("abort", onAbort, { once: true });
    promise.then(
      (value) => {
        signal.removeEventListener?.("abort", onAbort);
        resolve(value);
      },
      () => {
        signal.removeEventListener?.("abort", onAbort);
        resolve(null);
      },
    );
  });
}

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
  if (signal?.aborted) return Promise.resolve(null);
  const cached = readCachedVisitorCountry();
  if (cached.country && cached.fresh) return Promise.resolve(cached.country);
  let run = inflightByFetcher.get(fetcher);
  if (!run) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    run = fetcher("/api/visitor-country", { cache: "no-store", signal: controller.signal })
      .then((response) => (response.ok ? response.json() : {}))
      .then((body) => {
        const country = ISO2.test(body?.country || "") ? body.country : null;
        if (country) writeCachedVisitorCountry(country);
        return country;
      })
      .catch(() => null)
      .finally(() => {
        clearTimeout(timer);
        if (inflightByFetcher.get(fetcher) === run) inflightByFetcher.delete(fetcher);
      });
    inflightByFetcher.set(fetcher, run);
  }
  return waitWithSignal(run, signal);
}
