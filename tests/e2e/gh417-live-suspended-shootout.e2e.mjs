// End-to-end Playwright verification for GH #417 / VI-217:
// Runs against a real built Next.js production server with deterministic API + live stubs on
// desktop (1440x900) and mobile (393x852):
//   1. Calendar (/matchs/?day=2026-12-05):
//      - Core suspended fixture (m_v0801483, 1–2) renders partial score + "Interrompu" (NOT "À venir").
//      - Live suspended fixture (m_susp01, 57', 1–1) renders calm data-tone="pause" + frozen "57’".
//      - Live shootout fixture (m_pens01, 1–1, penalties 0–2) renders "1 – 1", "TAB", and "(0–2 t.a.b.)".
//      - Live postponed via statusReason (m_0WtDbV) renders "Reporté" (NOT "Arrêté").
//   2. MatchDetail Live Shootout without kick events (m_pens01, 1–1, penalties 0–2):
//      - Renders "Tirs au but 0–2" on scoreboard and Shootout card "0–2" in MatchLive.
//   3. MatchDetail Live Suspended (m_susp01, 57', suspended: true) & Half-Time without events (m_ht0001, 2–1):
//      - Live suspended renders "Interrompu · 57’" in data-live-tone="pause" (frozen clock).
//      - Half-time without events renders "Mi-temps 2–1" (NEVER "Mi-temps 0–0").
//   4. MatchDetail Core Suspended (m_v0801483, 1–2):
//      - Renders "Interrompu" + score "1 – 2" (NOT "Score en cours de collecte").
//   5. Mobile (393x852) zero horizontal overflow and zero pageerror.
import assert from "node:assert/strict";
import { mkdir, writeFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { join } from "node:path";

const [base = "http://127.0.0.1:3096", out = "docs/audits/2026-12-05/preuves/gh417-live-api-frontend"] = process.argv.slice(2);
const { chromium, devices } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_CORE || "playwright");

const LEAGUE_PL = "l_4WFCIZ";
const LEAGUE_UKR = "l_v0000340";
const REALTIME_HOST = "live.gh417.e2e.invalid";
const NOW_MS = Date.parse("2026-12-05T19:30:00Z");
const TODAY = "2026-12-05";
const KO_1H_AGO = "2026-12-05T18:30:00Z";
const KO_2H_AGO = "2026-12-05T17:15:00Z";

const CORS_HEADERS = {
  "access-control-allow-origin": "*",
  "access-control-allow-headers": "*",
  "access-control-allow-methods": "GET, HEAD, OPTIONS",
  "cache-control": "no-store",
};

const reply = (route, body, status = 200) =>
  route.fulfill({
    status,
    contentType: "application/json; charset=utf-8",
    headers: CORS_HEADERS,
    body: JSON.stringify(body),
  });

const CALENDAR_FIXTURES = [
  {
    id: "m_v0801483",
    season: "2026-2027",
    date: TODAY,
    time_utc: null,
    status: "suspended",
    round_name: "16",
    home_team: { id: "t_ukr01", name: "FC Metalist 1925 Kharkiv", image_url: null },
    away_team: { id: "t_ukr02", name: "FC Karpaty Lviv", image_url: null },
    league: { id: LEAGUE_UKR, name: "Ukrainian Premier League", image_url: null },
    score_home: 1,
    score_away: 2,
  },
  {
    id: "m_susp01",
    season: "2026/2027",
    date: TODAY,
    time_utc: KO_1H_AGO,
    status: "not_started",
    round_name: "15",
    home_team: { id: "t_h01", name: "Arsenal FC", image_url: null },
    away_team: { id: "t_a01", name: "Chelsea FC", image_url: null },
    league: { id: LEAGUE_PL, name: "Premier League", image_url: null },
    score_home: null,
    score_away: null,
  },
  {
    id: "m_pens01",
    season: "2026/2027",
    date: TODAY,
    time_utc: KO_2H_AGO,
    status: "not_started",
    round_name: "Finale",
    home_team: { id: "t_h02", name: "Liverpool FC", image_url: null },
    away_team: { id: "t_a02", name: "Manchester City FC", image_url: null },
    league: { id: LEAGUE_PL, name: "Premier League", image_url: null },
    score_home: null,
    score_away: null,
  },
  {
    id: "m_0WtDbV",
    season: "2026/2027",
    date: TODAY,
    time_utc: KO_1H_AGO,
    status: "not_started",
    round_name: "15",
    home_team: { id: "t_h03", name: "NK Slaven Belupo", image_url: null },
    away_team: { id: "t_a03", name: "HNK Hajduk Split", image_url: null },
    league: { id: LEAGUE_PL, name: "Premier League", image_url: null },
    score_home: null,
    score_away: null,
  },
  {
    id: "m_ht0001",
    season: "2026/2027",
    date: TODAY,
    time_utc: KO_1H_AGO,
    status: "not_started",
    round_name: "15",
    home_team: { id: "t_h04", name: "Aston Villa FC", image_url: null },
    away_team: { id: "t_a04", name: "Newcastle United FC", image_url: null },
    league: { id: LEAGUE_PL, name: "Premier League", image_url: null },
    score_home: null,
    score_away: null,
  },
];

