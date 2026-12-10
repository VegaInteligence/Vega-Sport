// E2E — a page is served with numbers written in its own language, so the browser draws what the server made.
// Found in production on 10 December 2026: an English /joueurs or /classement-joueurs was served « 84,1 » (the
// server formatted in French whatever the page's language) and drawn « 84.1 »: React #418 on 3 loads of 3.
// Failure modes R1-R5: tests/render-language.test.mjs.
//
// Two servers of one production build: `next start` (<base url>) and the same build as Vercel runs it
// (tests/e2e/support/vercel-mode-server.cjs, <vercel-mode url>). « Vercel's document » = the page loaded from <base url>
// with its document taken from the vercel-mode server at the proxy's internal path (/loc/<lang>/<route>).
//
// Expected outcomes (1280 × 900, Chromium; a chosen language: cookie vega.lang and its stored copy; 3 loads each):
//  D1 English /joueurs and /classement-joueurs, Vercel's document: the served HTML holds decimals with a point and
//     none with a comma; no page error on any load.
//  D2 The same two pages from next start: the same.
//  D3 English /clubs and /power-ranking, Vercel's document: no page error.
//  D4 German /joueurs (decimal comma, thousands with a point) and French /joueurs: no page error; the French page
//     keeps its comma (nothing changes for French).
//  X1 No page error in the whole run. Console errors are kept in the evidence, not judged.
//
// Run (NEXT_PUBLIC_API_ORIGIN = the public API at build time; from dashboard/):
//   node node_modules/next/dist/bin/next start frontend --hostname 127.0.0.1 --port 3480
//   NODE_ENV=production node ../tests/e2e/support/vercel-mode-server.cjs . 3481
//   PLAYWRIGHT_CORE=<playwright-core> node tests/e2e/render-language.e2e.mjs <base url> <vercel-mode url> <evidence dir>
// It writes evidence.json (setup, inputs, expected, actual, page errors, console) and one screenshot per case; exit
// code 1 when a check fails.
import { createRequire } from "node:module";
import { mkdir, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";

const [
  base = "http://127.0.0.1:3480",
  vercel = "http://127.0.0.1:3481",
  out = path.join(os.tmpdir(), "render-language-e2e"),
] = process.argv.slice(2);
await mkdir(out, { recursive: true });
const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_CORE || "playwright-core");
const LOADS = Number(process.env.LOADS || 3);
const LOCALES = { fr: "fr-FR", en: "en-GB", de: "de-DE" };

const results = [];
const pageErrors = [];
const consoleLog = [];
const check = (id, expected, actual, pass) => {
  results.push({ id, expected, actual, pass: Boolean(pass) });
  console.log(`${pass ? "PASS" : "FAIL"} ${id} — ${expected}\n      ${JSON.stringify(actual).slice(0, 600)}`);
};

// Decimals as the served HTML writes them between tags (a cell, a figure): « >84,1< » or « >84.1< ».
const decimals = (html) => ({
  comma: [...html.matchAll(/>(-?\d{1,3},\d{1,2})</g)].map((m) => m[1]).slice(0, 6),
  point: [...html.matchAll(/>(-?\d{1,3}\.\d{1,2})</g)].map((m) => m[1]).slice(0, 6),
});

const browser = await chromium.launch();
const engine = browser.version();

