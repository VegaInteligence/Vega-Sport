/**
 * HTTP layer of the read API. Same behaviour as the previous backend's
 * relational-core.js and cache-policy.js: same envelope, same validators, same
 * cache headers. One addition: every error says whether retrying can help.
 */

export class ApiError extends Error {
  constructor(status, message, code, { ttl } = {}) {
    super(message);
    this.status = status;
    this.code = code;
    this.ttl = ttl;
  }
}

export function reject(status, message, code, options) {
  throw new ApiError(status, message, code, options);
}

/** Unknown, repeated or oversized parameters are refused (legacy validateParams). */
export function validateParams(params, allowed) {
  if (
    [...params].some(([k, v]) => !allowed.includes(k) || v.length > 2048) ||
    new Set(params.keys()).size !== [...params].length
  )
    reject(400, "Paramètres invalides.");
}

/** Public 200 responses grant a short browser TTL (30 s current >= 60 s, 300 s archived/stable >= 3600 s) while keeping
 * live/in-play routes (< 60 s) and 404s at max-age=0 so errors and live scores never stick in browser caches (PERF-API-5). */
function browserMaxAge(ttl, immutable, maxAge) {
  if (immutable) return 31536000;
  if (maxAge !== null && maxAge !== undefined) return maxAge;
  if (ttl >= 3600) return 300;
  if (ttl >= 60) return 30;
  return 0;
}

/** Public responses carry explicit browser and CDN freshness. */
export function cacheHeaders(ttl = 60, swr = 30, { immutable = false, maxAge = null } = {}) {
  const browser = browserMaxAge(ttl, immutable, maxAge);
  const shared = immutable ? 31536000 : ttl;
  const stale = !immutable && swr ? `, stale-while-revalidate=${swr}` : "";
  return {
    "Cache-Control": `public, max-age=${browser}, s-maxage=${shared}${stale}${immutable ? ", immutable" : ", must-revalidate"}`,
    "CDN-Cache-Control": `public, s-maxage=${shared}${stale}`,
    "Vercel-CDN-Cache-Control": `public, s-maxage=${shared}${stale}`,
  };
}

/** A response CloudFront serves stale while it computes it again, and on an error
 * (doc "Accueil": a slightly old answer rather than an error). */
export function staleHeaders(ttl, { revalidate, error }, { maxAge = null } = {}) {
  const browser = browserMaxAge(ttl, false, maxAge);
  const value = `public, max-age=${browser}, s-maxage=${ttl}, stale-while-revalidate=${revalidate}, stale-if-error=${error}`;
  return { "Cache-Control": value, "CDN-Cache-Control": value, "Vercel-CDN-Cache-Control": value };
}

/** One visitor's response: the browser may keep it, a shared cache never. */
export const privateHeaders = {
  "Cache-Control": "private, max-age=0, must-revalidate",
  "CDN-Cache-Control": "no-store",
  "Vercel-CDN-Cache-Control": "no-store",
};

export const noStoreHeaders = {
  "Cache-Control": "no-store",
  "CDN-Cache-Control": "no-store",
  "Vercel-CDN-Cache-Control": "no-store",
};

/** If-None-Match's entity tags: `{ any: true }` for '*', else `{ any: false, tags }`, each tag without its `W/` (the
 * comparison is weak); null when the header is absent or malformed (it then matches nothing). */