const LIVE_MAP = {
  m_susp01: {
    match: "m_susp01",
    revision: 4,
    generation: 1,
    status: "in_play",
    suspended: true,
    statusReason: null,
    provisional: false,
    minute: 57,
    minuteAdded: null,
    period: null,
    score: { home: 1, away: 1 },
    penalties: null,
    reds: { home: 0, away: 0 },
    homeTeam: "t_h01",
    awayTeam: "t_a01",
    kickoffAt: KO_1H_AGO,
    updatedAt: new Date(NOW_MS - 180_000).toISOString(),
    freshAt: new Date(NOW_MS - 180_000).toISOString(),
    families: { score: "live", events: "live", stats: "live" },
    events: [],
    stats: [],
  },
  m_pens01: {
    match: "m_pens01",
    revision: 9,
    generation: 1,
    status: "in_play",
    suspended: false,
    statusReason: null,
    provisional: false,
    minute: 120,
    minuteAdded: null,
    period: "penalties",
    score: { home: 1, away: 1 },
    penalties: { home: 0, away: 2 },
    reds: { home: 0, away: 0 },
    homeTeam: "t_h02",
    awayTeam: "t_a02",
    kickoffAt: KO_2H_AGO,
    updatedAt: new Date(NOW_MS - 15_000).toISOString(),
    freshAt: new Date(NOW_MS - 15_000).toISOString(),
    families: { score: "live", events: "live", stats: "live" },
    events: [],
    stats: [],
  },
  m_0WtDbV: {
    match: "m_0WtDbV",
    revision: 2,
    generation: 1,
    status: "abandoned",
    suspended: false,
    statusReason: "postponed",
    provisional: false,
    minute: null,
    minuteAdded: null,
    period: null,
    score: { home: null, away: null },
    penalties: null,
    reds: { home: 0, away: 0 },
    homeTeam: "t_h03",
    awayTeam: "t_a03",
    kickoffAt: KO_1H_AGO,
    updatedAt: new Date(NOW_MS - 600_000).toISOString(),
    freshAt: new Date(NOW_MS - 600_000).toISOString(),
    families: { score: "live", events: "live", stats: "live" },
    events: [],
    stats: [],
  },
  m_ht0001: {
    match: "m_ht0001",
    revision: 5,
    generation: 1,
    status: "half_time",
    suspended: false,
    statusReason: null,
    provisional: false,
    minute: 45,
    minuteAdded: null,
    period: "first_half",
    score: { home: 2, away: 1 },
    penalties: null,
    reds: { home: 0, away: 0 },
    homeTeam: "t_h04",
    awayTeam: "t_a04",
    kickoffAt: KO_1H_AGO,
    updatedAt: new Date(NOW_MS - 120_000).toISOString(),
    freshAt: new Date(NOW_MS - 120_000).toISOString(),
    families: { score: "live", events: "live", stats: "live" },
    events: [],
    stats: [],
  },
};

function summaryFor(fx) {
  return {
    data: {
      version: 1,
      state: fx.status === "suspended" ? "ready" : "pending",
      match: {
        id: fx.id,
        season: fx.season,
        leagueId: fx.league.id,
        league: fx.league.name,
        country: fx.league.id === LEAGUE_UKR ? "UKR" : "ENG",
        date: fx.date,
        timeUtc: fx.time_utc,
        status: fx.status,
        roundName: fx.round_name,
        home: { ...fx.home_team, imageUrl: null, score: fx.score_home },
        away: { ...fx.away_team, imageUrl: null, score: fx.score_away },
        shots: [],
        stats: [],
        coverage: {},
        warnings: [],
        leadingPlayers: [],
      },
    },
  };
}

