// Wave 2 Frontend & Server-Proxy Speed Optimizations tests.
// Written BEFORE implementation from docs/audits/2026-12-01/perf-wave2-frontend-failure-modes.md:
//  FM-W2.1..W2.3 Direct CloudFront CORS crest extraction, Chrome non-CORS warm-cache recovery, /api/crest fallback.
//  FM-W2.4..W2.7 Zero-TTL read-only per-session Neon token singleflight (SHA-256 key, 0 ms retention, mutation bypass, detachment).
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
// Pillar 2 — Zero-TTL Read-Only Per-Session Singleflight (FM-W2.4..W2.7)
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
  assert.notEqual(keyA1, keyB, "distinct users must never share a flight key");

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

test("FM-W2.5: zero post-settlement retention guarantees immediate cross-instance session revocation", async () => {
  const { createSessionTokenCoalescer } = await import(
    "../dashboard/frontend/src/server/session-jwt-cache.js"
  );
  const coalescer = createSessionTokenCoalescer();
  const cookieA = "__Secure-neon-auth.session_token=cross-instance-user-A";
  const validJwt = makeJwt({ sub: "user-A", exp: Math.floor(Date.now() / 1000) + 3600 });

  let tokenCalls = 0;
  let sessionRevokedOnAnotherInstance = false;
  let upstreamCalls = 0;

  const callGet = () =>
    handleAccountRequest(
      new Request(`${SITE}/api/account/preferences`, { method: "GET", headers: { cookie: cookieA } }),
      {
        features: { auth: true, sync: true },
        upstream: UPSTREAM,
        tokenCoalescer: coalescer,
        getToken: async () => {
          tokenCalls++;
          return sessionRevokedOnAnotherInstance ? { error: "missing" } : { token: validJwt };
        },
        fetch: async () => {
          upstreamCalls++;
          return new Response(JSON.stringify({ ok: true }), {
            status: 200,
            headers: { "content-type": "application/json" },
          });
        },
      },
    );

  // 1st sequential GET succeeds and immediately clears in-flight state (0 ms retention)
  assert.equal((await callGet()).status, 200);
  assert.equal(tokenCalls, 1);
  assert.equal(upstreamCalls, 1);
  assert.equal(coalescer.inflightSize, 0, "no JWT may remain stored after settlement");

  // 2nd sequential GET MUST perform a fresh authoritative Neon Auth check (zero TTL cache!)
  assert.equal((await callGet()).status, 200);
  assert.equal(tokenCalls, 2, "sequential GET must never reuse a previously settled JWT");
  assert.equal(upstreamCalls, 2);
  assert.equal(coalescer.inflightSize, 0);

  // Revocation on another serverless instance (no local evict() called!) takes effect immediately
  sessionRevokedOnAnotherInstance = true;
  const revoked = await callGet();
  assert.equal(revoked.status, 401);
  assert.equal((await revoked.json()).error.code, "SESSION_REQUIRED");
  assert.equal(tokenCalls, 3);
  assert.equal(upstreamCalls, 2, "revoked session must never reach AWS account-front");
});

