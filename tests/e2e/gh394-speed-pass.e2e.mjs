// E2E verification for GH #394 / VI-207 (SP-4..SP-8):
// Drives real Next.js production build + real Read API (backend/api) backed by local PostgreSQL 18.3
// across Home, Upcoming Match, Club Profile (Overview -> Comparer), Player Directory & Profile, and Competitions.
//
//   PLAYWRIGHT_CORE=<path> node tests/e2e/gh394-speed-pass.e2e.mjs <site base url> <API origin> <evidence dir>
import assert from "node:assert/strict";
import { mkdir, writeFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { join } from "node:path";

const [base, api, out] = process.argv.slice(2);
if (!base || !api || !out)
  throw new Error("usage: node tests/e2e/gh394-speed-pass.e2e.mjs <site base url> <API origin> <evidence dir>");

const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_CORE || "playwright");
const apiOrigin = new URL(api).origin;
const siteOrigin = new URL(base).origin;
await mkdir(out, { recursive: true });

const failures = [];
const report = [];
const log = (msg) => console.log(`${new Date().toISOString().slice(11, 19)} ${msg}`);
const check = (name, fn) => {
  try {
    fn();
    log(`  PASS: ${name}`);
    return { name, ok: true };
  } catch (err) {
    log(`  FAIL: ${name} -> ${err.message}`);
    failures.push(`${name}: ${err.message}`);
    return { name, ok: false, error: err.message };
  }
};

async function waitQuiet(page, reads, quietMs = 1500, maxMs = 25_000) {
  for (let quiet = 0, waited = 0; quiet < quietMs; waited += 250) {
    const before = reads.length;
    const pending = reads.filter((r) => r.end === null);
    if (waited >= maxMs) break;
    await page.waitForTimeout(250);
    quiet = !pending.length && reads.length === before ? quiet + 250 : 0;
  }
}

async function openTracked(browser, urlPath, { viewport = { width: 1365, height: 900 }, waitText = null } = {}) {
  const context = await browser.newContext({ viewport, locale: "fr-FR", timezoneId: "Europe/Paris" });
  await context.addInitScript(() => {
    localStorage.setItem("vega.consent.v1", JSON.stringify({ measurement: false, at: Date.now() }));
  });
  const page = await context.newPage();
  const pageErrors = [];
  const reads = [];
  const rscPrefetches = [];
  const started = Date.now();
  page.on("pageerror", (e) => pageErrors.push(String(e).slice(0, 300)));
  page.on("request", (req) => {
    const url = new URL(req.url());
    if (url.origin === siteOrigin && url.searchParams.has("_rsc")) {
      rscPrefetches.push({ path: url.pathname, search: url.search, at: Date.now() - started });
    }
    if (url.origin === apiOrigin && url.pathname.startsWith("/api/")) {
      reads.push({
        request: req,
        path: url.pathname,
        query: Object.fromEntries(url.searchParams),
        start: Date.now() - started,
        end: null,
        status: null,
        bytes: null,
      });
    }
  });
  page.on("response", async (res) => {
    const rec = reads.find((r) => r.request === res.request());
    if (rec && rec.end === null) {
      rec.end = Date.now() - started;
      rec.status = res.status();
      const cl = res.headers()["content-length"];
      rec.bytes = cl ? Number(cl) : null;
    }
  });
  page.on("requestfailed", (req) => {
    const rec = reads.find((r) => r.request === req);
    if (rec && rec.end === null) {
      rec.end = Date.now() - started;
      rec.status = "failed";
    }
  });
  await page.goto(base + urlPath, { waitUntil: "domcontentloaded", timeout: 45_000 });
  if (waitText) await page.getByText(waitText, { exact: false }).first().waitFor({ timeout: 25_000 });
  await waitQuiet(page, reads);
  return { context, page, pageErrors, reads, rscPrefetches };
}

