// E2E — GH #305 / VI-182: /joueurs « Performances » with Vega-native l_v\d{7} competition in Europe
// focus (FA Cup ENG) and « Remplaçant » unfiltered + filtered (maxAge, maxValue, both).
//
// Self-contained full-stack run:
//   Chromium (Playwright) -> Next.js dev server -> local HTTP Read API (backend/api/src/handler.mjs)
//   -> vega_read role -> local PostgreSQL 18 (VEGA_V2_API_NODE_TEST_DSN seeded via backend/api/test/seed.py).
//
// Run:
//   set -a; eval "$(python3 backend/ci/test_databases.py postgresql://postgres:vega@127.0.0.1:55499)"; set +a
//   node tests/e2e/gh305-players-replacements.e2e.mjs docs/audits/2026-11-29/preuves/gh305-players-replacements
import http from "node:http";
import { createRequire } from "node:module";
import { spawn, execFileSync } from "node:child_process";
import { mkdir, writeFile } from "node:fs/promises";
import { existsSync, readdirSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..");
const out = path.resolve(process.argv[2] || path.join(os.tmpdir(), "gh305-e2e"));
await mkdir(out, { recursive: true });

const dsn = process.env.VEGA_V2_API_NODE_TEST_DSN;
if (!dsn) throw new Error("VEGA_V2_API_NODE_TEST_DSN required (run backend/ci/test_databases.py first)");
const target = new URL(dsn);
if (!["localhost", "127.0.0.1", "[::1]"].includes(target.hostname) || !/^\/vega_v2_[a-z0-9_]+$/.test(target.pathname)) {
  throw new Error("Refusing to run against non-local or non-test database");
}

function playwright() {
  const roots = [process.env.PLAYWRIGHT_CORE, ...(() => {
    const npx = path.join(os.homedir(), ".npm/_npx");
    return existsSync(npx) ? readdirSync(npx).map((d) => path.join(npx, d, "node_modules/playwright-core")) : [];
  })()].filter((p) => p && existsSync(path.join(p, "package.json")));
  if (!roots.length) throw new Error("playwright-core not found: set PLAYWRIGHT_CORE");
  return createRequire(import.meta.url)(roots[0]);
}

function shell() {
  const cache = path.join(os.homedir(), "Library/Caches/ms-playwright");
  const dir = existsSync(cache) ? readdirSync(cache).filter((d) => d.startsWith("chromium_headless_shell-")).sort().at(-1) : null;
  if (!dir) return undefined;
  const sub = readdirSync(path.join(cache, dir)).find((d) => d.startsWith("chrome-"));
  return path.join(cache, dir, sub, "chrome-headless-shell");
}

const pg = createRequire(path.join(ROOT, "backend/api/package.json"))("pg");
const { createReader } = await import(path.join(ROOT, "backend/api/src/db.mjs"));
const { createHandler } = await import(path.join(ROOT, "backend/api/src/handler.mjs"));

// 1. Seed fresh test DB + Vega-native FA Cup (l_v0009401, ENG cup -> included in Europe focus) + replacement candidates.
execFileSync("python3", [path.join(ROOT, "backend/api/test/seed.py"), dsn], { stdio: "inherit" });
const admin = new pg.Client({ connectionString: dsn });
await admin.connect();
try {
  await admin.query("BEGIN");
  await admin.query("INSERT INTO core.countries(code) VALUES ('ENG') ON CONFLICT DO NOTHING");
  await admin.query("INSERT INTO core.competitions(id, name, country_code, kind) VALUES (9401, 'FA Cup', 'ENG', 'cup') ON CONFLICT DO NOTHING");
  await admin.query("INSERT INTO core.competition_seasons(id, competition_id, season_id, native_label, is_current) VALUES (9401, 9401, 2025, '2025/2026', true) ON CONFLICT DO NOTHING");
  await admin.query("INSERT INTO core.players(id, name) VALUES (9401, 'Native Cup Player') ON CONFLICT DO NOTHING");
  await admin.query(
    `INSERT INTO core.matches(id, competition_season_id, season_id, source, status, home_team_id, away_team_id, home_score, away_score, match_date, kickoff_at)
     VALUES (9401, 9401, 2025, 'openfootball', 'finished', 1, 2, 2, 0, '2025-09-05', '2025-09-05T19:00:00Z') ON CONFLICT DO NOTHING`,
  );
  await admin.query("INSERT INTO core.match_coverage(season_id, match_id, player_stats) VALUES (2025, 9401, 'ok') ON CONFLICT DO NOTHING");
  await admin.query("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, position_id, minutes_played, goals, xg) VALUES (2025, 9401, 1, 9401, NULL, 90, 1, 0.7) ON CONFLICT DO NOTHING");
  await admin.query("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, position_id) VALUES (2025, 9401, 1, 9401, true, 91) ON CONFLICT DO NOTHING");
  await admin.query("SELECT agg.refresh_player_list(9401)");
  await admin.query("SELECT agg.refresh_performance_distribution(9401)");
  await admin.query("INSERT INTO agg.editions(competition_season_id, start_date, end_date, match_count, finished_count, collected_count, team_count) VALUES (9401, '2025-09-05', '2025-09-05', 1, 1, 1, 2) ON CONFLICT DO NOTHING");

  const zeros = Array(8).fill(0).join(",");
  const extras = [
    [9405, "p_gh305a", "Jeune Proche", 1, 0, "2004-01-01"],
    [9406, "p_gh305b", "Date Liée", 0, 1.5, null],
    [9407, "p_gh305c", "Sans Valeur", 1.8, 0, "2002-01-01"],
    [9408, "p_gh305d", "Quarantaine", 2.0, 0, null],
    [9409, "p_gh305e", "Trop Cher", 2.2, 0, "1998-01-01"],
    [9410, "p_gh305f", "Loin 1", 20, 0, "2003-01-01"],
    [9411, "p_gh305g", "Loin 2", 30, 0, "2003-01-01"],
    [9412, "p_gh305h", "Loin 3", 40, 0, "2003-01-01"],
    [9413, "p_gh305i", "Loin 4", 50, 0, "2003-01-01"],
  ];
  for (const [id, key, name, e1, e2, birth] of extras) {
    await admin.query("INSERT INTO core.players(id, name, birth_date) VALUES ($1,$2,$3) ON CONFLICT DO NOTHING", [id, name, birth]);
    await admin.query("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id) VALUES ('player','pitchapi',$1,$2) ON CONFLICT DO NOTHING", [key, id]);
    await admin.query(`INSERT INTO agg.player_embeddings(season_id,player_id,minutes,women,e1,e2,e3,e4,e5,e6,e7,e8,e9,e10) VALUES (2025,$1,900,false,$2,$3,${zeros}) ON CONFLICT DO NOTHING`, [id, e1, e2]);
  }
  await admin.query("UPDATE core.players SET birth_date='1996-01-01' WHERE id=101");
  await admin.query("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('player','transfermarkt','94006',9406),('player','transfermarkt','94008',9408) ON CONFLICT DO NOTHING");
  await admin.query("INSERT INTO core.provider_players(provider,provider_key,birth_date,read_on) VALUES ('transfermarkt','94006','2003-03-03','2026-06-01'),('transfermarkt','94008','2005-05-05','2026-06-01') ON CONFLICT DO NOTHING");
  await admin.query("INSERT INTO ops.provider_links(entity_type,provider,provider_key,entity_id,rule,quarantined_at,quarantine_reason) VALUES ('player','transfermarkt','94008',9408,'test',now(),'test') ON CONFLICT DO NOTHING");
  await admin.query(`INSERT INTO core.player_market_values(player_id,valued_at,value_eur,source,as_of,absent_since) VALUES
    (9405,'2026-01-10',20000000,'transfermarkt','2026-06-01',NULL),
    (9406,'2026-02-01',10000000,'transfermarkt','2026-06-01',NULL),
    (9408,'2026-02-01',5000000,'transfermarkt','2026-06-01',NULL),
    (9409,'2026-03-01',80000000,'transfermarkt','2026-06-01',NULL) ON CONFLICT DO NOTHING`);
  await admin.query("COMMIT");
} finally {
  await admin.end();
}

// 2. Start real Read API HTTP server under vega_read role.
const reader = createReader(dsn, { role: "vega_read" });
const handle = createHandler({ read: reader.read, mediaBase: "https://media.test/", clock: () => Date.parse("2025-09-20T12:00:00Z"), versions: { strict: true } });
const apiServer = http.createServer(async (req, res) => {
  try {
    const url = `http://127.0.0.1${req.url}`;
    const headers = {};
    for (const [k, v] of Object.entries(req.headers)) if (typeof v === "string") headers[k] = v;
    const response = await handle(new Request(url, { method: req.method, headers }));
    res.writeHead(response.status, Object.fromEntries(response.headers.entries()));
    res.end(Buffer.from(await response.arrayBuffer()));
  } catch (err) {
    res.writeHead(500, { "content-type": "application/json" });
    res.end(JSON.stringify({ error: String(err) }));
  }
});
await new Promise((resolve) => apiServer.listen(0, "127.0.0.1", resolve));
const apiPort = apiServer.address().port;

// 3. Start Next.js dev server proxying /api/* to our local Read API.
const nextPort = 3100 + Math.floor(Math.random() * 500);
const nextEnv = { ...process.env, ORION_API_ORIGIN: `http://127.0.0.1:${apiPort}`, NEXT_TELEMETRY_DISABLED: "1" };
delete nextEnv.NEXT_PUBLIC_API_ORIGIN;
const nextProc = spawn(
  process.execPath,
  [path.join(ROOT, "dashboard/node_modules/next/dist/bin/next"), "dev", "frontend", "--hostname", "127.0.0.1", "--port", String(nextPort)],
  { cwd: path.join(ROOT, "dashboard"), env: nextEnv, stdio: ["ignore", "pipe", "pipe"] },
);
let nextLog = "";
nextProc.stdout.on("data", (d) => { nextLog += d.toString(); });
nextProc.stderr.on("data", (d) => { nextLog += d.toString(); });

const base = `http://127.0.0.1:${nextPort}`;
const waitReady = async () => {
  const deadline = Date.now() + 60000;
  while (Date.now() < deadline) {
    try {
      const r = await fetch(`${base}/api/health`);
      if (r.ok) return;
    } catch {}
    await new Promise((r) => setTimeout(r, 400));
  }
  throw new Error(`Next.js server did not become ready on ${base}:\n${nextLog}`);
};

const results = [];
const consoleLog = [];
const networkLog = [];
const check = (id, expected, actual, ok) => {
  results.push({ id, expected, actual, ok: Boolean(ok) });
  console.log(ok ? "PASS" : "FAIL", id, "—", actual);
};

let browser;
try {
  await waitReady();
  const { chromium } = playwright();
  browser = await chromium.launch({ executablePath: shell() });

  const openPage = async (viewport, urlPath) => {
    const page = await browser.newPage({
      locale: "fr-FR",
      viewport,
      ...(viewport.width < 600 ? { isMobile: true, hasTouch: true } : {}),
    });
    page.on("console", (m) => m.type() === "error" && consoleLog.push(`[${viewport.width}] ${m.text()}`));
    page.on("pageerror", (e) => consoleLog.push(`[${viewport.width}] pageerror ${e.message}`));
    page.on("response", (res) => {
      const u = res.url();
      if (u.includes("/api/read/players") || u.includes("/api/players/") || u.includes("/api/dashboard/manifest") || u.includes("/api/player-form")) {
        networkLog.push({ url: u.replace(base, ""), status: res.status() });
      }
    });
    await page.goto(`${base}${urlPath}`, { waitUntil: "domcontentloaded", timeout: 60000 });
    await page.getByRole("tablist", { name: "Vues des joueurs" }).waitFor({ timeout: 60000 });
    return page;
  };

  // E1: /joueurs Performances tab on desktop — Europe focus sends l_v0009401 in leagues= and gets HTTP 200.
  let page = await openPage({ width: 1365, height: 900 }, "/joueurs");
  await page.waitForSelector("tbody tr", { timeout: 60000 });
  await page.waitForLoadState("networkidle").catch(() => {});
  const playersReqs = networkLog.filter((r) => r.url.startsWith("/api/read/players"));
  const hasNativeLeagueInReq = playersReqs.some((r) => r.url.includes("l_v0009401"));
  const allPlayers200 = playersReqs.length > 0 && playersReqs.every((r) => r.status === 200 || r.status === 304);
  const perfBody = await page.locator("main").innerText();
  check(
    "E1-performances-native-league",
    "/api/read/players called with l_v0009401 in leagues=, HTTP 200, no error alert, rows rendered",
    `reqs=${playersReqs.map((r) => `${r.status} ${r.url}`).join(" | ")}`,
    hasNativeLeagueInReq && allPlayers200 && !/Périmètre invalide|momentanément indisponible/i.test(perfBody) && perfBody.includes("Élie Durand"),
  );
  await page.screenshot({ path: path.join(out, "01-joueurs-performances-desktop.png"), fullPage: true });
  await page.close();

  // E2: /joueurs?playersView=replace&replace=p_aaaab1 unfiltered — HTTP 200, candidates rendered.
  networkLog.length = 0;
  page = await openPage({ width: 1365, height: 900 }, "/joueurs?playersView=replace&replace=p_aaaab1");
  const candLocator = page.locator("[data-replacement-candidate]");
  await candLocator.first().waitFor({ timeout: 60000 });
  await page.waitForLoadState("networkidle").catch(() => {});
  const readCandNames = () => candLocator.evaluateAll((rows) => rows.map((r) => ({ id: r.dataset.replacementCandidate, name: r.dataset.name })));
  const simUnfilteredReqs = networkLog.filter((r) => r.url.includes("/similar"));
  const unfilteredCands = await readCandNames();
  check(
    "E2-remplacant-unfiltered",
    "/api/players/p_aaaab1/similar returns HTTP 200 and lists candidates",
    `status=${simUnfilteredReqs.map((r) => r.status).join(",")} candidates=${unfilteredCands.map((c) => c.id).join(",")}`,
    simUnfilteredReqs.length > 0 && simUnfilteredReqs.every((r) => r.status === 200 || r.status === 304) && unfilteredCands.some((c) => c.id === "p_gh305a"),
  );
  await page.screenshot({ path: path.join(out, "02-joueurs-remplacant-unfiltered-desktop.png"), fullPage: true });

  // E3: Filter maxAge <= 25 ans
  networkLog.length = 0;
  await page.getByRole("group", { name: /Âge/i }).getByRole("button", { name: "≤ 25 ans", exact: true }).click();
  await page.waitForTimeout(400);
  await page.waitForLoadState("networkidle").catch(() => {});
  const ageReqs = networkLog.filter((r) => r.url.includes("maxAge=25"));
  const ageCands = await readCandNames();
  const ageIds = ageCands.map((c) => c.id);
  check(
    "E3-remplacant-maxAge-25",
    "maxAge=25 returns HTTP 200, includes p_gh305a & p_gh305b, excludes quarantined p_gh305d & older p_gh305e",
    `status=${ageReqs.map((r) => r.status).join(",")} ids=${ageIds.join(",")}`,
    ageReqs.every((r) => r.status === 200 || r.status === 304) && ageIds.includes("p_gh305a") && ageIds.includes("p_gh305b") && !ageIds.includes("p_gh305d") && !ageIds.includes("p_gh305e"),
  );

  // E4: Add filter maxValue <= 50 M€ (combined maxAge=25 & maxValue=50000000)
  networkLog.length = 0;
  await page.getByRole("group", { name: /Valeur/i }).getByRole("button", { name: "≤ 50 M€", exact: true }).click();
  await page.waitForTimeout(400);
  await page.waitForLoadState("networkidle").catch(() => {});
  const valReqs = networkLog.filter((r) => r.url.includes("maxValue=50000000"));
  const valCands = await readCandNames();
  const valIds = valCands.map((c) => c.id);
  check(
    "E4-remplacant-maxAge-and-maxValue",
    "maxAge=25 & maxValue=50M returns HTTP 200, keeps p_gh305a & p_gh305b, excludes p_gh305c/d/e",
    `status=${valReqs.map((r) => r.status).join(",")} ids=${valIds.join(",")}`,
    valReqs.every((r) => r.status === 200 || r.status === 304) && valIds.includes("p_gh305a") && valIds.includes("p_gh305b") && !valIds.includes("p_gh305c") && !valIds.includes("p_gh305d") && !valIds.includes("p_gh305e"),
  );
  await page.screenshot({ path: path.join(out, "03-joueurs-remplacant-filtered-desktop.png"), fullPage: true });
  await page.close();

  // E5: Mobile 393x852 on Performances & Remplaçant
  networkLog.length = 0;
  page = await openPage({ width: 393, height: 852 }, "/joueurs?playersView=replace&replace=p_aaaab1");
  await page.locator("[data-replacement-candidate]").first().waitFor({ timeout: 60000 });
  await page.waitForLoadState("networkidle").catch(() => {});
  const mobileOk = networkLog.every((r) => r.status === 200 || r.status === 304);
  check("E5-mobile-remplacant", "Mobile 393x852 renders Remplaçant with HTTP 200", `requests=${networkLog.length} allOk=${mobileOk}`, mobileOk);
  await page.screenshot({ path: path.join(out, "04-joueurs-remplacant-mobile.png"), fullPage: true });
  await page.close();

  // X1: No console errors or uncaught page errors
  check("X1-zero-console-errors", "0 console/page errors", `errors=${consoleLog.length}${consoleLog.length ? ": " + consoleLog.join(" | ") : ""}`, consoleLog.length === 0);

  await writeFile(path.join(out, "evidence.json"), JSON.stringify({
    date: new Date().toISOString(),
    apiPort,
    nextPort,
    results,
    consoleLog,
  }, null, 2));

  if (results.some((r) => !r.ok)) process.exitCode = 1;
} finally {
  await browser?.close().catch(() => {});
  nextProc.kill("SIGTERM");
  await new Promise((resolve) => apiServer.close(resolve));
  await reader.end();
}
