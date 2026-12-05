// End-to-end Playwright verification for GH #409 / VI-213:
// Runs against a real built Next.js production server with deterministic API + live stubs on
// desktop (1440x900) and mobile (393x852):
//   1. Champions League upcoming J6 match (m_ucl_6_0) with Qualifying + J1..J5 named + J6..J8 unnamed:
//      - MatchNav renders strip & Picker with Qualifications + J1..J8 (zero dropped matches!).
//   2. Postponed match on MatchDetail (m_post01):
//      - Renders "Reporté" (NOT "Score en cours de collecte"), no "— – —", reduced upcoming tabs.
//   3. Calendar (/matchs/?day=TODAY):
//      - Provisional finished match past KO + 4.5 h retains "2 – 1" (`data-state="over"`).
//      - Scheduled feed match is NOT counted as live (no live filter pill).
//      - Truncated week active day pill shows exact dayRead count ("2 matchs"), and round 1 shows "1re journée".
//   4. LaLiga Competition Schedule (/competitions/?id=l_0ErfuF):
//      - Defaults to in-progress J15 (NOT sparse advance J23!).
//      - Live J15 fixture renders "2 – 1 · 28’" (NOT kickoff time or tab=upcoming).
//      - Rescheduled J16 fixture (`date: 2026-12-14`, `time_utc: 2026-12-13T14:00:00Z`) renders "13 déc. 2026".
//   5. Native l_v* hyphenated season (l_v0000345, "2026-2027"):
//      - Browser normalizes to `season=2026/2027` (ZERO hyphenated 400 requests).
//   6. Zero pageerror and zero horizontal overflow on desktop & mobile; saves screenshots + summary.json.
import assert from "node:assert/strict";
import { mkdir, writeFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { join } from "node:path";

const [base = "http://127.0.0.1:3097", out = "docs/audits/2026-12-05/preuves/gh409-bug-hunt"] = process.argv.slice(2);
const { chromium, devices } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_CORE || "playwright");

const LEAGUE_UCL = "l_0bfbkO";
const LEAGUE_LL = "l_0ErfuF";
const LEAGUE_PL = "l_4WFCIZ";
const LEAGUE_WSL = "l_v0000345";
const REALTIME_HOST = "live.gh409.e2e.invalid";
// Pin E2E clock to 19:30Z (20:30 Paris) on 2026-12-05 so KO_5H_AGO (14:30Z = 15:30 Paris) and
// KO_30M_AGO (19:00Z = 20:00 Paris) always land on the same Paris calendar day regardless of wall clock (Astra #11).
const NOW_MS = Date.parse("2026-12-05T19:30:00Z");
const DAY = 86_400_000;
const TODAY_PARIS = "2026-12-05";
const PREV_DAY_PARIS = "2026-12-04";
const KO_5H_AGO = "2026-12-05T14:30:00Z";
const KO_30M_AGO = "2026-12-05T19:00:00Z";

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

// --- Build UEFA UCL 36-club fixtures: Qualifying + J1..J5 named + J6..J8 unnamed ---
function buildUclFixtures() {
  const clubs = Array.from({ length: 36 }, (_, i) => ({
    id: `t_ucl${String(i + 1).padStart(2, "0")}`,
    name: i === 0 ? "FC Barcelona" : i === 35 ? "Manchester City FC" : `UEFA Club ${i + 1}`,
    image_url: null,
  }));
  const rows = [
    {
      id: "m_uclq01",
      season: "2026/2027",
      date: "2026-07-15",
      time_utc: "2026-07-15T18:00:00Z",
      status: "finished",
      round_name: "Qualifying",
      has_playoff: false,
      home_team: { id: "t_qext1", name: "Qual Club A", image_url: null },
      away_team: { id: "t_qext2", name: "Qual Club B", image_url: null },
      league: { id: LEAGUE_UCL, name: "Champions League", image_url: null },
      score_home: 2,
      score_away: 0,
    },
  ];
  const ids = Array.from({ length: 36 }, (_, i) => i);
  let ring = ids.slice(1);
  const t0 = Date.parse("2026-09-15T19:00:00Z");
  for (let r = 1; r <= 8; r++) {
    const order = [0, ...ring];
    for (let i = 0; i < 18; i++) {
      const ts = t0 + r * 14 * DAY + i * 60_000;
      const done = r <= 5;
      rows.push({
        id: `m_ucl${r}${String(i).padStart(2, "0")}`,
        season: "2026/2027",
        date: new Date(ts).toISOString().slice(0, 10),
        time_utc: new Date(ts).toISOString(),
        status: done ? "finished" : "not_started",
        round_name: done ? String(r) : null,
        has_playoff: false,
        home_team: clubs[order[i]],
        away_team: clubs[order[35 - i]],
        league: { id: LEAGUE_UCL, name: "Champions League", image_url: null },
        score_home: done ? 2 : null,
        score_away: done ? 1 : null,
      });
    }
    ring = [ring.at(-1), ...ring.slice(0, -1)];
  }
  return rows;
}

