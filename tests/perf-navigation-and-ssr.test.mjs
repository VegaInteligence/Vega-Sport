import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { compile } from "./support/render-component.mjs";
import * as i18nConfig from "../dashboard/frontend/src/i18n/config.js";
import * as homePrefs from "../dashboard/frontend/src/services/home-bootstrap-preferences.js";
import { runWithDeadline } from "../dashboard/frontend/src/server/bootstrap-deadline.js";
import {
  routePrefetchTarget,
  matchIntent,
  prefetchMatch,
} from "../dashboard/frontend/src/services/navigation-prefetch.js";
import { publicPathname } from "../dashboard/frontend/src/services/route-data.js";

const ROOT = fileURLToPath(new URL("../", import.meta.url));
const SITE = "https://vegasport.vercel.app";

async function loadProxy() {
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
  return proxy;
}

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

test("PERF-NAV-1: proxy routes RSC soft-nav to static shells while keeping cold HTML on full SSR/ISR", async () => {
  const proxy = await loadProxy();

  const cases = [
    ["/", "/loc/fr/home-shell", "/loc/fr/home/FR"],
    ["/joueurs?id=p_2e0FPo", "/loc/fr/joueurs/s", "/loc/fr/joueurs/e/p_2e0FPo"],
    ["/clubs?id=t_32jSEF", "/loc/fr/clubs/s", "/loc/fr/clubs/e/t_32jSEF"],
    ["/matchs?id=m_0SaNeC", "/loc/fr/matchs/s", "/loc/fr/matchs/e/m_0SaNeC"],
  ];

  for (const [urlPath, expectedRsc, expectedCold] of cases) {
    const rscRes = proxy(
      makeReq(`${SITE}${urlPath}`, {
        headers: { "x-vercel-ip-country": "FR", rsc: "1" },
        cookies: { "vega.lang": "fr" },
      }),
    );
    assert.equal(
      new URL(rscRes.headers.get("x-middleware-rewrite")).pathname,
      expectedRsc,
      `RSC soft-nav for ${urlPath} must hit static shell ${expectedRsc}`,
    );

    const coldRes = proxy(
      makeReq(`${SITE}${urlPath}`, {
        headers: { "x-vercel-ip-country": "FR" },
        cookies: { "vega.lang": "fr" },
      }),
    );
    assert.equal(
      new URL(coldRes.headers.get("x-middleware-rewrite")).pathname,
      expectedCold,
      `Cold HTML for ${urlPath} must stay on SSR/ISR ${expectedCold}`,
    );
  }

  // External direct visits to internal /loc/.../home-shell or /s redirect back to public URLs.
  const redirHome = proxy(makeReq(`${SITE}/loc/fr/home-shell`));
  assert.equal(redirHome.status, 307);
  assert.equal(new URL(redirHome.headers.get("location")).pathname, "/");

  const redirEntity = proxy(makeReq(`${SITE}/loc/fr/joueurs/s?id=p_2e0FPo`));
  assert.equal(redirEntity.status, 307);
  assert.equal(new URL(redirEntity.headers.get("location")).pathname, "/joueurs");

  // publicPathname strips internal soft-nav shell suffixes cleanly.
  assert.equal(publicPathname("/loc/fr/home-shell"), "/");
  assert.equal(publicPathname("/loc/fr/joueurs/s"), "/joueurs");
  assert.equal(publicPathname("/loc/fr/clubs/s"), "/clubs");
  assert.equal(publicPathname("/loc/fr/matchs/s"), "/matchs");
});

test("PERF-NAV-2: browserHomeBootstrapMatches treats onboarded default-europe users as compatible with shared ISR bootstrap", (t) => {
  const prevWindow = globalThis.window;
  const prevLocal = globalThis.localStorage;
  const prevSession = globalThis.sessionStorage;
  const store = new Map();
  const sStore = new Map();
  globalThis.window = { location: { search: "" } };
  globalThis.localStorage = { getItem: (k) => (store.has(k) ? store.get(k) : null) };
  globalThis.sessionStorage = { getItem: (k) => (sStore.has(k) ? sStore.get(k) : null) };
  t.after(() => {
    if (prevWindow === undefined) delete globalThis.window;
    else globalThis.window = prevWindow;
    if (prevLocal === undefined) delete globalThis.localStorage;
    else globalThis.localStorage = prevLocal;
    if (prevSession === undefined) delete globalThis.sessionStorage;
    else globalThis.sessionStorage = prevSession;
  });

  const manifest = { defaultSeason: "2026/2027" };
  const bootstrap = {
    season: "2026/2027",
    preferences: {
      focus: "europe",
      defaultSeason: "",
      favoriteLeagueIds: [],
      onboardingComplete: false,
      homeCountry: "",
    },
    personalTeams: [],
    personalPlayers: [],
  };

  store.set(
    "orion.preferences.v1",
    JSON.stringify({ focus: "europe", onboardingComplete: true }),
  );
  assert.equal(homePrefs.browserHomeBootstrapMatches(bootstrap, manifest, ""), true);

  // focus="all" still distinguishes onboardingComplete=true vs false.
  store.set(
    "orion.preferences.v1",
    JSON.stringify({ focus: "all", onboardingComplete: true }),
  );
  assert.equal(
    homePrefs.browserHomeBootstrapMatches(
      { ...bootstrap, preferences: { ...bootstrap.preferences, focus: "all", onboardingComplete: false } },
      manifest,
      "",
    ),
    false,
  );
});

