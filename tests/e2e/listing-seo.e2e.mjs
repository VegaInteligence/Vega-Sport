// E2E — a competition's and a nation's own page, as a search engine and a visitor get them.
// Found in production on 10 December 2026: /competitions?… and /nations?id=… (371 of the sitemap's 1,084
// addresses) were all served the directory's page, title and canonical; and the sitemap named competitions by
// `?league=`, which the page does not read. Failure modes L1-L7: tests/seo-listing-pages.test.mjs.
//
// Two servers of one production build, as in tests/e2e/entity-hydration.e2e.mjs: `next start` (<base url>) and the
// same build as Vercel runs it (tests/e2e/support/vercel-mode-server.cjs, <vercel-mode url>). « Vercel's
// document » = the page loaded from <base url> with its document taken from the vercel-mode server at the proxy's
// internal path: Vercel renders a static page with that path, the browser with the public one, and a page that
// reads the path gets two answers (React #418, 9 December 2026).
//
// Expected outcomes (1280 × 900, Chromium; « served » = the HTML of the response, « drawn » = the page settled):
//  P1 A competition's page, Vercel's document, French: served title starts with its name, description holds it,
//     canonical is /competitions?id=<id>; no page error; the drawn page names the competition.
//  P2 A nation's page, Vercel's document, French: the same with /nations?id=<id> and the nation's French name.
//  P3 The same two pages from `next start` itself: same title and canonical; no page error.
//  P4 A competition's page in English (cookie vega.lang=en): the English title, the same canonical.
//  P5 A well-formed id the catalogue does not hold: the directory's title and canonical; no page error.
//  P6 The two directories, Vercel's document: their own title and canonical as before; no page error.
//  P7 /sitemap.xml: competitions by `?id=`, none by `?league=`; each competition address listed is one whose
//     page answers its own canonical (three sampled).
//  P8 A direct visit to the internal address /loc/fr/competitions/e/<id> ends on /competitions?id=<id>.
//  P9 From the nations' directory, a nation's link (a soft navigation) opens that nation; no page error.
//  X1 No page error in the whole run. Console errors are kept in the evidence, not judged.
//
// Run (NEXT_PUBLIC_API_ORIGIN = the public API at build time):
//   node node_modules/next/dist/bin/next start frontend --hostname 127.0.0.1 --port 3420        (in dashboard/)
//   NODE_ENV=production node tests/e2e/support/vercel-mode-server.cjs dashboard 3421
//   PLAYWRIGHT_CORE=<playwright-core> node tests/e2e/listing-seo.e2e.mjs <base url> <vercel-mode url> <evidence dir>
// Inputs: LISTING_COMPETITION (an id; default: « Ligue 1 » in the API's manifest, else its first competition),
// LISTING_NATION (default t_486gYN, Spain), API_ORIGIN (default: the public API).
// It writes evidence.json (setup, inputs, expected, actual, console) and screenshots; exit code 1 when a check fails.
import { createRequire } from "node:module";
import { mkdir, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";

const [
  base = "http://127.0.0.1:3420",
  vercel = "http://127.0.0.1:3421",
  out = path.join(os.tmpdir(), "listing-seo-e2e"),
] = process.argv.slice(2);
await mkdir(out, { recursive: true });
const api = process.env.API_ORIGIN || "https://dngp6kh9jx2bl.cloudfront.net";
const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_CORE || "playwright-core");

const results = [];
const pageErrors = [];
const consoleLog = [];
const check = (id, expected, actual, pass) => {
  results.push({ id, expected, actual, pass: Boolean(pass) });
  console.log(`${pass ? "PASS" : "FAIL"} ${id} — ${expected}\n      ${JSON.stringify(actual).slice(0, 700)}`);
};

const manifest = await (await fetch(`${api}/api/dashboard/manifest`)).json();
const catalogue = manifest.competitions || [];
const competition =
  catalogue.find((c) => c.id === process.env.LISTING_COMPETITION) ||
  catalogue.find((c) => c.name === "Ligue 1") ||
  catalogue[0];
const nationId = process.env.LISTING_NATION || "t_486gYN";
const nations = (await (await fetch(`${api}/api/nations?season=${encodeURIComponent(manifest.defaultSeason)}`)).json())?.data?.nations || [];
const nation = nations.find((n) => n.id === nationId);
const inputs = { competition: { id: competition?.id, name: competition?.name }, nation: { id: nationId, name: nation?.name }, season: manifest.defaultSeason };

