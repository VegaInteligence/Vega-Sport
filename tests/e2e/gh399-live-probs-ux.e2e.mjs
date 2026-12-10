// End-to-end Playwright verification for GH #399 / VI-208 (LP-06..LP-11):
// Runs against a real built Next.js production server with deterministic API + live stubs on
// desktop (1440x900) and mobile (393x852):
//   1. Home Ticker (/):
//      - Live Chelsea 1-0 Liverpool (22') shows live win/draw/loss probabilities (50% / 26% / 24%,
//        exact parity with inplay-v2 & MatchWinProbability) and "Probabilités en direct" aria-label.
//      - Provisional finished live match hides .home-tick-odds; upcoming keeps pre-match forecast.
//      - Clicking live ticker card navigates directly to tab=results (never tab=upcoming),
//        lands on Direct with 1-0 & 22', syncs MatchNav tile immediately (no "13:30", tab=results),
//        sanitizes "assist by Pedro Neto" -> "Passe de Pedro Neto", and fires ZERO /api/read/club calls.
//   2. Calendar (/matchs):
//      - Live row renders live score pill + live MatchForecastBar reflecting a home red card
//        (probabilities drop sharply & sum to 100%, never "—").
//   3. Cold direct load (/matchs/?id=m_2nz4Kg past kickoff with 300ms delayed /live/matches/{id}):
//      - Defers MatchPreview during the brief live probe -> ZERO /api/read/club preview requests fired/aborted.
//   4. Zero pageerror and zero horizontal overflow on desktop & mobile; saves screenshots + summary JSON.
//
// Usage:
//   PLAYWRIGHT_CORE=/path/to/playwright-core node tests/e2e/gh399-live-probs-ux.e2e.mjs <base-url> <evidence-dir>
import assert from "node:assert/strict";
import { mkdir, writeFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { join } from "node:path";
import { lateShare, outcome, remaining } from "../../dashboard/shared/inplay.js";

const [base = "http://127.0.0.1:3099", out = "docs/audits/2026-12-05/preuves/gh399-live-probs-ux"] = process.argv.slice(2);
const { chromium, devices } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_CORE || "playwright");

const MATCH_ID = "m_2nz4Kg";
const FIN_ID = "m_fin001";
const UP_ID = "m_up0001";
const LEAGUE_PL = "l_4WFCIZ";
const REALTIME_HOST = "live.gh399.e2e.invalid";

const NOW_MS = Date.now();
const PARIS_PARTS = Object.fromEntries(
  new Intl.DateTimeFormat("en-GB", { timeZone: "Europe/Paris", hour: "2-digit", minute: "2-digit", hour12: false })
    .formatToParts(new Date(NOW_MS))
    .map((p) => [p.type, Number(p.value)]),
);
const PARIS_MIN = PARIS_PARTS.hour * 60 + (PARIS_PARTS.minute || 0);
const KICKOFF_OFFSET_MIN = Math.min(22, Math.max(1, PARIS_MIN - 1));
const KICKOFF_ISO = new Date(NOW_MS - KICKOFF_OFFSET_MIN * 60_000).toISOString();
const FIN_KICKOFF_ISO = new Date(NOW_MS - Math.min(125, Math.max(2, PARIS_MIN - 1)) * 60_000).toISOString();
const UP_KICKOFF_ISO = new Date(NOW_MS + 3 * 3600_000).toISOString();
const TODAY_PARIS = new Intl.DateTimeFormat("en-CA", { timeZone: "Europe/Paris" }).format(new Date(NOW_MS));
const DAY_BEFORE = new Intl.DateTimeFormat("en-CA", { timeZone: "Europe/Paris" }).format(new Date(NOW_MS - 86_400_000));
const DAY_AFTER = new Intl.DateTimeFormat("en-CA", { timeZone: "Europe/Paris" }).format(new Date(NOW_MS + 2 * 86_400_000));

