// E2E — the home, and a player's or a club's page, reached by a link followed inside the site (a soft navigation:
// no new document, the browser asks the server for the next page's React payload only).
// Found in production on 10 December 2026 (Chromium, 12 loads each): from /wiki the header's brand link raised
// « TypeError: Cannot read properties of null (reading 'competitions') » 7 times, from /confidentialite 11 times, from
// a 404's main link 12 times; from a player's, a club's or a match's page never. React catches it: the error page
// (« Chargement impossible », « Réessayer ») replaces the home until the manifest has been read, then the home draws.
// Written before the fix. Cause, found by stopping the browser where the error is raised (readable stack: next dev):
//  - The proxy answers a soft navigation to `/` with the static shell `/loc/<lang>/home-shell`, to a player's, a
//    club's or a match's page with `/loc/<lang>/{joueurs,clubs,matchs}/s`. A shell renders its page alone, with no
//    server data and no `Providers home|scoped` (its BootstrapSeed), on the premise that « soft navigations already
//    have FootballProvider & cached resources mounted » (proxy.js).
//  - The persistent providers of the layout (app/providers.jsx) let their FootballProvider render its children before
//    its manifest is read (`passthroughWhileBootstrapping`) when the route « has a server bootstrap »: the page's own
//    BootstrapSeed then waits for it or supplies the server's data. `/` and an entity's address count as such. The
//    shells are meant to be excluded by their internal path, but in the browser `usePathname()` answers the public
//    one (`/`, `/joueurs`), so they never are.
//  - The premise fails when the page the link is followed from holds no manifest yet: the legal pages, the Wiki and
//    the 404 render outside the data providers (route-data.js), so the providers mount with the link; a page whose
//    own first read is slow (/rapport) has not received it yet. The home then renders with no manifest: not compact,
//    so LegacyOverview, which reads `f.data.competitions` with no data. A player's page's server render seeds the
//    manifest, so a link from there never meets an empty provider.
//  - Main's tests load the home as a document (its server render brings BootstrapSeed and the data) or reach it from
//    pages whose providers hold the manifest; the unit tests check the proxy's shell addresses as strings only. The
//    page heals within a second once the manifest arrives, so a test that looks at the settled page only sees a home.
//
// Two servers of one production build (next build): a normal `next start` (<base url>) and the same build as Vercel
// runs it (tests/e2e/support/vercel-mode-server.cjs, <vercel-mode url>). « Vercel's document » = the starting page
// loaded from <base url> with its document taken from the vercel-mode server at the proxy's internal path; what
// follows (scripts, the soft navigation's payload through the proxy, the API) is as in production.
//
// Failure modes and expected outcomes (French, Chromium, each try in a fresh browser context: no cache, no storage;
// « desktop » = 1280 × 900 and the header's brand link, « phone » = 390 × 844, touch, and the tab bar's home tab).
// Every cell is run from Vercel's document and from `next start`, HOME_SOFTNAV_TRIES times (default 6), and passes
// only when every try does. A try passes when, after the link is followed: no page error; no script error in the
// console (TypeError, ReferenceError, React's error report); the error page (`main.route-error > button`) never
// appears, not even for a frame; the navigation stays soft (no document request); the page reached draws what a cold
// load of it draws (the home: the same `main h2` headings in `main.home-page`; an entity: the same `main h1`) within
// 30 s, and no error follows in the next 1.5 s.
//  H1  From /wiki, desktop and phone.                    Before the fix: the TypeError and the error page.
//  H2  From /confidentialite, desktop and phone.         Before the fix: the same.
//  H3  From a 404 (/nimporte-quoi), its main link « Vue d’ensemble », desktop and phone. Before: the same.
//  H4  From /rapport, desktop and phone, while the API's manifest is slow (held 5 s in the browser, the link followed
//      2 s after the page loaded): the page's providers are mounted but hold no manifest yet. Before: the same.
//  H5  From /wiki, desktop, with the manifest held 5 s as in H4: the home waits on the loading page, then draws.
//      Before: the same as H1, on every try.
//  H6  Control: from a player's page (its server render seeds the manifest), desktop and phone. Passes before the
//      fix too; it must still pass after.
//  E1  The same cause on the entity shells: from /wiki, desktop, `window.next.router.push` (the call a header search
//      result's link makes) to a player's page and to a club's page. Before the fix: « reading 'matches' » and
//      « reading 'competitions' », the error page. After: the page's heading as a cold load draws it.
//  X1  No page error anywhere in the run (the reference loads included). Console errors that are not script errors
//      (the public API's own 404 and 5xx answers) are kept in the evidence, not judged.
//
// Run (NEXT_PUBLIC_API_ORIGIN = the public API at build time; servers from dashboard/):
//   node node_modules/next/dist/bin/next start frontend --hostname 127.0.0.1 --port 3470
//   NODE_ENV=production node ../tests/e2e/support/vercel-mode-server.cjs . 3471
//   PLAYWRIGHT_CORE=<playwright-core> node tests/e2e/home-soft-navigation.e2e.mjs <base url> <vercel-mode url> <evidence dir>
// Options (environment): HOME_SOFTNAV_TRIES (6), HOME_SOFTNAV_PARALLEL (cells run at once, 3), HOME_SOFTNAV_ONLY
// (comma-separated cell ids or prefixes, e.g. H1,E1), HOME_SOFTNAV_BUILD (free text: which build is served, recorded),
// ENTITY_PLAYER, ENTITY_CLUB (defaults below).
// It writes evidence.json (setup, inputs, rerun command, expected, actual per try, page errors, console) and
// screenshots (each cell's first try once settled; the error page when one shows); exit code 1 when a check fails.
import { createRequire } from "node:module";
import { mkdir, writeFile } from "node:fs/promises";
import { existsSync, readdirSync } from "node:fs";
import os from "node:os";
import path from "node:path";