const UCL_FIXTURES = buildUclFixtures();
const UCL_J6_MATCH = UCL_FIXTURES.find((m) => m.id === "m_ucl600");

// --- Build LaLiga competition fixtures (J15 in progress + live Barça–Celta + rescheduled J16 Espanyol–Celta + sparse advance J23) ---
const LL_FIXTURES = [
  {
    id: "m_ll15dn",
    season: "2026/2027",
    date: PREV_DAY_PARIS,
    time_utc: new Date(NOW_MS - DAY).toISOString(),
    status: "finished",
    round_name: "15",
    has_playoff: false,
    home_team: { id: "t_ll1", name: "Athletic Club", image_url: null },
    away_team: { id: "t_ll2", name: "Real Madrid CF", image_url: null },
    league: { id: LEAGUE_LL, name: "LaLiga", image_url: null },
    score_home: 1,
    score_away: 2,
  },
  {
    id: "m_ll15lv",
    season: "2026/2027",
    date: TODAY_PARIS,
    time_utc: KO_30M_AGO,
    status: "not_started",
    round_name: "15",
    has_playoff: false,
    home_team: { id: "t_ll3", name: "FC Barcelona", image_url: null },
    away_team: { id: "t_ll4", name: "Real Club Celta de Vigo", image_url: null },
    league: { id: LEAGUE_LL, name: "LaLiga", image_url: null },
    score_home: null,
    score_away: null,
    forecast: { home: 0.89, draw: 0.08, away: 0.03 },
    rates: { home: 2.5, away: 0.4 },
  },
  {
    id: "m_ll16rs",
    season: "2026/2027",
    date: "2026-12-14",
    time_utc: "2026-12-13T14:00:00Z",
    status: "not_started",
    round_name: "16",
    has_playoff: false,
    home_team: { id: "t_ll5", name: "RCD Espanyol", image_url: null },
    away_team: { id: "t_ll4", name: "Real Club Celta de Vigo", image_url: null },
    league: { id: LEAGUE_LL, name: "LaLiga", image_url: null },
    score_home: null,
    score_away: null,
  },
  {
    id: "m_ll23ad",
    season: "2026/2027",
    date: TODAY_PARIS,
    time_utc: new Date(NOW_MS - 4 * 3600_000).toISOString(),
    status: "finished",
    round_name: "23",
    has_playoff: false,
    home_team: { id: "t_ll3", name: "FC Barcelona", image_url: null },
    away_team: { id: "t_ll6", name: "Club Atlético de Madrid", image_url: null },
    league: { id: LEAGUE_LL, name: "LaLiga", image_url: null },
    score_home: 2,
    score_away: 1,
  },
  {
    id: "m_ll23f1",
    season: "2026/2027",
    date: "2027-02-07",
    time_utc: "2027-02-07T15:00:00Z",
    status: "not_started",
    round_name: "23",
    has_playoff: false,
    home_team: { id: "t_ll1", name: "Athletic Club", image_url: null },
    away_team: { id: "t_ll5", name: "RCD Espanyol", image_url: null },
    league: { id: LEAGUE_LL, name: "LaLiga", image_url: null },
    score_home: null,
    score_away: null,
  },
  {
    id: "m_ll23f2",
    season: "2026/2027",
    date: "2027-02-07",
    time_utc: "2027-02-07T18:00:00Z",
    status: "not_started",
    round_name: "23",
    has_playoff: false,
    home_team: { id: "t_ll2", name: "Real Madrid CF", image_url: null },
    away_team: { id: "t_ll4", name: "Real Club Celta de Vigo", image_url: null },
    league: { id: LEAGUE_LL, name: "LaLiga", image_url: null },
    score_home: null,
    score_away: null,
  },
];

