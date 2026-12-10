// E2E — the report routes against invented ids, seasons and parameters, and the site's other fixes of the security
// port of 10 Dec 2026, against a running site whose server reads the API through a recorder
// (tests/e2e/support/api-recorder.mjs): each check sees which reads of the API its request caused. Seen in
// production on 10 Dec, before the fix: /api/rapport?id=p_<invented> answered 200 with an empty « Joueur » report,
// and &junk=1 or season=1901/1902 made a new miss each time, five reads of the API each.
//
// Failure modes and expected outcomes (unit tests: report-endpoints, report-image-language, report-upstream-permits,
// catch-all-proxy, security-headers, worldcup-credit):
//  E1 An invented player, club or match: /api/rapport answers 404, kept a minute (public, s-maxage=60), after the
//     one cheap read of the entity; none of the heavy reads.
//  Q1 A parameter the site does not send (&junk=1), one repeated or out of order: 400 without a read.
//  S1 A season the site does not publish (1901/1902) or a malformed one: 404 without a read of the entity.
//  R1 A real player, club and match: 200, the report of that entity, its read first; a published past season too.
//  R2 The same report as production's (main's code) for data that no longer moves (a past season, a 2021 match),
//     the time it was made apart.
//  I1 Report images: one naming its language is a PNG kept an hour for everyone; without it, a 307 to the address
//     naming the visitor's (cookie, else French), private, without a read; an invented id 404; junk 400.
//  H1 A page carries the blocking Content-Security-Policy (object-src, base-uri, frame-ancestors and form-action
//     only) and the full policy report-only.
//  C1 The catch-all proxy: POST, PUT and DELETE answered 405 without a read; GET still forwarded.
//  P1 In a browser (French, 1280 × 900): a player's report page draws its six images, each address naming
//     « lang=fr »; a club's report of a past season loads; no page error.
//  W1 In a browser: an archived World Cup match (M-1998-64) links its source to GitHub.
//
// Run (dashboard/ installed; no NEXT_PUBLIC_API_ORIGIN, so that the site's /api goes through its catch-all proxy):
//   node tests/e2e/support/api-recorder.mjs 3472
//   (in dashboard/) ORION_API_ORIGIN=http://127.0.0.1:3472 NEON_AUTH_BASE_URL=http://127.0.0.1:9 \
//     NEON_AUTH_COOKIE_SECRET=<32 characters> node node_modules/next/dist/bin/next dev frontend --hostname 127.0.0.1 --port 3471
//   PLAYWRIGHT_CORE=<playwright-core> node tests/e2e/report-endpoints.e2e.mjs http://127.0.0.1:3471 http://127.0.0.1:3472 <evidence dir>
// Ids: REPORT_PLAYER, REPORT_CLUB, REPORT_MATCH (defaults below, read from the public API on 10 December 2026);
// PRODUCTION (default https://vegasport.vercel.app) for R2. Some 50 reads of the public API in all.
// It writes evidence.json (setup, inputs, expected, actual, reads, console) and screenshots; exit code 1 when a
// check fails.
import { createRequire } from "node:module";
import { mkdir, writeFile } from "node:fs/promises";
import { existsSync, readdirSync } from "node:fs";
import os from "node:os";
import path from "node:path";

const [base = "http://127.0.0.1:3471", recorder = "http://127.0.0.1:3472", out = path.join(os.tmpdir(), "report-endpoints-e2e")] =
  process.argv.slice(2);
await mkdir(out, { recursive: true });
const API = "https://dngp6kh9jx2bl.cloudfront.net";
const production = process.env.PRODUCTION || "https://vegasport.vercel.app";
const ids = {
  player: process.env.REPORT_PLAYER || "p_2ud1kC",
  club: process.env.REPORT_CLUB || "t_4XayA9",
  match: process.env.REPORT_MATCH || "m_v0792951",
};
const BLOCKING = "object-src 'none'; base-uri 'self'; frame-ancestors 'none'; form-action 'self'";
const ENTITY = { p: "/api/players/", t: "/api/teams/", m: "/api/matches/" };

const results = [], log = [], consoleLog = [];
const check = (id, expected, actual, ok) => {
  results.push({ id, expected, actual, ok: Boolean(ok) });
  console.log(ok ? "PASS" : "FAIL", id, "—", typeof actual === "string" ? actual : JSON.stringify(actual));
};

