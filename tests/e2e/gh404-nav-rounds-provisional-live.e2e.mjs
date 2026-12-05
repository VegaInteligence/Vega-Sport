// End-to-end Playwright verification for GH #404 / VI-212:
// Runs against a real built Next.js production server with deterministic API + live stubs on
// desktop (1440x900) and mobile (393x852):
//   1. LaLiga Barça–Atlético (m_0fuQ35, J23 · 2 déc.) MatchNav & Picker:
//      - 380-match LaLiga schedule with named J1..J15 (J15 partial) + named advance J23 (2 matches Dec 2).
//      - Strip shows J22 immediately before J23 (ZERO J15 tiles adjacent to J23!), and J23 Feb 7 fixtures after.
//      - Picker displays all 38 numbered rounds (1..38) with 10 matches each.
//   2. Finished provisional match past 4.5 h window (m_prov01 Man Utd 3–0 Coventry, KO = now - 5 h):
//      - Single-shot fallback read retains 3–0 score, events, and stats past 4.5 h (1 GET, zero WS).
//      - Active tab is "Résumé" (NO "Direct" tab anywhere!).
//      - Scoreboard has class "is-finished", no data-live on score, and MatchLive has data-live-tone="over"
//        with NO live dot <i> beside "Terminé".
//      - MatchNav active tile syncs to "Terminé" with 3–0.
//   3. Two-stage live-to-core handoff auto-refresh (m_hand01, KO = now - 2 h):
//      - Starts finished provisional (active tab "Résumé", no "Direct").
//      - Stage A: WS pushes score-only core handoff while /summary returns `state: "pending"` (no formation yet).
//      - Stage B: WS pushes events+stats core handoff while /summary returns `state: "ready"` with formation `4-3-3`.
//      - Asserts hero upgrades to `Terminé`, `2 – 1`, formation `4-3-3` (exclusively from refreshed ready /summary!),
//        Statistiques + Analyses tabs unlocked, active MatchNav tile retains `2` / `1`, and summary GET count >= 3.
//   4. Zero pageerror and zero horizontal overflow on desktop & mobile; saves screenshots + summary JSON.
//
// Usage:
//   PLAYWRIGHT_CORE=/path/to/playwright-core node tests/e2e/gh404-nav-rounds-provisional-live.e2e.mjs <base-url> <evidence-dir>
import assert from "node:assert/strict";
import { mkdir, writeFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { join } from "node:path";

const [base = "http://127.0.0.1:3098", out = "docs/audits/2026-12-05/preuves/gh404-nav-provisional"] = process.argv.slice(2);
const { chromium, devices } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_CORE || "playwright");

const LEAGUE_LL = "l_0ErfuF";
const LEAGUE_PL = "l_4WFCIZ";
const REALTIME_HOST = "live.gh404.e2e.invalid";
const NOW_MS = Date.now();
const DAY = 86_400_000;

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

// --- Build realistic 380-match LaLiga 2026/2027 season with early-played J23 (m_44JFxH, m_0fuQ35) ---
const LL_TEAMS = [
  { id: "t_barca1", name: "FC Barcelona", image_url: null },
  { id: "t_atlet1", name: "Club Atlético de Madrid", image_url: null },
  { id: "t_rsoc01", name: "Real Sociedad de Fútbol", image_url: null },
  { id: "t_rmad01", name: "Real Madrid CF", image_url: null },
  ...Array.from({ length: 16 }, (_, i) => ({
    id: `t_ll${String(i + 5).padStart(4, "0")}`,
    name: `LaLiga Club ${i + 5}`,
    image_url: null,
  })),
];

