// E2E — account onboarding popup over Vue d'ensemble (VI-178, GitHub #294; docs/COMPTES_SITE.md section 11).
//
// Exercises the real Next.js production server, real Better Auth stand-in (Neon Auth), real account API
// front + store on PostgreSQL 18 (migrations 001..004 as role vega_account), and a real Chromium browser
// across Desktop (1280x900) and Mobile (390x844):
//
//  OB1  New account created on /connexion -> redirected to / (Vue d'ensemble) -> onboarding popup opens.
//  OB2  Step 1 (Bienvenue.): night hero, 3 pillars, 4 progress bars, single Passer link, no country control (B8).
//  OB3  Steps 2-4: choose competitions, club + nation, player -> click Terminer -> popup closes cleanly.
//  OB4  AWS RDS state: account.accounts.is_onboarded = true, onboarded_at set; account.preferences holds
//       the selected competitions, club, nation and player (plus any pre-existing favourite preserved, B4).
//  OB5  Reload / -> popup does not reopen; /compte shows the saved club, nation, player and competitions.
//  OB6  Mobile (390x844): new account -> bottom sheet renders with zero horizontal overflow -> Passer closes
//       popup, marks is_onboarded = true in RDS, leaves preferences.onboardingComplete untouched (B5, B10),
//       and does not reopen on reload.
//  OB7  Existing account (is_onboarded = true in DB, simulating 004_onboarding backfill) signs in -> no popup (B3).
//  OB8  API failure (503 on POST /api/account/onboarding): popup stays open, shows role="alert" error,
//       keeps selections, retry succeeds cleanly (B6).
//  OB9  Signed-out visitor on /: no popup, zero /api/auth or /api/account requests (B1, W6).
//  OB10 Zero uncaught page errors.
//
// Usage:
//   node tests/e2e/accounts/onboarding.e2e.mjs <evidence dir>
// Requires: Next.js production server on SITE (default http://127.0.0.1:3100) built with
//   NEON_AUTH_BASE_URL=http://127.0.0.1:4100/neondb/auth
//   NEON_AUTH_COOKIE_SECRET=<32+ chars>
//   ACCOUNT_API_ORIGIN=http://127.0.0.1:4200
//   NEXT_PUBLIC_API_ORIGIN=http://127.0.0.1:8765 (or live VEGA_API)
// and local PostgreSQL with superuser credentials in AUTH_DSN / ACCOUNT_DSN.
import http from "node:http";
import { createRequire } from "node:module";
import { mkdirSync, writeFileSync } from "node:fs";
import path from "node:path";
import { startAuthStandIn } from "./auth-stand-in.mjs";
import { startAccountApiStandIn } from "./account-api-stand-in.mjs";

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT || "playwright");

const [OUT = "/tmp/vega-onboarding-e2e"] = process.argv.slice(2);
const SITE = process.env.SITE || "http://127.0.0.1:3100";
const DATA_PORT = Number(process.env.DATA_PORT || 8765);
const PASSWORD = "motdepasse-e2e-1";
const RUN = new Date().toISOString().replace(/[:.]/g, "-").toLowerCase();

mkdirSync(OUT, { recursive: true });

const results = [];
const pageErrors = [];
const authCalls = [];

function check(id, expected, actual, ok) {
  results.push({ id, expected, actual, ok: Boolean(ok) });
  console.log(`${ok ? "PASS" : "FAIL"} ${id} — expected ${JSON.stringify(expected)} — got ${JSON.stringify(actual)}`);
}

const until = async (fn, { timeout = 20000, every = 200 } = {}) => {
  const end = Date.now() + timeout;
  let last;
  while (Date.now() < end) {
    try {
      last = await fn();
      if (last) return last;
    } catch {}
    await new Promise((resolve) => setTimeout(resolve, every));
  }
  return last;
};