test("FM-W2.6: mutations (POST/PUT/DELETE) always bypass singleflight coalescing even while a GET is in flight", async () => {
  const { createSessionTokenCoalescer } = await import(
    "../dashboard/frontend/src/server/session-jwt-cache.js"
  );
  const coalescer = createSessionTokenCoalescer();
  const cookieA = "__Secure-neon-auth.session_token=mutation-bypass-user-A";
  const jwtGet = makeJwt({ sub: "user-A", kind: "get", exp: Math.floor(Date.now() / 1000) + 600 });
  const jwtMut = makeJwt({ sub: "user-A", kind: "mut", exp: Math.floor(Date.now() / 1000) + 600 });

  let releaseGet;
  const getGate = new Promise((r) => {
    releaseGet = r;
  });
  let tokenCalls = 0;
  const sentTokens = [];

  const getReq = handleAccountRequest(
    new Request(`${SITE}/api/account/preferences`, { method: "GET", headers: { cookie: cookieA } }),
    {
      features: { auth: true, sync: true },
      upstream: UPSTREAM,
      tokenCoalescer: coalescer,
      getToken: async () => {
        tokenCalls++;
        await getGate;
        return { token: jwtGet };
      },
      fetch: async (_url, init) => {
        sentTokens.push({ method: init.method, token: new Headers(init.headers).get("x-vega-session") });
        return new Response(JSON.stringify({ ok: true }), {
          status: 200,
          headers: { "content-type": "application/json" },
        });
      },
    },
  );

  // Wait a microtask so GET registers its in-flight entry
  await Promise.resolve();
  assert.equal(coalescer.inflightSize, 1);

  // Concurrent POST and PUT with the EXACT SAME cookie must NOT join the in-flight GET
  const runMutation = (method, pathname, body) =>
    handleAccountRequest(
      new Request(`${SITE}${pathname}`, {
        method,
        headers: { ...SAME_ORIGIN, cookie: cookieA },
        body,
      }),
      {
        features: { auth: true, sync: true },
        upstream: UPSTREAM,
        tokenCoalescer: coalescer,
        getToken: async () => {
          tokenCalls++;
          return { token: jwtMut };
        },
        fetch: async (_url, init) => {
          sentTokens.push({ method: init.method, token: new Headers(init.headers).get("x-vega-session") });
          return new Response(JSON.stringify({ ok: true }), {
            status: 200,
            headers: { "content-type": "application/json" },
          });
        },
      },
    );

  const [postRes, putRes] = await Promise.all([
    runMutation("POST", "/api/account/session", "{}"),
    runMutation("PUT", "/api/account/preferences", JSON.stringify({ v: 1 })),
  ]);
  assert.equal(postRes.status, 200);
  assert.equal(putRes.status, 200);
  assert.equal(tokenCalls, 3, "in-flight GET + POST + PUT must make 3 independent getToken() calls");

  releaseGet();
  assert.equal((await getReq).status, 200);
  assert.equal(coalescer.inflightSize, 0);
  assert.deepEqual(
    sentTokens.map((x) => `${x.method}:${x.token === jwtMut ? "mut" : "get"}`).sort(),
    ["GET:get", "POST:mut", "PUT:mut"],
  );
});