export function entityTags(value) {
  if (!value) return null;
  if (value.trim() === "*") return { any: true, tags: [] };
  const grammar = /(?:W\/)?"[\x21\x23-\x7e\x80-\xff]*"/g;
  if (!/^[\s,]*$/.test(value.replace(grammar, ""))) return null;
  return { any: false, tags: (value.match(grammar) || []).map((tag) => tag.replace(/^W\//, "")) };
}

/** GET/HEAD If-None-Match uses weak comparison, including lists and '*'. */
export function matchesEtag(value, etag) {
  const held = entityTags(value);
  return Boolean(held) && (held.any || held.tags.includes(etag.replace(/^W\//, "")));
}

/** An answer over its size limit (send's maxBytes, the data versions' spec). */
export const tooLarge = (req) => send(req, { error: { code: "PAGE_TOO_LARGE", message: "Réduisez la taille de page.", retry: false } }, 413);

/** `serialized`: the body, already its JSON. A 304 only for a tag the request holds (weak comparison) or '*'. */
export function send(req, value, status = 200, { etag, ttl = 0, maxBytes = 0, headers = {}, stale = null, personal = false, serialized = null } = {}) {
  const cached = (status === 200 || status === 404) && (ttl > 0 || (status === 200 && personal));
  // Raised SWR on non-live versioned routes (600 s current, up to 24 h archived) turns sync CloudFront RefreshHits
  // into fast background revalidations, while live/in-play (< 60 s) stays short (<= 30 s) (PERF-API-5).
  const defaultSwr =
    status === 200 && ttl >= 15
      ? ttl >= 3600
        ? Math.min(ttl * 5, 86400)
        : ttl >= 60
          ? Math.min(ttl * 5, 600)
          : Math.min(ttl * 2, 30)
      : 0;
  const h = {
    "Content-Type": "application/json; charset=utf-8",
    "X-Content-Type-Options": "nosniff",
    "X-Data-Source": "AWS",
    "X-Vega-Schema": "v2",
    ...(!cached
      ? noStoreHeaders
      : personal
        ? privateHeaders
        : stale
          ? staleHeaders(ttl, stale, { maxAge: status === 200 ? null : 0 })
          : cacheHeaders(ttl, defaultSwr, { maxAge: status === 200 ? null : 0 })),
    ...headers,
  };
  if (etag && status === 200) {
    h.ETag = etag;
    if (matchesEtag(req.headers.get("if-none-match"), etag)) return new Response(null, { status: 304, headers: h });
  }
  if (req.method === "HEAD") return new Response(null, { status, headers: h });
  const body = serialized ?? JSON.stringify(value),
    bytes = Buffer.byteLength(body);
  if (maxBytes && bytes > maxBytes) return tooLarge(req);
  return new Response(body, { status, headers: { ...h, "Content-Length": String(bytes) } });
}

/** Stable machine-readable codes, and whether the same request may succeed later. */
const ERRORS = {
  400: ["INVALID_PARAMETER", false],
  401: ["UNAUTHORIZED", false],
  404: ["RESOURCE_NOT_FOUND", false],
  405: ["METHOD_NOT_ALLOWED", false],
  409: ["PUBLICATION_CHANGED", true],
  413: ["PAGE_TOO_LARGE", false],
};

/**
 * A refused parameter (400 of the API's own validation): the same request is refused again, so the distribution may
 * answer it for ten seconds and junk sent over and over reaches the function once per ten seconds (security review of
 * 23 November 2026). CloudFront keeps a 400 only when the origin says max-age or s-maxage, for the longer of that and
 * the error's ErrorCachingMinTTL (0, infra/aws/api.yaml), within the behaviour's MaxTTL. No browser keeps it
 * (max-age=0), and no one longer while the function fails: stale-if-error=0, where transport.mjs gives every public
 * answer that names none a day. Every 400 of the read API checks the request alone; one that depends on time or state
 * passes `ttl: 0` and is kept by no one, as 401, 405, 409, 413 and 5xx (a 404 keeps its own minute).
 */
export const KEPT_REFUSAL = "public, max-age=0, s-maxage=10, stale-if-error=0";
const keptRefusal = { "Cache-Control": KEPT_REFUSAL, "CDN-Cache-Control": KEPT_REFUSAL, "Vercel-CDN-Cache-Control": KEPT_REFUSAL };

export function errorResponse(req, error) {
  const status = error.status >= 400 && error.status <= 599 ? error.status : 503;
  const [code, retry] = ERRORS[status] || ["DATA_UNAVAILABLE", true];
  const own = error instanceof ApiError;
  const cacheOpt =
    status === 404 && own && !retry
      ? { ttl: error.ttl ?? 60 }
      : status === 400 && own && error.ttl !== 0
        ? { headers: keptRefusal }
        : {};
  return send(
    req,
    {
      ok: false,
      available: false,
      error: {
        // Only the API's own codes are public; a database error is DATA_UNAVAILABLE.
        code: (error instanceof ApiError && error.code) || code,
        message: status === 503 ? "Données indisponibles." : error.message,
        retry,
      },
    },
    status,
    cacheOpt,
  );
}