async function recorded() {
  return (await fetch(`${recorder}/__reads`)).json();
}
/** A request to the site and the API reads it caused. */
async function request(url, init = {}) {
  const before = (await recorded()).length;
  const started = Date.now();
  const response = await fetch(base + url, { redirect: "manual", ...init, signal: AbortSignal.timeout(180_000) });
  const body = Buffer.from(await response.arrayBuffer());
  const reads = (await (await fetch(`${recorder}/__reads?since=${before}`)).json()).map((r) => r.path + r.query);
  const headers = Object.fromEntries(["cache-control", "content-type", "location", "vary", "allow", "content-security-policy"].map((k) => [k, response.headers.get(k)]));
  const entry = { url, method: init.method || "GET", status: response.status, ms: Date.now() - started, bytes: body.length, headers, reads };
  log.push(entry);
  return { ...entry, response, body };
}
const paths = (reads) => reads.map((r) => r.split("?")[0]);
const heavy = (reads, entity) => paths(reads).filter((p) => p !== entity && p !== "/api/dashboard/manifest");
const brief = (r) => `${r.status} ${r.headers["cache-control"] || ""} reads: ${r.reads.join(", ") || "none"}`;

const manifest = await (await fetch(`${API}/api/dashboard/manifest`)).json();
const seasons = manifest.seasons.map((s) => s.id);
const current = manifest.defaultSeason;
const past = seasons.find((s) => s < current);

// Warm the two routes (the dev server compiles each on its first request), with requests that read nothing.
await request(`/api/rapport?id=${ids.player}&warm=1`);
await request(`/api/rapport/image?id=${ids.player}&n=1&warm=1`);

