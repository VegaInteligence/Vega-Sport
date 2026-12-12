// Live v2 end-to-end verification in real Chromium (desktop 1280x800 + mobile 393x852, GH #391 / VI-205).
// Verifies on a real built Next.js site with deterministic offline-stubbed API + live endpoints:
//   1. /matchs (PL-72, PL-74):
//      - Calls batch GET /live/scores (ZERO per-match /live/matches/{id} detail calls).
//      - Floats competitions with active live matches to the top ahead of finished/upcoming competitions.
//      - Renders real live score + minute (2 – 1 · 67’) on live rows.
//      - Renders "En direct (1)" filter pill and toggles live-only filtering cleanly.
//   2. /matchs/?id=m_v20260001 (PL-69, PL-70, PL-73, PL-75, PL-76, PL-77):
//      - MatchNav recovers from a mid-session 409 PUBLICATION_CHANGED via unpinned /api/fixtures
//        and shows a sibling live tile score/clock via GET /live/scores.
//      - Live timeline renders assist ("Passe de Ousmane Dembélé") & substitution ("à la place de Bradley Barcola")
//        directly from relatedPlayerName even before lineups resolve.
//      - Live stats render expanded metrics (xG 1,85, Grosses occasions, Arrêts, Passes tentées, etc.).
//      - Win probability readout sums to exactly 100 % under 3-way largest-remainder rounding.
//      - Live tab bar hides broken post-match 404 tabs (Résumé, Statistiques, Analyses) until core arrives.
//      - Compositions tab renders live goal/card/sub markers and "Entrés en jeu" from live.events with
//        ZERO requests to /events, /players, /grades, or /api/forecasts/odds.
//      - Mobile formation ("4-2-3-1") stays on a single line (.scoreboard-formation nowrap).
//      - Zero pageerror and zero horizontal overflow on desktop and mobile.
//
// Usage:
//   PLAYWRIGHT_CORE=/path/to/playwright-core node tests/e2e/live-v2.e2e.mjs <base-url> <evidence-dir>
import assert from "node:assert/strict";
import { mkdir, writeFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { join } from "node:path";

const [base = "http://127.0.0.1:3000", out = "docs/audits/2026-12-05/preuves/gh391-live-v2"] = process.argv.slice(2);
const { chromium, devices } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_CORE || "playwright");

const MATCH_ID = "m_v2026001";
const SIBLING_ID = "m_v2026002";
const FINISHED_ID = "m_v2026003";
const LEAGUE_L1 = "l_3FJFUl";
const LEAGUE_L2 = "l_2b0000";
const REALTIME_HOST = "live.v2.e2e.invalid";

const NOW_MS = Date.now();
const PARIS_PARTS = Object.fromEntries(
  new Intl.DateTimeFormat("en-GB", {
    timeZone: "Europe/Paris",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  })
    .formatToParts(new Date(NOW_MS))
    .map((p) => [p.type, Number(p.value)]),
);
const PARIS_HOUR = PARIS_PARTS.hour;
const PARIS_MINUTES_INTO_DAY = PARIS_HOUR * 60 + (PARIS_PARTS.minute || 0);
// Keep both fixtures strictly on TODAY_PARIS regardless of time of day (even 00:00:30 CET, R2-P3-5).
const KICKOFF_OFFSET_MIN = Math.min(75, Math.max(0, PARIS_MINUTES_INTO_DAY - 1));
const KICKOFF_ISO = new Date(NOW_MS - KICKOFF_OFFSET_MIN * 60_000).toISOString();
const OTHER_IS_UPCOMING = PARIS_HOUR < 21;
const OTHER_ISO = new Date(NOW_MS + (OTHER_IS_UPCOMING ? 2 : -3) * 3600_000).toISOString();
const TODAY_PARIS = new Intl.DateTimeFormat("en-CA", { timeZone: "Europe/Paris" }).format(new Date(NOW_MS));

const HOME = { id: "t_41iFW3", name: "Paris Saint-Germain" };
const AWAY = { id: "t_2lHmy6", name: "Olympique Lyonnais" };
const SIB_H = { id: "t_0tnX1I", name: "Olympique de Marseille" };
const SIB_A = { id: "t_2ihyjC", name: "AS Monaco" };