// --- Calendar fixtures for TODAY_PARIS ---
const CAL_DAY_FIXTURES = [
  {
    id: "m_prov5h",
    season: "2026/2027",
    date: TODAY_PARIS,
    time_utc: KO_5H_AGO,
    status: "not_started",
    round_name: "1",
    has_playoff: false,
    home_team: { id: "t_p1", name: "NK Rudeš Zagreb", image_url: null },
    away_team: { id: "t_p2", name: "NK Istra 1961", image_url: null },
    league: { id: LEAGUE_PL, name: "Premier League", country: "ENG", image_url: null },
    score_home: null,
    score_away: null,
  },
  {
    id: "m_sched1",
    season: "2026/2027",
    date: TODAY_PARIS,
    time_utc: KO_30M_AGO,
    status: "not_started",
    round_name: "1",
    has_playoff: false,
    home_team: { id: "t_p3", name: "Olympiakos FC", image_url: null },
    away_team: { id: "t_p4", name: "AEK Athens FC", image_url: null },
    league: { id: LEAGUE_PL, name: "Premier League", country: "ENG", image_url: null },
    score_home: null,
    score_away: null,
  },
];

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
  publicationVersion: "e2e-gh409-1",
  competitions: [
    { id: LEAGUE_UCL, name: "Champions League", country: "INT-2", providerCountry: "INT-2", imageUrl: null, seasons: ["2026/2027"] },
    { id: LEAGUE_LL, name: "LaLiga", country: "ESP", providerCountry: "ESP", imageUrl: null, seasons: ["2026/2027"] },
    { id: LEAGUE_PL, name: "Premier League", country: "ENG", providerCountry: "ENG", imageUrl: null, seasons: ["2026/2027"] },
    { id: LEAGUE_WSL, name: "Women's Super League", country: "ENG", providerCountry: "ENG", imageUrl: null, seasons: ["2026-2027"] },
  ],
  clubCountries: {},
  scouting: { version: 2, sourceDigest: "e2e-gh409-1" },
  seasons: [
    {
      id: "2026/2027",
      chunks: [
        { leagueId: LEAGUE_UCL, sourceDigest: "d-ucl", meta: { matchCount: UCL_FIXTURES.length, expectedFinishedMatches: 170, collectedMatches: 170, teamCount: 36, retrievedAt: new Date(NOW_MS).toISOString(), startDate: "2026-07-01", endDate: "2027-05-31" } },
        { leagueId: LEAGUE_LL, sourceDigest: "d-ll", meta: { matchCount: LL_FIXTURES.length, expectedFinishedMatches: 2, collectedMatches: 2, teamCount: 6, retrievedAt: new Date(NOW_MS).toISOString(), startDate: "2026-08-01", endDate: "2027-05-31" } },
        { leagueId: LEAGUE_PL, sourceDigest: "d-pl", meta: { matchCount: 2, expectedFinishedMatches: 0, collectedMatches: 0, teamCount: 4, retrievedAt: new Date(NOW_MS).toISOString(), startDate: "2026-08-01", endDate: "2027-05-31" } },
        { leagueId: LEAGUE_WSL, sourceDigest: "d-wsl", meta: { matchCount: 2, expectedFinishedMatches: 2, collectedMatches: 2, teamCount: 4, retrievedAt: new Date(NOW_MS).toISOString(), startDate: "2026-08-01", endDate: "2027-05-31" } },
      ],
    },
  ],
};