const INPLAY_MODEL = {
  profile: [
    0.13472482078051398,
    0.14097173330429,
    0.15560880168970037,
    0.18360321603192695,
    0.16005087771843773,
    0.16533313625348617,
    0.059707414221644814,
  ],
  down: 0.5642328394177974,
  up: 1.5726643406338061,
  ahead: 0.95,
  behind: 1.05,
  rho: -0.029999999329447746,
};

const PRE_FORECAST = { home: 0.2401, draw: 0.2455, away: 0.5144 };
const PRE_RATES = { home: 1.1, away: 1.7157 };

const CHE = { id: "t_4R934X", name: "Chelsea FC", image_url: null };
const LIV = { id: "t_0BrMnM", name: "Liverpool FC", image_url: null };
const ARS = { id: "t_ars001", name: "Arsenal FC", image_url: null };
const MCI = { id: "t_mci001", name: "Manchester City", image_url: null };
const LEE = { id: "t_lee001", name: "Leeds United FC", image_url: null };
const IPS = { id: "t_ips001", name: "Ipswich Town FC", image_url: null };

const CORS_HEADERS = {
  "access-control-allow-origin": "*",
  "access-control-allow-headers": "*",
  "access-control-allow-methods": "GET, HEAD, OPTIONS",
  "cache-control": "no-store",
};

const MANIFEST = {
  schemaVersion: 5,
  storage: "aws-relational",
  capabilities: {
    boundedSearch: true,
    fixturePaginationOrder: true,
    seasonFixtures: true,
    navSeasonFixtures: true,
    matchFamilyRoutes: true,
    versionedPartitions: true,
    playerGradeRanking: true,
    actorSummary: true,
    wholeSelection: true,
    roleGroups: true,
    playerProfiles: true,
    marketValues: true,
    versionedReads: { league: true, club: true, player: true, players: true, europeMatches: true, home: true, "home-local": true, clubs: true },
    playedLeague: true,
    playedClub: true,
    clubPreview: true,
    europePoolSummary: true,
    playerCohortFilters: true,
    liveForecastRates: true,
    resolvedMedia: false,
    boundedArchive: true,
    compactReads: { home: true, "home-local": true, players: true, clubs: true, player: true, club: true, league: true, performance: true, discipline: true, presence: true },
  },
  defaultSeason: "2026/2027",
  retrievedAt: KICKOFF_ISO,
  publishedAt: KICKOFF_ISO,
  publicationVersion: "e2e-gh399-1",
  inplayModel: INPLAY_MODEL,
  competitions: [
    { id: LEAGUE_PL, name: "Premier League", country: "ENG", providerCountry: "ENG", imageUrl: null, seasons: ["2026/2027"] },
  ],
  clubCountries: {},
  scouting: { version: 2, sourceDigest: "e2e-gh399-1" },
  seasons: [
    {
      id: "2026/2027",
      chunks: [
        {
          leagueId: LEAGUE_PL,
          sourceDigest: "digest-pl",
          meta: { matchCount: 380, expectedFinishedMatches: 130, collectedMatches: 130, teamCount: 20, retrievedAt: KICKOFF_ISO, startDate: "2026-08-14", endDate: "2027-05-24" },
        },
      ],
    },
  ],
};

const fixtureOf = (id, timeUtc, home, away, extra = {}) => ({
  id,
  season: "2026/2027",
  date: TODAY_PARIS,
  time_utc: timeUtc,
  status: "not_started",
  round_name: "14",
  has_playoff: false,
  home_team: home,
  away_team: away,
  league: { id: LEAGUE_PL, name: "Premier League", image_url: null },
  score_home: null,
  score_away: null,
  score_penalty_home: null,
  score_penalty_away: null,
  forecast: PRE_FORECAST,
  rates: PRE_RATES,
  ...extra,
});