const [
  base = "http://127.0.0.1:3470",
  vercel = "http://127.0.0.1:3471",
  out = path.join(os.tmpdir(), "home-soft-navigation-e2e"),
] = process.argv.slice(2);
await mkdir(out, { recursive: true });

const TRIES = Math.max(1, Number(process.env.HOME_SOFTNAV_TRIES || 6));
const PARALLEL = Math.max(1, Number(process.env.HOME_SOFTNAV_PARALLEL || 3));
const ONLY = (process.env.HOME_SOFTNAV_ONLY || "").split(",").map((s) => s.trim()).filter(Boolean);
const ids = { player: process.env.ENTITY_PLAYER || "p_2ud1kC", club: process.env.ENTITY_CLUB || "t_4XayA9" };
const WAIT_BEFORE_LINK = 2000;
const HOLD_MANIFEST = 5000;
const DRAW_TIMEOUT = 30000;
const SETTLE = 1500;
const VIEWPORTS = { desktop: { width: 1280, height: 900 }, phone: { width: 390, height: 844 } };
const LINKS = {
  brand: "header.topbar a.brand",
  tab: 'a.tabbar-item[data-tab="overview"]',
  notFound: "main.route-error > a.button-primary",
};

function playwright() {
  const roots = [
    process.env.PLAYWRIGHT_CORE,
    ...(() => {
      const npx = path.join(os.homedir(), ".npm/_npx");
      return existsSync(npx) ? readdirSync(npx).map((d) => path.join(npx, d, "node_modules/playwright-core")) : [];
    })(),
  ].filter(Boolean);
  for (const root of roots) {
    try {
      return createRequire(import.meta.url)(root);
    } catch {}
  }
  return createRequire(import.meta.url)("playwright-core");
}
const { chromium } = playwright();

/** The proxy's internal path for a starting address (frontend/proxy.js), and the route Vercel matches. */
function internal(route) {
  const url = new URL(route, base);
  const id = url.searchParams.get("id");
  if (["/joueurs", "/clubs", "/matchs"].includes(url.pathname) && id) {
    return { path: `/loc/fr${url.pathname}/e/${id}`, matched: `/loc/[lang]${url.pathname}/e/[id]` };
  }
  const known = ["/wiki", "/confidentialite", "/conditions-utilisation", "/conditions-generales-de-vente", "/rapport"];
  if (known.includes(url.pathname)) return { path: `/loc/fr${url.pathname}`, matched: `/loc/[lang]${url.pathname}` };
  return { path: "/loc/fr/not-found-page", matched: "/loc/[lang]/not-found-page" };
}