async function installStubs(context, state) {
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
  await context.route("**/api/fixtures/season*", (r) => {
    const u = new URL(r.request().url());
    const league = u.searchParams.get("league");
    const season = u.searchParams.get("season");
    state.seasonUrls.push({ league, season, url: u.pathname + u.search });
    if (season && /^\d{4}-\d{4}$/.test(season)) {
      state.hyphen400s.push(u.search);
      return reply(r, { ok: false, error: { code: "INVALID_PARAMETER" } }, 400);
    }
    const matches =
      league === LEAGUE_UCL
        ? UCL_FIXTURES
        : league === LEAGUE_LL
          ? LL_FIXTURES
          : league === LEAGUE_WSL
            ? [
                { id: "m_v0802385", season: "2026-2027", date: "2026-09-04", time_utc: null, status: "finished", round_name: "1", has_playoff: false, home_team: { id: "t_w1", name: "London City" }, away_team: { id: "t_w2", name: "Man Utd W" }, league: { id: LEAGUE_WSL, name: "Women's Super League" }, score_home: 2, score_away: 1 },
                { id: "m_v0802386", season: "2026-2027", date: "2026-09-11", time_utc: null, status: "finished", round_name: "2", has_playoff: false, home_team: { id: "t_w2", name: "Man Utd W" }, away_team: { id: "t_w1", name: "London City" }, league: { id: LEAGUE_WSL, name: "Women's Super League" }, score_home: 1, score_away: 0 },
              ]
            : CAL_DAY_FIXTURES;
    return reply(r, { meta: { generation: "e2e-gh409-1", count: matches.length }, data: { matches } });
  });
  await context.route("**/api/fixtures?*", (r) => {
    const u = new URL(r.request().url());
    const from = u.searchParams.get("from");
    const to = u.searchParams.get("to");
    // Simulate a truncated week read (7-day span cuts off on PREV_DAY_PARIS) vs complete single-day read
    if (from && to && to === TODAY_PARIS && from === PREV_DAY_PARIS) {
      return reply(r, {
        pagination: { generation: "e2e-gh409-1", nextCursor: null },
        data: { matches: CAL_DAY_FIXTURES },
      });
    }
    // Week span: return truncated page ending on PREV_DAY_PARIS with nextCursor so coveredDay(TODAY_PARIS) === false!
    return reply(r, {
      pagination: { generation: "e2e-gh409-1", nextCursor: "more-pages" },
      data: {
        matches: [
          {
            id: "m_prevday",
            season: "2026/2027",
            date: PREV_DAY_PARIS,
            time_utc: new Date(NOW_MS - DAY).toISOString(),
            status: "finished",
            round_name: "1",
            home_team: { id: "t_prev1", name: "Prev H" },
            away_team: { id: "t_prev2", name: "Prev A" },
            league: { id: LEAGUE_PL, name: "Premier League", country: "ENG" },
            score_home: 1,
            score_away: 0,
          },
        ],
      },
    });
  });
  await context.route("**/api/matchdays*", (r) => reply(r, { matches: {} }, 503));
  await context.route("**/api/read/league*", (r) =>
    reply(r, {
      meta: { generation: "e2e-gh409-1" },
      data: {
        competition: { id: LEAGUE_LL, name: "LaLiga", country: "ESP" },
        season: "2026/2027",
        fixtures: LL_FIXTURES,
        matches: [],
        standings: [],
        clubs: [],
        players: [],
      },
    }),
  );
  await context.route("**/api/matches/m_ucl600/summary*", (r) =>
    reply(r, {
      data: {
        match: {
          id: "m_ucl600",
          season: "2026/2027",
          leagueId: LEAGUE_UCL,
          league: "Champions League",
          date: UCL_J6_MATCH.date,
          timeUtc: UCL_J6_MATCH.time_utc,
          status: "not_started",
          roundName: null,
          home: { id: UCL_J6_MATCH.home_team.id, name: UCL_J6_MATCH.home_team.name, imageUrl: null, score: null },
          away: { id: UCL_J6_MATCH.away_team.id, name: UCL_J6_MATCH.away_team.name, imageUrl: null, score: null },
          stats: [],
          shots: [],
          leadingPlayers: [],
          coverage: {},
        },
      },
    }),
  );
  await context.route("**/api/matches/m_post01/summary*", (r) =>
    reply(r, {
      data: {
        match: {
          id: "m_post01",
          season: "2026/2027",
          leagueId: LEAGUE_PL,
          league: "Premier League",
          date: TODAY_PARIS,
          timeUtc: KO_5H_AGO,
          status: "postponed",
          roundName: "14",
          home: { id: "t_p1", name: "Club Post A", imageUrl: null, score: null },
          away: { id: "t_p2", name: "Club Post B", imageUrl: null, score: null },
          stats: [],
          shots: [],
          leadingPlayers: [],
          coverage: {},
        },
      },
    }),
  );
  await context.route("**/api/matches/m_v0802385/summary*", (r) =>
    reply(r, {
      data: {
        match: {
          id: "m_v0802385",
          season: "2026-2027",
          leagueId: LEAGUE_WSL,
          league: "Women's Super League",
          date: "2026-09-04",
          timeUtc: null,
          status: "finished",
          roundName: "1",
          home: { id: "t_w1", name: "London City", imageUrl: null, score: 2 },
          away: { id: "t_w2", name: "Man Utd W", imageUrl: null, score: 1 },
          stats: [],
          shots: [],
          leadingPlayers: [],
          coverage: {},
        },
      },
    }),
  );
  await context.route("**/api/matches/*/lineups*", (r) => reply(r, { data: { home: null, away: null } }));
  await context.route("**/api/matches/*/events*", (r) => reply(r, { data: { events: [] } }));
  await context.route("**/api/matches/*/shots*", (r) => reply(r, { data: { shots: [] } }));
  await context.route("**/api/matches/*/stats*", (r) => reply(r, { data: { periods: [] } }));
  await context.route("**/api/matches/*/players*", (r) => reply(r, { data: { players: [] } }));
  await context.route("**/api/matches/*/absences*", (r) => reply(r, { data: { home: [], away: [] } }));
  await context.route("**/api/matches/*/injuries*", (r) => reply(r, { data: { home: [], away: [] } }));
  await context.route("**/api/forecasts/live*", (r) => reply(r, { error: "none" }, 404));
  await context.route("**/api/forecasts/match*", (r) => reply(r, { error: "none" }, 404));
  await context.route("**/api/forecasts/season*", (r) => reply(r, { error: "none" }, 404));
  await context.route("**/api/standings*", (r) => reply(r, { tables: [] }));
  await context.route("**/live/config*", (r) => reply(r, { enabled: true, http: REALTIME_HOST, realtime: REALTIME_HOST, key: "da2-e2e-key" }));
  await context.route("**/live/scores*", (r) =>
    reply(r, {
      updatedAt: new Date(NOW_MS).toISOString(),
      matches: {
        m_prov5h: {
          match: "m_prov5h",
          revision: 99,
          generation: 1,
          status: "finished",
          provisional: true,
          score: { home: 2, away: 1 },
          reds: { home: 0, away: 0 },
          families: { score: "live", events: "live", stats: "live" },
        },
        m_sched1: {
          match: "m_sched1",
          revision: 1,
          generation: 1,
          status: "scheduled",
          provisional: false,
          score: { home: null, away: null },
          reds: { home: 0, away: 0 },
          families: { score: "live", events: "live", stats: "live" },
        },
        m_ll15lv: {
          match: "m_ll15lv",
          revision: 45,
          generation: 1,
          status: "in_play",
          provisional: false,
          minute: 28,
          minuteAdded: null,
          period: "first_half",
          score: { home: 2, away: 1 },
          reds: { home: 0, away: 0 },
          updatedAt: new Date(NOW_MS).toISOString(),
          freshAt: new Date(NOW_MS).toISOString(),
          families: { score: "live", events: "live", stats: "live" },
        },
      },
    }),
  );
  await context.route("**/live/matches/*", (r) => reply(r, { error: "not found" }, 404));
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
  const evidence = { base, todayParis: TODAY_PARIS, checks: [] };

  try {
    // ===== Desktop (1440x900) =====
    const state = { seasonUrls: [], hyphen400s: [] };
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: "fr-FR" });
    await installStubs(ctx, state);
    const page = await ctx.newPage();
    await page.clock.install({ time: NOW_MS });
    const pageErrors = [];
    page.on("pageerror", (err) => pageErrors.push(String(err)));

    // 1. UCL upcoming J6 match (m_ucl600) -> MatchNav present with J5->J6 & Qualifications + 1..8 in Picker
    await page.goto(`${base}/matchs/?id=m_ucl600&competition=${LEAGUE_UCL}&sourceSeason=2026%2F2027`, { waitUntil: "domcontentloaded" });
    await page.waitForSelector('[data-match-tile="m_ucl600"]', { timeout: 15_000 });
    const uclStrip = await page.$$eval("[data-match-strip] [data-match-tile]", (els) =>
      els.map((e) => ({ id: e.getAttribute("data-match-tile"), head: e.querySelector("small")?.textContent?.trim() || "" })),
    );
    assert.ok(uclStrip.some((t) => t.id === "m_ucl600" && t.head.startsWith("J6")), `UCL J6 tile missing: ${JSON.stringify(uclStrip)}`);
    assert.ok(uclStrip.some((t) => t.head.startsWith("J5")), `UCL J5 must precede J6: ${JSON.stringify(uclStrip)}`);
    await page.click("[data-match-picker]");
    await page.waitForSelector('[data-round="regular:8"]', { timeout: 10_000 });
    const uclPicker = await page.$$eval("[data-round]", (els) => els.map((e) => ({ key: e.getAttribute("data-round"), text: e.textContent?.trim() })));
    assert.equal(uclPicker.length, 9, `UCL picker must have Qualifications + J1..J8 (9 rounds), got ${JSON.stringify(uclPicker)}`);
    assert.ok(uclPicker.some((r) => r.text === "Qualifications"), `Qualifying must localize to Qualifications, got ${JSON.stringify(uclPicker)}`);
    await page.keyboard.press("Escape");
    await page.screenshot({ path: join(out, "desktop-ucl-j6-matchnav.png"), fullPage: false });
    evidence.checks.push({ scenario: "desktop-ucl-j6-matchnav", uclPickerCount: uclPicker.length, sampleStrip: uclStrip.slice(0, 6) });

    // 2. Postponed match on MatchDetail (m_post01) — verify Reporté, no — – —, no post-match KPIs, reduced tabs
    await page.goto(`${base}/matchs/?id=m_post01&competition=${LEAGUE_PL}&sourceSeason=2026%2F2027`, { waitUntil: "domcontentloaded" });
    await page.waitForSelector(".match-status", { timeout: 15_000 });
    const postCheck = await page.evaluate(() => ({
      statusText: document.querySelector(".match-status")?.textContent?.trim() || "",
      scoreText: document.querySelector(".scoreboard-score")?.textContent?.trim() || "",
      hasKpis: Boolean(document.querySelector(".match-kpis")),
      tabs: [...document.querySelectorAll('.match-view-tabs [role="tab"]')].map((e) => e.textContent?.trim()),
    }));
    assert.match(postCheck.statusText, /Reporté/, `Postponed MatchDetail must show Reporté, got: ${postCheck.statusText}`);
    assert.doesNotMatch(postCheck.statusText, /Score en cours de collecte/i);
    assert.doesNotMatch(postCheck.scoreText, /—\s*–\s*—/);
    assert.equal(postCheck.hasKpis, false, "Postponed MatchDetail must NOT render empty post-match KPI strip");
    assert.equal(postCheck.tabs.includes("Statistiques"), false, `Postponed match must not open post-match Statistiques tab: ${JSON.stringify(postCheck.tabs)}`);
    await page.screenshot({ path: join(out, "desktop-postponed-match.png"), fullPage: false });
    evidence.checks.push({ scenario: "desktop-postponed-match", ...postCheck });

    // 3. Calendar (/matchs/?day=TODAY_PARIS)
    await page.goto(`${base}/matchs/?day=${TODAY_PARIS}`, { waitUntil: "domcontentloaded" });
    await page.waitForSelector('[data-fixture-id="m_prov5h"][data-state="over"]', { timeout: 15_000 });
    const calCheck = await page.evaluate(() => {
      const prov = document.querySelector('[data-fixture-id="m_prov5h"]');
      const sched = document.querySelector('[data-fixture-id="m_sched1"]');
      const activeDay = document.querySelector('.calendar-day[aria-current="date"]');
      const roundMeta = document.querySelector(".calendar-group-meta")?.innerHTML || "";
      const liveFilter = document.querySelector("[data-live-filter]");
      return {
        provState: prov?.getAttribute("data-state"),
        provMid: prov?.querySelector(".calendar-mid")?.textContent?.trim(),
        schedState: sched?.getAttribute("data-state"),
        schedMidState: sched?.querySelector(".calendar-mid")?.getAttribute("data-state"),
        activeDayCount: activeDay?.querySelector(".calendar-day-count")?.textContent?.trim(),
        roundMeta,
        hasLiveFilter: Boolean(liveFilter),
      };
    });
    assert.equal(calCheck.provState, "over");
    assert.equal(calCheck.provMid, "2 – 1");
    assert.equal(calCheck.schedState, "upcoming");
    assert.equal(calCheck.schedMidState, "upcoming", `Scheduled calendar-mid must have data-state="upcoming", got ${calCheck.schedMidState}`);
    assert.equal(calCheck.hasLiveFilter, false);
    assert.equal(calCheck.activeDayCount, "2 matchs");
    assert.ok(calCheck.roundMeta.includes("1<sup>re</sup> journée"), `Expected 1re journée, got: ${calCheck.roundMeta}`);
    await page.screenshot({ path: join(out, "desktop-calendar-provisional-5h.png"), fullPage: false });
    evidence.checks.push({ scenario: "desktop-calendar-provisional-5h", ...calCheck });

    // 4. LaLiga Competition Schedule (/competitions/?id=l_0ErfuF):
    //    - Survives /api/matchdays 503 via fixture round_name fallback
    //    - Defaults to in-progress J15 (NOT sparse advance J23)
    //    - Renders live Barça–Celta "2 – 1 · 28’" (NOT tab=upcoming)
    //    - Renders rescheduled J16 Espanyol–Celta with Paris date "13 déc. 2026" (NOT stale "14 déc. 2026")
    await page.goto(`${base}/competitions/?id=${LEAGUE_LL}`, { waitUntil: "domcontentloaded" });
    await page.waitForSelector(".matchday-heading", { timeout: 15_000 }).catch(async () => {
      // Click "Matchs" tab if overview is default
      const tab = page.locator('[role="tab"], button').filter({ hasText: /^Matchs$/i }).first();
      if (await tab.count()) await tab.click();
      await page.waitForSelector(".matchday-heading", { timeout: 15_000 });
    });
    await page.waitForFunction(
      () => [...document.querySelectorAll(".match-row")].some((el) => (el.textContent || "").includes("2 – 1")),
      { timeout: 15_000 },
    );
    const compCheck = await page.evaluate(() => {
      const heading = document.querySelector(".matchday-heading")?.textContent?.trim() || "";
      const nextHeading = document.querySelector(".matchday-next-heading")?.textContent?.trim() || "";
      const rows = [...document.querySelectorAll(".match-row")].map((el) => ({
        href: el.getAttribute("href") || "",
        date: el.querySelector(".match-date")?.textContent?.trim() || "",
        score: el.querySelector(".score")?.textContent?.trim() || "",
        text: el.textContent?.trim() || "",
      }));
      return { heading, nextHeading, rows };
    });
    assert.match(compCheck.heading, /15/, `LaLiga schedule must default to J15 over sparse advance J23, got: ${compCheck.heading}`);
    const liveRow = compCheck.rows.find((r) => r.text.includes("FC Barcelona") && r.text.includes("Celta"));
    assert.ok(liveRow && liveRow.score.includes("2 – 1") && liveRow.score.includes("28’"), `Live competition row must show 2 – 1 · 28’, got: ${JSON.stringify(liveRow)}`);
    assert.equal(liveRow.href.includes("tab=upcoming"), false, `Live competition row must NOT link to tab=upcoming: ${liveRow.href}`);
    const reschRow = compCheck.rows.find((r) => r.text.includes("Espanyol"));
    assert.ok(reschRow && reschRow.date.includes("13 déc. 2026"), `Rescheduled J16 row must show Paris date 13 déc. 2026, got: ${JSON.stringify(reschRow)}`);
    await page.screenshot({ path: join(out, "desktop-laliga-schedule-live-and-dates.png"), fullPage: false });
    evidence.checks.push({ scenario: "desktop-laliga-schedule-live-and-dates", heading: compCheck.heading, nextHeading: compCheck.nextHeading, liveRow, reschRow });

    // 5. Native l_v* hyphenated season (m_v0802385, 2026-2027) -> normalized to 2026/2027 with ZERO HTTP 400!
    state.seasonUrls = [];
    state.hyphen400s = [];
    await page.goto(`${base}/matchs/?id=m_v0802385&competition=${LEAGUE_WSL}&sourceSeason=2026-2027`, { waitUntil: "domcontentloaded" });
    await page.waitForSelector('[data-match-tile="m_v0802385"]', { timeout: 15_000 });
    assert.deepEqual(state.hyphen400s, [], `Must emit ZERO hyphenated season 400s, got ${JSON.stringify(state.hyphen400s)}`);
    assert.ok(state.seasonUrls.some((x) => x.league === LEAGUE_WSL && x.season === "2026/2027"), `Expected normalized 2026/2027 fetch, got ${JSON.stringify(state.seasonUrls)}`);
    evidence.checks.push({ scenario: "desktop-native-hyphen-season", seasonUrls: state.seasonUrls });

    const overflowDesktop = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
    assert.equal(overflowDesktop, false, "zero desktop horizontal overflow");
    assert.deepEqual(pageErrors, [], `zero desktop pageerrors, got ${pageErrors}`);
    await ctx.close();

    // ===== Mobile (393x852) =====
    const mState = { seasonUrls: [], hyphen400s: [] };
    const mCtx = await browser.newContext({ ...devices["iPhone 14"], viewport: { width: 393, height: 852 }, locale: "fr-FR" });
    await installStubs(mCtx, mState);
    const mPage = await mCtx.newPage();
    await mPage.clock.install({ time: NOW_MS });
    const mErrors = [];
    mPage.on("pageerror", (err) => mErrors.push(String(err)));

    await mPage.goto(`${base}/matchs/?id=m_ucl600&competition=${LEAGUE_UCL}&sourceSeason=2026%2F2027`, { waitUntil: "domcontentloaded" });
    await mPage.waitForSelector('[data-match-tile="m_ucl600"]', { timeout: 15_000 });
    await mPage.screenshot({ path: join(out, "mobile-ucl-j6-matchnav.png"), fullPage: false });
    const mOverflow = await mPage.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
    assert.equal(mOverflow, false, "zero mobile horizontal overflow");
    assert.deepEqual(mErrors, [], `zero mobile pageerrors, got ${mErrors}`);
    evidence.checks.push({ scenario: "mobile-ucl-j6-matchnav", overflow: mOverflow });
    await mCtx.close();

    await writeFile(join(out, "summary.json"), JSON.stringify(evidence, null, 2));
    console.log("E2E_GH409_OK", JSON.stringify({ checks: evidence.checks.length }));
  } finally {
    await browser.close();
  }
}

run().catch((err) => {
  console.error(err);
  process.exit(1);
});