const CORS_HEADERS = {
  "access-control-allow-origin": "*",
  "access-control-allow-headers": "*",
  "access-control-allow-methods": "GET, HEAD, OPTIONS",
  "access-control-expose-headers": "ETag, Content-Length, Cache-Control, Age, X-Cache, X-Data-Source, Server-Timing, Retry-After",
  "cache-control": "no-store",
};

const MANIFEST = {
  schemaVersion: 5,
  storage: "aws-relational",
  capabilities: {
    boundedSearch: true,
    fixturePaginationOrder: true,
    seasonFixtures: true,
    versionedPartitions: true,
    playerGradeRanking: true,
    actorSummary: true,
    wholeSelection: true,
    roleGroups: true,
    playerProfiles: true,
    marketValues: true,
    versionedReads: { league: true, club: true, player: true, europeMatches: true },
    playedLeague: true,
    resolvedMedia: false,
    boundedArchive: true,
    compactReads: { home: true, players: true, clubs: true, player: true, club: true, league: true, performance: true, discipline: true, presence: true },
  },
  defaultSeason: "2026/2027",
  retrievedAt: KICKOFF_ISO,
  publishedAt: KICKOFF_ISO,
  publicationVersion: "e2e-pub-n",
  competitions: [
    { id: LEAGUE_L1, name: "Ligue 1", country: "FRA", providerCountry: "FRA", imageUrl: null, seasons: ["2026/2027"] },
    { id: LEAGUE_L2, name: "Ligue 2", country: "FRA", providerCountry: "FRA", imageUrl: null, seasons: ["2026/2027"] },
  ],
  clubCountries: {},
  scouting: { version: 2, sourceDigest: "e2e-pub-n" },
  seasons: [
    {
      id: "2026/2027",
      chunks: [
        {
          leagueId: LEAGUE_L1,
          sourceDigest: "digest-l1",
          meta: { matchCount: 306, expectedFinishedMatches: 120, collectedMatches: 120, teamCount: 18, retrievedAt: KICKOFF_ISO, startDate: "2026-08-01", endDate: "2027-06-30" },
        },
        {
          leagueId: LEAGUE_L2,
          sourceDigest: "digest-l2",
          meta: { matchCount: 306, expectedFinishedMatches: 120, collectedMatches: 120, teamCount: 18, retrievedAt: KICKOFF_ISO, startDate: "2026-08-01", endDate: "2027-06-30" },
        },
      ],
    },
  ],
};

const FIXTURES_CALENDAR = [
  {
    id: FINISHED_ID,
    season: "2026/2027",
    date: TODAY_PARIS,
    time_utc: OTHER_ISO,
    status: OTHER_IS_UPCOMING ? "not_started" : "finished",
    finished: !OTHER_IS_UPCOMING,
    round_name: "15",
    league: { id: LEAGUE_L1, name: "Ligue 1" },
    home_team: { id: SIB_H.id, name: SIB_H.name, image_url: null },
    away_team: { id: SIB_A.id, name: SIB_A.name, image_url: null },
    score_home: OTHER_IS_UPCOMING ? null : 1,
    score_away: OTHER_IS_UPCOMING ? null : 0,
  },
  {
    id: MATCH_ID,
    season: "2026/2027",
    date: TODAY_PARIS,
    time_utc: KICKOFF_ISO,
    status: "in_play",
    finished: false,
    round_name: "15",
    league: { id: LEAGUE_L2, name: "Ligue 2" },
    home_team: { id: HOME.id, name: HOME.name, image_url: null },
    away_team: { id: AWAY.id, name: AWAY.name, image_url: null },
    score_home: null,
    score_away: null,
  },
];

const FIXTURES_SEASON_L1 = [
  {
    id: MATCH_ID,
    season: "2026/2027",
    date: TODAY_PARIS,
    time_utc: KICKOFF_ISO,
    status: "in_play",
    finished: false,
    round_name: "15",
    league: { id: LEAGUE_L1, name: "Ligue 1" },
    home_team: { id: HOME.id, name: HOME.name, image_url: null },
    away_team: { id: AWAY.id, name: AWAY.name, image_url: null },
    score_home: null,
    score_away: null,
  },
  {
    id: SIBLING_ID,
    season: "2026/2027",
    date: TODAY_PARIS,
    time_utc: KICKOFF_ISO,
    status: "in_play",
    finished: false,
    round_name: "15",
    league: { id: LEAGUE_L1, name: "Ligue 1" },
    home_team: { id: SIB_H.id, name: SIB_H.name, image_url: null },
    away_team: { id: SIB_A.id, name: SIB_A.name, image_url: null },
    score_home: null,
    score_away: null,
  },
];