const browser = await chromium.launch();
try {
  // 1. Home page (desktop + mobile)
  log("Scenario 1: Home /");
  const home = await openTracked(browser, "/");
  await home.page.screenshot({ path: join(out, "home-desktop.png"), fullPage: false });
  const homeChecks = [
    check("Home: zero page errors", () => assert.deepEqual(home.pageErrors, [])),
    check("Home (SP-8): zero /matchs?_rsc= prefetch spam", () => {
      const matchPrefetches = home.rscPrefetches.filter((r) => r.path.startsWith("/matchs"));
      assert.equal(matchPrefetches.length, 0, `Unexpected /matchs RSC prefetches: ${JSON.stringify(matchPrefetches)}`);
    }),
    check("Home (SP-4/SP-8): at most 1 client /api/read/home request on cold load", () => {
      const homeCalls = home.reads.filter((r) => r.path === "/api/read/home");
      assert.ok(homeCalls.length <= 1, `Expected <=1 /api/read/home call, got ${homeCalls.length}`);
    }),
  ];
  report.push({
    scenario: "home",
    url: "/",
    checks: homeChecks,
    reads: home.reads.map(({ request: _r, ...r }) => r),
    rscPrefetches: home.rscPrefetches,
  });
  await home.context.close();

  // 2. Upcoming match page (SP-5)
  log("Scenario 2: Upcoming match /matchs?tab=upcoming&id=m_aaaaa6&competition=l_3FJFUl&sourceSeason=2025/2026");
  const upcomingUrl = "/matchs?tab=upcoming&id=m_aaaaa6&competition=l_3FJFUl&sourceSeason=2025%2F2026";
  const match = await openTracked(browser, upcomingUrl, { waitText: "Racing Club" });
  await match.page.screenshot({ path: join(out, "upcoming-match-desktop.png"), fullPage: false });
  const matchChecks = [
    check("Upcoming match: zero page errors", () => assert.deepEqual(match.pageErrors, [])),
    check("Upcoming match (SP-5): MatchNav uses /api/fixtures/season?detail=nav without generation=", () => {
      const navCalls = match.reads.filter((r) => r.path === "/api/fixtures/season");
      assert.ok(navCalls.length >= 1, "Expected /api/fixtures/season call");
      assert.equal(navCalls[0].query.detail, "nav", `Expected detail=nav, got ${JSON.stringify(navCalls[0].query)}`);
      assert.equal(navCalls[0].query.generation, undefined, "detail=nav must omit generation=");
    }),
    check("Upcoming match (SP-5): club context uses played=1&detail=preview&limit=100", () => {
      const clubCalls = match.reads.filter((r) => r.path === "/api/read/club");
      assert.ok(clubCalls.length >= 2, `Expected 2 /api/read/club calls, got ${clubCalls.length}`);
      for (const c of clubCalls) {
        assert.equal(c.query.played, "1", `Expected played=1 on ${JSON.stringify(c.query)}`);
        assert.equal(c.query.detail, "preview", `Expected detail=preview on ${JSON.stringify(c.query)}`);
        assert.equal(c.query.limit, "100", `Expected limit=100 on ${JSON.stringify(c.query)}`);
        assert.equal(c.status, 200);
      }
    }),
    check("Upcoming match (SP-5): club reads start in parallel with /api/scouting/routes (not serially after)", () => {
      const routes = match.reads.find((r) => r.path === "/api/scouting/routes");
      const firstClub = match.reads.find((r) => r.path === "/api/read/club");
      assert.ok(routes && firstClub, "Both /api/scouting/routes and /api/read/club must execute");
      assert.ok(
        firstClub.start <= routes.end + 10,
        `Club read started at ${firstClub.start}ms after routes ended at ${routes.end}ms`,
      );
    }),
  ];
  report.push({
    scenario: "upcoming-match",
    url: upcomingUrl,
    checks: matchChecks,
    reads: match.reads.map(({ request: _r, ...r }) => r),
  });
  await match.context.close();

  // 3. Club profile (SP-6)
  log("Scenario 3: Club profile /clubs?id=t_aaaaa1");
  const club = await openTracked(browser, "/clubs?id=t_aaaaa1", { waitText: "Olympique Été" });
  await club.page.screenshot({ path: join(out, "club-overview-desktop.png"), fullPage: false });
  const cleanSheetText = await club.page.locator("body").innerText();
  const similarBefore = club.reads.filter((r) => r.path.endsWith("/similar")).length;
  const europeSummaryCalls = club.reads.filter((r) => r.path === "/api/clubs/europe/summary");
  const europeMatchesCalls = club.reads.filter((r) => r.path === "/api/clubs/europe/matches");

  // Click Comparaison tab to verify /similar loads lazily on demand!
  const compareTab = club.page.getByRole("tab", { name: /Comparaison/i });
  const compareTabCount = await compareTab.count();
  if (compareTabCount) {
    await compareTab.first().click();
    await waitQuiet(club.page, club.reads, 1200, 10_000);
  }
  const similarAfter = club.reads.filter((r) => r.path.endsWith("/similar")).length;
  const clubChecks = [
    check("Club: zero page errors", () => assert.deepEqual(club.pageErrors, [])),
    check("Club (SP-6): uses single /api/clubs/europe/summary and 0 /api/clubs/europe/matches", () => {
      assert.equal(europeSummaryCalls.length, 1, `Expected 1 /api/clubs/europe/summary, got ${europeSummaryCalls.length}`);
      assert.equal(europeSummaryCalls[0].status, 200);
      assert.equal(europeMatchesCalls.length, 0, `Expected 0 /api/clubs/europe/matches, got ${europeMatchesCalls.length}`);
    }),
    check("Club (SP-6): Sans encaisser tile displays real match count (not 0 matchs)", () => {
      assert.match(cleanSheetText, /Sans encaisser[\s\S]{0,80}67\s*%[\s\S]{0,40}2 matchs/, "Expected 67% with 2 matchs on Olympique Été");
    }),
    check("Club (SP-6): zero /similar call on overview tab, fires on Comparaison tab", () => {
      assert.equal(similarBefore, 0, `Expected 0 /similar on overview, got ${similarBefore}`);
      assert.ok(compareTabCount >= 1, "Expected Comparaison tab to be rendered");
      assert.ok(similarAfter >= 1, `Expected /similar after clicking Comparaison tab, got ${similarAfter}`);
    }),
  ];
  report.push({
    scenario: "club",
    url: "/clubs?id=t_aaaaa1",
    checks: clubChecks,
    reads: club.reads.map(({ request: _r, ...r }) => r),
  });
  await club.context.close();

  // 4. Players directory (SP-7)
  log("Scenario 4: Players directory /joueurs");
  const players = await openTracked(browser, "/joueurs", { waitText: "Élie Durand" });
  await players.page.screenshot({ path: join(out, "players-directory-desktop.png"), fullPage: false });
  const playersChecks = [
    check("Players directory: zero page errors", () => assert.deepEqual(players.pageErrors, [])),
    check("Players directory (SP-7): /api/read/players omits generation= (versioned 304 eligible)", () => {
      const dirCalls = players.reads.filter((r) => r.path === "/api/read/players");
      assert.ok(dirCalls.length >= 1, "Expected /api/read/players call");
      assert.equal(dirCalls[0].query.generation, undefined, `Expected no generation=, got ${JSON.stringify(dirCalls[0].query)}`);
      assert.equal(dirCalls[0].status, 200);
    }),
  ];
  report.push({
    scenario: "players-directory",
    url: "/joueurs",
    checks: playersChecks,
    reads: players.reads.map(({ request: _r, ...r }) => r),
  });
  await players.context.close();

  // 4b. Player profile (SP-5 & SP-7)
  log("Scenario 4b: Player profile /joueurs?id=p_aaaab1");
  const playerProfile = await openTracked(browser, "/joueurs?id=p_aaaab1", { waitText: "Élie Durand" });
  await playerProfile.page.screenshot({ path: join(out, "player-profile-desktop.png"), fullPage: false });
  const statsTab = playerProfile.page.getByRole("tab", { name: /^Statistiques$/i });
  const statsTabCount = await statsTab.count();
  if (statsTabCount) {
    await statsTab.first().click();
    await waitQuiet(playerProfile.page, playerProfile.reads, 1200, 10_000);
  }
  const playerProfileChecks = [
    check("Player profile: zero page errors", () => assert.deepEqual(playerProfile.pageErrors, [])),
    check("Player profile (SP-7): Statistiques tab cohort /api/read/players uses detail=profile&whole=1&minTotalMinutes=450&teams=... without generation=", () => {
      assert.ok(statsTabCount >= 1, "Expected Statistiques tab to be rendered");
      const cCalls = playerProfile.reads.filter((r) => r.path === "/api/read/players" && r.query.detail === "profile");
      assert.ok(cCalls.length >= 1, "Expected /api/read/players?detail=profile cohort call");
      assert.equal(cCalls[0].query.generation, undefined, "Cohort must omit generation=");
      assert.equal(cCalls[0].query.whole, "1", "Cohort must use whole=1");
      assert.equal(cCalls[0].query.minTotalMinutes, "450", `Expected minTotalMinutes=450, got ${JSON.stringify(cCalls[0].query)}`);
      assert.ok(cCalls[0].query.teams && cCalls[0].query.teams.includes("t_aaaaa1"), `Expected peer teams filter containing t_aaaaa1, got ${JSON.stringify(cCalls[0].query)}`);
      assert.equal(cCalls[0].status, 200);
    }),
  ];
  report.push({
    scenario: "player-profile",
    url: "/joueurs?id=p_aaaab1",
    checks: playerProfileChecks,
    reads: playerProfile.reads.map(({ request: _r, ...r }) => r),
  });
  await playerProfile.context.close();

  // 5. Competitions page (SP-8)
  log("Scenario 5: Competitions /competitions");
  const comps = await openTracked(browser, "/competitions", { waitText: "Ligue 1" });
  const compsChecks = [
    check("Competitions: zero page errors", () => assert.deepEqual(comps.pageErrors, [])),
    check("Competitions (SP-8): zero /api/rankings/round request with empty round=", () => {
      const badRound = comps.reads.filter((r) => r.path === "/api/rankings/round" && !r.query.round);
      assert.equal(badRound.length, 0, `Unexpected empty-round call: ${JSON.stringify(badRound)}`);
    }),
  ];
  report.push({
    scenario: "competitions",
    url: "/competitions",
    checks: compsChecks,
    reads: comps.reads.map(({ request: _r, ...r }) => r),
  });
  await comps.context.close();

  // 6. Mobile upcoming match screenshot (390x844)
  log("Scenario 6: Upcoming match mobile 390x844");
  const mobileMatch = await openTracked(browser, upcomingUrl, {
    viewport: { width: 390, height: 844 },
    waitText: "Racing Club",
  });
  await mobileMatch.page.screenshot({ path: join(out, "upcoming-match-mobile.png"), fullPage: false });
  report.push({
    scenario: "upcoming-match-mobile",
    url: upcomingUrl,
    checks: [check("Mobile upcoming match: zero page errors", () => assert.deepEqual(mobileMatch.pageErrors, []))],
    reads: mobileMatch.reads.map(({ request: _r, ...r }) => r),
  });
  await mobileMatch.context.close();
} finally {
  await browser.close();
}

await writeFile(join(out, "results.json"), JSON.stringify({ failures, report }, null, 2));
if (failures.length) {
  console.error(`\nFAILED (${failures.length}):\n- ${failures.join("\n- ")}`);
  process.exit(1);
}
console.log(`\nALL E2E CHECKS PASSED (${report.reduce((t, s) => t + s.checks.length, 0)} checks across ${report.length} scenarios).`);