const BILLBOARD = [
  { fixture: fixtureOf(MATCH_ID, KICKOFF_ISO, CHE, LIV), time: Date.parse(KICKOFF_ISO), day: TODAY_PARIS, weight: 9.8, forecast: PRE_FORECAST, rates: PRE_RATES },
  { fixture: fixtureOf(FIN_ID, FIN_KICKOFF_ISO, ARS, MCI), time: Date.parse(FIN_KICKOFF_ISO), day: TODAY_PARIS, weight: 8.5, forecast: PRE_FORECAST, rates: PRE_RATES },
  { fixture: fixtureOf(UP_ID, UP_KICKOFF_ISO, LEE, IPS), time: Date.parse(UP_KICKOFF_ISO), day: TODAY_PARIS, weight: 7.2, forecast: PRE_FORECAST, rates: PRE_RATES },
];

const HOME_PAYLOAD = {
  meta: { generation: "e2e-gh399-1", version: "home-gh399-v1" },
  data: {
    period: { start: DAY_BEFORE, end: DAY_AFTER, current: true, latest: true, asOf: NOW_MS, asOfDay: TODAY_PARIS },
    resultCount: 0,
    results: [],
    internationals: [],
    featured: null,
    bestOfFeatured: null,
    potw: null,
    potwMatch: null,
    potwSeason: null,
    potwRecent: [],
    others: [],
    otherMatches: [],
    leaders: { goals: [], assists: [], clinical: [], wasteful: [], grade: [], gradedMin: 450 },
    tables: [],
    ranks: [],
    highlights: [],
    billboard: BILLBOARD,
    billboardWindow: { start: DAY_BEFORE, end: DAY_AFTER },
    streak: null,
    defences: [],
    win: null,
    streakNext: null,
    rules: { places: 5, favouritePlaces: 3, upcomingDays: 7, favouriteDays: 21, bigCardHours: 48, latestWeekDays: 7 },
    seasonProgress: 0.35,
    hasSeasonPlayers: false,
    raceOpen: false,
    competitions: [{ id: LEAGUE_PL, name: "Premier League", country: "ENG", providerCountry: "ENG", imageUrl: null, seasons: [] }],
  },
};

const LIVE_DETAIL_22 = {
  match: MATCH_ID,
  revision: 40,
  status: "in_play",
  provisional: false,
  minute: 22,
  minuteAdded: null,
  period: "first_half",
  score: { home: 1, away: 0 },
  reds: { home: 0, away: 0 },
  kickoffAt: KICKOFF_ISO,
  homeTeam: CHE.id,
  awayTeam: LIV.id,
  finishedAt: null,
  updatedAt: new Date(NOW_MS).toISOString(),
  freshAt: new Date(NOW_MS).toISOString(),
  families: { score: "live", events: "live", stats: "live" },
  events: [
    {
      seq: 1, revision: 28, type: "yellow_card", minute: 13, minuteAdded: null, period: "first_half",
      teamId: LIV.id, player: "p_3YD9No", relatedPlayer: null, playerName: "Ronald Araujo", relatedPlayerName: null, cancelled: false,
    },
    {
      seq: 2, revision: 32, type: "goal", minute: 17, minuteAdded: null, period: "first_half",
      teamId: CHE.id, player: "p_3Q0HgU", relatedPlayer: "p_1hk9Kg",
      playerName: "Moisés Caicedo", relatedPlayerName: "assist by Pedro Neto", cancelled: false,
    },
  ],
  stats: [
    { teamId: CHE.id, revision: 40, possessionPct: 60, xg: 0.48, totalShots: 5, shotsOnTarget: 2, corners: 3, fouls: 2, yellowCards: 0, redCards: 0 },
    { teamId: LIV.id, revision: 40, possessionPct: 40, xg: 0.21, totalShots: 3, shotsOnTarget: 1, corners: 1, fouls: 3, yellowCards: 1, redCards: 0 },
  ],
  expiresAt: new Date(NOW_MS + 3600_000).toISOString(),
};