const SUMMARY = {
  id: MATCH_ID,
  season: "2026/2027",
  leagueId: LEAGUE_L1,
  league: "Ligue 1",
  summaryVersion: 1,
  date: TODAY_PARIS,
  timeUtc: KICKOFF_ISO,
  status: "in_play",
  home: { ...HOME, score: null, formation: "4-2-3-1" },
  away: { ...AWAY, score: null, formation: "3-4-2-1" },
  shots: [],
  stats: [],
  leadingPlayers: [],
  coverage: {},
};

const LIVE_SCORES = {
  generatedAt: new Date(NOW_MS).toISOString(),
  matches: {
    [MATCH_ID]: {
      match: MATCH_ID,
      revision: 6,
      status: "in_play",
      minute: 67,
      minuteAdded: null,
      period: "second_half",
      score: { home: 2, away: 1 },
      updatedAt: new Date(NOW_MS - 10_000).toISOString(),
      families: { score: "live", events: "live", stats: "live" },
    },
    [SIBLING_ID]: {
      match: SIBLING_ID,
      revision: 3,
      status: "in_play",
      minute: 54,
      minuteAdded: null,
      period: "second_half",
      score: { home: 1, away: 1 },
      updatedAt: new Date(NOW_MS - 10_000).toISOString(),
      families: { score: "live", events: "live", stats: "live" },
    },
  },
};

const LIVE_DETAIL = {
  match: MATCH_ID,
  revision: 6,
  status: "in_play",
  provisional: false,
  minute: 67,
  minuteAdded: null,
  period: "second_half",
  score: { home: 2, away: 1 },
  kickoffAt: KICKOFF_ISO,
  homeTeam: HOME.id,
  awayTeam: AWAY.id,
  finishedAt: null,
  updatedAt: new Date(NOW_MS - 10_000).toISOString(),
  families: { score: "live", events: "live", stats: "live" },
  events: [
    {
      seq: 1, revision: 2, type: "goal", minute: 22, minuteAdded: null, period: "first_half",
      teamId: HOME.id, player: "p_h1", relatedPlayer: "p_h2",
      playerName: "Bradley Barcola", relatedPlayerName: "Ousmane Dembélé", cancelled: false,
    },
    {
      seq: 2, revision: 4, type: "goal", minute: 51, minuteAdded: null, period: "second_half",
      teamId: AWAY.id, player: "p_a1", relatedPlayer: null,
      playerName: "Rayan Cherki", relatedPlayerName: null, cancelled: false,
    },
    {
      seq: 3, revision: 5, type: "goal", minute: 60, minuteAdded: null, period: "second_half",
      teamId: HOME.id, player: "p_h2", relatedPlayer: null,
      playerName: "Ousmane Dembélé", relatedPlayerName: null, cancelled: false,
    },
    {
      seq: 4, revision: 6, type: "substitution", minute: 64, minuteAdded: null, period: "second_half",
      teamId: HOME.id, player: "p_h12", relatedPlayer: "p_h1",
      playerName: "Désiré Doué", relatedPlayerName: "Bradley Barcola", cancelled: false,
    },
  ],
  stats: [
    {
      teamId: HOME.id, revision: 6,
      possessionPct: 61, xg: 1.85, totalShots: 14, shotsOnTarget: 6, shotsOffTarget: 5,
      blockedShots: 3, shotsInsideBox: 9, bigChances: 3, keeperSaves: 2,
      corners: 6, offsides: 2, passes: 412, accuratePasses: 365, fouls: 8, yellowCards: 1, redCards: 0,
    },
    {
      teamId: AWAY.id, revision: 6,
      possessionPct: 39, xg: 0.72, totalShots: 7, shotsOnTarget: 3, shotsOffTarget: 3,
      blockedShots: 1, shotsInsideBox: 4, bigChances: 1, keeperSaves: 4,
      corners: 3, offsides: 1, passes: 268, accuratePasses: 215, fouls: 12, yellowCards: 2, redCards: 0,
    },
  ],
};

