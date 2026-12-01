import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import nextConfig from "../dashboard/frontend/next.config.mjs";
import { prepareHomeBootstrap } from "../dashboard/frontend/src/server/home-bootstrap.js";
import { searchIdentities } from "../dashboard/frontend/src/services/global-search-client.js";
import { acceptanceTelemetryURLs } from "../dashboard/frontend/src/services/navigation-acceptance.js";
import { fetchVisitorCountry } from "../dashboard/frontend/src/services/visitor-country.js";

const FRONTEND = path.resolve("dashboard/frontend");
const read = (rel) => fs.readFileSync(path.join(FRONTEND, rel), "utf8");

test("SITE-SPEED-3: home-bootstrap uses Next Data Cache, <=2s shared budget, and versioned home/home-local without generation=", async () => {
  const src = read("src/server/home-bootstrap.js");
  assert.doesNotMatch(src, /cache:\s*"no-store"/, "home-bootstrap must use Next Data Cache instead of cache: no-store");
  assert.match(src, /revalidate:/, "home-bootstrap must set next.revalidate");
  assert.doesNotMatch(src, /AbortSignal\.timeout\(7000\)/, "timeout must be tightened from 7000ms to <=2000ms");

  const calls = [];
  const manifest = {
    storage: "aws-relational",
    defaultSeason: "2025/2026",
    retrievedAt: "2025-09-20T11:00:00Z",
    seasons: [{ id: "2025/2026", chunks: [{ id: "l_3FJFUl", meta: { startDate: "2025-08-01" } }] }],
    publication: { generation: 42 },
    capabilities: {
      compactReads: { home: true, "home-local": true },
      versionedReads: { home: true, "home-local": true },
      resolvedMedia: false,
    },
  };
  const fetcher = async (url) => {
    calls.push(url);
    if (url.startsWith("/api/dashboard/manifest")) return manifest;
    if (url.startsWith("/api/read/home-local")) return { data: { country: "FRA" }, meta: { generation: 41 } };
    return { data: { period: {} }, meta: { generation: 41 } };
  };
  const boot = await prepareHomeBootstrap(new URLSearchParams(), null, fetcher, Date.parse("2025-09-20T12:00:00Z"), { country: "FR" });
  assert.equal(boot.homeReady, true, "versioned SWR response from generation 41 must still seed bootstrap");
  const homeUrl = calls.find((u) => u.startsWith("/api/read/home?"));
  const localUrl = calls.find((u) => u.startsWith("/api/read/home-local?"));
  assert.ok(homeUrl && !homeUrl.includes("generation="), `home URL must omit generation=: ${homeUrl}`);
  assert.ok(localUrl && !localUrl.includes("generation="), `home-local URL must omit generation=: ${localUrl}`);
});

test("SITE-SPEED-4: searchIdentities canonicalizes q and caches normalized queries in memory", async () => {
  const fetched = [];
  const fakeFetch = async (url) => {
    fetched.push(String(url));
    return {
      ok: true,
      json: async () => ({ players: [], clubs: [], playersHasMore: false, clubsHasMore: false }),
    };
  };
  await searchIdentities("  Mbappé   PSG ", "2025/2026", { fetcher: fakeFetch });
  await searchIdentities("mbappe psg", "2025/2026", { fetcher: fakeFetch });
  assert.equal(fetched.length, 1, "equivalent queries differing only by case/accents/spaces must reuse cached result");
  const u = new URL(fetched[0], "https://example.test");
  assert.equal(u.searchParams.get("q"), "mbappe psg");
});

