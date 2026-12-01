// Wave 2 Frontend & Server-Proxy Speed Optimizations tests.
// Written BEFORE implementation from docs/audits/2026-12-01/perf-wave2-frontend-failure-modes.md:
//  FM-W2.1..W2.3 Direct CloudFront CORS crest extraction, Chrome non-CORS warm-cache recovery, /api/crest fallback.
//  FM-W2.4..W2.8 Bounded SHA-256 per-session Neon JWT cache, strict exp TTL, LRU cap, 401 evict+retry, sign-out/erasure eviction.
//  FM-W2.9       Default vega.home.v1 cookie ISR routing & focus=europe canonicalization in proxy.js.
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { handleAccountRequest } from "../dashboard/frontend/src/server/account-proxy.js";
import {
  HOME_STATE_COOKIE,
  encodeHomeState,
} from "../dashboard/frontend/src/services/home-bootstrap-preferences.js";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const FRONTEND = path.join(ROOT, "dashboard/frontend");
const readFrontend = (rel) => readFileSync(path.join(FRONTEND, rel), "utf8");

const HASH = "a".repeat(64);
const CLOUDFRONT_CREST = `https://dngp6kh9jx2bl.cloudfront.net/data/sources/v2/images/${HASH}.webp`;
const CREST_FALLBACK = `/api/crest/data/sources/v2/images/${HASH}.webp`;

const SITE = "https://vegasport.vercel.app";
const UPSTREAM = "https://abc.lambda-url.us-east-2.on.aws";
const SAME_ORIGIN = {
  "sec-fetch-site": "same-origin",
  origin: SITE,
  "content-type": "application/json",
};

function makeJwt(payload) {
  const header = Buffer.from(JSON.stringify({ alg: "EdDSA", typ: "JWT" })).toString("base64url");
  const body = Buffer.from(JSON.stringify(payload)).toString("base64url");
  return `${header}.${body}.c2lnbmF0dXJl`;
}

function makeSolidRgba(r, g, b, a = 255, side = 48) {
  const out = new Uint8ClampedArray(side * side * 4);
  for (let i = 0; i < out.length; i += 4) {
    out[i] = r;
    out[i + 1] = g;
    out[i + 2] = b;
    out[i + 3] = a;
  }
  return out;
}

function makeFakeDocument({ onGetImageData }) {
  return {
    createElement(tag) {
      assert.equal(tag, "canvas");
      let drawn = null;
      return {
        width: 0,
        height: 0,
        getContext(kind) {
          assert.equal(kind, "2d");
          return {
            drawImage(source) {
              drawn = source;
            },
            getImageData() {
              return { data: onGetImageData(drawn) };
            },
          };
        },
      };
    },
  };
}

function makeFakeImageClass({ behavior }) {
  const created = [];
  class FakeImage {
    constructor() {
      this._src = "";
      this.crossOrigin = null;
      this.decoding = "";
      this.referrerPolicy = "";
      this.naturalWidth = 48;
      this.naturalHeight = 48;
      this.onload = null;
      this.onerror = null;
      this.crossOriginAtSrcSet = null;
      this.referrerPolicyAtSrcSet = null;
      created.push(this);
    }
    get src() {
      return this._src;
    }
    set src(value) {
      this._src = value;
      this.crossOriginAtSrcSet = this.crossOrigin;
      this.referrerPolicyAtSrcSet = this.referrerPolicy;
      queueMicrotask(() => behavior(this));
    }
  }
  return { FakeImage, created };
}

// ============================================================================
// Pillar 1 — Direct CloudFront CORS Crest Extraction (FM-W2.1..W2.3)
// ============================================================================