const head = (html) => ({
  title: (html.match(/<title>([^<]*)<\/title>/) || [])[1]?.replace(/&amp;/g, "&") || null,
  canonical: ((html.match(/<link rel="canonical" href="([^"]*)"/) || [])[1] || "").replace(/&amp;/g, "&").replace(/^https?:\/\/[^/]+/, "") || null,
  description: (html.match(/<meta name="description" content="([^"]*)"/) || [])[1] || null,
  lang: (html.match(/<html[^>]*\blang="([a-z]{2})"/) || [])[1] || null,
});

const browser = await chromium.launch();
const engine = browser.version();

async function newPage(name, lang = "fr") {
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 }, locale: lang === "en" ? "en-GB" : "fr-FR", timezoneId: "Europe/Paris", colorScheme: "dark" });
  await context.addCookies([{ name: "vega.lang", value: lang, url: base }]);
  const page = await context.newPage();
  await page.addInitScript(() =>
    localStorage.setItem("vega.consent.v1", JSON.stringify({ measurement: false, at: "2026-11-25T12:00:00Z" })),
  );
  page.__errors = [];
  page.on("pageerror", (e) => {
    const line = `pageerror ${String(e).slice(0, 240)}`;
    page.__errors.push(line);
    pageErrors.push(`${name} ${line}`);
  });
  page.on("console", (m) => {
    if (m.type() === "error") consoleLog.push(`${name} console ${m.text().slice(0, 200)}`);
  });
  return page;
}

/** The proxy's internal path for a public address (frontend/proxy.js), and its route. */
function internal(route, lang) {
  const url = new URL(route, base);
  const id = url.searchParams.get("id");
  const own = id && /^[lt]_(?:[A-Za-z0-9]{6}|v\d{7})$/.test(id);
  return own
    ? { path: `/loc/${lang}${url.pathname}/e/${id}`, matched: `/loc/[lang]${url.pathname}/e/[id]` }
    : { path: `/loc/${lang}${url.pathname}`, matched: `/loc/[lang]${url.pathname}` };
}

/** One page: what was served, what is drawn, its page errors. */
async function visit(name, route, { asVercel = false, lang = "fr", names = [], shot = false } = {}) {
  const page = await newPage(name, lang);
  let html = "";
  if (asVercel) {
    const target = new URL(route, base);
    await page.route(
      (url) => url.pathname === target.pathname && url.search === target.search,
      async (intercepted) => {
        if (intercepted.request().resourceType() !== "document") return intercepted.continue();
        const { path: internalPath, matched } = internal(route, lang);
        const response = await fetch(vercel + internalPath, { headers: { "x-matched-path": matched, cookie: `vega.lang=${lang}` } });
        html = await response.text();
        await intercepted.fulfill({ status: response.status, contentType: "text/html; charset=utf-8", body: html });
      },
    );
  }
  const response = await page.goto(new URL(route, base).href, { waitUntil: "load" });
  if (!asVercel) html = response ? await response.text() : "";
  await page.locator("header.topbar").first().waitFor({ state: "attached", timeout: 30000 }).catch(() => {});
  for (const expected of names) {
    await page.waitForFunction((text) => document.body.innerText.includes(text), expected, { timeout: 20000 }).catch(() => {});
  }
  await page.waitForTimeout(2500);
  const drawn = await page.evaluate((expected) => ({ names: expected.filter((text) => document.body.innerText.includes(text)), address: location.pathname + location.search }), names);
  if (shot) await page.screenshot({ path: path.join(out, `${name}.png`) });
  const run = { route, served: head(html), drawn, errors: page.__errors };
  await page.context().close();
  return run;
}