test("SITE-SPEED-5 & SITE-SPEED-6: next.config caches public assets, redirects /calendrier without wildcard /api, and deletes app/calendrier", async () => {
  const headers = await nextConfig.headers();
  const bySource = Object.fromEntries(headers.map((h) => [h.source, h.headers]));
  assert.ok(bySource["/fonts/:path*"]?.some((h) => h.key === "Cache-Control" && /immutable/.test(h.value)));
  assert.ok(bySource["/trophies/:path*"]?.some((h) => h.key === "Cache-Control" && /max-age=/.test(h.value)));
  assert.ok(bySource["/branding/vega/:path*"]?.some((h) => h.key === "Cache-Control" && /max-age=/.test(h.value)));

  const redirects = await nextConfig.redirects();
  assert.ok(redirects.some((r) => r.source === "/calendrier" && r.destination === "/matchs"));
  assert.ok(!redirects.some((r) => r.source.startsWith("/api")), "must NEVER wildcard-redirect /api/* (breaks auth/account routes)");
  assert.equal(fs.existsSync(path.join(FRONTEND, "app/calendrier/page.jsx")), false, "dynamic app/calendrier/page.jsx must be deleted");

  const layout = read("app/(locale)/loc/[lang]/layout.jsx");
  assert.match(layout, /<link\s+rel="preconnect"\s+href=\{apiOrigin\}\s*\/>/, "layout must include non-CORS preconnect for CloudFront images");
  const stadium = read("src/components/StadiumDialog.jsx");
  assert.doesNotMatch(stadium, /href=\{`\/api\/assets|href=\{"\/api\/assets/, "StadiumDialog must wrap /api/assets with apiUrl()");
  const footer = read("src/components/SiteFooter.jsx");
  assert.match(footer, /prefetch=\{false\}/);
  assert.match(footer, /loading="lazy"/);
  const homeSeason = read("src/components/HomeSeason.jsx");
  assert.doesNotMatch(homeSeason, /f\.href\("\/calendrier\/"\)/, "HomeSeason must link to /matchs/ directly");
  assert.match(read("src/components/SiteNavigation.jsx"), /prefetch=\{[^}]*false/);
  assert.match(read("src/components/TabBar.jsx"), /prefetch=\{[^}]*false/);
});

test("SITE-SPEED-7: heavy route modules lazy-loaded, compact country codes, and dynamic acceptance module", async () => {
  const matches = read("src/views/MatchesPage.jsx");
  assert.doesNotMatch(matches, /^import MatchDetail from/m);
  assert.doesNotMatch(matches, /^import WorldCupArchiveMatch from/m);
  const players = read("src/views/PlayersPage.jsx");
  assert.doesNotMatch(players, /^import PlayerMatchesPage from/m);
  const clubs = read("src/views/ClubsPage.jsx");
  assert.doesNotMatch(clubs, /^import \{ useClubStart \} from "\.\.\/services\/club-scout\.js"/m);
  const flags = read("src/services/national-flags.js");
  assert.doesNotMatch(flags, /flag-icons\/country\.json/, "national-flags must use compact country table instead of 51.5 KiB country.json");
  const inst = read("instrumentation-client.js");
  assert.doesNotMatch(inst, /^import \{[^}]+\} from "\.\/src\/services\/navigation-acceptance\.js"/m);
});

test("SITE-SPEED-8: route-scoped CSS sheets removed from global app/layout.jsx", async () => {
  const layout = read("app/(locale)/loc/[lang]/layout.jsx");
  for (const sheet of [
    "home.css",
    "competitions-pills.css",
    "players-pills.css",
    "calendar.css",
    "team-pages.css",
    "legal.css",
    "player-profile-redesign.css",
    "onboarding.css",
    "match-pills.css",
    "openfootball-history.css",
  ]) {
    assert.doesNotMatch(layout, new RegExp(`["']\\.\\.\\/src\\/${sheet.replace(".", "\\.")}["']`), `${sheet} must be imported by its owning route, not layout.jsx`);
  }
});

test("SITE-SPEED-9: PageWorkspace marks vega:content and acceptanceTelemetryURLs allows /_vercel/insights/event", async () => {
  const ws = read("src/components/PageWorkspace.jsx");
  assert.match(ws, /performance\.mark\(["']vega:content["']\)/);
  const urls = acceptanceTelemetryURLs([{ dataset: { sdkn: "@vercel/analytics/next" } }], "https://vegasport.vercel.app/");
  assert.ok(urls.has("https://vegasport.vercel.app/_vercel/insights/view"));
  assert.ok(urls.has("https://vegasport.vercel.app/_vercel/insights/event"), "acceptanceTelemetryURLs must allow /_vercel/insights/event");
});

test("SITE-SPEED-10: PageWorkspace measures SPA navigation readiness relative to mount start, not session age", async () => {
  const ws = read("src/components/PageWorkspace.jsx");
  assert.match(ws, /measureContentReadyMs/, "PageWorkspace must compute relative SPA duration via measureContentReadyMs");
  const { measureContentReadyMs } = await import("../dashboard/frontend/src/services/consent.js");
  assert.equal(typeof measureContentReadyMs, "function", "measureContentReadyMs must be exported from consent.js");
  assert.equal(measureContentReadyMs(1420.4, 100, true), 1420, "initial document load reports full performance.now()");
  assert.equal(measureContentReadyMs(300180.6, 300020.2, false), 160, "SPA navigation subtracts mount start time");
  assert.equal(measureContentReadyMs(50, 80, false), 0, "clamps negative clock deltas to 0");
});

test("SITE-SPEED-11: fetchVisitorCountry isolates caller abort signals from shared inflight request", async () => {
  const origWindow = globalThis.window;
  const store = new Map();
  globalThis.window = {
    localStorage: {
      getItem: (k) => (store.has(k) ? store.get(k) : null),
      setItem: (k, v) => store.set(k, String(v)),
    },
  };
  try {
    let calls = 0;
    let resolveFetch;
    const fakeFetch = (_url, init) => {
      calls += 1;
      return new Promise((resolve, reject) => {
        init?.signal?.addEventListener?.("abort", () => reject(new DOMException("Aborted", "AbortError")), { once: true });
        resolveFetch = () => resolve({ ok: true, json: async () => ({ country: "FR" }) });
      });
    };
    const ac1 = new AbortController();
    const ac2 = new AbortController();
    const p1 = fetchVisitorCountry({ signal: ac1.signal, fetcher: fakeFetch, timeoutMs: 2500 });
    ac1.abort();
    const p2 = fetchVisitorCountry({ signal: ac2.signal, fetcher: fakeFetch, timeoutMs: 2500 });
    assert.equal(await p1, null, "aborted first caller resolves null immediately");
    resolveFetch();
    assert.equal(await p2, "FR", "second caller must still receive FR when first caller aborted");
    assert.equal(calls, 1, "shared request must be fetched once without being cancelled by first caller");
  } finally {
    globalThis.window = origWindow;
  }
});