test("FM-W2.1: crestTarget resolves CloudFront direct URL + /api/crest fallback and useCrestColours delegates to it", async () => {
  const { crestTarget } = await import("../dashboard/frontend/src/services/crest-loader.js");
  assert.deepEqual(crestTarget(CLOUDFRONT_CREST), {
    direct: CLOUDFRONT_CREST,
    fallback: CREST_FALLBACK,
  });
  for (const bad of [
    "",
    null,
    undefined,
    "https://evil.example/data/sources/v2/images/" + HASH + ".webp",
    CLOUDFRONT_CREST + "?x=1",
    "https://dngp6kh9jx2bl.cloudfront.net/api/read/home",
  ]) {
    assert.equal(crestTarget(bad), null, String(bad));
  }

  const hookSrc = readFrontend("src/hooks/useCrestColours.js");
  assert.match(hookSrc, /crest-loader\.js/, "useCrestColours must delegate to crest-loader.js");
  assert.doesNotMatch(
    hookSrc,
    /["']\/api\/crest["']\s*\+/,
    "useCrestColours must not unconditionally rewrite CloudFront URLs to /api/crest",
  );
});

test("FM-W2.1: direct CloudFront CORS image sets crossOrigin before src and makes zero /api/crest or fetch calls", async () => {
  const { loadCrestColours } = await import("../dashboard/frontend/src/services/crest-loader.js");
  const red = makeSolidRgba(200, 16, 46);
  const { FakeImage, created } = makeFakeImageClass({
    behavior: (img) => img.onload?.(),
  });
  const fetches = [];
  const doc = makeFakeDocument({ onGetImageData: () => red });

  const colours = await loadCrestColours(CLOUDFRONT_CREST, {
    ImageImpl: FakeImage,
    documentImpl: doc,
    fetchImpl: async (url) => {
      fetches.push(url);
      throw new Error("should not fetch on happy path");
    },
  });

  assert.equal(created.length, 1);
  assert.equal(created[0].src, CLOUDFRONT_CREST);
  assert.equal(created[0].crossOriginAtSrcSet, "anonymous");
  assert.equal(created[0].referrerPolicyAtSrcSet, "no-referrer");
  assert.equal(fetches.length, 0);
  assert.equal(colours.length, 1);
  assert.ok(colours[0].h >= 345 || colours[0].h <= 5);
});

test("FM-W2.1: readable monochrome crest returns [] without triggering CORS fetch or /api/crest fallback", async () => {
  const { loadCrestColours } = await import("../dashboard/frontend/src/services/crest-loader.js");
  const white = makeSolidRgba(255, 255, 255);
  const { FakeImage, created } = makeFakeImageClass({
    behavior: (img) => img.onload?.(),
  });
  let fetchCalls = 0;
  const doc = makeFakeDocument({ onGetImageData: () => white });

  const colours = await loadCrestColours(CLOUDFRONT_CREST, {
    ImageImpl: FakeImage,
    documentImpl: doc,
    fetchImpl: async () => {
      fetchCalls++;
      return new Response(null, { status: 500 });
    },
  });

  assert.deepEqual(colours, []);
  assert.equal(created.length, 1);
  assert.equal(fetchCalls, 0);
});

test("FM-W2.2: onerror on direct Image retries once via cache-safe CORS fetch + createImageBitmap and closes bitmap", async () => {
  const { loadCrestColours } = await import("../dashboard/frontend/src/services/crest-loader.js");
  const blue = makeSolidRgba(0, 65, 150);
  const { FakeImage, created } = makeFakeImageClass({
    behavior: (img) => img.onerror?.(),
  });
  const fetches = [];
  let closed = false;
  const fakeBitmap = {
    width: 48,
    height: 48,
    close() {
      closed = true;
    },
  };
  const doc = makeFakeDocument({
    onGetImageData: (drawn) => {
      assert.equal(drawn, fakeBitmap);
      return blue;
    },
  });

  const colours = await loadCrestColours(CLOUDFRONT_CREST, {
    ImageImpl: FakeImage,
    documentImpl: doc,
    fetchImpl: async (url, init) => {
      fetches.push({ url, init });
      return { ok: true, blob: async () => ({ type: "image/webp" }) };
    },
    createImageBitmapImpl: async () => fakeBitmap,
  });

  assert.equal(created.length, 1, "should not hit /api/crest when CORS fetch succeeds");
  assert.equal(fetches.length, 1);
  assert.equal(fetches[0].url, CLOUDFRONT_CREST);
  assert.equal(fetches[0].init.mode, "cors");
  assert.equal(fetches[0].init.credentials, "omit");
  assert.equal(fetches[0].init.cache, "reload");
  assert.equal(closed, true);
  assert.equal(colours.length, 1);
  assert.ok(colours[0].h > 200 && colours[0].h < 230);
});

test("FM-W2.2: canvas SecurityError retries via CORS fetch + blob URL fallback and always revokes object URL", async () => {
  const { loadCrestColours } = await import("../dashboard/frontend/src/services/crest-loader.js");
  const red = makeSolidRgba(200, 16, 46);
  const { FakeImage, created } = makeFakeImageClass({
    behavior: (img) => img.onload?.(),
  });
  const revoked = [];
  const doc = makeFakeDocument({
    onGetImageData: (drawn) => {
      if (drawn.src === CLOUDFRONT_CREST) {
        const err = new Error("Tainted canvases may not be exported");
        err.name = "SecurityError";
        throw err;
      }
      assert.equal(drawn.src, "blob:crest-test-1");
      return red;
    },
  });

  const colours = await loadCrestColours(CLOUDFRONT_CREST, {
    ImageImpl: FakeImage,
    documentImpl: doc,
    fetchImpl: async () => ({ ok: true, blob: async () => ({ size: 10 }) }),
    createImageBitmapImpl: async () => {
      throw new Error("bitmap unsupported");
    },
    URLImpl: {
      createObjectURL: () => "blob:crest-test-1",
      revokeObjectURL: (u) => revoked.push(u),
    },
  });

  assert.equal(created.length, 2);
  assert.equal(created[0].src, CLOUDFRONT_CREST);
  assert.equal(created[1].src, "blob:crest-test-1");
  assert.deepEqual(revoked, ["blob:crest-test-1"]);
  assert.equal(colours.length, 1);
  assert.ok(colours[0].h >= 345 || colours[0].h <= 5);
});

test("FM-W2.3: falls back to same-origin /api/crest when direct Image and CORS fetch fail, and returns [] if all fail", async () => {
  const { loadCrestColours } = await import("../dashboard/frontend/src/services/crest-loader.js");
  const orange = makeSolidRgba(240, 120, 20);
  const { FakeImage, created } = makeFakeImageClass({
    behavior: (img) => {
      if (img.src === CLOUDFRONT_CREST) img.onerror?.();
      else img.onload?.();
    },
  });
  const doc = makeFakeDocument({ onGetImageData: () => orange });

  const colours = await loadCrestColours(CLOUDFRONT_CREST, {
    ImageImpl: FakeImage,
    documentImpl: doc,
    fetchImpl: async () => {
      throw new TypeError("CORS blocked by proxy");
    },
  });

  assert.equal(created.length, 2);
  assert.equal(created[0].src, CLOUDFRONT_CREST);
  assert.equal(created[1].src, CREST_FALLBACK);
  assert.equal(created[1].crossOriginAtSrcSet, null, "same-origin fallback must not require CORS");
  assert.equal(colours.length, 1);
  assert.ok(colours[0].h >= 15 && colours[0].h <= 40);

  // Total failure resolves [] without throwing
  const { FakeImage: FailImage } = makeFakeImageClass({
    behavior: (img) => img.onerror?.(),
  });
  const empty = await loadCrestColours(CLOUDFRONT_CREST, {
    ImageImpl: FailImage,
    documentImpl: doc,
    fetchImpl: async () => ({ ok: false, status: 502 }),
  });
  assert.deepEqual(empty, []);
});

// ============================================================================
// Pillar 2 — Bounded Per-Session Neon JWT Cache (FM-W2.4..W2.8)
// ============================================================================

test("FM-W2.4: sessionCookieKey hashes only Neon session cookies via SHA-256 and returns null when absent", async () => {
  const { sessionCookieKey } = await import("../dashboard/frontend/src/server/session-jwt-cache.js");
  assert.equal(sessionCookieKey(null), null);
  assert.equal(sessionCookieKey(""), null);
  assert.equal(sessionCookieKey("vega.lang=fr; vega.home.v1=abc"), null);
  assert.equal(sessionCookieKey("__Secure-neon-auth.session_challenge=xyz"), null);
  assert.equal(sessionCookieKey("__Secure-neon-auth.session_token="), null);

  const rawSecret = "super-secret-session-token-user-A";
  const keyA1 = sessionCookieKey(`vega.lang=fr; __Secure-neon-auth.session_token=${rawSecret}`);
  const keyA2 = sessionCookieKey(`__Secure-neon-auth.session_token=${rawSecret}; vega.lang=en`);
  const keyB = sessionCookieKey(`__Secure-neon-auth.session_token=different-session-user-B`);

  assert.match(keyA1, /^[a-f0-9]{64}$/);
  assert.ok(!keyA1.includes(rawSecret));
  assert.equal(keyA1, keyA2, "unrelated cookie changes/order must preserve session key");
  assert.notEqual(keyA1, keyB, "distinct users must never share a cache key");

  // Chunked session cookies are included deterministically
  const chunk1 = sessionCookieKey("__Secure-neon-auth.session_token.0=p1; __Secure-neon-auth.session_token.1=p2");
  const chunk2 = sessionCookieKey("__Secure-neon-auth.session_token.1=p2; __Secure-neon-auth.session_token.0=p1");
  assert.match(chunk1, /^[a-f0-9]{64}$/);
  assert.equal(chunk1, chunk2);

  // Never log tokens or cookie hashes
  for (const rel of [
    "src/server/session-jwt-cache.js",
    "src/server/account-proxy.js",
    "src/server/neon-auth.js",
  ]) {
    assert.doesNotMatch(readFrontend(rel), /\bconsole\.(log|info|warn|error|debug)\b/, rel);
  }
});

test("FM-W2.5: strict JWT exp decoding and TTL strictly bounded by min(exp - 30s, 300s)", async () => {
  const { createSessionJwtCache, decodeJwtExpMs } = await import(
    "../dashboard/frontend/src/server/session-jwt-cache.js"
  );
  let now = 1_700_000_000_000;
  const cache = createSessionJwtCache({ now: () => now });
  const cookie = "__Secure-neon-auth.session_token=tok_ttl";

  for (const bad of [
    "",
    "not-a-jwt",
    "a.b",
    "a.b.c.d",
    "a.!!!.c",
    makeJwt({ sub: "user-1" }),
    makeJwt({ sub: "user-1", exp: "9999999999" }),
    makeJwt({ sub: "user-1", exp: 0 }),
    makeJwt({ sub: "user-1", exp: -10 }),
    "eyJhbGciOiJFZERTQSJ9.W10.c2ln",
  ]) {
    assert.equal(decodeJwtExpMs(bad), null, String(bad));
    assert.equal(cache.set(cookie, bad), false, String(bad));
  }
  assert.equal(cache.size, 0);

  // Already expired or within 30s skew -> never cached
  const expPast = makeJwt({ sub: "u", exp: Math.floor(now / 1000) - 5 });
  const expWithinSkew = makeJwt({ sub: "u", exp: Math.floor(now / 1000) + 30 });
  assert.equal(cache.set(cookie, expPast), false);
  assert.equal(cache.set(cookie, expWithinSkew), false);
  assert.equal(cache.size, 0);

  // Short-lived JWT (exp = now + 90s) -> cached until now + 60s (exp - 30s)
  const shortJwt = makeJwt({ sub: "u", exp: Math.floor(now / 1000) + 90 });
  assert.equal(cache.set(cookie, shortJwt), true);
  now += 59_999;
  assert.equal(cache.get(cookie), shortJwt);
  now += 1;
  assert.equal(cache.get(cookie), null, "must expire at exp - 30s");
  assert.equal(cache.size, 0);

  // Long-lived JWT (exp = now + 3600s) -> strictly capped at 300s
  const longJwt = makeJwt({ sub: "u", exp: Math.floor(now / 1000) + 3600 });
  assert.equal(cache.set(cookie, longJwt), true);
  now += 299_999;
  assert.equal(cache.get(cookie), longJwt);
  now += 1;
  assert.equal(cache.get(cookie), null, "must cap TTL at 300s");
  assert.equal(cache.size, 0);
});

test("FM-W2.6: bounded LRU eviction keeps hot entries and enforces maxEntries ceiling", async () => {
  const { createSessionJwtCache } = await import(
    "../dashboard/frontend/src/server/session-jwt-cache.js"
  );
  const now = 1_700_000_000_000;
  const cache = createSessionJwtCache({ maxEntries: 3, now: () => now });
  const jwt = (sub) => makeJwt({ sub, exp: Math.floor(now / 1000) + 600 });
  const c = (id) => `__Secure-neon-auth.session_token=${id}`;

  cache.set(c("A"), jwt("A"));
  cache.set(c("B"), jwt("B"));
  cache.set(c("C"), jwt("C"));
  assert.equal(cache.size, 3);

  // Touch A so B becomes least recently used
  assert.equal(cache.get(c("A")), jwt("A"));

  cache.set(c("D"), jwt("D"));
  assert.equal(cache.size, 3);
  assert.equal(cache.get(c("B")), null, "LRU entry B must be evicted");
  assert.equal(cache.get(c("A")), jwt("A"));
  assert.equal(cache.get(c("C")), jwt("C"));
  assert.equal(cache.get(c("D")), jwt("D"));
});

test("FM-W2.4 & FM-W2.7: handleAccountRequest caches per user, isolates sessions, and retries once on cached 401", async () => {
  const { createSessionJwtCache } = await import(
    "../dashboard/frontend/src/server/session-jwt-cache.js"
  );
  const now = 1_700_000_000_000;
  const tokenCache = createSessionJwtCache({ now: () => now });
  const cookieA = "__Secure-neon-auth.session_token=session-A";
  const cookieB = "__Secure-neon-auth.session_token=session-B";
  const jwtA1 = makeJwt({ sub: "user-A", v: 1, exp: Math.floor(now / 1000) + 600 });
  const jwtA2 = makeJwt({ sub: "user-A", v: 2, exp: Math.floor(now / 1000) + 600 });
  const jwtB1 = makeJwt({ sub: "user-B", v: 1, exp: Math.floor(now / 1000) + 600 });

  let tokenCalls = 0;
  let nextToken = jwtA1;
  const upstreamCalls = [];
  let rejectToken = null;

  const callProxy = (method, pathName, { cookie, body, ifMatch } = {}) => {
    const headers = {};
    if (method !== "GET") Object.assign(headers, SAME_ORIGIN);
    if (cookie) headers.cookie = cookie;
    if (ifMatch) headers["if-match"] = ifMatch;
    return handleAccountRequest(new Request(`${SITE}${pathName}`, { method, headers, body }), {
      features: { auth: true, sync: true },
      upstream: UPSTREAM,
      tokenCache,
      getToken: async () => {
        tokenCalls++;
        return { token: nextToken };
      },
      fetch: async (url, init) => {
        const sent = new Headers(init.headers).get("x-vega-session");
        upstreamCalls.push({
          url,
          method: init.method,
          sent,
          body: init.body,
          ifMatch: new Headers(init.headers).get("if-match"),
        });
        if (rejectToken && sent === rejectToken) {
          return new Response(
            JSON.stringify({ ok: false, error: { code: "SESSION_REQUIRED", message: "expired", retry: false } }),
            { status: 401, headers: { "content-type": "application/json" } },
          );
        }
        return new Response(JSON.stringify({ ok: true }), {
          status: 200,
          headers: { "content-type": "application/json" },
        });
      },
    });
  };

  // 1. Cold call for User A populates cache (1 getToken call)
  assert.equal((await callProxy("GET", "/api/account/preferences", { cookie: cookieA })).status, 200);
  assert.equal(tokenCalls, 1);

  // 2. Second call for User A hits cache (still 1 getToken call!)
  assert.equal((await callProxy("GET", "/api/account/preferences", { cookie: cookieA })).status, 200);
  assert.equal(tokenCalls, 1);
  assert.equal(upstreamCalls[1].sent, jwtA1);

  // 3. Call for User B NEVER reuses User A's JWT
  nextToken = jwtB1;
  assert.equal((await callProxy("GET", "/api/account/preferences", { cookie: cookieB })).status, 200);
  assert.equal(tokenCalls, 2);
  assert.equal(upstreamCalls[2].sent, jwtB1);

  // 4. Call with NO session cookie NEVER caches or reuses any cached JWT
  nextToken = jwtA1;
  assert.equal((await callProxy("GET", "/api/account/preferences")).status, 200);
  assert.equal(tokenCalls, 3);
  assert.equal((await callProxy("GET", "/api/account/preferences")).status, 200);
  assert.equal(tokenCalls, 4);

  // 5. Upstream 401 on cached jwtA1 triggers immediate eviction + 1 fresh retry preserving PUT body & If-Match
  rejectToken = jwtA1;
  nextToken = jwtA2;
  const putBody = JSON.stringify({ v: 1, theme: "dark" });
  const retried = await callProxy("PUT", "/api/account/preferences", {
    cookie: cookieA,
    body: putBody,
    ifMatch: "7",
  });
  assert.equal(retried.status, 200);
  assert.equal(tokenCalls, 5, "should fetch exactly 1 fresh token on cached 401");
  const lastTwo = upstreamCalls.slice(-2);
  assert.equal(lastTwo[0].sent, jwtA1);
  assert.equal(lastTwo[1].sent, jwtA2);
  assert.equal(lastTwo[1].body, putBody);
  assert.equal(lastTwo[1].ifMatch, "7");

  // 6. Subsequent call for User A hits refreshed jwtA2 cache (0 new getToken calls)
  assert.equal((await callProxy("GET", "/api/account/preferences", { cookie: cookieA })).status, 200);
  assert.equal(tokenCalls, 5);
  assert.equal(upstreamCalls.at(-1).sent, jwtA2);

  // 7. If BOTH cached token and fresh retry return 401, stop after 1 retry and do NOT cache rejected token
  const jwtA3 = makeJwt({ sub: "user-A", v: 3, exp: Math.floor(now / 1000) + 600 });
  const always401 = await handleAccountRequest(
    new Request(`${SITE}/api/account/preferences`, { method: "GET", headers: { cookie: cookieA } }),
    {
      features: { auth: true, sync: true },
      upstream: UPSTREAM,
      tokenCache,
      getToken: async () => {
        tokenCalls++;
        return { token: jwtA3 };
      },
      fetch: async () =>
        new Response(
          JSON.stringify({ ok: false, error: { code: "SESSION_REQUIRED", message: "revoked", retry: false } }),
          { status: 401, headers: { "content-type": "application/json" } },
        ),
    },
  );
  assert.equal(always401.status, 401);
  assert.equal(tokenCalls, 6, "must retry at most once");
  assert.equal(tokenCache.get(cookieA), null, "rejected fresh token must not stay cached");

  // 8. If fresh getToken during 401 retry reports missing session, return 401 SESSION_REQUIRED without 2nd upstream call
  tokenCache.set(cookieA, jwtA2);
  let retryUpstreamCount = 0;
  const missingOnRetry = await handleAccountRequest(
    new Request(`${SITE}/api/account/preferences`, { method: "GET", headers: { cookie: cookieA } }),
    {
      features: { auth: true, sync: true },
      upstream: UPSTREAM,
      tokenCache,
      getToken: async () => ({ error: "missing" }),
      fetch: async () => {
        retryUpstreamCount++;
        return new Response(
          JSON.stringify({ ok: false, error: { code: "SESSION_REQUIRED", message: "expired", retry: false } }),
          { status: 401, headers: { "content-type": "application/json" } },
        );
      },
    },
  );
  assert.equal(missingOnRetry.status, 401);
  assert.equal((await missingOnRetry.json()).error.code, "SESSION_REQUIRED");
  assert.equal(retryUpstreamCount, 1, "must not call upstream again when fresh getToken reports missing");
});

test("FM-W2.8: erasure (DELETE /api/account), 410, sign-out auth routes, and concurrent in-flight races evict cleanly", async () => {
  const {
    createSessionJwtCache,
    evictSessionForAuthRequest,
    shouldEvictAuthRequest,
  } = await import("../dashboard/frontend/src/server/session-jwt-cache.js");
  const now = 1_700_000_000_000;
  const tokenCache = createSessionJwtCache({ now: () => now });
  const cookieA = "__Secure-neon-auth.session_token=erase-user-A";
  const cookieB = "__Secure-neon-auth.session_token=other-user-B";
  const jwtA = makeJwt({ sub: "A", exp: Math.floor(now / 1000) + 600 });
  const jwtB = makeJwt({ sub: "B", exp: Math.floor(now / 1000) + 600 });

  tokenCache.set(cookieA, jwtA);
  tokenCache.set(cookieB, jwtB);

  // DELETE /api/account evicts User A's cached JWT without affecting User B
  const delRes = await handleAccountRequest(
    new Request(`${SITE}/api/account`, {
      method: "DELETE",
      headers: { ...SAME_ORIGIN, cookie: cookieA },
    }),
    {
      features: { auth: true, sync: true },
      upstream: UPSTREAM,
      tokenCache,
      getToken: async () => {
        throw new Error("should use cached token for the DELETE itself");
      },
      fetch: async () =>
        new Response(JSON.stringify({ ok: true }), {
          status: 200,
          headers: { "content-type": "application/json" },
        }),
    },
  );
  assert.equal(delRes.status, 200);
  assert.equal(tokenCache.get(cookieA), null, "DELETE /api/account must evict User A cache");
  assert.equal(tokenCache.get(cookieB), jwtB, "User B cache must remain untouched");

  // Upstream 410 ACCOUNT_ERASED also evicts cached JWT
  tokenCache.set(cookieA, jwtA);
  const goneRes = await handleAccountRequest(
    new Request(`${SITE}/api/account/preferences`, { method: "GET", headers: { cookie: cookieA } }),
    {
      features: { auth: true, sync: true },
      upstream: UPSTREAM,
      tokenCache,
      getToken: async () => {
        throw new Error("should use cached token before 410");
      },
      fetch: async () =>
        new Response(
          JSON.stringify({ ok: false, error: { code: "ACCOUNT_ERASED", message: "erased", retry: false } }),
          { status: 410, headers: { "content-type": "application/json" } },
        ),
    },
  );
  assert.equal(goneRes.status, 410);
  assert.equal(tokenCache.get(cookieA), null, "upstream 410 must evict cached JWT");

  // Auth sign-out & Set-Cookie rotation eviction helpers
  tokenCache.set(cookieA, jwtA);
  const signOutReq = new Request(`${SITE}/api/auth/sign-out`, {
    method: "POST",
    headers: { cookie: cookieA },
  });
  assert.equal(shouldEvictAuthRequest(signOutReq), true);
  assert.equal(shouldEvictAuthRequest(new Request(`${SITE}/api/auth/get-session`, { method: "GET" })), false);
  evictSessionForAuthRequest(signOutReq, null, tokenCache);
  assert.equal(tokenCache.get(cookieA), null, "POST /api/auth/sign-out must evict User A");
  assert.equal(tokenCache.get(cookieB), jwtB);

  // Any auth response clearing/rotating neon-auth.session_token via Set-Cookie also evicts
  tokenCache.set(cookieA, jwtA);
  const rotateRes = new Response(null, {
    status: 200,
    headers: { "set-cookie": "__Secure-neon-auth.session_token=; Path=/; Max-Age=0" },
  });
  evictSessionForAuthRequest(
    new Request(`${SITE}/api/auth/custom-endpoint`, { method: "POST", headers: { cookie: cookieA } }),
    rotateRes,
    tokenCache,
  );
  assert.equal(tokenCache.get(cookieA), null);

  // Concurrent cold requests from same session share 1 getToken() call
  let sharedCalls = 0;
  let releaseFetch;
  const gate = new Promise((r) => {
    releaseFetch = r;
  });
  const p1 = tokenCache.resolve(cookieA, async () => {
    sharedCalls++;
    await gate;
    return { token: jwtA };
  });
  const p2 = tokenCache.resolve(cookieA, async () => {
    sharedCalls++;
    return { token: jwtA };
  });
  releaseFetch();
  const [r1, r2] = await Promise.all([p1, p2]);
  assert.equal(sharedCalls, 1, "same-session concurrent requests must share 1 Neon token fetch");
  assert.equal(r1.token, jwtA);
  assert.equal(r2.token, jwtA);

  // Eviction while an in-flight token fetch is pending must NEVER resurrect the signed-out token
  tokenCache.evict(cookieA);
  let releaseRace;
  const raceGate = new Promise((r) => {
    releaseRace = r;
  });
  const pending = tokenCache.resolve(cookieA, async () => {
    await raceGate;
    return { token: jwtA };
  });
  tokenCache.evict(cookieA);
  releaseRace();
  await pending;
  assert.equal(tokenCache.get(cookieA), null, "in-flight fetch started before eviction must not repopulate cache");

  // Verify app/api/auth/[...path]/route.js wires eviction
  const authRouteSrc = readFrontend("app/api/auth/[...path]/route.js");
  assert.match(authRouteSrc, /evictSessionForAuthRequest/);
});

test("FM-W2.8: concurrent evict/clear mid-401-retry never resurrects JWT while unrelated user eviction keeps commit intact", async () => {
  const { createSessionJwtCache } = await import(
    "../dashboard/frontend/src/server/session-jwt-cache.js"
  );
  const now = 1_700_000_000_000;
  const tokenCache = createSessionJwtCache({ now: () => now });
  const cookieA = "__Secure-neon-auth.session_token=race-401-user-A";
  const cookieB = "__Secure-neon-auth.session_token=race-401-user-B";
  const jwtOld = makeJwt({ sub: "A", v: 1, exp: Math.floor(now / 1000) + 600 });
  const jwtFresh = makeJwt({ sub: "A", v: 2, exp: Math.floor(now / 1000) + 600 });
  const jwtB = makeJwt({ sub: "B", v: 1, exp: Math.floor(now / 1000) + 600 });

  // Case A: sign-out/evict fires while fresh getToken() is in flight during a 401 retry
  tokenCache.set(cookieA, jwtOld);
  tokenCache.set(cookieB, jwtB);
  const resMidToken = await handleAccountRequest(
    new Request(`${SITE}/api/account/preferences`, { method: "GET", headers: { cookie: cookieA } }),
    {
      features: { auth: true, sync: true },
      upstream: UPSTREAM,
      tokenCache,
      getToken: async () => {
        tokenCache.evict(cookieA); // concurrent sign-out / erasure mid-getToken
        return { token: jwtFresh };
      },
      fetch: async (_url, init) => {
        const sent = new Headers(init.headers).get("x-vega-session");
        return new Response(JSON.stringify({ ok: sent === jwtFresh }), {
          status: sent === jwtOld ? 401 : 200,
          headers: { "content-type": "application/json" },
        });
      },
    },
  );
  assert.equal(resMidToken.status, 200);
  assert.equal(tokenCache.get(cookieA), null, "evict during 401-retry getToken must not resurrect JWT");
  assert.equal(tokenCache.get(cookieB), jwtB);

  // Case B: sign-out/evict fires while retry forwardUpstream() is in flight (after fresh getToken resolved)
  tokenCache.set(cookieA, jwtOld);
  const resMidUpstream = await handleAccountRequest(
    new Request(`${SITE}/api/account/preferences`, { method: "GET", headers: { cookie: cookieA } }),
    {
      features: { auth: true, sync: true },
      upstream: UPSTREAM,
      tokenCache,
      getToken: async () => ({ token: jwtFresh }),
      fetch: async (_url, init) => {
        const sent = new Headers(init.headers).get("x-vega-session");
        if (sent === jwtOld) {
          return new Response(JSON.stringify({ ok: false, error: { code: "SESSION_REQUIRED", message: "x", retry: false } }), {
            status: 401,
            headers: { "content-type": "application/json" },
          });
        }
        // Concurrent sign-out arrives while AWS account-front processes the retry
        tokenCache.evict(cookieA);
        return new Response(JSON.stringify({ ok: true }), {
          status: 200,
          headers: { "content-type": "application/json" },
        });
      },
    },
  );
  assert.equal(resMidUpstream.status, 200);
  assert.equal(tokenCache.get(cookieA), null, "evict during 401-retry upstream fetch must not resurrect JWT");

  // Case C: cache.clear() mid-401-retry also prevents resurrection
  tokenCache.set(cookieA, jwtOld);
  const resMidClear = await handleAccountRequest(
    new Request(`${SITE}/api/account/preferences`, { method: "GET", headers: { cookie: cookieA } }),
    {
      features: { auth: true, sync: true },
      upstream: UPSTREAM,
      tokenCache,
      getToken: async () => {
        tokenCache.clear();
        return { token: jwtFresh };
      },
      fetch: async (_url, init) => {
        const sent = new Headers(init.headers).get("x-vega-session");
        return new Response(JSON.stringify({ ok: sent === jwtFresh }), {
          status: sent === jwtOld ? 401 : 200,
          headers: { "content-type": "application/json" },
        });
      },
    },
  );
  assert.equal(resMidClear.status, 200);
  assert.equal(tokenCache.get(cookieA), null, "clear() during 401-retry must not resurrect JWT");

  // Case D: evicting an unrelated user B mid-401-retry does NOT block committing user A's refreshed JWT
  tokenCache.set(cookieA, jwtOld);
  tokenCache.set(cookieB, jwtB);
  const resOtherUser = await handleAccountRequest(
    new Request(`${SITE}/api/account/preferences`, { method: "GET", headers: { cookie: cookieA } }),
    {
      features: { auth: true, sync: true },
      upstream: UPSTREAM,
      tokenCache,
      getToken: async () => {
        tokenCache.evict(cookieB);
        return { token: jwtFresh };
      },
      fetch: async (_url, init) => {
        const sent = new Headers(init.headers).get("x-vega-session");
        return new Response(JSON.stringify({ ok: sent === jwtFresh }), {
          status: sent === jwtOld ? 401 : 200,
          headers: { "content-type": "application/json" },
        });
      },
    },
  );
  assert.equal(resOtherUser.status, 200);
  assert.equal(tokenCache.get(cookieA), jwtFresh, "unrelated user eviction must not block user A commit");
  assert.equal(tokenCache.get(cookieB), null);
});

// ============================================================================
// Pillar 3 — Warm `/` & Header Logo Default-Cookie ISR Routing (FM-W2.9)
// ============================================================================

test("FM-W2.9: proxy.js routes default-state vega.home.v1 and Header Logo focus=europe to shared ISR home segment", async () => {
  const { compile } = await import("./support/render-component.mjs");
  const i18nConfig = await import("../dashboard/frontend/src/i18n/config.js");
  const homePrefs = await import("../dashboard/frontend/src/services/home-bootstrap-preferences.js");
  const NextResponseMock = {
    next: () => ({ headers: new Headers(), cookies: { set: () => {} } }),
    redirect: (url, status = 307) => ({
      status,
      headers: new Headers({ location: String(url) }),
      cookies: { set: () => {} },
    }),
    rewrite: (url) => ({
      status: 200,
      headers: new Headers({ "x-middleware-rewrite": String(url) }),
      cookies: { set: () => {} },
    }),
  };
  const { proxy } = await compile("../proxy.js", {
    "next/server": { NextResponse: NextResponseMock },
    "./src/i18n/config.js": i18nConfig,
    "./src/services/home-bootstrap-preferences.js": homePrefs,
  });

  const makeReq = (rawUrl, { headers = {}, cookies = {} } = {}) => {
    const nextUrl = new URL(rawUrl);
    nextUrl.clone = () => new URL(nextUrl.href);
    return {
      url: rawUrl,
      nextUrl,
      headers: new Headers(headers),
      cookies: { get: (k) => (cookies[k] ? { value: cookies[k] } : undefined) },
    };
  };

  const defaultCookie = encodeHomeState({
    preferences: {
      focus: "europe",
      defaultSeason: "",
      favoriteLeagueIds: [],
      onboardingComplete: false,
      homeCountry: "",
    },
    season: "2026/2027",
    personalTeams: [],
    personalPlayers: [],
  });

  // Warm `/` reload with default vega.home.v1 cookie hits ISR (NOT home-dynamic!)
  const warmHome = proxy(
    makeReq(`${SITE}/`, {
      headers: { "x-vercel-ip-country": "FR" },
      cookies: { [HOME_STATE_COOKIE]: defaultCookie, "vega.lang": "fr" },
    }),
  );
  const warmTarget = new URL(warmHome.headers.get("x-middleware-rewrite")).pathname;
  assert.equal(warmTarget, "/loc/fr/home/FR~_~2026-2027");

  // Header Logo `/?season=2026%2F2027&focus=europe` with default cookie shares the EXACT SAME ISR key
  const logoWithCookie = proxy(
    makeReq(`${SITE}/?season=2026%2F2027&focus=europe`, {
      headers: { "x-vercel-ip-country": "FR", rsc: "1" },
      cookies: { [HOME_STATE_COOKIE]: defaultCookie, "vega.lang": "fr" },
    }),
  );
  const logoTarget = new URL(logoWithCookie.headers.get("x-middleware-rewrite")).pathname;
  assert.equal(logoTarget, warmTarget);

  // Explicit URL ?season overrides cookie season on ISR
  const explicitSeason = proxy(
    makeReq(`${SITE}/?season=2025%2F2026&focus=europe`, {
      headers: { "x-vercel-ip-country": "FR" },
      cookies: { [HOME_STATE_COOKIE]: defaultCookie, "vega.lang": "fr" },
    }),
  );
  assert.equal(
    new URL(explicitSeason.headers.get("x-middleware-rewrite")).pathname,
    "/loc/fr/home/FR~_~2025-2026",
  );

  // Explicit ?focus=all keeps all in ISR segment
  const explicitAll = proxy(
    makeReq(`${SITE}/?season=2026%2F2027&focus=all`, {
      headers: { "x-vercel-ip-country": "FR" },
      cookies: { [HOME_STATE_COOKIE]: defaultCookie, "vega.lang": "fr" },
    }),
  );
  assert.equal(
    new URL(explicitAll.headers.get("x-middleware-rewrite")).pathname,
    "/loc/fr/home/FR~all~2026-2027",
  );

  // Any real personalization MUST stay on /home-dynamic
  const personalizedCases = [
    encodeHomeState({ preferences: { focus: "europe", favoriteLeagueIds: ["l_000001"] }, season: "2026/2027" }),
    encodeHomeState({ preferences: { focus: "europe" }, personalTeams: ["t_000001"], season: "2026/2027" }),
    encodeHomeState({ preferences: { focus: "europe" }, personalPlayers: ["p_000001"], season: "2026/2027" }),
    encodeHomeState({ preferences: { focus: "europe", homeCountry: "BRA" }, season: "2026/2027" }),
    encodeHomeState({ preferences: { focus: "europe", homeCountry: "none" }, season: "2026/2027" }),
    encodeHomeState({ preferences: { focus: "europe", defaultSeason: "2025/2026" }, season: "2025/2026" }),
    encodeHomeState({ preferences: { focus: "all", onboardingComplete: false }, season: "2026/2027" }),
    encodeHomeState({ preferences: { focus: "europe", onboardingComplete: true }, season: "2026/2027" }),
    encodeHomeState({ preferences: { focus: "europe" }, season: "2026" }),
    encodeURIComponent(JSON.stringify({ v: 1, clientOnly: true })),
    "%malformed-cookie",
  ];
  for (const rawCookie of personalizedCases) {
    const res = proxy(
      makeReq(`${SITE}/`, {
        headers: { "x-vercel-ip-country": "FR" },
        cookies: { [HOME_STATE_COOKIE]: rawCookie, "vega.lang": "fr" },
      }),
    );
    assert.equal(
      new URL(res.headers.get("x-middleware-rewrite")).pathname,
      "/loc/fr/home-dynamic",
      `personalized cookie must stay dynamic: ${rawCookie}`,
    );
  }
});