/** Self-contained public football API stand-in for deterministic onboarding suggestions & Vue d'ensemble. */
async function startPublicDataStandIn(port) {
  const season = "2026/2027";
  const leagues = [
    { id: "l_3FJFUl", name: "Ligue 1", country: "FRA", countryCode: "FRA", imageUrl: "" },
    { id: "l_4WFCIZ", name: "Premier League", country: "ENG", countryCode: "ENG", imageUrl: "" },
    { id: "l_0ALvwF", name: "LaLiga", country: "ESP", countryCode: "ESP", imageUrl: "" },
    { id: "l_1Isor4", name: "Serie A", country: "ITA", countryCode: "ITA", imageUrl: "" },
    { id: "l_2BxK9Q", name: "Bundesliga", country: "GER", countryCode: "GER", imageUrl: "" },
    { id: "l_9Ucl01", name: "UEFA Champions League", country: "INT", countryCode: "INT", imageUrl: "" },
  ];
  const clubs = [
    { rank: 1, teamId: "t_41iFW3", name: "Paris Saint-Germain", country: "FRA", imageUrl: "", score: 96.4, elo: 2041 },
    { rank: 2, teamId: "t_4NZcri", name: "Real Madrid", country: "ESP", imageUrl: "", score: 95.8, elo: 2028 },
    { rank: 3, teamId: "t_1gkhxH", name: "Arsenal", country: "ENG", imageUrl: "", score: 95.1, elo: 2019 },
    { rank: 4, teamId: "t_2s2eyG", name: "Olympique de Marseille", country: "FRA", imageUrl: "", score: 87.3, elo: 1862 },
  ];
  const nations = [
    { id: "t_Fra001", name: "France", imageUrl: "", matches: 14, elo: 2076, ranking: { rank: 2, elo: 2076 } },
    { id: "t_Esp001", name: "Spain", imageUrl: "", matches: 15, elo: 2092, ranking: { rank: 1, elo: 2092 } },
    { id: "t_Arg001", name: "Argentina", imageUrl: "", matches: 13, elo: 2084, ranking: { rank: 3, elo: 2084 } },
  ];
  const players = [
    { rank: 1, playerId: "p_1xKTvn", name: "Ousmane Dembélé", team: "Paris Saint-Germain", position: "F", imageUrl: "", score: 94.8 },
    { rank: 2, playerId: "p_217YMB", name: "Kylian Mbappé", team: "Real Madrid", position: "F", imageUrl: "", score: 94.2 },
    { rank: 3, playerId: "p_0QyXN7", name: "Vitinha", team: "Paris Saint-Germain", position: "M", imageUrl: "", score: 91.9 },
  ];

  const manifest = {
    storage: "aws-relational",
    publicationVersion: "20261129",
    publishedAt: "2026-11-29T00:00:00Z",
    retrievedAt: "2026-11-29T00:00:00Z",
    defaultSeason: season,
    capabilities: {
      compactReads: {
        home: true,
        "home-favourites": true,
        "home-local": true,
        players: true,
        clubs: true,
        player: true,
        club: true,
      },
      boundedSearch: true,
    },
    competitions: leagues,
    seasons: [
      {
        id: season,
        chunks: leagues.map((league) => ({
          leagueId: league.id,
          competitions: [league],
          meta: { matchCount: 30, appearanceCount: 600, publishedAt: "2026-11-29T00:00:00Z" },
        })),
      },
    ],
  };

  const homeData = {
    country: "FRA",
    season,
    period: { start: "2026-11-23", end: "2026-11-29", current: true, latest: false },
    results: [
      {
        id: "m_E2e001",
        leagueId: "l_3FJFUl",
        date: "2026-11-28",
        kickoff: "2026-11-28T20:00:00Z",
        home: { id: "t_41iFW3", name: "Paris Saint-Germain", score: 3 },
        away: { id: "t_2s2eyG", name: "Olympique de Marseille", score: 1 },
        homeScore: 3,
        awayScore: 1,
        homeTeam: "Paris Saint-Germain",
        awayTeam: "Olympique de Marseille",
        homeTeamId: "t_41iFW3",
        awayTeamId: "t_2s2eyG",
        status: "finished",
      },
    ],
    internationals: [],
    tables: [],
    highlights: [],
    performances: [],
    others: [],
    ranks: [
      ["t_41iFW3", 1],
      ["t_4NZcri", 1],
      ["t_1gkhxH", 1],
    ],
    competitions: leagues,
    leaders: { goals: [], assists: [], clinical: [], wasteful: [] },
    defences: [],
    yourPlayers: [],
    seasonProgress: 0.35,
  };

  const server = http.createServer((req, res) => {
    const url = new URL(req.url, `http://127.0.0.1:${port}`);
    const headers = {
      "content-type": "application/json; charset=utf-8",
      "access-control-allow-origin": "*",
      "cache-control": "no-store",
    };
    if (req.method === "OPTIONS") {
      res.writeHead(204, headers);
      return res.end();
    }
    const send = (body, status = 200) => {
      res.writeHead(status, headers);
      res.end(JSON.stringify(body));
    };
    if (url.pathname === "/api/dashboard/manifest") return send(manifest);
    if (url.pathname === "/api/status") return send({ ok: true, configured: true, generation: manifest.publicationVersion });
    if (url.pathname === "/api/rankings/power") {
      const kind = url.searchParams.get("kind");
      return send({ season, kind, rows: kind === "clubs" ? clubs : players, total: kind === "clubs" ? clubs.length : players.length });
    }
    if (url.pathname === "/api/nations") return send({ season, ranked: nations.length, nations });
    if (url.pathname === "/api/search") {
      const q = (url.searchParams.get("q") || "").toLowerCase();
      return send({
        players: players
          .filter((p) => `${p.name} ${p.team}`.toLowerCase().includes(q))
          .map((p) => ({ kind: "players", id: p.playerId, name: p.name, meta: p.team, imageUrl: p.imageUrl, rank: 0 })),
        clubs: clubs
          .filter((c) => c.name.toLowerCase().includes(q))
          .map((c) => ({ kind: "clubs", id: c.teamId, name: c.name, meta: c.country, imageUrl: c.imageUrl, rank: 0 })),
        playersHasMore: false,
        clubsHasMore: false,
      });
    }
    if (url.pathname === "/api/read/home") {
      return send({ meta: { generation: manifest.publicationVersion, season }, data: homeData });
    }
    if (url.pathname === "/api/read/home-favourites") {
      return send({
        meta: { generation: manifest.publicationVersion, season },
        data: { favourites: [], upcoming: [], yourPlayers: [] },
      });
    }
    if (url.pathname === "/api/read/home-local") {
      return send({
        meta: { generation: manifest.publicationVersion, season },
        data: { country: url.searchParams.get("country") || "FRA", competitions: leagues.slice(0, 1), results: [], upcoming: [] },
      });
    }
    if (url.pathname === "/api/rankings/ballon-dor" || url.pathname === "/api/cups/rounds") {
      return send({ season, rows: [], rounds: {} });
    }
    return send({ ok: false }, 404);
  });

  await new Promise((resolve) => server.listen(port, "127.0.0.1", resolve));
  return {
    origin: `http://127.0.0.1:${port}`,
    close: () => new Promise((resolve) => server.close(resolve)),
  };
}