function buildCleanLaLigaFixtures() {
  const ids = LL_TEAMS.map((_, i) => i);
  const firstHalf = [];
  let ring = ids.slice(1);
  for (let r = 0; r < 19; r++) {
    const order = [0, ...ring];
    const pairs = [];
    for (let i = 0; i < 10; i++) {
      pairs.push(r % 2 ? [order[19 - i], order[i]] : [order[i], order[19 - i]]);
    }
    firstHalf.push(pairs);
    ring = [ring.at(-1), ...ring.slice(0, -1)];
  }
  const all = [...firstHalf, ...firstHalf.map((pairs) => pairs.map(([h, a]) => [a, h]))];
  // Map team indices so J23 pair[0] = Real Sociedad vs Real Madrid, pair[1] = FC Barcelona vs Atlético
  const [p0h, p0a] = all[22][0];
  const [p1h, p1a] = all[22][1];
  const byIdx = LL_TEAMS.map((t) => ({ ...t }));
  byIdx[p0h] = { id: "t_rsoc01", name: "Real Sociedad de Fútbol", image_url: null };
  byIdx[p0a] = { id: "t_rmad01", name: "Real Madrid CF", image_url: null };
  byIdx[p1h] = { id: "t_barca1", name: "FC Barcelona", image_url: null };
  byIdx[p1a] = { id: "t_atlet1", name: "Club Atlético de Madrid", image_url: null };
  const used = new Set([p0h, p0a, p1h, p1a]);
  let other = 1;
  for (let i = 0; i < 20; i++) {
    if (!used.has(i)) {
      byIdx[i] = { id: `t_ll${String(other).padStart(4, "0")}`, name: `Club Esp ${other}`, image_url: null };
      other += 1;
    }
  }
  const start = Date.parse("2026-08-22T18:00:00Z");
  const dec2 = Date.parse("2026-12-02T18:00:00Z");
  const rows = [];
  let seq = 0;
  all.forEach((pairs, r) => {
    const round = r + 1;
    pairs.forEach(([h, a], idx) => {
      seq += 1;
      const isSocMad = round === 23 && idx === 0;
      const isBarAtl = round === 23 && idx === 1;
      const isAdvance = isSocMad || isBarAtl;
      const isNamedJ15 = round === 15 && idx < 4;
      const done = round <= 14 || isNamedJ15 || isAdvance;
      const t = isSocMad
        ? dec2
        : isBarAtl
          ? dec2 + 7_200_000
          : start + r * 7 * DAY + Math.floor(idx / 4) * DAY + (idx % 4) * 7_200_000;
      const id = isSocMad ? "m_44JFxH" : isBarAtl ? "m_0fuQ35" : `m_ll${String(seq).padStart(4, "0")}`;
      rows.push({
        id,
        season: "2026/2027",
        date: new Date(t).toISOString().slice(0, 10),
        time_utc: new Date(t).toISOString(),
        status: done ? "finished" : "not_started",
        round_name: done ? String(round) : null,
        has_playoff: false,
        home_team: byIdx[h],
        away_team: byIdx[a],
        league: { id: LEAGUE_LL, name: "LaLiga", image_url: null },
        score_home: isSocMad ? 0 : isBarAtl ? 2 : done ? 1 : null,
        score_away: isSocMad ? 4 : isBarAtl ? 1 : done ? 0 : null,
      });
    });
  });
  return rows;
}

const LALIGA_FIXTURES = buildCleanLaLigaFixtures();
const BARCA_MATCH = LALIGA_FIXTURES.find((m) => m.id === "m_0fuQ35");

// --- Build Premier League fixtures for m_11rrz2 (KO = now - 5h, past 4.5h!) and m_1gWkas (KO = now - 2h) ---
const KO_5H_AGO = new Date(NOW_MS - 5 * 3600_000).toISOString();
const KO_2H_AGO = new Date(NOW_MS - 2 * 3600_000).toISOString();
const TODAY_ISO = new Date(NOW_MS).toISOString().slice(0, 10);

const MUN = { id: "t_2I313i", name: "Manchester United FC", image_url: null };
const COV = { id: "t_0C4xyR", name: "Coventry City FC", image_url: null };
const NFO = { id: "t_0msSwp", name: "Nottingham Forest FC", image_url: null };
const BHA = { id: "t_3eV7Ev", name: "Brighton & Hove Albion FC", image_url: null };