// The cells: H1-H6 to the home, E1 to an entity's page.
const homeCells = [];
for (const doc of ["vercel", "start"]) {
  for (const device of ["desktop", "phone"]) {
    const link = device === "desktop" ? LINKS.brand : LINKS.tab;
    homeCells.push(
      { id: `H1-wiki-${device}-${doc}`, start: "/wiki", device, doc, link },
      { id: `H2-confidentialite-${device}-${doc}`, start: "/confidentialite", device, doc, link },
      { id: `H3-404-${device}-${doc}`, start: "/nimporte-quoi", device, doc, link: LINKS.notFound, status: 404 },
      { id: `H4-rapport-slow-manifest-${device}-${doc}`, start: "/rapport", device, doc, link, holdManifest: HOLD_MANIFEST },
      { id: `H6-control-player-${device}-${doc}`, start: `/joueurs?id=${ids.player}`, device, doc, link, control: true },
    );
  }
  homeCells.push({ id: `H5-wiki-slow-manifest-desktop-${doc}`, start: "/wiki", device: "desktop", doc, link: LINKS.brand, holdManifest: HOLD_MANIFEST });
}
const entityCells = [
  { id: "E1-wiki-to-player-desktop-start", start: "/wiki", device: "desktop", doc: "start", push: `/joueurs?id=${ids.player}`, entity: "player" },
  { id: "E1-wiki-to-club-desktop-start", start: "/wiki", device: "desktop", doc: "start", push: `/clubs?id=${ids.club}`, entity: "club" },
];
const cells = [...homeCells, ...entityCells]
  .map((cell) => ({ target: cell.push ? new URL(cell.push, base).pathname : "/", ...cell }))
  .filter((cell) => !ONLY.length || ONLY.some((prefix) => cell.id.startsWith(prefix)))
  .sort((a, b) => a.id.localeCompare(b.id));

const browser = await chromium.launch();
const engine = browser.version();
const pageErrors = [];
const consoleLog = [];
const results = [];
const SCRIPT_ERROR = /TypeError|ReferenceError|SyntaxError|Minified React error|The above error occurred|Uncaught/;

// In the page, before its scripts: the error page's appearances and disappearances, by time.
const watchErrorPage = () => {
  localStorage.setItem("statarena.language", "fr");
  localStorage.setItem("vega.consent.v1", JSON.stringify({ measurement: false, at: "2026-11-25T12:00:00Z" }));
  const state = (window.__vegaSoftNav = { link: null, errorPages: [] });
  const look = () => {
    const shown = Boolean(document.querySelector("main.route-error > button"));
    const last = state.errorPages[state.errorPages.length - 1];
    if (shown && (!last || last.end != null)) state.errorPages.push({ start: performance.now(), end: null });
    if (!shown && last && last.end == null) last.end = performance.now();
  };
  new MutationObserver(look).observe(document, { childList: true, subtree: true });
};

async function newPage(cell, label) {
  const phone = cell.device === "phone";
  const context = await browser.newContext({
    viewport: VIEWPORTS[cell.device],
    locale: "fr-FR",
    timezoneId: "Europe/Paris",
    colorScheme: "dark",
    ...(phone ? { hasTouch: true, isMobile: true } : {}),
  });
  // A chosen language: its cookie and its stored copy, as the language menu writes them.
  await context.addCookies([{ name: "vega.lang", value: "fr", url: base }]);
  const page = await context.newPage();
  await page.addInitScript(watchErrorPage);
  const run = { errors: [], scriptErrors: [], documents: [], manifestReads: [], linkedAt: null };
  const since = () => (run.linkedAt == null ? null : Date.now() - run.linkedAt);
  page.on("pageerror", (error) => {
    const line = { afterLink: since(), message: String(error).slice(0, 300), stack: (error.stack || "").split("\n").slice(0, 6).join(" | ") };
    run.errors.push(line);
    pageErrors.push({ label, ...line });
  });
  page.on("console", (message) => {
    if (message.type() !== "error") return;
    const text = message.text().slice(0, 600);
    consoleLog.push({ label, afterLink: since(), text: text.slice(0, 300) });
    if (SCRIPT_ERROR.test(text)) run.scriptErrors.push({ afterLink: since(), text });
  });
  page.on("request", (request) => {
    const url = new URL(request.url());
    if (request.resourceType() === "document") run.documents.push({ afterLink: since(), url: url.pathname + url.search });
    if (url.pathname === "/api/dashboard/manifest") run.manifestReads.push({ afterLink: since() });
  });
  if (cell.holdManifest) {
    await page.route(
      (url) => url.pathname === "/api/dashboard/manifest",
      async (route) => {
        await new Promise((resolve) => setTimeout(resolve, cell.holdManifest));
        await route.continue().catch(() => {});
      },
    );
  }
  if (cell.doc === "vercel") {
    const target = new URL(cell.start, base);
    await page.route(
      (url) => url.origin === target.origin && url.pathname === target.pathname && url.search === target.search,
      async (intercepted) => {
        if (intercepted.request().resourceType() !== "document") return intercepted.fallback();
        const { path: internalPath, matched } = internal(cell.start);
        const response = await fetch(vercel + internalPath, { headers: { "x-matched-path": matched, cookie: "vega.lang=fr" } });
        run.vercelDocument = { path: internalPath, matched, status: response.status };
        await intercepted.fulfill({ status: response.status, contentType: "text/html; charset=utf-8", body: await response.text() });
      },
    );
  }
  return { page, context, run };
}

