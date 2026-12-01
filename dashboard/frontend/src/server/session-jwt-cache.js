/**
 * Bounded in-memory per-session Neon JWT cache for server-side `/api/account/*` proxying.
 * Failure modes: docs/audits/2026-12-01/perf-wave2-frontend-failure-modes.md (FM-W2.4..W2.8).
 *
 * Security invariants:
 *  - Keys are 64-char SHA-256 hex digests of canonicalized Neon session-token cookies only.
 *    Raw cookie strings are never stored as keys and never logged.
 *  - Requests with no Neon session-token cookie are never cached.
 *  - TTL is strictly bounded by `min(jwt.exp - 30s, 300s)`; expired, near-expiry, malformed,
 *    or exp-less tokens are never cached.
 *  - Bounded LRU eviction caps memory (default 256 entries).
 *  - Eviction immediately clears cached entries and prevents stale in-flight fetches from
 *    repopulating the cache after sign-out, erasure, or upstream 401.
 */
import { createHash } from "node:crypto";

export const DEFAULT_MAX_ENTRIES = 256;
export const DEFAULT_MAX_TTL_MS = 300_000;
export const DEFAULT_SKEW_MS = 30_000;

const BASE64URL = /^[A-Za-z0-9_-]+$/;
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

/**
 * Safely decodes `exp` (in epoch milliseconds) from a JWT payload without trusting it.
 * Returns `null` for malformed tokens or tokens without a finite positive numeric `exp`.
 */
export function decodeJwtExpMs(token) {
  if (typeof token !== "string" || !token) return null;
  const parts = token.split(".");
  if (parts.length !== 3) return null;
  if (!parts.every((segment) => segment.length > 0 && BASE64URL.test(segment))) return null;
  let payload;
  try {
    const json = Buffer.from(parts[1], "base64url").toString("utf8");
    payload = JSON.parse(json);
  } catch {
    return null;
  }
  if (!payload || typeof payload !== "object" || Array.isArray(payload)) return null;
  if (typeof payload.exp !== "number" || !Number.isFinite(payload.exp) || payload.exp <= 0) {
    return null;
  }
  const expMs = payload.exp * 1000;
  return Number.isFinite(expMs) ? expMs : null;
}

/** Creates an isolated, bounded LRU per-session JWT cache instance. */
export function createSessionJwtCache({
  maxEntries = DEFAULT_MAX_ENTRIES,
  maxTtlMs = DEFAULT_MAX_TTL_MS,
  skewMs = DEFAULT_SKEW_MS,
  now = Date.now,
} = {}) {
  const cap = Number.isInteger(maxEntries) && maxEntries > 0 ? maxEntries : DEFAULT_MAX_ENTRIES;
  const entries = new Map();
  const inflight = new Map();
  const watchers = new Map();

  function getByKey(key) {
    if (!key) return null;
    const entry = entries.get(key);
    if (!entry) return null;
    if (entry.expiresAt <= now()) {
      entries.delete(key);
      return null;
    }
    // Refresh LRU order.
    entries.delete(key);
    entries.set(key, entry);
    return entry.token;
  }

  function setByKey(key, token) {
    if (!key) return false;
    const expMs = decodeJwtExpMs(token);
    if (expMs === null) return false;
    const nowMs = now();
    const expiresAt = Math.min(expMs - skewMs, nowMs + maxTtlMs);
    if (expiresAt <= nowMs) {
      entries.delete(key);
      return false;
    }
    if (entries.has(key)) entries.delete(key);
    while (entries.size >= cap) {
      const oldest = entries.keys().next().value;
      entries.delete(oldest);
    }
    entries.set(key, { token, expiresAt });
    return true;
  }

  function evictByKey(key) {
    if (!key) return false;
    const flight = inflight.get(key);
    if (flight) {
      flight.evicted = true;
      inflight.delete(key);
    }
    const activeWatchers = watchers.get(key);
    if (activeWatchers) {
      for (const ticket of activeWatchers) ticket.evicted = true;
      watchers.delete(key);
    }
    return entries.delete(key);
  }

  /**
   * Registers a per-session eviction watcher for a deferred cache write (e.g. a 401 retry).
   * If `evict(cookieHeader)` or `clear()` runs before `commit(token)`, `commit` refuses to
   * write and returns `false`. Callers must invoke `release()` in `finally`.
   */
  function watch(cookieHeader) {
    const key = sessionCookieKey(cookieHeader);
    if (!key) return { commit: () => false, release: () => {} };
    const ticket = { evicted: false };
    let set = watchers.get(key);
    if (!set) {
      set = new Set();
      watchers.set(key, set);
    }
    set.add(ticket);
    const release = () => {
      const current = watchers.get(key);
      if (!current) return;
      current.delete(ticket);
      if (current.size === 0) watchers.delete(key);
    };
    return {
      commit(token) {
        release();
        if (ticket.evicted) return false;
        return setByKey(key, token);
      },
      release,
    };
  }

  function get(cookieHeader) {
    return getByKey(sessionCookieKey(cookieHeader));
  }

  function set(cookieHeader, token) {
    return setByKey(sessionCookieKey(cookieHeader), token);
  }

  function evict(cookieHeader) {
    return evictByKey(sessionCookieKey(cookieHeader));
  }

  /**
   * Resolves a JWT for `cookieHeader`:
   *  - Cache HIT -> returns `{ token, fromCache: true }` without invoking `fetcher`.
   *  - Cache MISS with session cookie -> deduplicates concurrent same-session `fetcher()` calls,
   *    storing the token only if valid and not evicted while in flight.
   *  - No session cookie -> invokes `fetcher()` directly without touching the cache.
   */
  async function resolve(cookieHeader, fetcher) {
    const key = sessionCookieKey(cookieHeader);
    if (!key) {
      let found;
      try {
        found = await fetcher();
      } catch {
        found = { error: "unavailable" };
      }
      return { ...(found && typeof found === "object" ? found : { error: "unavailable" }), fromCache: false };
    }
    const cached = getByKey(key);
    if (cached) return { token: cached, fromCache: true };
    const active = inflight.get(key);
    if (active) {
      const found = await active.promise;
      return { ...(found && typeof found === "object" ? found : { error: "unavailable" }), fromCache: false };
    }
    const flight = { promise: null, evicted: false };
    flight.promise = (async () => {
      let found;
      try {
        found = await fetcher();
      } catch {
        found = { error: "unavailable" };
      }
      if (!flight.evicted && typeof found?.token === "string" && found.token) {
        setByKey(key, found.token);
      }
      return found;
    })().finally(() => {
      if (inflight.get(key) === flight) inflight.delete(key);
    });
    inflight.set(key, flight);
    const found = await flight.promise;
    return { ...(found && typeof found === "object" ? found : { error: "unavailable" }), fromCache: false };
  }

  return {
    get,
    set,
    evict,
    watch,
    resolve,
    clear() {
      for (const flight of inflight.values()) flight.evicted = true;
      inflight.clear();
      for (const set of watchers.values()) {
        for (const ticket of set) ticket.evicted = true;
      }
      watchers.clear();
      entries.clear();
    },
    get size() {
      return entries.size;
    },
  };
}

/** Process-local bounded JWT cache shared between `/api/account/*` and `/api/auth/*`. */
export const sessionJwtCache = createSessionJwtCache();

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

/** Evicts the caller's cached JWT when an `/api/auth/*` request/response signs out or rotates cookies. */
export function evictSessionForAuthRequest(request, response = null, cache = sessionJwtCache) {
  if (!shouldEvictAuthRequest(request, response)) return false;
  return cache.evict(request?.headers?.get?.("cookie") ?? null);
}