const LINEUPS = {
  home: {
    confirmed: true,
    formation: "4-2-3-1",
    coach: "Luis Enrique",
    starters: [
      { player_id: "p_h1", name: "Bradley Barcola", shirt_number: 29, x: 0.72, y: 0.25, position_id: 27 },
      { player_id: "p_h2", name: "Ousmane Dembélé", shirt_number: 10, x: 0.72, y: 0.75, position_id: 27 },
    ],
    subs: [
      { player_id: "p_h12", name: "Désiré Doué", shirt_number: 14 },
      { player_id: "p_h13", name: "Lee Kang-in", shirt_number: 19 },
    ],
  },
  away: {
    confirmed: true,
    formation: "3-4-2-1",
    coach: "Pierre Sage",
    starters: [
      { player_id: "p_a1", name: "Rayan Cherki", shirt_number: 18, x: 0.68, y: 0.5, position_id: 26 },
    ],
    subs: [
      { player_id: "p_a12", name: "Saïd Benrahma", shirt_number: 17 },
    ],
  },
};

// Pre-match probabilities chosen specifically so naive Math.round() would sum to 99% (33+33+33):
// PL-77 shareTriplet() must yield exact 100% sum!
const WIN_PROB = {
  status: "in_play",
  lineups: true,
  rates: { home: 1.4, away: 1.4 },
  rho: 0,
  inplay: {
    profile: [0.14, 0.16, 0.16, 0.16, 0.16, 0.16, 0.06],
    down: 0.72,
    up: 1.25,
    ahead: 0.9,
    behind: 1.1,
  },
  points: [
    { minute: 0, home: 0.334, draw: 0.334, away: 0.332, score: [0, 0] },
    { minute: 45, home: 0.554, draw: 0.224, away: 0.222, score: [1, 0] },
    { minute: 67, home: 0.664, draw: 0.168, away: 0.168, score: [2, 1] },
  ],
  events: [
    { minute: 22, kind: "goal", side: "home" },
    { minute: 51, kind: "goal", side: "away" },
    { minute: 60, kind: "goal", side: "home" },
  ],
};

const DESKTOP = { viewport: { width: 1280, height: 800 } };
const MOBILE = { ...devices["iPhone 15"], viewport: { width: 393, height: 852 } };

await mkdir(out, { recursive: true });
const browser = await chromium.launch();
const report = { base, matchId: MATCH_ID, today: TODAY_PARIS, runs: [] };