async function load(name, lang, route, asVercel, index) {
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 }, locale: LOCALES[lang], timezoneId: "Europe/Paris", colorScheme: "dark" });
  await context.addCookies([{ name: "vega.lang", value: lang, url: base }]);
  await context.addInitScript((chosen) => {
    localStorage.setItem("statarena.language", chosen);
    localStorage.setItem("vega.consent.v1", JSON.stringify({ measurement: false, at: "2026-11-25T12:00:00Z" }));
  }, lang);
  const page = await context.newPage();
  const errors = [];
  page.on("pageerror", (e) => {
    errors.push(String(e).slice(0, 240));
    pageErrors.push(`${name}#${index} ${String(e).slice(0, 240)}`);
  });
  page.on("console", (m) => {
    if (m.type() === "error") consoleLog.push(`${name}#${index} ${m.text().slice(0, 200)}`);
  });
  let html = "";
  page.on("response", async (response) => {
    if (response.request().isNavigationRequest() && response.request().frame() === page.mainFrame() && !html) {
      html = await response.text().catch(() => "");
    }
  });
  if (asVercel) {
    const target = new URL(route, base);
    await page.route(
      (url) => url.pathname === target.pathname && url.search === target.search,
      async (intercepted) => {
        if (intercepted.request().resourceType() !== "document") return intercepted.continue();
        const internal = `/loc/${lang}${target.pathname}`;
        const response = await fetch(vercel + internal, { headers: { "x-matched-path": `/loc/[lang]${target.pathname}`, cookie: `vega.lang=${lang}` } });
        const body = await response.text();
        await intercepted.fulfill({ status: response.status, contentType: "text/html; charset=utf-8", body });
      },
    );
  }
  await page.goto(new URL(route, base).href, { waitUntil: "load", timeout: 60000 });
  await page.locator("header.topbar").first().waitFor({ state: "attached", timeout: 30000 }).catch(() => {});
  await page.waitForTimeout(3000);
  const servedLang = (html.match(/<html[^>]*\blang="([a-z]{2})"/) || [])[1] || null;
  if (index === 0) await page.screenshot({ path: path.join(out, `${name}.png`) });
  await context.close();
  return { servedLang, decimals: decimals(html), errors };
}

async function run(name, lang, route, asVercel) {
  const loads = [];
  for (let index = 0; index < LOADS; index++) loads.push(await load(name, lang, route, asVercel, index));
  return { route, lang, asVercel, loads };
}

const englishDecimals = (runs) =>
  runs.every((r) => r.loads.every((l) => l.servedLang === "en" && l.errors.length === 0 && l.decimals.comma.length === 0 && l.decimals.point.length > 0));
const noError = (runs) => runs.every((r) => r.loads.every((l) => l.errors.length === 0));

try {
  {
    const runs = [await run("D1-joueurs", "en", "/joueurs", true), await run("D1-classement", "en", "/classement-joueurs", true)];
    check("D1", "English /joueurs and /classement-joueurs, Vercel's document: decimals with a point, none with a comma; no page error", runs, englishDecimals(runs));
  }
  {
    const runs = [await run("D2-joueurs", "en", "/joueurs", false), await run("D2-classement", "en", "/classement-joueurs", false)];
    check("D2", "The same two pages from next start: the same", runs, englishDecimals(runs));
  }
  {
    const runs = [await run("D3-clubs", "en", "/clubs", true), await run("D3-power", "en", "/power-ranking", true)];
    check("D3", "English /clubs and /power-ranking, Vercel's document: no page error", runs, noError(runs));
  }
  {
    const runs = [await run("D4-de", "de", "/joueurs", true), await run("D4-fr", "fr", "/joueurs", true)];
    const french = runs[1].loads.every((l) => l.decimals.comma.length > 0 && l.decimals.point.length === 0);
    check("D4", "German and French /joueurs: no page error; the French page keeps its comma", runs, noError(runs) && french);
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
        test: "tests/e2e/render-language.e2e.mjs",
        ranAt: new Date().toISOString(),
        setup: { base, vercelMode: vercel, build: "next build, then next start (base) and tests/e2e/support/vercel-mode-server.cjs (vercel mode) on that build", engine: `chromium ${engine}`, viewport: "1280×900, Europe/Paris, dark; language chosen (cookie vega.lang and its stored copy)", loadsPerCase: LOADS },
        rerun: `PLAYWRIGHT_CORE=<playwright-core> node tests/e2e/render-language.e2e.mjs ${base} ${vercel} ${out}`,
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