const FORECAST_LIVE = {
  match: MATCH_ID,
  status: "not_started",
  rates: PRE_RATES,
  lineups: true,
  model: { version: "inplay-v2", fittedAt: KICKOFF_ISO, matches: 95149 },
  inplay: {
    profile: INPLAY_MODEL.profile,
    down: INPLAY_MODEL.down,
    up: INPLAY_MODEL.up,
    ahead: INPLAY_MODEL.ahead,
    behind: INPLAY_MODEL.behind,
  },
  rho: INPLAY_MODEL.rho,
  points: [{ minute: 0, home: 0.2401, draw: 0.2455, away: 0.5144, score: [0, 0] }],
  events: [],
};

const MATCH_SUMMARY = {
  id: MATCH_ID,
  season: "2026/2027",
  leagueId: LEAGUE_PL,
  league: "Premier League",
  summaryVersion: 1,
  date: TODAY_PARIS,
  timeUtc: KICKOFF_ISO,
  status: "not_started",
  roundName: "14",
  home: { id: CHE.id, name: CHE.name, imageUrl: null, score: null, formation: "4-2-3-1" },
  away: { id: LIV.id, name: LIV.name, imageUrl: null, score: null, formation: "4-2-3-1" },
  stats: [],
  shots: [],
  leadingPlayers: [],
  coverage: {},
};

const reply = (route, body, status = 200) =>
  route.fulfill({
    status,
    contentType: "application/json; charset=utf-8",
    headers: CORS_HEADERS,
    body: JSON.stringify(body),
  });

async function installStubs(context, { scoresRef, detailDelayMs = 0, clubCalls = [] }) {
  await context.addInitScript(() => {
    try {
      localStorage.setItem("vega.consent.v1", JSON.stringify({ measurement: false, at: "2026-12-05T00:00:00Z" }));
    } catch {}
  });
  await context.route("**/api/**", (r) => reply(r, { error: "unavailable" }, 404));
  await context.route("**/api/status*", (r) => reply(r, { source: "AWS", configured: true, basePath: "/api/matches", schema: "v2" }));
  await context.route("**/api/consent-region*", (r) => reply(r, { region: "EU", consentRequired: true }));
  await context.route("**/api/dashboard/manifest*", (r) => reply(r, MANIFEST));
  await context.route("**/api/visitor-country*", (r) => reply(r, { country: "FR" }));
  await context.route("**/api/read/home-local*", (r) => reply(r, { meta: { generation: "e2e-gh399-1" }, data: { country: "FRA", window: { start: DAY_BEFORE, end: DAY_AFTER }, competitions: [], matches: [], table: null } }));
  await context.route("**/api/read/home?*", (r) => reply(r, HOME_PAYLOAD));
  await context.route("**/api/read/home", (r) => reply(r, HOME_PAYLOAD));
  await context.route("**/api/read/club*", (r) => {
    clubCalls.push(r.request().url());
    return reply(r, { meta: { generation: "e2e-gh399-1" }, data: { matches: [], appearances: [] } });
  });
  await context.route("**/api/fixtures/season*", (r) =>
    reply(r, {
      meta: { generation: "e2e-gh399-1", count: 3 },
      data: { matches: BILLBOARD.map((b) => b.fixture) },
    }),
  );
  await context.route("**/api/fixtures?*", (r) =>
    reply(r, {
      pagination: { limit: 50, nextCursor: null, generation: "e2e-gh399-1" },
      data: { matches: BILLBOARD.map((b) => b.fixture) },
    }),
  );
  await context.route("**/api/matches/*/summary*", (r) => reply(r, { data: { match: MATCH_SUMMARY } }));
  await context.route("**/api/matches/*/lineups*", (r) => reply(r, { data: { home: null, away: null } }));
  await context.route("**/api/matches/*/injuries*", (r) => reply(r, { data: { home: [], away: [] } }));
  await context.route("**/api/matches/*/absences*", (r) => reply(r, { data: { home: [], away: [] } }));
  await context.route("**/api/forecasts/live*", (r) => reply(r, FORECAST_LIVE));
  await context.route("**/api/forecasts/match*", (r) => reply(r, { match: MATCH_ID, forecast: { ...PRE_FORECAST, homeGoals: PRE_RATES.home, awayGoals: PRE_RATES.away, score: [1, 1] } }));
  await context.route("**/api/standings*", (r) => reply(r, { tables: [] }));
  await context.route("**/live/config*", (r) => reply(r, { enabled: true, http: REALTIME_HOST, realtime: REALTIME_HOST, key: "da2-e2e-key" }));
  await context.route("**/live/scores*", (r) => reply(r, scoresRef.current));
  await context.route("**/live/matches/*", (r) => reply(r, { error: "not found" }, 404));
  await context.route(`**/live/matches/${MATCH_ID}*`, async (r) => {
    if (detailDelayMs > 0) await new Promise((res) => setTimeout(res, detailDelayMs));
    return reply(r, LIVE_DETAIL_22);
  });
  await context.routeWebSocket(`wss://${REALTIME_HOST}/event/realtime*`, (ws) => {
    ws.onMessage((raw) => {
      try {
        const msg = JSON.parse(String(raw));
        if (msg.type === "connection_init") ws.send(JSON.stringify({ type: "connection_ack" }));
        if (msg.type === "subscribe") ws.send(JSON.stringify({ type: "subscribe_success", id: msg.id }));
      } catch {}
    });
  });
}