const browser = await chromium.launch();
async function makeDevice(name, { phone = false, colorScheme = "dark" } = {}) {
  const context = await browser.newContext({
    ...(phone
      ? { viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true }
      : { viewport: { width: 1280, height: 900 } }),
    locale: "fr-FR",
    colorScheme,
  });
  context.on("request", (req) => {
    const url = new URL(req.url());
    if (url.origin === SITE && /^\/api\/(auth|account)(\/|$)/.test(url.pathname)) {
      authCalls.push({ device: name, method: req.method(), path: url.pathname });
    }
  });
  const page = await context.newPage();
  page.on("pageerror", (error) => pageErrors.push(`${name}: ${error.message}`.slice(0, 300)));
  return { context, page };
}

async function signUp(page, email) {
  await page.goto(`${SITE}/connexion?mode=creer`, { waitUntil: "domcontentloaded", timeout: 60000 });
  await page.locator('input[name="email"]').waitFor({ timeout: 30000 });
  await page.locator('input[name="email"]').fill(email);
  await page.locator('input[name="password"]').fill(PASSWORD);
  await page.locator(".account-submit").click();
  await until(async () => new URL(page.url()).pathname === "/", { timeout: 30000 });
}

let dataServer = null,
  auth = null,
  api = null,
  failure = null;