/** What the page shows now (runs in the page). */
function drawnState({ entity }) {
  const text = (node) => (node?.textContent || "").replace(/\s+/g, " ").trim();
  return {
    url: location.pathname + location.search,
    home: Boolean(document.querySelector("main.home-page")),
    h1: [...document.querySelectorAll("main h1")].map(text).filter(Boolean),
    h2: entity ? [] : [...document.querySelectorAll("main h2")].map(text).filter(Boolean),
    errorPageNow: Boolean(document.querySelector("main.route-error > button")),
    loading: Boolean(document.querySelector(".loading-page, [data-loading-page]")),
  };
}

// What a cold load (a document, from next start) of each page reached draws: the reference of « drawn ».
const references = {};
async function reference(key, route, device, entity) {
  const cell = { device, doc: "start", start: route };
  const { page, context, run } = await newPage(cell, `reference-${key}`);
  await page.goto(base + route, { waitUntil: "load", timeout: 60000 });
  await page.waitForLoadState("networkidle", { timeout: 20000 }).catch(() => {});
  if (entity) await page.locator("main h1").first().waitFor({ timeout: 20000 }).catch(() => {});
  else await page.locator("main.home-page h2").first().waitFor({ timeout: 20000 }).catch(() => {});
  await page.waitForTimeout(3000);
  const state = await page.evaluate(drawnState, { entity });
  await page.screenshot({ path: path.join(out, `reference-${key}.png`) });
  await context.close();
  references[key] = { route, device, ...state, errors: run.errors, scriptErrors: run.scriptErrors };
}

function drawnAsReference(cell, state) {
  if (cell.entity) {
    const ref = references[cell.entity];
    return new URL(state.url, base).pathname === cell.target && Boolean(ref.h1[0]) && state.h1[0] === ref.h1[0];
  }
  const ref = references[`home-${cell.device}`];
  return (
    new URL(state.url, base).pathname === "/" &&
    state.home &&
    !state.errorPageNow &&
    ref.h2.length > 0 &&
    ref.h2.every((heading) => state.h2.includes(heading))
  );
}