try {
  for (const [label, device] of [["desktop", DESKTOP], ["mobile", MOBILE]]) {
    const context = await browser.newContext({ ...device, locale: "fr-FR", colorScheme: "dark" });
    const page = await context.newPage();
    page.setDefaultTimeout(15_000);

    const run = { label, viewport: device.viewport, errors: [], requests: [], checks: {} };
    report.runs.push(run);

    await page.addInitScript(() => {
      localStorage.setItem("vega.consent.v1", JSON.stringify({ measurement: false, at: "2026-12-05T00:00:00Z" }));
    });
    page.on("pageerror", (err) => run.errors.push(err.message));
    page.on("request", (req) => {
      const u = req.url();
      if (u.includes("/api/") || u.includes("/live/")) run.requests.push(u);
    });

    const reply = (route, json, status = 200) => route.fulfill({ status, headers: CORS_HEADERS, json });

    // Catch-all 404 first (Playwright evaluates most-recently registered route first).
    await context.route("**/api/**", (route) => reply(route, { error: "unavailable" }, 404));
    await context.route("**/api/status*", (route) => reply(route, { ok: true, storage: "aws-relational", publicationVersion: "e2e-pub-n" }));
    await context.route("**/api/dashboard/manifest*", (route) => reply(route, MANIFEST));
    await context.route("**/api/visitor-country*", (route) => reply(route, { country: "FR" }));
    await context.route("**/api/consent-region*", (route) => reply(route, { region: "EU", consentRequired: true }));
    await context.route("**/api/seasons/partition*", (route) =>
      reply(route, { data: { matches: [], fixtures: [], teams: [], players: [], appearances: [], standings: [] }, pagination: { generation: "e2e-pub-n", nextCursor: null } }),
    );
    await context.route("**/api/fixtures/season*", (route) =>
      reply(route, { error: { code: "PUBLICATION_CHANGED" } }, 409),
    );
    await context.route("**/api/fixtures?*", (route) => {
      const url = new URL(route.request().url());
      if (url.searchParams.get("generation") === "e2e-pub-n" && url.searchParams.get("league") === LEAGUE_L1) {
        return reply(route, { error: { code: "PUBLICATION_CHANGED" } }, 409);
      }
      if (url.searchParams.get("league") === LEAGUE_L1) {
        return reply(route, { data: { matches: FIXTURES_SEASON_L1 }, pagination: { generation: "e2e-pub-n1", nextCursor: null } });
      }
      return reply(route, { data: { matches: FIXTURES_CALENDAR }, pagination: { generation: "e2e-pub-n", nextCursor: null } });
    });
    await context.route("**/api/matches/" + MATCH_ID + "/summary*", (route) => reply(route, { data: { match: SUMMARY } }));
    await context.route("**/api/matches/" + MATCH_ID + "/lineups*", (route) => reply(route, { data: LINEUPS }));
    await context.route("**/api/matches/" + MATCH_ID + "/injuries*", (route) => reply(route, { data: { home: [], away: [] } }));
    await context.route("**/api/forecasts/live*", (route) => reply(route, WIN_PROB));
    await context.route("**/live/config*", (route) =>
      reply(route, { enabled: true, http: REALTIME_HOST, realtime: REALTIME_HOST, key: "e2e-key" }),
    );
    await context.route("**/live/scores*", (route) => reply(route, LIVE_SCORES));
    await context.route("**/live/matches/" + MATCH_ID + "*", (route) => reply(route, LIVE_DETAIL));
    await context.routeWebSocket(`wss://${REALTIME_HOST}/event/realtime*`, (ws) => {
      ws.onMessage((raw) => {
        try {
          const msg = JSON.parse(String(raw));
          if (msg.type === "connection_init") ws.send(JSON.stringify({ type: "connection_ack" }));
          if (msg.type === "subscribe") ws.send(JSON.stringify({ type: "subscribe_success", id: msg.id }));
        } catch {}
      });
    });

    // ---- 1. /matchs Calendar live scores, sorting, and "En direct (1)" filter ----
    await page.goto(`${base}/matchs/?day=${TODAY_PARIS}`, { waitUntil: "domcontentloaded", timeout: 45_000 });
    await page.locator(`[data-fixture-id="${MATCH_ID}"] .calendar-live-score`).waitFor({ timeout: 12_000 });

    const calGroups = await page.locator(".calendar-group").evaluateAll((els) => els.map((e) => e.getAttribute("data-league")));
    assert.equal(calGroups[0], LEAGUE_L2, `Live competition (${LEAGUE_L2}) must float above finished Tier-1 (${LEAGUE_L1}): ${JSON.stringify(calGroups)}`);

    const liveRowText = await page.locator(`[data-fixture-id="${MATCH_ID}"] .calendar-mid`).textContent();
    assert.ok(liveRowText.includes("2 – 1") && liveRowText.includes("67’"), `Calendar live row expected '2 – 1' & '67’', got: ${liveRowText}`);

    const liveFilterBtn = page.getByRole("button", { name: "En direct (1)", exact: true });
    assert.ok(await liveFilterBtn.isVisible(), "En direct (1) filter pill must be visible");
    assert.ok((await liveFilterBtn.textContent()).includes("(1)"), `Filter pill expected (1), got: ${await liveFilterBtn.textContent()}`);

    const detailCallsOnCal = run.requests.filter((u) => u.includes("/live/matches/"));
    assert.equal(detailCallsOnCal.length, 0, `/matchs must NEVER call /live/matches/{id}: ${detailCallsOnCal}`);

    await page.screenshot({ path: join(out, `${label}-calendar-live.png`), fullPage: true });

    await liveFilterBtn.click();
    assert.equal(await page.locator(".calendar-row").count(), 1, "Live-only filter must show only the 1 live match");
    await liveFilterBtn.click();
    assert.equal(await page.locator(".calendar-row").count(), 2, "Un-toggling live filter restores all 2 matches");

    const calOverflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    assert.ok(calOverflow <= 0, `Calendar horizontal overflow on ${label}: ${calOverflow}px`);
    run.checks.calendar = { passed: true, groupOrder: calGroups, liveRowText, calOverflow };

    // ---- 2. /matchs/?id=m_v20260001 Live detail, MatchNav 409 recovery, tabs, stats, lineups, win prob ----
    run.requests.length = 0;
    await page.goto(`${base}/matchs/?id=${MATCH_ID}&competition=${LEAGUE_L1}&sourceSeason=2026%2F2027`, {
      waitUntil: "domcontentloaded",
      timeout: 45_000,
    });
    try {
      await page.locator("[data-live-view]").waitFor({ timeout: 12_000 });
    } catch (err) {
      const bodyText = await page.locator("body").innerText().catch(() => "");
      console.error("DIAGNOSTIC ON [data-live-view] TIMEOUT:", {
        url: page.url(),
        errors: run.errors,
        requests: run.requests,
        bodySnippet: bodyText.slice(0, 600),
      });
      throw err;
    }
    // Mobile uses the round picker instead of the desktop carousel (GH #457).
    const sibling = page.locator(`[data-match-tile="${SIBLING_ID}"]`);
    await sibling.waitFor({ state: "attached", timeout: 12_000 });
    if (label === "mobile") {
      assert.equal(await sibling.isVisible(), false);
      await page.locator("[data-match-picker]").waitFor();
    } else {
      await sibling.waitFor();
    }
    await page.waitForFunction(
      (id) => (document.querySelector(`[data-match-tile="${id}"]`)?.textContent || "").includes("54’"),
      SIBLING_ID,
      { timeout: 12_000 },
    );

    // PL-75: MatchNav recovered after 409 and shows sibling live score/clock
    const siblingTileText = await sibling.textContent();
    assert.ok(siblingTileText.includes("54’") && siblingTileText.includes("1"), `Sibling live tile expected 54’ & score, got: ${siblingTileText}`);

    // PL-76: Clean live tab bar hides Résumé, Statistiques, Analyses
    const tabLabels = await page.locator('.match-view-tabs [role="tab"]').allTextContents();
    assert.deepEqual(
      tabLabels.map((s) => s.trim()),
      ["Direct", "Compositions", "Classement", "Avant-match"],
      `Unexpected live tabs: ${JSON.stringify(tabLabels)}`,
    );

    // PL-69 & PL-70: Assist + substitution relatedPlayerName + expanded live stats (xG, Grosses occasions, Arrêts)
    const liveViewText = await page.locator("[data-live-view]").textContent();
    assert.ok(liveViewText.includes("Passe de Ousmane Dembélé"), "Assist name must render from relatedPlayerName");
    assert.ok(liveViewText.includes("à la place de Bradley Barcola"), "Sub-out name must render from relatedPlayerName");
    assert.ok(liveViewText.includes("1,85"), "Live xG 1,85 must render in stats");
    assert.ok(liveViewText.includes("Grosses occasions"), "Expanded live stat Grosses occasions must render");
    assert.ok(liveViewText.includes("Arrêts"), "Expanded live stat Arrêts must render");

    // Redesigned Live layout: full-width stats first, TV broadcast card absent, 3/4 Win Prob + 1/4 Insights below, slide timeline toggle
    assert.equal(await page.locator('[data-live-view] [data-match-broadcast="card"]').count(), 0, "TV broadcast card must be absent from MatchLive");
    assert.equal(await page.locator('[data-live-view]').getAttribute("data-timeline-open"), "false", "Timeline must start collapsed");
    assert.ok(await page.locator("[data-live-insights]").isVisible(), "1/4 live insights card must be visible beside Win Probability");
    const statsCard = page.locator("[data-live-stage] > section.card").first();
    const statsBefore = await statsCard.boundingBox();

    // PL-77: Win probability readout sums to exactly 100 %
    await page.locator("[data-readout] dd").first().waitFor({ timeout: 10_000 });
    const readoutPcts = await page.locator("[data-readout] dd").allTextContents();
    const sumPct = readoutPcts.reduce((acc, s) => acc + parseInt(s, 10), 0);
    assert.equal(sumPct, 100, `Win probability readout must sum to 100%, got ${JSON.stringify(readoutPcts)} (sum=${sumPct})`);

    // PL-77: Formation nowrap on scoreboard
    const formationLines = await page.locator(".scoreboard-formation").evaluateAll((els) =>
      els.map((el) => el.getClientRects().length),
    );
    assert.ok(formationLines.length === 2 && formationLines.every((n) => n === 1), `Formation wrapped: ${JSON.stringify(formationLines)}`);

    await page.screenshot({ path: join(out, `${label}-match-live.png`), fullPage: true });

    // Click timeline toggle -> stats slide left on desktop and Fil du match reveals on the right
    await page.locator("[data-live-timeline-toggle]").click();
    assert.equal(await page.locator("[data-live-view]").getAttribute("data-timeline-open"), "true");
    await page.waitForTimeout(420);
    const timelineBox = await page.locator("[data-live-timeline]").boundingBox();
    const statsAfter = await statsCard.boundingBox();
    assert.ok(timelineBox && timelineBox.width > 240 && timelineBox.height > 120, `Timeline must open visibly on ${label}: ${JSON.stringify(timelineBox)}`);
    if (label === "desktop") {
      assert.ok(statsAfter.width < statsBefore.width - 150, `Desktop stats must slide narrower when timeline opens (${statsBefore.width} -> ${statsAfter.width})`);
      assert.ok(timelineBox.x >= statsAfter.x + statsAfter.width - 2, "Desktop timeline must appear to the right of stats");
    }
    await page.screenshot({ path: join(out, `${label}-match-live-timeline.png`), fullPage: true });
    await page.locator("[data-live-timeline-toggle]").click();
    assert.equal(await page.locator("[data-live-view]").getAttribute("data-timeline-open"), "false");
    await page.waitForTimeout(400);

    // PL-76: Click Compositions tab -> live goal/sub markers appear, ZERO core /events /players /grades /odds requests!
    await page.getByRole("tab", { name: "Compositions" }).click();
    await page.locator("[data-lineup-pitch]").waitFor({ timeout: 10_000 });
    const lineupsText = await page.locator(".match-lineups-view").textContent();
    assert.ok(lineupsText.includes("Désiré Doué") && lineupsText.includes("Bradley Barcola"), "Compositions must show live substitution in Entrés en jeu");
    assert.ok(lineupsText.includes("64′"), "Compositions must show live sub minute 64′");

    const forbidden404s = run.requests.filter((u) =>
      new RegExp(`/matches/${MATCH_ID}/(events|players|grades)|/api/forecasts/odds|/api/rankings/match`).test(u),
    );
    assert.deepEqual(forbidden404s, [], `Live match detail must NOT issue guaranteed-404 requests: ${JSON.stringify(forbidden404s)}`);

    if (label === "desktop") {
      await page.screenshot({ path: join(out, `${label}-match-lineups.png`), fullPage: true });
    }

    // A stoppage-time equaliser on the published live model. Reload with a new
    // revision so the readout cannot depend on the previously selected point.
    const late = {
      ...LIVE_DETAIL, revision: 7, minute: 90, minuteAdded: 3, score: { home: 2, away: 2 },
      events: [...LIVE_DETAIL.events, { ...LIVE_DETAIL.events[1], seq: 5, revision: 7, minute: 90, minuteAdded: 2 }],
    };
    await context.route("**/live/matches/" + MATCH_ID + "*", (route) => reply(route, late));
    await context.route("**/api/forecasts/live*", (route) => reply(route, { ...WIN_PROB, model: { version: "inplay-v3" } }));
    await page.goto(`${base}/matchs/?id=${MATCH_ID}&competition=${LEAGUE_L1}&sourceSeason=2026%2F2027`, { waitUntil: "domcontentloaded" });
    const readout = page.locator("[data-readout]");
    await readout.getByText(/90\+3.*2–2/).waitFor();
    const latePcts = await readout.locator("dd").allTextContents();
    assert.equal(latePcts.length, 3);
    assert.ok(latePcts.every(p => !p.includes("100")), JSON.stringify(latePcts));
    await page.locator("figure").filter({ has: readout }).screenshot({
      path: join(out, `${label}-added-time.png`),
    });

    const matchOverflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    assert.ok(matchOverflow <= 0, `Match detail horizontal overflow on ${label}: ${matchOverflow}px`);
    assert.deepEqual(run.errors, [], `pageerror on ${label}: ${run.errors.join("; ")}`);

    run.checks.matchDetail = {
      passed: true,
      tabLabels: tabLabels.map((s) => s.trim()),
      readoutPcts,
      sumPct,
      formationLines,
      siblingTileText: siblingTileText.replace(/\s+/g, " ").trim(),
      matchOverflow,
    };
    process.stdout.write(`PASS ${label}: calendar+matchDetail green, tabs=${tabLabels.length}, winProbSum=${sumPct}%, overflowX=${matchOverflow}\n`);
    await context.close();
  }
} finally {
  await browser.close();
}

await writeFile(join(out, "report.json"), JSON.stringify(report, null, 2) + "\n");
process.stdout.write(`E2E PASS: evidence written to ${out}\n`);