test("FM-W2.7: concurrent same-session GETs coalesce onto 1 flight, isolate users/no-cookie, enforce cap, and detach on evict", async () => {
  const {
    createSessionTokenCoalescer,
    evictSessionForAuthRequest,
    shouldEvictAuthRequest,
  } = await import("../dashboard/frontend/src/server/session-jwt-cache.js");
  const coalescer = createSessionTokenCoalescer({ maxInflight: 2 });
  const cookieA = "__Secure-neon-auth.session_token=flight-user-A";
  const cookieB = "__Secure-neon-auth.session_token=flight-user-B";
  const cookieC = "__Secure-neon-auth.session_token=flight-user-C";
  const jwtA1 = makeJwt({ sub: "A", v: 1, exp: Math.floor(Date.now() / 1000) + 600 });
  const jwtA2 = makeJwt({ sub: "A", v: 2, exp: Math.floor(Date.now() / 1000) + 600 });
  const jwtB = makeJwt({ sub: "B", v: 1, exp: Math.floor(Date.now() / 1000) + 600 });
  const jwtC = makeJwt({ sub: "C", v: 1, exp: Math.floor(Date.now() / 1000) + 600 });

  // 1. Two concurrent GETs for User A share 1 Neon Auth call; User B & no-cookie stay strictly isolated
  let callsA = 0;
  let callsB = 0;
  let callsNoCookie = 0;
  let releaseAll;
  const gate = new Promise((r) => {
    releaseAll = r;
  });

  const makeGet = (pathname, cookie, onToken) =>
    handleAccountRequest(
      new Request(`${SITE}${pathname}`, { method: "GET", headers: cookie ? { cookie } : {} }),
      {
        features: { auth: true, sync: true },
        upstream: UPSTREAM,
        tokenCoalescer: coalescer,
        getToken: onToken,
        fetch: async (_url, init) =>
          new Response(JSON.stringify({ sent: new Headers(init.headers).get("x-vega-session") }), {
            status: 200,
            headers: { "content-type": "application/json" },
          }),
      },
    );

  const pA1 = makeGet("/api/account/preferences", cookieA, async () => {
    callsA++;
    await gate;
    return { token: jwtA1 };
  });
  const pA2 = makeGet("/api/account/export", cookieA, async () => {
    callsA++;
    return { token: jwtA1 };
  });
  const pB = makeGet("/api/account/preferences", cookieB, async () => {
    callsB++;
    await gate;
    return { token: jwtB };
  });
  // 3rd distinct session exceeds maxInflight=2 -> bypasses cleanly without growing map past cap
  const pC = makeGet("/api/account/preferences", cookieC, async () => {
    await gate;
    return { token: jwtC };
  });
  // No session cookie -> never coalesces
  const pNone1 = makeGet("/api/account/preferences", null, async () => {
    callsNoCookie++;
    await gate;
    return { token: jwtA1 };
  });
  const pNone2 = makeGet("/api/account/preferences", null, async () => {
    callsNoCookie++;
    await gate;
    return { token: jwtA1 };
  });

  await Promise.resolve();
  assert.equal(coalescer.inflightSize, 2, "inflight map must stay strictly bounded by maxInflight");

  releaseAll();
  const [rA1, rA2, rB, rC, rNone1, rNone2] = await Promise.all([pA1, pA2, pB, pC, pNone1, pNone2]);
  assert.equal(callsA, 1, "concurrent same-session GETs must coalesce onto 1 getToken() call");
  assert.equal(callsB, 1, "User B must never share User A's in-flight promise");
  assert.equal(callsNoCookie, 2, "requests without session cookie must never coalesce");
  assert.equal((await rA1.json()).sent, jwtA1);
  assert.equal((await rA2.json()).sent, jwtA1);
  assert.equal((await rB.json()).sent, jwtB);
  assert.equal((await rC.json()).sent, jwtC);
  assert.equal(rNone1.status, 200);
  assert.equal(rNone2.status, 200);
  assert.equal(coalescer.inflightSize, 0, "inflight map must be empty immediately after settlement");

  // 2. Sign-out / DELETE / Set-Cookie eviction detaches active in-flight GET for that user only
  let releaseFirst;
  const firstGate = new Promise((r) => {
    releaseFirst = r;
  });
  let secondGetCalls = 0;
  const firstFlight = coalescer.resolve(cookieA, async () => {
    await firstGate;
    return { token: jwtA1 };
  });
  let releaseB;
  const bGate = new Promise((r) => {
    releaseB = r;
  });
  const bFlight = coalescer.resolve(cookieB, async () => {
    await bGate;
    return { token: jwtB };
  });

  // POST /api/auth/sign-out for User A detaches User A's active flight without touching User B
  const signOutReq = new Request(`${SITE}/api/auth/sign-out`, {
    method: "POST",
    headers: { cookie: cookieA },
  });
  assert.equal(shouldEvictAuthRequest(signOutReq), true);
  assert.equal(shouldEvictAuthRequest(new Request(`${SITE}/api/auth/get-session`, { method: "GET" })), false);
  evictSessionForAuthRequest(signOutReq, null, coalescer);

  // Subsequent GET for User A arriving before firstFlight finishes MUST NOT join the detached pre-sign-out flight
  const secondFlight = coalescer.resolve(cookieA, async () => {
    secondGetCalls++;
    return { token: jwtA2 };
  });
  assert.equal((await secondFlight).token, jwtA2);
  assert.equal(secondGetCalls, 1);

  // Set-Cookie rotation also triggers eviction
  const rotateRes = new Response(null, {
    status: 200,
    headers: { "set-cookie": "__Secure-neon-auth.session_token=; Path=/; Max-Age=0" },
  });
  assert.equal(
    shouldEvictAuthRequest(
      new Request(`${SITE}/api/auth/custom`, { method: "POST", headers: { cookie: cookieB } }),
      rotateRes,
    ),
    true,
  );

  // DELETE /api/account also detaches active in-flight GET for that user
  let releaseDelGet;
  const delGetGate = new Promise((r) => {
    releaseDelGet = r;
  });
  const preDeleteGet = coalescer.resolve(cookieA, async () => {
    await delGetGate;
    return { token: jwtA1 };
  });
  assert.equal(coalescer.inflightSize, 2); // cookieB + cookieA
  const delRes = await handleAccountRequest(
    new Request(`${SITE}/api/account`, {
      method: "DELETE",
      headers: { ...SAME_ORIGIN, cookie: cookieA },
    }),
    {
      features: { auth: true, sync: true },
      upstream: UPSTREAM,
      tokenCoalescer: coalescer,
      getToken: async () => ({ token: jwtA2 }),
      fetch: async () =>
        new Response(JSON.stringify({ ok: true }), {
          status: 200,
          headers: { "content-type": "application/json" },
        }),
    },
  );
  assert.equal(delRes.status, 200);
  assert.equal(coalescer.inflightSize, 1, "DELETE /api/account must detach User A's flight while preserving User B's");

  releaseFirst();
  releaseB();
  releaseDelGet();
  await Promise.all([firstFlight, bFlight, preDeleteGet]);
  assert.equal(coalescer.inflightSize, 0);

  // Verify app/api/auth/[...path]/route.js wires eviction
  const authRouteSrc = readFrontend("app/api/auth/[...path]/route.js");
  assert.match(authRouteSrc, /evictSessionForAuthRequest/);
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

  // Cold document load of `/?season=2026%2F2027&focus=europe` with default cookie shares the EXACT SAME ISR key
  const logoWithCookie = proxy(
    makeReq(`${SITE}/?season=2026%2F2027&focus=europe`, {
      headers: { "x-vercel-ip-country": "FR" },
      cookies: { [HOME_STATE_COOKIE]: defaultCookie, "vega.lang": "fr" },
    }),
  );
  const logoTarget = new URL(logoWithCookie.headers.get("x-middleware-rewrite")).pathname;
  assert.equal(logoTarget, warmTarget);

  // Client soft-navigation (RSC: 1) routes to the static home-shell for instant navigation without cle1 blocking
  const softNavLogo = proxy(
    makeReq(`${SITE}/?season=2026%2F2027&focus=europe`, {
      headers: { "x-vercel-ip-country": "FR", rsc: "1" },
      cookies: { [HOME_STATE_COOKIE]: defaultCookie, "vega.lang": "fr" },
    }),
  );
  assert.equal(
    new URL(softNavLogo.headers.get("x-middleware-rewrite")).pathname,
    "/loc/fr/home-shell",
  );

  // Onboarded visitor with default European focus and no favourites STILL shares the ISR home key
  const onboardedDefaultCookie = encodeHomeState({
    preferences: { focus: "europe", onboardingComplete: true },
    season: "2026/2027",
  });
  const onboardedWarmHome = proxy(
    makeReq(`${SITE}/`, {
      headers: { "x-vercel-ip-country": "FR" },
      cookies: { [HOME_STATE_COOKIE]: onboardedDefaultCookie, "vega.lang": "fr" },
    }),
  );
  assert.equal(
    new URL(onboardedWarmHome.headers.get("x-middleware-rewrite")).pathname,
    warmTarget,
  );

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
    encodeHomeState({ preferences: { focus: "all", onboardingComplete: true }, season: "2026/2027" }),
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