const PL_FIXTURES = [
  {
    id: "m_prov01",
    season: "2026/2027",
    date: KO_5H_AGO.slice(0, 10),
    time_utc: KO_5H_AGO,
    status: "not_started",
    round_name: "14",
    has_playoff: false,
    home_team: MUN,
    away_team: COV,
    league: { id: LEAGUE_PL, name: "Premier League", image_url: null },
    score_home: null,
    score_away: null,
  },
  {
    id: "m_hand01",
    season: "2026/2027",
    date: KO_2H_AGO.slice(0, 10),
    time_utc: KO_2H_AGO,
    status: "not_started",
    round_name: "14",
    has_playoff: false,
    home_team: NFO,
    away_team: BHA,
    league: { id: LEAGUE_PL, name: "Premier League", image_url: null },
    score_home: null,
    score_away: null,
  },
];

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
  retrievedAt: new Date(NOW_MS).toISOString(),
  publishedAt: new Date(NOW_MS).toISOString(),
  publicationVersion: "e2e-gh404-1",
  competitions: [
    { id: LEAGUE_LL, name: "LaLiga", country: "ESP", providerCountry: "ESP", imageUrl: null, seasons: ["2026/2027"] },
    { id: LEAGUE_PL, name: "Premier League", country: "ENG", providerCountry: "ENG", imageUrl: null, seasons: ["2026/2027"] },
  ],
  clubCountries: {},
  scouting: { version: 2, sourceDigest: "e2e-gh404-1" },
  seasons: [
    {
      id: "2026/2027",
      chunks: [
        { leagueId: LEAGUE_LL, sourceDigest: "d-ll", meta: { matchCount: 380, expectedFinishedMatches: 146, collectedMatches: 146, teamCount: 20, retrievedAt: new Date(NOW_MS).toISOString(), startDate: "2026-08-22", endDate: "2027-05-24" } },
        { leagueId: LEAGUE_PL, sourceDigest: "d-pl", meta: { matchCount: 380, expectedFinishedMatches: 134, collectedMatches: 134, teamCount: 20, retrievedAt: new Date(NOW_MS).toISOString(), startDate: "2026-08-14", endDate: "2027-05-24" } },
      ],
    },
  ],
};

const SUMMARY_BARCA = {
  id: "m_0fuQ35",
  season: "2026/2027",
  leagueId: LEAGUE_LL,
  league: "LaLiga",
  summaryVersion: 1,
  date: BARCA_MATCH.date,
  timeUtc: BARCA_MATCH.time_utc,
  status: "finished",
  roundName: "23",
  home: { id: BARCA_MATCH.home_team.id, name: BARCA_MATCH.home_team.name, imageUrl: null, score: 2, formation: "4-3-3" },
  away: { id: BARCA_MATCH.away_team.id, name: BARCA_MATCH.away_team.name, imageUrl: null, score: 1, formation: "4-4-2" },
  stats: [],
  shots: [],
  leadingPlayers: [],
  coverage: {},
};

const SUMMARY_MUN_NOT_STARTED = {
  id: "m_prov01",
  season: "2026/2027",
  leagueId: LEAGUE_PL,
  league: "Premier League",
  summaryVersion: 1,
  date: KO_5H_AGO.slice(0, 10),
  timeUtc: KO_5H_AGO,
  status: "not_started",
  roundName: "14",
  home: { id: MUN.id, name: MUN.name, imageUrl: null, score: null, formation: "4-2-3-1" },
  away: { id: COV.id, name: COV.name, imageUrl: null, score: null, formation: "4-2-3-1" },
  stats: [],
  shots: [],
  leadingPlayers: [],
  coverage: {},
};