async function attempt(cell, index, shots) {
  const label = `${cell.id}#${index}`;
  const { page, context, run } = await newPage(cell, label);
  const record = { try: index };
  try {
    const response = await page.goto(base + cell.start, { waitUntil: "load", timeout: 60000 });
    record.startStatus = response?.status() ?? null;
    record.vercelDocument = run.vercelDocument || null;
    await page.locator("main").first().waitFor({ state: "attached", timeout: 30000 }).catch(() => {});
    await page.waitForTimeout(WAIT_BEFORE_LINK);
    record.errorsBeforeLink = run.errors.length + run.scriptErrors.length;
    record.startText = await page.evaluate(() => (document.querySelector("main")?.innerText || "").slice(0, 80).replace(/\n+/g, " | "));
    const documentsBefore = run.documents.length;
    await page.evaluate(() => (window.__vegaSoftNav.link = performance.now()));
    run.linkedAt = Date.now();
    if (cell.push) {
      await page.evaluate((to) => window.next.router.push(to), cell.push);
      record.href = cell.push;
    } else {
      const link = page.locator(cell.link).filter({ visible: true }).first();
      record.href = await link.getAttribute("href", { timeout: 10000 });
      await (cell.device === "phone" ? link.tap({ timeout: 10000 }) : link.click({ timeout: 10000 }));
    }
    // Until the page reached is drawn as its cold load draws it; the error page is photographed when it shows.
    let state = null;
    while (Date.now() - run.linkedAt < DRAW_TIMEOUT) {
      state = await page.evaluate(drawnState, { entity: cell.entity }).catch(() => null);
      if (state?.errorPageNow && !shots.errorPage) {
        shots.errorPage = `${cell.id}-error-page.png`;
        await page.screenshot({ path: path.join(out, shots.errorPage) }).catch(() => {});
      }
      if (state && drawnAsReference(cell, state)) {
        record.drawnAfterMs = Date.now() - run.linkedAt;
        break;
      }
      await page.waitForTimeout(100);
    }
    await page.waitForTimeout(SETTLE);
    state = await page.evaluate(drawnState, { entity: cell.entity }).catch(() => state);
    const timeline = await page.evaluate(() => {
      const s = window.__vegaSoftNav;
      return s.errorPages.filter((e) => e.start >= s.link).map((e) => ({ fromMs: Math.round(e.start - s.link), toMs: e.end == null ? null : Math.round(e.end - s.link) }));
    });
    if (!shots.first) {
      shots.first = `${cell.id}.png`;
      await page.screenshot({ path: path.join(out, shots.first) }).catch(() => {});
    }
    Object.assign(record, {
      final: state,
      drawn: record.drawnAfterMs != null && state != null && drawnAsReference(cell, state),
      errorPage: timeline,
      pageErrors: run.errors.filter((e) => e.afterLink != null),
      scriptErrors: run.scriptErrors.filter((e) => e.afterLink != null),
      documentsAfterLink: run.documents.slice(documentsBefore),
      manifestReads: run.manifestReads,
    });
  } catch (error) {
    record.failure = String(error).slice(0, 300);
  }
  await context.close();
  record.pass =
    !record.failure &&
    record.errorsBeforeLink === 0 &&
    (cell.status ? record.startStatus === cell.status : record.startStatus === 200) &&
    record.drawn &&
    record.pageErrors.length === 0 &&
    record.scriptErrors.length === 0 &&
    record.errorPage.length === 0 &&
    record.documentsAfterLink.length === 0;
  return record;
}

const EXPECTED = {
  H1: "From /wiki: the home draws its sections; no page error, no script error, never the error page, a soft navigation",
  H2: "From /confidentialite: the same",
  H3: "From a 404, its main link: the same",
  H4: "From /rapport while the manifest is slow (held 5 s): the same, after the loading page",
  H5: "From /wiki while the manifest is slow (held 5 s): the same, after the loading page",
  H6: "Control, from a player's page: the same (passes before the fix too)",
  E1: "From /wiki, a soft navigation to an entity's page: it draws its heading; no page error, no script error, never the error page",
};

async function runCell(cell) {
  const shots = {};
  const tries = [];
  for (let i = 0; i < TRIES; i++) tries.push(await attempt(cell, i, shots));
  const failed = tries.filter((t) => !t.pass);
  const pass = failed.length === 0;
  const group = cell.id.slice(0, 2);
  const summary = {
    failed: failed.length,
    of: tries.length,
    errors: [...new Set(failed.flatMap((t) => [...(t.pageErrors || []), ...(t.scriptErrors || [])].map((e) => (e.message || e.text || "").split("\n")[0].replace(/^%o\s*%s\s*/, "").slice(0, 120))))],
    errorPageMs: failed.flatMap((t) => (t.errorPage || []).map((e) => `${e.fromMs}→${e.toMs ?? "end"}`)),
    drawnAfterMs: tries.map((t) => t.drawnAfterMs ?? null),
    failures: failed.map((t) => t.failure).filter(Boolean),
  };
  results.push({ id: cell.id, expected: EXPECTED[group], cell, pass, summary, shots, tries });
  console.log(`${pass ? "PASS" : "FAIL"} ${cell.id} — ${failed.length} of ${tries.length} tries failed${summary.errors.length ? ` — ${summary.errors.join(" ; ")}` : ""}${summary.errorPageMs.length ? ` — error page ${summary.errorPageMs.slice(0, 4).join(", ")} ms` : ""} — drawn after ${summary.drawnAfterMs.join(",")} ms`);
}