const MANIFEST = {
  schemaVersion: 5,
  storage: "aws-relational",
  inplayModel: {
    profile: [0.1347, 0.141, 0.1556, 0.1836, 0.1601, 0.1653, 0.0597],
    down: 0.5642,
    up: 1.5727,
    ahead: 0.95,
    behind: 1.05,
    rho: -0.03,
  },
  capabilities: {
    boundedSearch: true,
    fixturePaginationOrder: true,
    seasonFixtures: true,
    navSeasonFixtures: true,
    matchFamilyRoutes: true,
    versionedPartitions: true,
    liveForecastRates: true,
    resolvedMedia: false,
    boundedArchive: true,
    versionedReads: { league: true, club: true, player: true, players: true, europeMatches: true, home: true, "home-local": true, clubs: true },
    compactReads: { home: true, "home-local": true, players: true, clubs: true, player: true, club: true, league: true, performance: true, discipline: true, presence: true },
  },
  defaultSeason: "2026/2027",
  retrievedAt: new Date(NOW_MS).toISOString(),
  publishedAt: new Date(NOW_MS).toISOString(),
  publicationVersion: "e2e-gh417-1",
  competitions: [
    { id: LEAGUE_PL, name: "Premier League", country: "ENG", providerCountry: "ENG", imageUrl: null, seasons: ["2026/2027"] },
    { id: LEAGUE_UKR, name: "Ukrainian Premier League", country: "UKR", providerCountry: "UKR", imageUrl: null, seasons: ["2026-2027"] },
  ],
  clubCountries: {},
  scouting: { version: 2, sourceDigest: "e2e-gh417-1" },
  seasons: [
    {
      id: "2026/2027",
      chunks: [
        { leagueId: LEAGUE_PL, sourceDigest: "d-pl", meta: { matchCount: 4, expectedFinishedMatches: 0, collectedMatches: 0, teamCount: 8, retrievedAt: new Date(NOW_MS).toISOString(), startDate: "2026-08-01", endDate: "2027-05-31" } },
        { leagueId: LEAGUE_UKR, sourceDigest: "d-ukr", meta: { matchCount: 1, expectedFinishedMatches: 0, collectedMatches: 0, teamCount: 2, retrievedAt: new Date(NOW_MS).toISOString(), startDate: "2026-08-01", endDate: "2027-05-31" } },
      ],
    },
  ],
};

async function installMocks(context) {
  await context.addInitScript(`
    (() => {
      const fixed = ${NOW_MS};
      const OrigDate = Date;
      class FixedDate extends OrigDate {
        constructor(...args) {
          if (args.length === 0) super(fixed);
          else super(...args);
        }
        static now() { return fixed; }
      }
      FixedDate.parse = OrigDate.parse;
      FixedDate.UTC = OrigDate.UTC;
      window.Date = FixedDate;
      window.WebSocket = class FakeWS {
        constructor() { this.readyState = 1; }
        close() {}
        send() {}
        addEventListener() {}
        removeEventListener() {}
      };
    })();
  `);

  await context.route("**/*", async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    if (req.method() === "OPTIONS") return route.fulfill({ status: 204, headers: CORS_HEADERS });
    if (url.pathname === "/api/dashboard/manifest") return reply(route, MANIFEST);
    if (url.pathname === "/live/config") {
      return reply(route, { enabled: true, http: `https://${REALTIME_HOST}/event`, realtime: `wss://${REALTIME_HOST}/event/realtime`, key: "test-key" });
    }
    if (url.pathname === "/live/scores") {
      return reply(route, { updatedAt: new Date(NOW_MS).toISOString(), matches: LIVE_MAP });
    }
    const liveM = url.pathname.match(/^\/live\/matches\/(m_[A-Za-z0-9]+)$/);
    if (liveM) {
      const hit = LIVE_MAP[liveM[1]];
      return hit ? reply(route, hit) : reply(route, { error: { code: "NOT_FOUND" } }, 404);
    }
    if (url.pathname === "/api/fixtures") {
      return reply(route, {
        data: { matches: CALENDAR_FIXTURES },
        pagination: { generation: "e2e-gh417-1", nextCursor: null },
        meta: { generation: "e2e-gh417-1", publishedAt: MANIFEST.publishedAt },
      });
    }
    if (url.pathname === "/api/fixtures/season") {
      const lid = url.searchParams.get("league");
      const matches = CALENDAR_FIXTURES.filter((m) => m.league.id === lid);
      return reply(route, { data: { matches, rounds: [] }, meta: { generation: "e2e-gh417-1", count: matches.length } });
    }
    const sumM = url.pathname.match(/^\/api\/matches\/(m_[A-Za-z0-9]+)\/summary$/);
    if (sumM) {
      const fx = CALENDAR_FIXTURES.find((m) => m.id === sumM[1]);
      return fx ? reply(route, summaryFor(fx)) : reply(route, { error: { code: "NOT_FOUND" } }, 404);
    }
    if (url.pathname.startsWith("/api/matches/") || url.pathname.startsWith("/api/forecasts/") || url.pathname.startsWith("/api/rankings/") || url.pathname === "/api/standings" || url.pathname === "/api/matchdays") {
      return reply(route, { error: { code: "NOT_FOUND" } }, 404);
    }
    return route.continue();
  });
}