test("PERF-SSR-1: runWithDeadline returns fallback within deadline even when work ignores AbortSignal", async () => {
  let aborted = false;
  const started = Date.now();
  const result = await runWithDeadline(
    (signal) =>
      new Promise(() => {
        signal.addEventListener("abort", () => {
          aborted = true;
        });
      }),
    40,
    { fallback: true },
  );
  const elapsed = Date.now() - started;
  assert.deepEqual(result, { fallback: true });
  assert.equal(aborted, true, "runWithDeadline must abort the signal on timeout");
  assert.ok(elapsed < 400, `expected fast deadline fallback, took ${elapsed}ms`);

  const fast = await runWithDeadline(async () => "ok", 500, "fallback");
  assert.equal(fast, "ok");
});

test("PERF-NAV-3: navigation-prefetch normalizes route targets and prefetches match summaries once", async () => {
  assert.equal(routePrefetchTarget("/joueurs?id=p_2e0FPo", `${SITE}/`), "/joueurs?id=p_2e0FPo");
  assert.equal(routePrefetchTarget("/joueurs?id=p_2e0FPo#stats", `${SITE}/`), "/joueurs?id=p_2e0FPo");
  assert.equal(routePrefetchTarget("/joueurs?id=p_2e0FPo", `${SITE}/joueurs?id=p_2e0FPo`), null);
  assert.equal(routePrefetchTarget("https://example.com/other", `${SITE}/`), null);
  assert.equal(routePrefetchTarget("/api/fixtures", `${SITE}/`), null);

  const football = { manifest: { storage: "aws-relational", publicationVersion: "1" } };
  const intent = matchIntent("/matchs?id=m_0SaNeC", `${SITE}/`, football);
  assert.equal(intent?.kind, "match");
  assert.equal(intent?.id, "m_0SaNeC");
  assert.equal(matchIntent("/matchs", `${SITE}/`, football), null);
  assert.equal(matchIntent("/matchs?id=bad", `${SITE}/`, football), null);

  const cache = new Map();
  const calls = [];
  const readJson = async (url) => {
    calls.push(url);
    return { data: { match: { id: "m_0SaNeC", status: "finished" } } };
  };
  const prime = async (key, loader) => {
    const val = await loader({});
    cache.set(key, val);
    return val;
  };
  const cached = (key) => cache.get(key);
  await prefetchMatch(intent, { prime, cached, readJson });
  await prefetchMatch(intent, { prime, cached, readJson });
  assert.deepEqual(calls, ["/api/matches/m_0SaNeC/summary"]);
});

test("PERF-EDGE-1: next.config.mjs adds edge API redirects and geolocation routes use Edge runtime", async () => {
  const savedOrigin = process.env.NEXT_PUBLIC_API_ORIGIN;
  process.env.NEXT_PUBLIC_API_ORIGIN = "https://dngp6kh9jx2bl.cloudfront.net";
  try {
    const mod = await import(`../dashboard/frontend/next.config.mjs?edgeTest=${Date.now()}`);
    const config = mod.default;
    const redirects = await config.redirects();
    const sources = new Set(redirects.map((r) => r.source));
    for (const expected of [
      "/api/dashboard/:path*",
      "/api/fixtures",
      "/api/fixtures/:path*",
      "/api/standings",
      "/api/matchdays",
      "/api/read/:path*",
      "/api/rankings/:path*",
      "/api/forecasts/:path*",
      "/api/matches/:path*",
      "/api/nations",
    ]) {
      assert.ok(sources.has(expected), `next.config.mjs must edge-redirect ${expected}`);
    }
    const sample = redirects.find((r) => r.source === "/api/fixtures");
    assert.equal(sample.destination, "https://dngp6kh9jx2bl.cloudfront.net/api/fixtures");
    assert.equal(sample.permanent, false);
  } finally {
    if (savedOrigin === undefined) delete process.env.NEXT_PUBLIC_API_ORIGIN;
    else process.env.NEXT_PUBLIC_API_ORIGIN = savedOrigin;
  }

  for (const rel of [
    "dashboard/frontend/app/api/consent-region/route.js",
    "dashboard/frontend/app/api/visitor-country/route.js",
  ]) {
    const src = fs.readFileSync(path.join(ROOT, rel), "utf8");
    assert.match(src, /export\s+const\s+runtime\s*=\s*["']edge["']/, `${rel} must run on Vercel Edge runtime`);
  }
});