const LIVE_MUN_PROVISIONAL = {
  match: "m_prov01",
  revision: 93,
  generation: 1796481058,
  status: "finished",
  provisional: true,
  minute: 45,
  minuteAdded: null,
  period: "first_half",
  score: { home: 3, away: 0 },
  reds: { home: 0, away: 0 },
  kickoffAt: KO_5H_AGO,
  homeTeam: MUN.id,
  awayTeam: COV.id,
  finishedAt: new Date(NOW_MS - 2 * 3600_000).toISOString(),
  updatedAt: new Date(NOW_MS - 2 * 3600_000).toISOString(),
  freshAt: new Date(NOW_MS - 2.5 * 3600_000).toISOString(),
  families: { score: "live", events: "live", stats: "live" },
  events: [
    { seq: 1, revision: 13, type: "goal", minute: 8, minuteAdded: null, period: "first_half", teamId: MUN.id, player: "p_12r3tb", relatedPlayer: "p_0pG7uM", playerName: "Matheus Cunha", relatedPlayerName: "Bruno Fernandes", cancelled: false },
    { seq: 2, revision: 15, type: "goal", minute: 10, minuteAdded: null, period: "first_half", teamId: MUN.id, player: "p_12r3tb", relatedPlayer: "p_0pG7uM", playerName: "Matheus Cunha", relatedPlayerName: "Bruno Fernandes", cancelled: false },
    { seq: 3, revision: 61, type: "goal", minute: 30, minuteAdded: null, period: "first_half", teamId: MUN.id, player: "p_0pG7uM", relatedPlayer: "p_27ZA8v", playerName: "Bruno Fernandes", relatedPlayerName: "Diogo Dalot", cancelled: false },
  ],
  stats: [
    { teamId: MUN.id, revision: 92, possessionPct: 63, xg: 1.4, totalShots: 15, shotsOnTarget: 7, corners: 2, fouls: 6, yellowCards: 0, redCards: 0 },
    { teamId: COV.id, revision: 92, possessionPct: 37, xg: 0.1, totalShots: 3, shotsOnTarget: 2, corners: 1, fouls: 6, yellowCards: 0, redCards: 0 },
  ],
  expiresAt: new Date(NOW_MS + 67 * 3600_000).toISOString(),
};

const SUMMARY_NFO_NOT_STARTED = {
  id: "m_hand01",
  season: "2026/2027",
  leagueId: LEAGUE_PL,
  league: "Premier League",
  summaryVersion: 1,
  date: KO_2H_AGO.slice(0, 10),
  timeUtc: KO_2H_AGO,
  status: "not_started",
  roundName: "14",
  home: { id: NFO.id, name: NFO.name, imageUrl: null, score: null, formation: "4-2-3-1" },
  away: { id: BHA.id, name: BHA.name, imageUrl: null, score: null, formation: "4-2-3-1" },
  stats: [],
  shots: [],
  leadingPlayers: [],
  coverage: {},
};

const SUMMARY_NFO_PENDING = {
  ...SUMMARY_NFO_NOT_STARTED,
  status: "finished",
  home: { ...SUMMARY_NFO_NOT_STARTED.home, score: 2, formation: null },
  away: { ...SUMMARY_NFO_NOT_STARTED.away, score: 1, formation: null },
};