let exitCode = 0;
const startedAt = new Date().toISOString();
try {
  for (const device of ["desktop", "phone"]) await reference(`home-${device}`, "/", device, null);
  if (cells.some((c) => c.entity === "player")) await reference("player", `/joueurs?id=${ids.player}`, "desktop", "player");
  if (cells.some((c) => c.entity === "club")) await reference("club", `/clubs?id=${ids.club}`, "desktop", "club");
  console.log(`references: ${JSON.stringify(Object.fromEntries(Object.entries(references).map(([k, v]) => [k, v.h2.length ? v.h2 : v.h1])))}`);
  const queue = [...cells];
  await Promise.all(Array.from({ length: Math.min(PARALLEL, queue.length) }, async () => {
    while (queue.length) await runCell(queue.shift());
  }));
} catch (error) {
  console.log(`FAIL run — ${error.stack || error}`);
  results.push({ id: "run", pass: false, error: String(error.stack || error) });
}
results.sort((a, b) => a.id.localeCompare(b.id));
const referenceErrors = Object.values(references).flatMap((r) => [...r.errors, ...r.scriptErrors]);
const x1 = { id: "X1", expected: "No page error anywhere in the run (reference loads included)", pass: pageErrors.length === 0 && referenceErrors.length === 0, summary: { pageErrors: pageErrors.length, referenceErrors } };
results.push(x1);
console.log(`${x1.pass ? "PASS" : "FAIL"} X1 — ${pageErrors.length} page errors`);
const failedCells = results.filter((r) => !r.pass);
if (failedCells.length) exitCode = 1;
const referencesShown = Object.fromEntries(Object.entries(references).map(([k, v]) => [k, { route: v.route, device: v.device, h1: v.h1, h2: v.h2 }]));
await writeFile(
  path.join(out, "evidence.json"),
  JSON.stringify(
    {
      test: "tests/e2e/home-soft-navigation.e2e.mjs",
      startedAt,
      finishedAt: new Date().toISOString(),
      setup: {
        base,
        vercelMode: vercel,
        build: process.env.HOME_SOFTNAV_BUILD || "(not given: set HOME_SOFTNAV_BUILD)",
        servers: "one next build; next start (base) and tests/e2e/support/vercel-mode-server.cjs (vercel mode) on it",
        browser: `Chromium ${engine}`,
        locale: "fr-FR, cookie vega.lang=fr and stored statarena.language=fr, consent stored (measurement refused)",
        tries: TRIES,
        parallel: PARALLEL,
        waitBeforeLinkMs: WAIT_BEFORE_LINK,
        holdManifestMs: HOLD_MANIFEST,
        drawTimeoutMs: DRAW_TIMEOUT,
        settleMs: SETTLE,
      },
      inputs: { ids, cells, references: referencesShown },
      rerun: `${process.env.HOME_SOFTNAV_TRIES ? `HOME_SOFTNAV_TRIES=${TRIES} ` : ""}${ONLY.length ? `HOME_SOFTNAV_ONLY=${ONLY.join(",")} ` : ""}PLAYWRIGHT_CORE=<playwright-core> node tests/e2e/home-soft-navigation.e2e.mjs ${base} ${vercel} ${out}`,
      expected: EXPECTED,
      verdict: { pass: failedCells.length === 0, failedCells: failedCells.map((r) => r.id), cells: results.map((r) => ({ id: r.id, pass: r.pass, ...(r.summary || {}) })) },
      results,
      pageErrors,
      console: consoleLog.slice(0, 400),
    },
    null,
    1,
  ),
);
console.log(`${failedCells.length ? "FAIL" : "PASS"} ${results.length - failedCells.length} of ${results.length} checks passed; evidence: ${path.join(out, "evidence.json")}`);
await browser.close();
process.exit(exitCode);