try {
  if (!process.env.VEGA_API) dataServer = await startPublicDataStandIn(DATA_PORT);
  auth = await startAuthStandIn({ port: 4100, siteOrigin: SITE });
  api = await startAccountApiStandIn({
    port: 4200,
    authUrl: "https://auth.stand-in.test/neondb/auth",
    jwksUrl: auth.jwksUrl,
    deleteUser: (id) => auth.deleteUser(id),
  });

  const userIdOf = async (email) => (await auth.pool.query('SELECT id FROM "user" WHERE email = $1', [email])).rows[0]?.id ?? null;
  const accountRow = async (id) =>
    (await api.db.query("SELECT is_onboarded, onboarded_at FROM account.accounts WHERE account_id = $1", [id])).rows[0] ?? null;

  // OB9: signed-out visitor on / sees no popup and triggers zero /api/auth or /api/account calls.
  const visitor = await makeDevice("visitor");
  await visitor.page.goto(`${SITE}/`, { waitUntil: "domcontentloaded", timeout: 60000 });
  await visitor.page.waitForTimeout(2500);
  const visitorDialogCount = await visitor.page.locator(".onb-card").count();
  const visitorCalls = authCalls.filter((c) => c.device === "visitor");
  check("OB9 signed-out visitor: no popup, zero auth/account calls", { dialogs: 0, calls: 0 }, { dialogs: visitorDialogCount, calls: visitorCalls.length }, visitorDialogCount === 0 && visitorCalls.length === 0);
  await visitor.context.close();

  // OB1–OB5: Desktop full sign-up -> popup over Vue d'ensemble -> pick competitions, club, nation, player -> Terminer.
  const desktop = await makeDevice("desktop");
  // Pre-seed a favourite added before sign-up to prove B4 preserves existing favourites.
  await desktop.page.goto(`${SITE}/`, { waitUntil: "domcontentloaded", timeout: 60000 });
  await desktop.page.evaluate(() => {
    localStorage.setItem(
      "statarena.research.v1",
      JSON.stringify({
        version: 1,
        activeList: "main",
        lists: [{ id: "main", name: "Ma sélection", entries: [{ id: "t_2s2eyG", kind: "clubs", name: "Olympique de Marseille", season: "", imageUrl: "" }] }],
        views: [],
        templates: [],
        comparison: [],
        settings: {},
      }),
    );
  });

  const emailA = `onb-desktop-${RUN}@example.test`;
  await signUp(desktop.page, emailA);
  const dialog = desktop.page.locator('.onb-card[role="dialog"]');
  await dialog.waitFor({ timeout: 25000 });
  const ob1Open = await dialog.isVisible();
  check("OB1 new account redirected to Vue d'ensemble sees onboarding popup", true, ob1Open, ob1Open);

  // OB2: Step 1 structure & no country choice (B8).
  await desktop.page.waitForTimeout(380);
  const step1 = await desktop.page.evaluate(() => ({
    title: document.querySelector(".onb-title")?.textContent?.trim(),
    pillars: document.querySelectorAll(".onb-pillar").length,
    bars: document.querySelectorAll(".onb-progress-bar").length,
    skips: document.querySelectorAll(".onb-skip").length,
    hasCountry: /pays d|votre pays|home-country/i.test(document.querySelector(".onb-card")?.textContent || ""),
    modal: document.querySelector(".onb-card")?.getAttribute("aria-modal"),
    zIndex: Number(getComputedStyle(document.querySelector(".onb-veil")).zIndex),
  }));
  await desktop.page.screenshot({ path: path.join(OUT, "01-desktop-step1-bienvenue.png") });
  check(
    "OB2 step 1 structure (Bienvenue, 3 pillars, 4 progress bars, 1 Passer, no country, top layer)",
    { title: "Bienvenue", pillars: 3, bars: 4, skips: 1, hasCountry: false, modal: "true", zIndexAtLeast: 1300 },
    step1,
    step1.title === "Bienvenue" && step1.pillars === 3 && step1.bars === 4 && step1.skips === 1 && !step1.hasCountry && step1.modal === "true" && step1.zIndex >= 1300,
  );

  // Step 2: Compétitions -> select Ligue 1 and Premier League.
  await desktop.page.locator(".onb-cta").click();
  await desktop.page.locator('.onb-tile[data-id="l_3FJFUl"]').waitFor({ timeout: 15000 });
  await desktop.page.locator('.onb-tile[data-id="l_3FJFUl"]').click();
  await desktop.page.locator('.onb-tile[data-id="l_4WFCIZ"]').click();
  await desktop.page.waitForTimeout(240);
  const searchBorder = await desktop.page.evaluate(() => getComputedStyle(document.querySelector(".onb-search input")).borderTopWidth);
  await desktop.page.screenshot({ path: path.join(OUT, "02-desktop-step2-competitions.png") });

  // Step 3: Équipes -> select Paris Saint-Germain (club), then Sélections -> France.
  await desktop.page.locator(".onb-cta").click();
  await desktop.page.locator('.onb-tile[data-id="t_41iFW3"]').waitFor({ timeout: 15000 });
  await desktop.page.locator('.onb-tile[data-id="t_41iFW3"]').click();
  await desktop.page.locator(".onb-segment button", { hasText: "Sélections" }).click();
  await desktop.page.locator('.onb-tile[data-id="t_Fra001"]').waitFor({ timeout: 15000 });
  await desktop.page.locator('.onb-tile[data-id="t_Fra001"]').click();
  await desktop.page.waitForTimeout(240);
  await desktop.page.screenshot({ path: path.join(OUT, "03-desktop-step3-equipes.png") });

  // Step 4: Joueurs -> select Ousmane Dembélé -> Terminer.
  await desktop.page.locator(".onb-cta").click();
  await desktop.page.locator('.onb-tile[data-id="p_1xKTvn"]').waitFor({ timeout: 15000 });
  await desktop.page.locator('.onb-tile[data-id="p_1xKTvn"]').click();
  await desktop.page.waitForTimeout(240);
  await desktop.page.screenshot({ path: path.join(OUT, "04-desktop-step4-joueurs.png") });
  await desktop.page.locator(".onb-cta").click();
  await dialog.waitFor({ state: "detached", timeout: 20000 });
  check("OB3 completing onboarding closes popup cleanly (and clean borderless search pill)", { dialogs: 0, searchBorder: "0px" }, { dialogs: await dialog.count(), searchBorder }, (await dialog.count()) === 0 && searchBorder === "0px");

  // OB4: Verify AWS RDS account.accounts + account.preferences.
  const idA = await userIdOf(emailA);
  const rowA = await accountRow(idA);
  const docA = await until(async () => {
    const held = await api.document(idA);
    const ids = held?.document?.lists?.flatMap((l) => l.entries.map((e) => `${e.kind}:${e.id}`)) || [];
    return ids.includes("clubs:t_41iFW3") && ids.includes("nations:t_Fra001") && ids.includes("players:p_1xKTvn")
      ? held.document
      : null;
  });
  const entryKeys = docA?.lists?.flatMap((l) => l.entries.map((e) => `${e.kind}:${e.id}`)) || [];
  const ob4Ok =
    rowA?.is_onboarded === true &&
    Boolean(rowA?.onboarded_at) &&
    docA?.leagues?.includes("l_3FJFUl") &&
    docA?.leagues?.includes("l_4WFCIZ") &&
    entryKeys.includes("clubs:t_2s2eyG") && // pre-signup favourite preserved (B4)
    entryKeys.includes("clubs:t_41iFW3") &&
    entryKeys.includes("nations:t_Fra001") &&
    entryKeys.includes("players:p_1xKTvn");
  check(
    "OB4 RDS is_onboarded=true + onboarded_at + preferences hold competitions, club, nation, player & pre-signup favourite",
    { is_onboarded: true, leagues: ["l_3FJFUl", "l_4WFCIZ"], hasPreAndNewEntries: true },
    { is_onboarded: rowA?.is_onboarded, onboarded_at: Boolean(rowA?.onboarded_at), leagues: docA?.leagues, entryKeys },
    ob4Ok,
  );

  // OB5: Reload / -> popup does not reopen; /compte shows saved selections.
  await desktop.page.reload({ waitUntil: "domcontentloaded", timeout: 60000 });
  await desktop.page.waitForTimeout(2500);
  const reopenedA = await dialog.count();
  await desktop.page.goto(`${SITE}/compte`, { waitUntil: "domcontentloaded", timeout: 60000 });
  await desktop.page.locator(".account-lettre").waitFor({ timeout: 25000 });
  const compteText = await desktop.page.locator(".account-lettre").textContent();
  await desktop.page.screenshot({ path: path.join(OUT, "05-desktop-compte-after.png") });
  check(
    "OB5 reload never reopens popup and /compte shows chosen favourites & competitions",
    { reopened: 0, hasChoices: true },
    { reopened: reopenedA, hasPsg: compteText.includes("Paris Saint-Germain"), hasDembele: compteText.includes("Ousmane Dembélé"), hasLigue1: compteText.includes("Ligue 1") },
    reopenedA === 0 && compteText.includes("Paris Saint-Germain") && compteText.includes("Ousmane Dembélé") && compteText.includes("Ligue 1"),
  );
  await desktop.context.close();

  // OB6: Mobile (390x844) sign-up -> bottom sheet, zero overflow, Passer skips cleanly without touching preferences.onboardingComplete.
  const mobile = await makeDevice("mobile", { phone: true });
  const emailB = `onb-mobile-${RUN}@example.test`;
  await signUp(mobile.page, emailB);
  const mobileDialog = mobile.page.locator('.onb-card[role="dialog"]');
  await mobileDialog.waitFor({ timeout: 25000 });
  await mobile.page.waitForTimeout(380);
  const mobileMetrics = await mobile.page.evaluate(() => {
    const rect = document.querySelector(".onb-card")?.getBoundingClientRect();
    return {
      overflow: document.documentElement.scrollWidth > window.innerWidth,
      scrollWidth: document.documentElement.scrollWidth,
      innerWidth: window.innerWidth,
      bottomGap: rect ? Math.round(window.innerHeight - rect.bottom) : null,
    };
  });
  await mobile.page.screenshot({ path: path.join(OUT, "06-mobile-bottom-sheet.png") });
  await mobile.page.locator(".onb-skip").click();
  await mobileDialog.waitFor({ state: "detached", timeout: 20000 });
  const idB = await userIdOf(emailB);
  const rowB = await accountRow(idB);
  const localPrefB = await mobile.page.evaluate(() => JSON.parse(localStorage.getItem("orion.preferences.v1") || "{}"));
  await mobile.page.reload({ waitUntil: "domcontentloaded", timeout: 60000 });
  await mobile.page.waitForTimeout(2000);
  const reopenedB = await mobileDialog.count();
  check(
    "OB6 mobile bottom sheet (no overflow) + Passer sets is_onboarded=true, leaves onboardingComplete untouched, never reopens",
    { overflow: false, bottomGap: 0, is_onboarded: true, onboardingComplete: false, reopened: 0 },
    { ...mobileMetrics, is_onboarded: rowB?.is_onboarded, onboardingComplete: Boolean(localPrefB.onboardingComplete), reopened: reopenedB },
    !mobileMetrics.overflow && Math.abs(mobileMetrics.bottomGap) <= 2 && rowB?.is_onboarded === true && !localPrefB.onboardingComplete && reopenedB === 0,
  );
  await mobile.context.close();

  // OB7: Existing account (is_onboarded = true before sign-in, simulating 004_onboarding backfill) never sees popup.
  const returning = await makeDevice("returning");
  await returning.page.goto(`${SITE}/connexion`, { waitUntil: "domcontentloaded", timeout: 60000 });
  await returning.page.locator('input[name="email"]').fill(emailA);
  await returning.page.locator('input[name="password"]').fill(PASSWORD);
  await returning.page.locator(".account-submit").click();
  await until(async () => new URL(returning.page.url()).pathname === "/", { timeout: 30000 });
  await returning.page.waitForTimeout(2500);
  const returningDialogs = await returning.page.locator(".onb-card").count();
  check("OB7 already-onboarded account signs in on fresh device: popup never opens", 0, returningDialogs, returningDialogs === 0);
  await returning.context.close();

  // OB8: API failure (503) keeps popup open with role="alert", retry succeeds (B6); also verifies light theme rendering.
  const retryDev = await makeDevice("retry", { colorScheme: "light" });
  let failOnce = true;
  await retryDev.context.route(`${SITE}/api/account/onboarding`, async (route) => {
    if (failOnce) {
      failOnce = false;
      return route.fulfill({
        status: 503,
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ ok: false, error: { code: "STORE_UNAVAILABLE", message: "Comptes momentanément indisponibles.", retry: true } }),
      });
    }
    return route.continue();
  });
  const emailC = `onb-retry-${RUN}@example.test`;
  await signUp(retryDev.page, emailC);
  const retryDialog = retryDev.page.locator('.onb-card[role="dialog"]');
  await retryDialog.waitFor({ timeout: 25000 });
  await retryDev.page.waitForTimeout(380);
  await retryDev.page.screenshot({ path: path.join(OUT, "07-desktop-light-step1.png") });
  await retryDev.page.locator(".onb-skip").click();
  await retryDev.page.locator('.onb-error[role="alert"]').waitFor({ timeout: 10000 });
  const alertText = (await retryDev.page.locator('.onb-error[role="alert"]').textContent())?.trim();
  const stayedOpen = await retryDialog.isVisible();
  await retryDev.page.locator(".onb-skip").click();
  await retryDialog.waitFor({ state: "detached", timeout: 15000 });
  const closedAfterRetry = (await retryDialog.count()) === 0;
  check(
    "OB8 503 on POST /api/account/onboarding shows alert, keeps dialog open, retry succeeds",
    { stayedOpen: true, hasAlert: true, closedAfterRetry: true },
    { stayedOpen, alertText, closedAfterRetry },
    stayedOpen && Boolean(alertText) && closedAfterRetry,
  );
  await retryDev.context.close();
} catch (error) {
  failure = String(error?.stack || error);
  console.error(`FAILED ${failure}`);
}

check("OB10 zero uncaught page errors", [], pageErrors, pageErrors.length === 0);
const failed = results.filter((r) => !r.ok);
const summary = {
  subject: "Account onboarding popup over Vue d'ensemble (VI-178, GitHub #294)",
  observed: new Date().toISOString(),
  site: SITE,
  rerun: `SITE=${SITE} node tests/e2e/accounts/onboarding.e2e.mjs <evidence-dir>`,
  results,
  pageErrors,
  failure,
  result: failure ? "failed" : `${results.length - failed.length}/${results.length}`,
};
writeFileSync(path.join(OUT, "evidence.json"), JSON.stringify(summary, null, 2));
console.log(failure ? "FAILED" : `${results.length - failed.length}/${results.length} ok`);

await browser.close();
await api?.close().catch(() => {});
await auth?.close().catch(() => {});
await dataServer?.close().catch(() => {});
process.exit(failure || failed.length ? 1 : 0);