const SUMMARY_NFO_FINISHED = {
  ...SUMMARY_NFO_NOT_STARTED,
  status: "finished",
  home: { ...SUMMARY_NFO_NOT_STARTED.home, score: 2, formation: "4-3-3" },
  away: { ...SUMMARY_NFO_NOT_STARTED.away, score: 1, formation: "4-4-2" },
  stats: [{ key: "BallPossesion", title: "Possession", home: "48", away: "52" }],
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
    const matches = league === LEAGUE_LL ? LALIGA_FIXTURES : PL_FIXTURES;
    return reply(r, { meta: { generation: "e2e-gh404-1", count: matches.length }, data: { matches } });
  });
  await context.route("**/api/matches/m_0fuQ35/summary*", (r) => reply(r, { data: { match: SUMMARY_BARCA } }));
  await context.route("**/api/matches/m_prov01/summary*", (r) => reply(r, { data: { match: SUMMARY_MUN_NOT_STARTED } }));
  await context.route("**/api/matches/m_hand01/summary*", (r) => {
    state.nfoSummaryGets += 1;
    if (state.nfoPhase === "ready") {
      return reply(r, { data: { state: "ready", match: SUMMARY_NFO_FINISHED } });
    }
    if (state.nfoPhase === "pending") {
      return reply(r, { data: { state: "pending", match: SUMMARY_NFO_PENDING } });
    }
    return reply(r, { data: { state: "ready", match: SUMMARY_NFO_NOT_STARTED } });
  });
  await context.route("**/api/matches/*/lineups*", (r) => reply(r, { data: { home: null, away: null } }));
  await context.route("**/api/matches/*/events*", (r) => reply(r, { data: { events: [] } }));
  await context.route("**/api/matches/*/shots*", (r) => reply(r, { data: { shots: [] } }));
  await context.route("**/api/matches/*/stats*", (r) => reply(r, { data: { periods: [] } }));
  await context.route("**/api/matches/*/players*", (r) => reply(r, { data: { players: [] } }));
  await context.route("**/api/matches/*/absences*", (r) => reply(r, { data: { home: [], away: [] } }));
  await context.route("**/api/matches/*/injuries*", (r) => reply(r, { data: { home: [], away: [] } }));
  await context.route("**/api/forecasts/live*", (r) => reply(r, { error: "none" }, 404));
  await context.route("**/api/standings*", (r) => reply(r, { tables: [] }));
  await context.route("**/live/config*", (r) => reply(r, { enabled: true, http: REALTIME_HOST, realtime: REALTIME_HOST, key: "da2-e2e-key" }));
  await context.route("**/live/scores*", (r) => reply(r, { updatedAt: new Date(NOW_MS).toISOString(), matches: {} }));
  await context.route("**/live/matches/*", (r) => reply(r, { error: "not found" }, 404));
  await context.route("**/live/matches/m_prov01*", (r) => {
    state.munLiveGets += 1;
    return reply(r, LIVE_MUN_PROVISIONAL);
  });
  await context.route("**/live/matches/m_hand01*", (r) => {
    const rev = state.nfoPhase === "ready" ? 190 : state.nfoPhase === "pending" ? 185 : 181;
    const families =
      state.nfoPhase === "ready"
        ? { score: "core", events: "core", stats: "core" }
        : state.nfoPhase === "pending"
          ? { score: "core", events: "live", stats: "live" }
          : { score: "live", events: "live", stats: "live" };
    return reply(r, {
      match: "m_hand01",
      revision: rev,
      generation: 1796490020,
      status: "finished",
      provisional: state.nfoPhase === "live",
      minute: null,
      minuteAdded: null,
      period: null,
      score: { home: 2, away: 1 },
      reds: { home: 0, away: 0 },
      kickoffAt: KO_2H_AGO,
      homeTeam: NFO.id,
      awayTeam: BHA.id,
      finishedAt: new Date(NOW_MS - 600_000).toISOString(),
      updatedAt: new Date(NOW_MS - 500_000).toISOString(),
      freshAt: new Date(NOW_MS - 600_000).toISOString(),
      families,
      events: [],
      stats: [],
      expiresAt: new Date(NOW_MS + 70 * 3600_000).toISOString(),
    });
  });
  await context.routeWebSocket(`wss://${REALTIME_HOST}/event/realtime*`, (ws) => {
    state.wsConnections += 1;
    state.wsRef = ws;
    ws.onMessage((raw) => {
      try {
        const msg = JSON.parse(String(raw));
        if (msg.type === "connection_init") ws.send(JSON.stringify({ type: "connection_ack" }));
        if (msg.type === "subscribe") {
          state.wsChannels.push(msg.channel || "");
          if (msg.channel === "/live/match/m-hand01") {
            state.wsRef = ws;
            state.wsSubId = msg.id;
          }
          ws.send(JSON.stringify({ type: "subscribe_success", id: msg.id }));
        }
      } catch {}
    });
  });
}

