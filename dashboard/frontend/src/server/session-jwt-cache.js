/**
 * Zero-TTL, read-only per-session Neon token singleflight coalescer for `/api/account/*`.
 * Failure modes: docs/audits/2026-12-01/perf-wave2-frontend-failure-modes.md (FM-W2.4..W2.7).
 *
 * Security invariants:
 *  - Zero post-settlement JWT retention (0 ms TTL): every in-flight entry is deleted
 *    immediately in `finally` when the Neon Auth exchange settles, guaranteeing immediate
 *    session revocation across serverless instances (since AWS verifies JWTs offline via JWKS).
 *  - Coalescing applies strictly to concurrent read-only (`GET`/`HEAD`) requests; mutations
 *    pass `{ coalesce: false }` and always execute an independent live `auth.token()` check.
 *  - Keys are 64-char SHA-256 hex digests of canonicalized Neon session-token cookies only.
 *    Raw cookie strings are never stored as keys and never logged.
 *  - Requests with no Neon session-token cookie never coalesce.
 *  - Bounded active in-flight cap (`DEFAULT_MAX_INFLIGHT = 256`) prevents unbounded growth.
 *  - Sign-out / account erasure immediately detaches any active in-flight entry for that session.
 */
import { createHash } from "node:crypto";

export const DEFAULT_MAX_INFLIGHT = 256;

const SESSION_COOKIE_SET = new Set([
  "__Secure-neon-auth.session_token",
  "neon-auth.session_token",
]);
const AUTH_EVICT_SEGMENTS = new Set([
  "sign-out",
  "logout",
  "revoke-session",
  "revoke-sessions",
  "revoke-other-sessions",
  "delete-user",
]);

function isNeonSessionCookieName(name) {
  return (
    SESSION_COOKIE_SET.has(name) ||
    name.startsWith("__Secure-neon-auth.session_token.") ||
    name.startsWith("neon-auth.session_token.")
  );
}

/**
 * Extracts only Neon Auth session-token cookie(s) from a `Cookie` header and returns
 * a deterministic SHA-256 hex digest, or `null` when no non-empty session cookie exists.
 */
export function sessionCookieKey(cookieHeader) {
  if (typeof cookieHeader !== "string" || !cookieHeader.trim()) return null;
  const matched = [];
  for (const rawPart of cookieHeader.split(";")) {
    const part = rawPart.trim();
    if (!part) continue;
    const eq = part.indexOf("=");
    if (eq <= 0) continue;
    const name = part.slice(0, eq).trim();
    if (!isNeonSessionCookieName(name)) continue;
    const value = part.slice(eq + 1).trim();
    if (!value) continue;
    matched.push([name, value]);
  }
  if (!matched.length) return null;
  matched.sort((a, b) =>
    a[0] === b[0] ? (a[1] < b[1] ? -1 : a[1] > b[1] ? 1 : 0) : a[0] < b[0] ? -1 : 1,
  );
  const canonical = matched
    .map(([name, value]) => `${name.length}:${name}=${value.length}:${value}`)
    .join("\0");
  return createHash("sha256").update(canonical).digest("hex");
}

async function runFresh(fetcher) {
  try {
    const found = await fetcher();
    return found && typeof found === "object" ? found : { error: "unavailable" };
  } catch {
    return { error: "unavailable" };
  }
}

/**
 * Creates a bounded, zero-TTL in-flight token coalescer.
 * No JWT is ever retained after its in-flight promise settles.
 */
export function createSessionTokenCoalescer({ maxInflight = DEFAULT_MAX_INFLIGHT } = {}) {
  const cap = Number.isInteger(maxInflight) && maxInflight > 0 ? maxInflight : DEFAULT_MAX_INFLIGHT;
  const inflight = new Map();

  function evict(cookieHeader) {
    const key = sessionCookieKey(cookieHeader);
    return key ? inflight.delete(key) : false;
  }

  /**
   * Resolves a Neon Auth token for `cookieHeader`:
   *  - `coalesce: false` (all mutations) or missing session cookie -> invokes `fetcher()` directly.
   *  - `coalesce: true` (read-only GET/HEAD) -> joins an active in-flight promise for the same
   *    SHA-256 cookie digest if one is running, otherwise starts one and deletes it in `finally`
   *    immediately upon settlement (0 ms post-response retention).
   */
  async function resolve(cookieHeader, fetcher, { coalesce = true } = {}) {
    if (!coalesce) return runFresh(fetcher);
    const key = sessionCookieKey(cookieHeader);
    if (!key) return runFresh(fetcher);
    const active = inflight.get(key);
    if (active) return active;
    if (inflight.size >= cap) return runFresh(fetcher);
    const promise = runFresh(fetcher).finally(() => {
      if (inflight.get(key) === promise) inflight.delete(key);
    });
    inflight.set(key, promise);
    return promise;
  }

  return {
    evict,
    resolve,
    clear() {
      inflight.clear();
    },
    get inflightSize() {
      return inflight.size;
    },
  };
}

/** Process-local zero-TTL singleflight coalescer shared between `/api/account/*` and `/api/auth/*`. */
export const sessionTokenCoalescer = createSessionTokenCoalescer();

/** Returns true when an `/api/auth/*` request or response terminates/rotates a Neon session. */
export function shouldEvictAuthRequest(request, response = null) {
  if (request?.url) {
    try {
      const pathname = new URL(request.url).pathname.replace(/\/+$/, "").toLowerCase();
      const segment = pathname.slice(pathname.lastIndexOf("/") + 1);
      if (AUTH_EVICT_SEGMENTS.has(segment)) return true;
    } catch {}
  }
  const headers = response?.headers;
  if (headers) {
    const setCookies =
      typeof headers.getSetCookie === "function"
        ? headers.getSetCookie()
        : headers.get("set-cookie")
          ? [headers.get("set-cookie")]
          : [];
    for (const cookie of setCookies) {
      if (/neon-auth\.session_token/i.test(cookie)) return true;
    }
  }
  return false;
}

/** Detaches any active in-flight read promise when an `/api/auth/*` request signs out or rotates cookies. */
export function evictSessionForAuthRequest(request, response = null, coalescer = sessionTokenCoalescer) {
  if (!shouldEvictAuthRequest(request, response)) return false;
  return coalescer.evict(request?.headers?.get?.("cookie") ?? null);
}