// E1
for (const [id, entity] of [["p_zzzzzz", "/api/players/p_zzzzzz"], ["t_zzzzzz", "/api/teams/t_zzzzzz"], ["m_zzzzzz", "/api/matches/m_zzzzzz"]]) {
  const r = await request(`/api/rapport?id=${id}`);
  check(`E1 ${id}`, `404 public, s-maxage=60, reads: ${entity}`, brief(r),
    r.status === 404 && r.headers["cache-control"] === "public, s-maxage=60" && paths(r.reads).join() === entity);
}
// Q1
for (const query of [`?id=${ids.player}&junk=1`, `?id=${ids.player}&id=${ids.player}`, `?season=${encodeURIComponent(current)}&id=${ids.player}`]) {
  const r = await request(`/api/rapport${query}`);
  check(`Q1 ${query}`, "400, no read", brief(r), r.status === 400 && r.reads.length === 0);
}
// S1
for (const season of ["1901/1902", "2026-27"]) {
  const r = await request(`/api/rapport?${new URLSearchParams({ id: ids.player, season })}`);
  check(`S1 ${season}`, "404 public, s-maxage=60, no read of the player (the manifest at most)", brief(r),
    r.status === 404 && r.headers["cache-control"] === "public, s-maxage=60" && paths(r.reads).every((p) => p === "/api/dashboard/manifest"));
}
// R1
const reports = {};
for (const [kind, id, season] of [["player", ids.player], ["club", ids.club], ["match", ids.match], ["player", ids.player, past], ["club", ids.club, past]]) {
  const r = await request(`/api/rapport?${new URLSearchParams({ id, ...(season ? { season } : {}) })}`);
  const body = r.status === 200 ? JSON.parse(r.body) : null;
  const entity = ENTITY[id[0]] + id;
  reports[`${id} ${season || "current"}`] = body;
  check(`R1 ${kind} ${id} ${season || "current"}`, `200 ${kind} report, ${entity} read first, then the rest`,
    `${r.status} kind ${body?.kind} id ${body?.id} season ${body?.season ?? "-"} title ${body?.title} reads: ${r.reads.join(", ")}`,
    r.status === 200 && body?.kind === kind && body?.id === id && (!season || body?.season === season) &&
      paths(r.reads).filter((p) => p !== "/api/dashboard/manifest")[0] === entity && heavy(r.reads, entity).length > 0 &&
      r.headers["cache-control"] === "public, s-maxage=600, stale-while-revalidate=3600");
}
// R2
const withoutTime = ({ generatedAt, ...rest }) => rest;
for (const [id, season] of [[ids.match], [ids.club, past], [ids.player, past]]) {
  const query = `?${new URLSearchParams({ id, ...(season ? { season } : {}) })}`;
  const theirs = await fetch(`${production}/api/rapport${query}`, { signal: AbortSignal.timeout(120_000) });
  const prod = theirs.ok ? withoutTime(await theirs.json()) : null;
  const ours = reports[`${id} ${season || "current"}`] ? withoutTime(reports[`${id} ${season || "current"}`]) : null;
  const differing = prod && ours ? Object.keys({ ...prod, ...ours }).filter((k) => JSON.stringify(prod[k]) !== JSON.stringify(ours[k])) : ["(missing)"];
  check(`R2 ${id} ${season || "current"}`, "the same report as production's", differing.length ? `differs in: ${differing.join(", ")}` : `same (${theirs.status})`, differing.length === 0);
}
// I1
{
  const png = await request(`/api/rapport/image?id=${ids.player}&n=1&lang=fr`);
  check("I1 image with its language", "200 image/png public, s-maxage=3600", brief(png),
    png.status === 200 && png.headers["content-type"] === "image/png" && /^public, s-maxage=3600/.test(png.headers["cache-control"] || ""));
  await writeFile(path.join(out, "report-image-player-1-fr.png"), png.body);
  for (const [cookie, lang] of [[null, "fr"], ["vega.lang=en", "en"]]) {
    const r = await request(`/api/rapport/image?id=${ids.player}&n=1`, cookie ? { headers: { cookie } } : {});
    check(`I1 image without its language (cookie ${cookie || "none"})`, `307 to …&lang=${lang}, private no-store, Vary: Cookie, no read`,
      `${brief(r)} location ${r.headers.location} vary ${r.headers.vary}`,
      r.status === 307 && r.headers.location === `/api/rapport/image?id=${ids.player}&n=1&lang=${lang}` &&
        /^private.*no-store/.test(r.headers["cache-control"] || "") && /Cookie/i.test(r.headers.vary || "") && r.reads.length === 0);
  }
  const invented = await request("/api/rapport/image?id=p_zzzzzz&n=1&lang=fr");
  check("I1 image of an invented player", "404 public, s-maxage=60, reads: /api/players/p_zzzzzz", brief(invented),
    invented.status === 404 && invented.headers["cache-control"] === "public, s-maxage=60" && paths(invented.reads).join() === "/api/players/p_zzzzzz");
  for (const query of [`?id=${ids.player}&n=1&lang=fr&junk=1`, `?id=${ids.player}&n=01&lang=fr`, `?id=${ids.player}&n=1&lang=fr-FR`]) {
    const r = await request(`/api/rapport/image${query}`);
    check(`I1 image ${query}`, "400, no read", brief(r), r.status === 400 && r.reads.length === 0);
  }
}
// H1
for (const url of ["/", `/rapport?id=${ids.player}`]) {
  const r = await request(url);
  const reportOnly = r.response.headers.get("content-security-policy-report-only") || "";
  check(`H1 ${url}`, `200, Content-Security-Policy: ${BLOCKING}; the full policy report-only`,
    `${r.status} blocking: ${r.headers["content-security-policy"]} | report-only has script-src: ${/script-src/.test(reportOnly)} | X-Frame-Options ${r.response.headers.get("x-frame-options")}`,
    r.status === 200 && r.headers["content-security-policy"] === BLOCKING && /script-src/.test(reportOnly) && r.response.headers.get("x-frame-options") === "DENY");
}
// C1
for (const method of ["POST", "PUT", "DELETE"]) {
  const r = await request(`/api/teams/${ids.club}`, { method, headers: { "content-type": "application/json" }, body: "{}" });
  check(`C1 ${method} through the catch-all`, "405, no read", `${r.status} allow ${r.headers.allow} reads: ${r.reads.join(", ") || "none"}`, r.status === 405 && r.reads.length === 0);
}
{
  const r = await request(`/api/teams/${ids.club}`);
  check("C1 GET through the catch-all", `200, reads: /api/teams/${ids.club}`, brief(r), r.status === 200 && paths(r.reads).join() === `/api/teams/${ids.club}`);
}