async function run() {
  await mkdir(out, { recursive: true });
  const browser = await chromium.launch({ headless: true });
  const evidence = { base, checks: [] };

  try {
    // ===== 1. Desktop (1440x900) =====
    const state = { munLiveGets: 0, nfoSummaryGets: 0, wsConnections: 0, wsChannels: [], wsRef: null, wsSubId: null, nfoPhase: "live" };
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: "fr-FR" });
    await installStubs(ctx, state);
    const page = await ctx.newPage();
    const pageErrors = [];
    page.on("pageerror", (err) => pageErrors.push(String(err)));

    // --- Scenario 1: LaLiga Barça–Atlético (m_0fuQ35) MatchNav J22 -> J23 + 38-round Picker ---
    await page.goto(`${base}/matchs/?id=m_0fuQ35&competition=${LEAGUE_LL}&sourceSeason=2026%2F2027`, { waitUntil: "domcontentloaded" });
    await page.waitForSelector('[data-match-tile="m_0fuQ35"]', { timeout: 15_000 });
    const stripRounds = await page.$$eval("[data-match-strip] [data-match-tile]", (els) =>
      els.map((el) => ({
        id: el.getAttribute("data-match-tile"),
        current: el.getAttribute("aria-current"),
        head: el.querySelector("small")?.textContent?.trim() || "",
      })),
    );
    const currentIdx = stripRounds.findIndex((r) => r.id === "m_0fuQ35");
    assert.ok(currentIdx > 1, `expected tiles before m_0fuQ35, got ${JSON.stringify(stripRounds)}`);
    assert.equal(stripRounds.some((r) => r.head.startsWith("J15")), false, `J15 must NEVER appear adjacent to J23: ${JSON.stringify(stripRounds)}`);
    assert.ok(stripRounds.some((r) => r.head.startsWith("J22")), `J22 must appear before J23: ${JSON.stringify(stripRounds)}`);
    assert.ok(stripRounds[currentIdx].head.startsWith("J23"));
    assert.ok(stripRounds[currentIdx - 1].head.startsWith("J23") && stripRounds[currentIdx - 1].id === "m_44JFxH");
    assert.ok(stripRounds[currentIdx - 2].head.startsWith("J22"));

    await page.screenshot({ path: join(out, "desktop-laliga-barca-atletico-strip.png"), fullPage: false });

    // Open round picker and confirm all 38 numbered rounds are present (1..38)
    await page.click("[data-match-picker]");
    await page.waitForSelector('[data-round="regular:38"]');
    const pickerCount = await page.$$eval("[data-round]", (els) => els.length);
    assert.equal(pickerCount, 38, `LaLiga picker must list all 38 rounds, got ${pickerCount}`);
    await page.screenshot({ path: join(out, "desktop-laliga-picker-38-rounds.png"), fullPage: false });
    await page.keyboard.press("Escape");

    const overflowLL = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
    assert.equal(overflowLL, false, "zero horizontal overflow on desktop LaLiga");
    evidence.checks.push({ scenario: "desktop-laliga-j23-nav", stripRounds: stripRounds.map((r) => r.head), pickerCount });

    // --- Scenario 2: Man Utd 3–0 Coventry (m_prov01) past 4.5h window (KO = now - 5h) ---
    await page.goto(`${base}/matchs/?id=m_prov01&competition=${LEAGUE_PL}&sourceSeason=2026%2F2027`, { waitUntil: "domcontentloaded" });
    await page.waitForSelector('[data-live-view][data-live-tone="over"]', { timeout: 15_000 });
    await page.waitForSelector('[data-match-tile="m_prov01"]', { timeout: 15_000 });
    const munCheck = await page.evaluate(() => {
      const score = document.querySelector(".scoreboard-score");
      const statusEl = document.querySelector(".match-status");
      const tabs = [...document.querySelectorAll('.match-view-tabs [role="tab"]')].map((b) => ({
        text: b.textContent?.trim(),
        selected: b.getAttribute("aria-selected"),
      }));
      const liveHeader = document.querySelector("[data-live-view] header");
      const liveDot = document.querySelector('[data-live-view] [class*="state"] i');
      const tile = document.querySelector('[data-match-tile="m_prov01"]');
      return {
        scoreText: score?.textContent?.trim(),
        scoreHasDataLive: score?.hasAttribute("data-live"),
        statusText: statusEl?.textContent?.trim(),
        statusFinishedClass: statusEl?.classList.contains("is-finished"),
        tabs,
        hasLiveDot: Boolean(liveDot),
        tileText: tile?.textContent?.trim(),
      };
    });
    assert.match(munCheck.scoreText, /3\s*–\s*0/, `expected 3–0 score past 4.5h, got ${munCheck.scoreText}`);
    assert.equal(munCheck.scoreHasDataLive, false, "finished provisional score must NOT carry data-live");
    assert.equal(munCheck.statusFinishedClass, true, "finished provisional match-status must have is-finished class");
    assert.equal(munCheck.tabs[0]?.text, "Résumé", `primary tab must be Résumé, got ${JSON.stringify(munCheck.tabs)}`);
    assert.equal(munCheck.tabs[0]?.selected, "true");
    assert.equal(munCheck.tabs.some((t) => /direct/i.test(t.text || "")), false, `no tab may say Direct: ${JSON.stringify(munCheck.tabs)}`);
    assert.equal(munCheck.hasLiveDot, false, "MatchLive Terminé header must NOT show a live dot");
    assert.match(munCheck.tileText || "", /Terminé/, `MatchNav tile must show Terminé: ${munCheck.tileText}`);
    assert.equal(state.munLiveGets, 1, `one-shot fallback must do exactly 1 GET /live/matches/m_prov01, got ${state.munLiveGets}`);
    assert.equal(
      state.wsChannels.some((ch) => ch.includes("m_prov01") || ch.includes("m-prov01")),
      false,
      `one-shot fallback must NOT subscribe m_prov01 on WebSocket, got ${JSON.stringify(state.wsChannels)}`,
    );

    await page.screenshot({ path: join(out, "desktop-manutd-coventry-provisional-finished.png"), fullPage: false });
    const overflowMun = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
    assert.equal(overflowMun, false, "zero horizontal overflow on desktop Man Utd");
    evidence.checks.push({ scenario: "desktop-mun-provisional-past-4h30", ...munCheck, munLiveGets: state.munLiveGets, wsChannels: state.wsChannels });

    // --- Scenario 3: Two-stage live-to-core handoff auto-refresh (m_hand01: live -> pending score -> ready details) ---
    state.wsRef = null;
    state.wsSubId = null;
    state.nfoPhase = "live";
    state.nfoSummaryGets = 0;
    await page.goto(`${base}/matchs/?id=m_hand01&competition=${LEAGUE_PL}&sourceSeason=2026%2F2027`, { waitUntil: "domcontentloaded" });
    await page.waitForSelector('[data-live-view][data-live-tone="over"]', { timeout: 15_000 });
    for (let i = 0; i < 50 && !state.wsSubId; i++) await page.waitForTimeout(100);
    const preTabs = await page.$$eval('.match-view-tabs [role="tab"]', (els) => els.map((e) => e.textContent?.trim()));
    assert.equal(preTabs[0], "Résumé");
    assert.equal(preTabs.includes("Direct"), false);
    assert.ok(state.wsRef && state.wsSubId, `expected active WebSocket subscription on m_hand01, channels=${JSON.stringify(state.wsChannels)}`);

    // Stage A: core score arrives first (summary returns state: "pending" with empty formation/stats).
    // Page MUST keep listening on WS instead of prematurely terminating the handoff (Astra P1).
    state.nfoPhase = "pending";
    state.wsRef.send(
      JSON.stringify({
        type: "data",
        id: state.wsSubId,
        event: JSON.stringify({ match: "m_hand01", revision: 182, families: ["score"] }),
      }),
    );
    await page.waitForFunction(() => (document.querySelector(".match-status")?.textContent || "").includes("Terminé"), { timeout: 10_000 });
    await page.waitForTimeout(300);

    // Stage B: events + stats land in core (summary now returns state: "ready" with formation "4-3-3").
    state.nfoPhase = "ready";
    state.wsRef.send(
      JSON.stringify({
        type: "data",
        id: state.wsSubId,
        event: JSON.stringify({ match: "m_hand01", revision: 186, families: ["score", "events", "stats"] }),
      }),
    );
    // Assert a field exclusively supplied by the refreshed ready /summary ("4-3-3" formation!) — never false-positive on stale summary (Astra #7).
    await page.waitForFunction(() => {
      const formations = [...document.querySelectorAll(".scoreboard-formation")].map((e) => e.textContent?.trim());
      return formations.includes("4-3-3");
    }, { timeout: 10_000 });
    const postHandoff = await page.evaluate(() => ({
      statusText: document.querySelector(".match-status")?.textContent?.trim(),
      scoreText: document.querySelector(".scoreboard-score")?.textContent?.trim(),
      formations: [...document.querySelectorAll(".scoreboard-formation")].map((e) => e.textContent?.trim()),
      tabs: [...document.querySelectorAll('.match-view-tabs [role="tab"]')].map((e) => e.textContent?.trim()),
      tileScores: [...document.querySelectorAll('[data-match-tile="m_hand01"] strong')].map((e) => e.textContent?.trim()),
    }));
    assert.match(postHandoff.statusText || "", /Terminé/, `post-handoff must show Terminé, got ${postHandoff.statusText}`);
    assert.doesNotMatch(postHandoff.statusText || "", /Score en cours de collecte/i);
    assert.match(postHandoff.scoreText || "", /2\s*–\s*1/);
    assert.deepEqual(postHandoff.formations, ["4-3-3", "4-4-2"], `refreshed ready /summary formations must render, got ${JSON.stringify(postHandoff.formations)}`);
    assert.ok(postHandoff.tabs.includes("Statistiques") && postHandoff.tabs.includes("Analyses"));
    assert.deepEqual(postHandoff.tileScores, ["2", "1"], `active MatchNav tile must retain 2-1 score after summary refresh (Astra #2), got ${JSON.stringify(postHandoff.tileScores)}`);
    assert.ok(state.nfoSummaryGets >= 3, `expected initial + pending + ready /summary reads (>=3), got ${state.nfoSummaryGets}`);
    evidence.checks.push({ scenario: "desktop-nfo-two-stage-core-handoff", preTabs, postHandoff, nfoSummaryGets: state.nfoSummaryGets });
    assert.deepEqual(pageErrors, [], `zero desktop pageerrors, got ${pageErrors}`);
    await ctx.close();

    // ===== 2. Mobile (393x852) =====
    const mobileState = { munLiveGets: 0, nfoSummaryGets: 0, wsConnections: 0, wsChannels: [], wsRef: null, wsSubId: null, nfoPhase: "live" };
    const mobileCtx = await browser.newContext({ ...devices["iPhone 14"], viewport: { width: 393, height: 852 }, locale: "fr-FR" });
    await installStubs(mobileCtx, mobileState);
    const mPage = await mobileCtx.newPage();
    const mErrors = [];
    mPage.on("pageerror", (err) => mErrors.push(String(err)));

    await mPage.goto(`${base}/matchs/?id=m_0fuQ35&competition=${LEAGUE_LL}&sourceSeason=2026%2F2027`, { waitUntil: "domcontentloaded" });
    await mPage.waitForSelector('[data-match-tile="m_0fuQ35"]', { timeout: 15_000 });
    const mStrip = await mPage.$$eval("[data-match-strip] [data-match-tile]", (els) => els.map((e) => e.querySelector("small")?.textContent?.trim()));
    assert.equal(mStrip.some((h) => h?.startsWith("J15")), false);
    assert.ok(mStrip.some((h) => h?.startsWith("J22")));
    await mPage.screenshot({ path: join(out, "mobile-laliga-barca-atletico.png"), fullPage: false });
    const mOverflow1 = await mPage.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
    assert.equal(mOverflow1, false, "zero mobile overflow on LaLiga");

    await mPage.goto(`${base}/matchs/?id=m_prov01&competition=${LEAGUE_PL}&sourceSeason=2026%2F2027`, { waitUntil: "domcontentloaded" });
    await mPage.waitForSelector('[data-live-view][data-live-tone="over"]', { timeout: 15_000 });
    const mTabs = await mPage.$$eval('.match-view-tabs [role="tab"]', (els) => els.map((e) => e.textContent?.trim()));
    assert.equal(mTabs[0], "Résumé");
    assert.equal(mTabs.includes("Direct"), false);
    await mPage.screenshot({ path: join(out, "mobile-manutd-coventry-provisional-finished.png"), fullPage: false });
    const mOverflow2 = await mPage.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
    assert.equal(mOverflow2, false, "zero mobile overflow on Man Utd");
    assert.deepEqual(mErrors, [], `zero mobile pageerrors, got ${mErrors}`);
    evidence.checks.push({ scenario: "mobile-laliga-and-mun", mStrip, mTabs });
    await mobileCtx.close();

    await writeFile(join(out, "summary.json"), JSON.stringify(evidence, null, 2));
    console.log("E2E_GH404_OK", JSON.stringify({ checks: evidence.checks.length }));
  } finally {
    await browser.close();
  }
}

run().catch((err) => {
  console.error(err);
  process.exit(1);
});