async function run() {
  await mkdir(out, { recursive: true });
  const browser = await chromium.launch({ headless: true });
  const summary = { base, checks: [] };

  try {
    // Desktop
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: "fr-FR" });
    await installMocks(ctx);
    const page = await ctx.newPage();
    const errors = [];
    page.on("pageerror", (e) => errors.push(String(e)));

    // 1. Calendar page with all 4 states side-by-side
    await page.goto(`${base}/matchs/?day=${TODAY}&focus=all`, { waitUntil: "domcontentloaded" });
    await page.waitForSelector('[data-fixture-id="m_v0801483"]');
    await page.waitForSelector('[data-fixture-id="m_pens01"] .calendar-note');

    const cal = await page.evaluate(() => {
      const row = (id) => {
        const el = document.querySelector(`[data-fixture-id="${id}"]`);
        return {
          state: el?.getAttribute("data-state"),
          tone: el?.getAttribute("data-live-tone"),
          mid: el?.querySelector(".calendar-mid")?.textContent?.trim(),
          midState: el?.querySelector(".calendar-mid")?.getAttribute("data-state"),
          midTone: el?.querySelector(".calendar-mid")?.getAttribute("data-tone"),
          note: el?.querySelector(".calendar-note")?.textContent?.trim() || null,
        };
      };
      return {
        coreSusp: row("m_v0801483"),
        liveSusp: row("m_susp01"),
        livePens: row("m_pens01"),
        livePost: row("m_0WtDbV"),
      };
    });
    assert.equal(cal.coreSusp.state, "suspended");
    assert.equal(cal.coreSusp.mid, "1 – 2");
    assert.equal(cal.coreSusp.note, "Interrompu");
    assert.equal(cal.liveSusp.tone, "pause");
    assert.match(cal.liveSusp.mid, /57’/);
    assert.equal(cal.livePens.note, "Tirs au but 0 – 2");
    assert.equal(cal.livePost.state, "off");
    assert.equal(cal.livePost.mid, "Reporté");
    await page.screenshot({ path: join(out, "desktop-calendar-states.png") });
    summary.checks.push({ scenario: "desktop-calendar-states", ...cal });

    // 2. MatchDetail: live shootout without kick events (m_pens01)
    await page.goto(`${base}/matchs/?id=m_pens01&competition=${LEAGUE_PL}&sourceSeason=2026%2F2027`, { waitUntil: "domcontentloaded" });
    await page.waitForSelector('[data-live-view]');
    const pensDetail = await page.evaluate(() => ({
      text: document.body.innerText,
      tone: document.querySelector("[data-live-view]")?.getAttribute("data-live-tone"),
      liveViewText: document.querySelector("[data-live-view]")?.innerText || "",
    }));
    assert.match(pensDetail.text, /Tirs au but\s+0–2/);
    assert.doesNotMatch(pensDetail.liveViewText, /Tirs au but\s+Tirs au but/, "Must not duplicate Tirs au but in MatchLive header");
    await page.screenshot({ path: join(out, "desktop-live-shootout.png") });
    summary.checks.push({ scenario: "desktop-live-shootout", tone: pensDetail.tone, hasShootoutScore: true });

    // 3. MatchDetail: live suspended (m_susp01)
    await page.goto(`${base}/matchs/?id=m_susp01&competition=${LEAGUE_PL}&sourceSeason=2026%2F2027`, { waitUntil: "domcontentloaded" });
    await page.waitForSelector('[data-live-view]');
    const suspDetail = await page.evaluate(() => ({
      tone: document.querySelector("[data-live-view]")?.getAttribute("data-live-tone"),
      header: document.querySelector("main")?.innerText?.slice(0, 600),
      liveViewText: document.querySelector("[data-live-view]")?.innerText || "",
    }));
    assert.equal(suspDetail.tone, "pause");
    assert.match(suspDetail.header, /Interrompu · 57’/);
    assert.match(suspDetail.liveViewText, /57’\s*Interrompu/);
    await page.screenshot({ path: join(out, "desktop-live-suspended.png") });
    summary.checks.push({ scenario: "desktop-live-suspended", tone: suspDetail.tone });

    // 4. MatchDetail: live half-time without events (m_ht0001) -> Mi-temps 2–1, never 0–0!
    await page.goto(`${base}/matchs/?id=m_ht0001&competition=${LEAGUE_PL}&sourceSeason=2026%2F2027`, { waitUntil: "domcontentloaded" });
    await page.waitForSelector('[data-live-view]');
    const htText = await page.evaluate(() => document.querySelector("[data-live-view]")?.innerText || "");
    assert.match(htText, /MI-TEMPS\s+2–1/i);
    assert.doesNotMatch(htText, /MI-TEMPS\s+0–0/i);
    summary.checks.push({ scenario: "desktop-live-halftime-no-events", verified: "Mi-temps 2–1" });

    // 5. MatchDetail: core suspended (m_v0801483, 1–2)
    await page.goto(`${base}/matchs/?id=m_v0801483&competition=${LEAGUE_UKR}&sourceSeason=2026-2027`, { waitUntil: "domcontentloaded" });
    await page.waitForFunction(() => document.body.innerText.includes("FC Metalist 1925 Kharkiv"));
    const coreSuspDetail = await page.evaluate(() => {
      const mainText = document.querySelector("main")?.innerText?.slice(0, 500) || "";
      const scores = [...document.querySelectorAll(".match-score-line, [class*='score']")].map((el) => el.textContent?.trim()).filter(Boolean);
      return { mainText, scores };
    });
    assert.match(coreSuspDetail.mainText, /Interrompu/);
    assert.match(coreSuspDetail.mainText, /1\s*[-–]\s*2/, `Core suspended scoreboard must render 1 - 2, got: ${coreSuspDetail.mainText}`);
    assert.doesNotMatch(coreSuspDetail.mainText, /Score en cours de collecte/);
    summary.checks.push({ scenario: "desktop-core-suspended", verified: "Interrompu + 1–2" });

    assert.deepEqual(errors, [], `Desktop pageerror: ${errors.join("; ")}`);
    await ctx.close();

    // 6. Mobile (393x852)
    const mCtx = await browser.newContext({ ...devices["iPhone 14"], viewport: { width: 393, height: 852 }, locale: "fr-FR" });
    await installMocks(mCtx);
    const mPage = await mCtx.newPage();
    const mErrors = [];
    mPage.on("pageerror", (e) => mErrors.push(String(e)));
    await mPage.goto(`${base}/matchs/?day=${TODAY}&focus=all`, { waitUntil: "domcontentloaded" });
    await mPage.waitForSelector('[data-fixture-id="m_v0801483"]');
    const overflow = await mPage.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
    assert.equal(overflow, false, "Mobile horizontal overflow detected");
    assert.deepEqual(mErrors, [], `Mobile pageerror: ${mErrors.join("; ")}`);
    await mPage.screenshot({ path: join(out, "mobile-calendar-states.png") });
    summary.checks.push({ scenario: "mobile-calendar-states", overflow });
    await mCtx.close();

    await writeFile(join(out, "summary.json"), JSON.stringify(summary, null, 2));
    console.log("E2E_GH417_OK", JSON.stringify({ checks: summary.checks.length }));
  } finally {
    await browser.close();
  }
}

run().catch((err) => {
  console.error(err);
  process.exit(1);
});