// P1, W1: in a browser.
function playwright() {
  const roots = [
    process.env.PLAYWRIGHT_CORE,
    ...(() => {
      const npx = path.join(os.homedir(), ".npm/_npx");
      return existsSync(npx) ? readdirSync(npx).map((d) => path.join(npx, d, "node_modules/playwright-core")) : [];
    })(),
  ].filter((p) => p && existsSync(path.join(p, "package.json")));
  if (!roots.length) throw new Error("playwright not found: set PLAYWRIGHT_CORE");
  return createRequire(import.meta.url)(roots[0]);
}
const { chromium } = playwright();
const browser = await chromium.launch();
try {
  const context = await browser.newContext({ locale: "fr-FR", viewport: { width: 1280, height: 900 } });
  const page = await context.newPage();
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  page.on("console", (m) => m.type() === "error" && consoleLog.push({ url: page.url(), text: m.text() }));

  await page.goto(`${base}/rapport?id=${ids.player}`, { waitUntil: "domcontentloaded", timeout: 180_000 });
  await page.waitForFunction(() => document.querySelectorAll(".report-image img").length === 6, null, { timeout: 120_000 }).catch(() => {});
  await page.waitForFunction(() => [...document.querySelectorAll(".report-image img")].every((i) => i.complete && i.naturalWidth > 0), null, { timeout: 180_000 }).catch(() => {});
  const images = await page.evaluate(() => [...document.querySelectorAll(".report-image img")].map((i) => ({ src: i.getAttribute("src"), width: i.naturalWidth })));
  await page.screenshot({ path: path.join(out, "report-player.png"), fullPage: true });
  check("P1 a player's report page", "six images drawn (1080 wide), each address naming lang=fr",
    images.map((i) => `${i.width} ${i.src}`).join(" | ") || "no image",
    images.length === 6 && images.every((i) => i.width === 1080 && /[?&]lang=fr$/.test(i.src || "")));

  await page.goto(`${base}/rapport?id=${ids.club}&season=${encodeURIComponent(past)}`, { waitUntil: "domcontentloaded", timeout: 180_000 });
  const title = await page.waitForSelector(".report-image img", { timeout: 120_000 }).then(() => page.title()).catch(() => null);
  const srcs = await page.evaluate(() => [...document.querySelectorAll(".report-image img")].map((i) => i.getAttribute("src")));
  await page.screenshot({ path: path.join(out, "report-club-past-season.png"), fullPage: true });
  check(`P1 a club's report page, season ${past}`, "loads; its images name the season and lang=fr", `${title} | ${srcs[0] || "no image"}`,
    title && srcs.length === 6 && srcs.every((s) => s.includes(`season=${encodeURIComponent(past)}`) && /[?&]lang=fr$/.test(s)));

  await page.goto(`${base}/matchs?cdm=M-1998-64`, { waitUntil: "domcontentloaded", timeout: 180_000 });
  const credit = await page.waitForSelector(".wcm-credit", { timeout: 120_000 }).then(() =>
    page.evaluate(() => ({ text: document.querySelector(".wcm-credit")?.textContent, links: [...document.querySelectorAll(".wcm-credit a")].map((a) => a.getAttribute("href")) }))).catch(() => null);
  await page.screenshot({ path: path.join(out, "worldcup-archive-match.png"), fullPage: true });
  check("W1 an archived World Cup match's credit", "the source linked to https://github.com/jfjelstul/worldcup, the licence linked",
    JSON.stringify(credit), credit?.links?.[0] === "https://github.com/jfjelstul/worldcup" && /creativecommons/.test(credit?.links?.[1] || ""));
  check("X1 no page error", "none", errors.join(" | ") || "none", errors.length === 0);
  await context.close();
} finally {
  await browser.close();
}

await writeFile(path.join(out, "evidence.json"), JSON.stringify({
  setup: { base, recorder, production, node: process.version, ids, seasons: { current, past } },
  rerun: `node tests/e2e/report-endpoints.e2e.mjs ${base} ${recorder} ${out}`,
  results, requests: log, console: consoleLog,
}, null, 2));
const failed = results.filter((r) => !r.ok);
console.log(`${results.length - failed.length}/${results.length} checks passed; evidence in ${out}`);
process.exit(failed.length ? 1 : 0);