try {
  const competitionRoute = `/competitions?id=${competition.id}`;
  const nationRoute = `/nations?id=${nationId}`;
  const own = (run, name, canonical) =>
    run.errors.length === 0 &&
    Boolean(run.served.title?.startsWith(`${name} — `)) &&
    run.served.canonical === canonical &&
    Boolean(run.served.description?.includes(name));
  {
    const run = await visit("P1", competitionRoute, { asVercel: true, names: [competition.name], shot: true });
    check("P1", `A competition's page, Vercel's document: title « ${competition.name} — … », own description and canonical; no page error; drawn with its name`, run, own(run, competition.name, competitionRoute) && run.drawn.names.length === 1);
  }
  {
    const run = await visit("P2", nationRoute, { asVercel: true, names: ["Espagne"], shot: true });
    check("P2", "A nation's page, Vercel's document: title « Espagne — … », own description and canonical; no page error; drawn with its name", run, own(run, "Espagne", nationRoute) && run.drawn.names.length === 1);
  }
  {
    const runs = [await visit("P3-competition", competitionRoute, { names: [competition.name] }), await visit("P3-nation", nationRoute, { names: ["Espagne"] })];
    check("P3", "The same two pages from next start: own title and canonical; no page error", runs, own(runs[0], competition.name, competitionRoute) && own(runs[1], "Espagne", nationRoute));
  }
  {
    const run = await visit("P4", competitionRoute, { asVercel: true, lang: "en" });
    check("P4", "A competition's page in English: the English title, the same canonical", run, run.errors.length === 0 && run.served.lang === "en" && run.served.title?.startsWith(`${competition.name} — Standings`) && run.served.canonical === competitionRoute);
  }
  {
    const run = await visit("P5", "/competitions?id=l_000000", { asVercel: true });
    check("P5", "An id the catalogue does not hold: the directory's title and canonical; no page error", run, run.errors.length === 0 && run.served.title?.startsWith("Compétitions") && run.served.canonical === "/competitions");
  }
  {
    const runs = [await visit("P6-competitions", "/competitions", { asVercel: true }), await visit("P6-nations", "/nations", { asVercel: true })];
    check("P6", "The two directories, Vercel's document: their own title and canonical; no page error", runs, runs.every((run) => run.errors.length === 0) && runs[0].served.title?.startsWith("Compétitions") && runs[0].served.canonical === "/competitions" && runs[1].served.title?.startsWith("Nations") && runs[1].served.canonical === "/nations");
  }
  {
    const xml = await (await fetch(`${base}/sitemap.xml`)).text();
    const locs = [...xml.matchAll(/<loc>([^<]*)<\/loc>/g)].map((m) => m[1].replace(/&amp;/g, "&"));
    const byId = locs.filter((u) => /\/competitions\?id=l_/.test(u));
    const byLeague = locs.filter((u) => /league=/.test(u));
    const sampled = [];
    for (const address of byId.slice(0, 3)) {
      const route = new URL(address).pathname + new URL(address).search;
      const html = await (await fetch(base + route, { headers: { cookie: "vega.lang=fr" } })).text();
      sampled.push({ route, ...head(html) });
    }
    check("P7", "The sitemap: competitions by ?id=, none by ?league=; three sampled answer their own canonical", { addresses: locs.length, byId: byId.length, byLeague: byLeague.length, sampled }, byId.length > 0 && byLeague.length === 0 && sampled.length === Math.min(3, byId.length) && sampled.every((s) => s.canonical === s.route));
  }
  {
    const response = await fetch(`${base}/loc/fr/competitions/e/${competition.id}`, { redirect: "manual" });
    const location = response.headers.get("location") || "";
    const to = location ? new URL(location, base) : null;
    check("P8", "The internal address is sent back to the public one", { status: response.status, location }, response.status === 307 && to?.pathname === "/competitions" && to.searchParams.get("id") === competition.id);
  }
  {
    const page = await newPage("P9");
    await page.goto(`${base}/nations`, { waitUntil: "load" });
    const link = page.locator('a[href*="/nations"][href*="id=t_"]').first();
    await link.waitFor({ state: "visible", timeout: 30000 }).catch(() => {});
    const href = await link.getAttribute("href").catch(() => null);
    await link.click().catch(() => {});
    await page.waitForURL((url) => url.pathname.replace(/\/$/, "") === "/nations" && Boolean(url.searchParams.get("id")), { timeout: 30000 }).catch(() => {});
    await page.waitForTimeout(2500);
    const at = new URL(page.url());
    const profile = await page.locator(".nation-page").count();
    await page.screenshot({ path: path.join(out, "P9.png") });
    check("P9", "From the nations' directory, a nation's link opens that nation; no page error", { href, address: at.pathname + at.search, profile, errors: page.__errors }, page.__errors.length === 0 && Boolean(at.searchParams.get("id")) && profile > 0);
    await page.context().close();
  }
} catch (error) {
  check("RUN", "the run completes", String(error).slice(0, 400), false);
} finally {
  check("X1", "no page error in the whole run (#418 included)", pageErrors, pageErrors.length === 0);
  await browser.close();
  const failed = results.filter((r) => !r.pass);
  await writeFile(
    path.join(out, "evidence.json"),
    JSON.stringify(
      {
        test: "tests/e2e/listing-seo.e2e.mjs",
        ranAt: new Date().toISOString(),
        setup: {
          base,
          vercelMode: vercel,
          api,
          build: "next build, then next start (base) and tests/e2e/support/vercel-mode-server.cjs (vercel mode) on that build",
          engine: `chromium ${engine}`,
          viewport: "1280×900, fr-FR, Europe/Paris, dark; vega.lang cookie fr (P4: en-GB, cookie en)",
        },
        inputs,
        rerun: `PLAYWRIGHT_CORE=<playwright-core> node tests/e2e/listing-seo.e2e.mjs ${base} ${vercel} ${out}`,
        summary: `${results.length - failed.length}/${results.length} checks passed`,
        results,
        pageErrors,
        console: consoleLog,
      },
      null,
      1,
    ),
  );
  console.log(`${results.length - failed.length}/${results.length} passed — ${out}`);
  process.exitCode = failed.length ? 1 : 0;
}