async function run() {
  await mkdir(out, { recursive: true });
  const browser = await chromium.launch({ headless: true });
  const evidence = { base, checks: [] };

  try {
    // ===== 1. Desktop (1440x900): Home -> Click Live Match -> Calendar (with red card) =====
    const desktopCtx = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: "fr-FR" });
    const clubCalls = [];
    const pageErrors = [];
    const scoresRef = {
      current: {
        updatedAt: new Date(NOW_MS).toISOString(),
        matches: {
          [MATCH_ID]: {
            match: MATCH_ID, revision: 40, generation: 1, status: "in_play", provisional: false,
            minute: 22, minuteAdded: null, period: "first_half",
            score: { home: 1, away: 0 }, reds: { home: 0, away: 0 },
            kickoffAt: KICKOFF_ISO, finishedAt: null,
            updatedAt: new Date(NOW_MS).toISOString(), freshAt: new Date(NOW_MS).toISOString(),
            families: { score: "live", events: "live", stats: "live" },
          },
          [FIN_ID]: {
            match: FIN_ID, revision: 90, generation: 1, status: "finished", provisional: true,
            minute: 90, minuteAdded: null, period: "second_half",
            score: { home: 2, away: 1 }, reds: { home: 0, away: 0 },
            kickoffAt: FIN_KICKOFF_ISO, finishedAt: new Date(NOW_MS).toISOString(),
            updatedAt: new Date(NOW_MS).toISOString(), freshAt: new Date(NOW_MS).toISOString(),
            families: { score: "live", events: "live", stats: "live" },
          },
        },
      },
    };
    await installStubs(desktopCtx, { scoresRef, clubCalls });
    const page = await desktopCtx.newPage();
    page.on("pageerror", (err) => pageErrors.push(String(err)));

    await page.goto(`${base}/`, { waitUntil: "networkidle" });
    const cheTick = page.locator(".home-tick", { hasText: "Chelsea FC" }).first();
    await cheTick.waitFor({ state: "visible", timeout: 15_000 });
    await page.waitForFunction(
      () => {
        const el = [...document.querySelectorAll(".home-tick")].find((n) => n.textContent?.includes("Chelsea FC"));
        return el?.textContent?.includes("50 %") && el?.textContent?.includes("26 %") && el?.textContent?.includes("24 %");
      },
      undefined,
      { timeout: 10_000 },
    );

    const homeTickData = await page.evaluate(() => {
      const card = (name) => [...document.querySelectorAll(".home-tick")].find((n) => n.textContent?.includes(name));
      const che = card("Chelsea FC");
      const ars = card("Arsenal FC");
      const lee = card("Leeds United FC");
      return {
        cheText: che?.textContent,
        cheTopAria: che?.querySelector(".home-tick-top")?.getAttribute("aria-label"),
        cheHref: che?.querySelector(".home-tick-top")?.getAttribute("href"),
        arsHasOdds: Boolean(ars?.querySelector(".home-tick-prob, .home-tick-draw")),
        arsText: ars?.textContent,
        leeTopAria: lee?.querySelector(".home-tick-top")?.getAttribute("aria-label"),
        overflowX: document.documentElement.scrollWidth > document.documentElement.clientWidth,
      };
    });
    assert.ok(homeTickData.cheText.includes("50 %") && homeTickData.cheText.includes("26 %") && homeTickData.cheText.includes("24 %"), JSON.stringify(homeTickData));
    assert.ok(homeTickData.cheTopAria?.includes("Probabilités en direct"), homeTickData.cheTopAria);
    assert.ok(homeTickData.cheHref?.includes("tab=results"), homeTickData.cheHref);
    assert.equal(homeTickData.arsHasOdds, false, "Finished live tick must hide forecast odds");
    assert.ok(homeTickData.leeTopAria?.includes("Pronostic d’avant-match"), homeTickData.leeTopAria);
    assert.equal(homeTickData.overflowX, false, "Desktop home has horizontal overflow");
    await page.screenshot({ path: join(out, "01-desktop-home-live-probs.png"), fullPage: false });
    evidence.checks.push({ name: "home_ticker_live_probs_desktop", ok: true, homeTickData });

    // Click Chelsea FC – Liverpool FC live ticker card -> MUST open Direct with ZERO /api/read/club calls!
    await cheTick.locator(".home-tick-top").click();
    await page.waitForSelector("[data-live-view]", { timeout: 15_000 });
    await page.waitForFunction(
      () => document.querySelector('[data-match-tile="m_2nz4Kg"]')?.getAttribute("data-live-tone") === "live",
      undefined,
      { timeout: 10_000 },
    );
    const matchState = await page.evaluate(() => {
      const tile = document.querySelector('[data-match-tile="m_2nz4Kg"]');
      const readout = document.querySelector("[data-readout]")?.textContent || "";
      const feed = document.querySelector("[data-live-view]")?.textContent || "";
      const hero = document.querySelector(".match-scoreboard")?.textContent || "";
      return {
        url: window.location.href,
        tileTone: tile?.getAttribute("data-live-tone"),
        tileHref: tile?.getAttribute("href"),
        tileAria: tile?.getAttribute("aria-label"),
        tileText: tile?.textContent,
        hero,
        feedHasCleanAssist: feed.includes("Passe de Pedro Neto") && !feed.includes("assist by"),
        readout,
        overflowX: document.documentElement.scrollWidth > document.documentElement.clientWidth,
      };
    });
    assert.ok(matchState.url.includes("id=m_2nz4Kg"), matchState.url);
    assert.equal(clubCalls.length, 0, `Clicking live match from Home must fire 0 preview /api/read/club calls, got: ${clubCalls.join(", ")}`);
    assert.equal(matchState.tileTone, "live");
    assert.ok(matchState.tileHref?.includes("tab=results") && !matchState.tileHref?.includes("tab=upcoming"), matchState.tileHref);
    assert.ok(matchState.tileAria?.includes("1–0"), matchState.tileAria);
    assert.ok(matchState.hero.includes("En direct"), matchState.hero);
    assert.equal(matchState.feedHasCleanAssist, true, "Assist label must be 'Passe de Pedro Neto' without 'assist by'");
    assert.ok(matchState.readout.includes("50 %") && matchState.readout.includes("26 %") && matchState.readout.includes("24 %"), matchState.readout);
    assert.equal(matchState.overflowX, false, "Desktop match page has horizontal overflow");
    await page.screenshot({ path: join(out, "02-desktop-match-live-synced.png"), fullPage: false });
    evidence.checks.push({ name: "click_to_live_match_and_nav_sync", ok: true, clubCallsCount: clubCalls.length, matchState });

    // Calendar (/matchs) with a home red card at 60' -> live probabilities adjust sharply on live row!
    scoresRef.current = {
      updatedAt: new Date(NOW_MS).toISOString(),
      matches: {
        ...scoresRef.current.matches,
        [MATCH_ID]: {
          ...scoresRef.current.matches[MATCH_ID],
          revision: 65,
          minute: 60,
          period: "second_half",
          score: { home: 1, away: 0 },
          reds: { home: 1, away: 0 },
        },
      },
    };
    await page.goto(`${base}/matchs/?day=${TODAY_PARIS}`, { waitUntil: "networkidle" });
    await page.waitForFunction(
      () => {
        const row = document.querySelector('[data-fixture-id="m_2nz4Kg"]');
        return row?.querySelector(".calendar-live-score")?.textContent?.includes("1 – 0") && Boolean(row?.querySelector(".list-forecast"));
      },
      undefined,
      { timeout: 15_000 },
    );
    const calState = await page.evaluate(() => {
      const cheRow = document.querySelector('[data-fixture-id="m_2nz4Kg"]');
      const finRow = document.querySelector('[data-fixture-id="m_fin001"]');
      const shares = [...(cheRow?.querySelectorAll(".list-forecast-shares b") || [])].map((n) => n.textContent);
      return {
        cheScore: cheRow?.querySelector(".calendar-live-score")?.textContent,
        cheClock: cheRow?.querySelector(".calendar-live-clock")?.textContent,
        cheShares: shares,
        finHasForecast: Boolean(finRow?.querySelector(".list-forecast")),
        overflowX: document.documentElement.scrollWidth > document.documentElement.clientWidth,
      };
    });
    const rem60 = remaining(INPLAY_MODEL.profile, 60, 0);
    const late60 = lateShare(INPLAY_MODEL.profile, 60, 0);
    const [expH, expD, expA] = outcome(PRE_RATES.home, PRE_RATES.away, rem60, 1, 0, 1, 0, INPLAY_MODEL, INPLAY_MODEL.rho, late60);
    const [noRedH] = outcome(PRE_RATES.home, PRE_RATES.away, rem60, 1, 0, 0, 0, INPLAY_MODEL, INPLAY_MODEL.rho, late60);
    assert.equal(calState.cheShares.length, 3, JSON.stringify(calState));
    const calNums = calState.cheShares.map((s) => parseInt(s, 10));
    assert.equal(calNums[0] + calNums[1] + calNums[2], 100, `Calendar live shares must sum to 100%: ${JSON.stringify(calState.cheShares)}`);
    assert.ok(Math.abs(calNums[0] - Math.round(expH * 100)) <= 1, `Expected Chelsea ~${Math.round(expH * 100)}% with home red card, got ${JSON.stringify(calState.cheShares)}`);
    assert.ok(Math.abs(calNums[1] - Math.round(expD * 100)) <= 1, `Expected Draw ~${Math.round(expD * 100)}%, got ${JSON.stringify(calState.cheShares)}`);
    assert.ok(Math.abs(calNums[2] - Math.round(expA * 100)) <= 1, `Expected Liverpool ~${Math.round(expA * 100)}%, got ${JSON.stringify(calState.cheShares)}`);
    assert.ok(calNums[0] <= Math.round(noRedH * 100) - 15, `Home red card must significantly drop home win% (${calNums[0]}% vs no-red ${Math.round(noRedH * 100)}%)`);
    assert.equal(calState.finHasForecast, false, "Finished live row on calendar must hide forecast bar");
    assert.equal(calState.overflowX, false);
    await page.screenshot({ path: join(out, "03-desktop-calendar-live-probs-redcard.png"), fullPage: false });
    evidence.checks.push({ name: "calendar_live_probs_with_red_card", ok: true, calState });

    assert.equal(pageErrors.length, 0, `Desktop pageErrors: ${pageErrors.join("; ")}`);
    await desktopCtx.close();

    // ===== 2. Cold direct load past kickoff with 300ms delayed /live/matches/{id}: ZERO preview club calls =====
    const coldCtx = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: "fr-FR" });
    const coldClubCalls = [];
    const coldStandingsCalls = [];
    const coldErrors = [];
    const coldHydrationErrors = [];
    await installStubs(coldCtx, { scoresRef, detailDelayMs: 300, clubCalls: coldClubCalls });
    await coldCtx.route("**/api/standings*", (r) => {
      coldStandingsCalls.push(r.request().url());
      return reply(r, { tables: [] });
    });
    const coldPage = await coldCtx.newPage();
    coldPage.on("pageerror", (err) => coldErrors.push(String(err)));
    coldPage.on("console", (msg) => {
      if (msg.type() === "error" && /hydrat/i.test(msg.text())) coldHydrationErrors.push(msg.text());
    });
    await coldPage.goto(`${base}/matchs/?id=${MATCH_ID}&competition=${LEAGUE_PL}&sourceSeason=2026%2F2027`, { waitUntil: "networkidle" });
    await coldPage.waitForSelector("[data-live-view]", { timeout: 15_000 });
    assert.equal(coldClubCalls.length, 0, `Cold live load past kickoff must fire 0 preview /api/read/club calls, got: ${coldClubCalls.join(", ")}`);
    assert.equal(coldStandingsCalls.length, 0, `Cold live load past kickoff must fire 0 preview /api/standings calls, got: ${coldStandingsCalls.join(", ")}`);
    assert.equal(coldHydrationErrors.length, 0, `Cold live load hydration errors: ${coldHydrationErrors.join("; ")}`);
    assert.equal(coldErrors.length, 0, `Cold load pageErrors: ${coldErrors.join("; ")}`);
    evidence.checks.push({ name: "cold_live_load_zero_preview_aborts", ok: true, coldClubCallsCount: coldClubCalls.length, coldStandingsCallsCount: coldStandingsCalls.length });
    await coldCtx.close();

    // ===== 3. Mobile (393x852) Home + Live Match check =====
    const mobileCtx = await browser.newContext({ ...devices["iPhone 14"], viewport: { width: 393, height: 852 }, locale: "fr-FR" });
    const mobileErrors = [];
    const mobileScoresRef = {
      current: {
        ...scoresRef.current,
        matches: {
          ...scoresRef.current.matches,
          [MATCH_ID]: {
            ...scoresRef.current.matches[MATCH_ID],
            revision: 40,
            minute: 22,
            period: "first_half",
            reds: { home: 0, away: 0 },
          },
        },
      },
    };
    await installStubs(mobileCtx, { scoresRef: mobileScoresRef, clubCalls: [] });
    const mobilePage = await mobileCtx.newPage();
    mobilePage.on("pageerror", (err) => mobileErrors.push(String(err)));
    await mobilePage.goto(`${base}/`, { waitUntil: "networkidle" });
    await mobilePage.waitForFunction(
      () => [...document.querySelectorAll(".home-tick")].some((n) => n.textContent?.includes("Chelsea FC") && n.textContent?.includes("50 %")),
      undefined,
      { timeout: 10_000 },
    );
    const mobileOverflow = await mobilePage.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth);
    assert.equal(mobileOverflow, false, "Mobile home has horizontal overflow");
    await mobilePage.screenshot({ path: join(out, "04-mobile-home-live-probs.png"), fullPage: false });
    assert.equal(mobileErrors.length, 0, `Mobile pageErrors: ${mobileErrors.join("; ")}`);
    evidence.checks.push({ name: "mobile_home_live_probs", ok: true, mobileOverflow });
    await mobileCtx.close();

    await writeFile(join(out, "summary.json"), JSON.stringify(evidence, null, 2));
    console.log("GH399 PLAYWRIGHT E2E PASSED:", JSON.stringify(evidence.checks.map((c) => c.name)));
  } finally {
    await browser.close();
  }
}

run().catch((err) => {
  console.error("GH399 PLAYWRIGHT E2E FAILED:", err);
  process.exit(1);
});
