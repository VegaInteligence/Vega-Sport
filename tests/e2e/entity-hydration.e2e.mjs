// E2E — a player's, a club's and a match's page hydrate as they were served.
// Found in production on 9 December 2026: React #418 (« server rendered HTML didn't match the client ») on these
// pages, 22 loads of 32 and later 8 of 8; React then throws the served page away and renders it again.
// Written before the fix. Cause found by stopping the browser where React raises the error:
//  - The top bar is drawn « detail » (class `is-detail`, with the phone's back link) or « tab root » (`is-tab-root`,
//    without it). usePhoneTab decided it from `usePathname()`: an entity page when the path is the internal
//    `/loc/<lang>/joueurs/e/<id>`.
//  - Vercel renders a static page with that internal path, so the served bar is « detail ». The browser's
//    `usePathname()` answers the public `/joueurs`, and the query is read only after mount, so the first render
//    there is « tab root »: React looks for the bar's title where the served HTML has the back link.
//  - `next start` renders with the public address: bar served « tab root », drawn « tab root », then « detail »
//    once the query is read. No error there, which is why the defect was not seen locally; the back link came late.
//
// Two servers of one production build (next build): a normal `next start` (<base url>) and the same build as Vercel
// runs it (tests/e2e/support/vercel-mode-server.cjs, <vercel-mode url>). « Vercel's document » = the page loaded
// from <base url> with its document taken from the vercel-mode server at the proxy's internal path.
//
// Failure modes and expected outcomes (French, 1280 × 900, Chromium; « served » = the HTML of that very response,
// « drawn » = the page once loaded and settled):
//  V1  A player's page, Vercel's document: no page error; the served top bars are all « detail » and hold the back
//      link; the drawn bar is « detail ».
//  V2  A club's page, Vercel's document: the same.
//  V3  A match's page, Vercel's document: the same.
//  V4  A player's page with a season in its address (`&season=`, internal path `/e/<id>~<season>`), Vercel's
//      document: the same.
//  V5  A player's page on a phone (390 × 844), Vercel's document: no page error; the back link is visible.
//  V6  The players' directory, Vercel's document: no page error; served bars « tab root » without a back link, drawn
//      « tab root ».
//  S1  A player's, a club's and a match's page from `next start` itself: no page error; the page's served bar is
//      the drawn one (« detail », back link in the HTML). Before the fix: served « tab root », drawn « detail ».
//      The page's bar is the last one served; those before it belong to the loading shells, which React replaces
//      without hydrating them and which `next start` still serves « tab root » (it has no internal path).
//  S2  The players' directory from `next start`: no page error; served and drawn « tab root ».
//  S3  Nothing else breaks, on a phone (390 × 844): from a player's page the bar's back link opens the players'
//      directory, bar « tab root »; the browser's back button returns to the player, bar « detail »; no page error.
//      (Not through the home: with `next start` the home breaks after a link from a player's page, before this
//      change as after it — « Cannot read properties of null (reading 'competitions') », 11 loads of 12.)
//  S4  A performance selected on a match survives the link to the player.
//  S5  A match-log link and the bare player link share the same initial profile, then draw their own view.
//  M1  One mount per cold visit, including the home page. Replacing the already interactive workspace when
//      the shared manifest arrives discards focus and local state without raising a hydration error.
//  M2  The player name served in the document stays in the page while it hydrates.
//  X1  No page error anywhere in the run (#418 included). Console errors are kept in the evidence, not judged: the
//      public API's own 404 and 5xx answers show there.
//
// Run (NEXT_PUBLIC_API_ORIGIN = the public API at build time):
//   node node_modules/next/dist/bin/next start frontend --hostname 127.0.0.1 --port 3420        (in dashboard/)
//   NODE_ENV=production node tests/e2e/support/vercel-mode-server.cjs dashboard 3421
//   PLAYWRIGHT_CORE=<playwright-core> node tests/e2e/entity-hydration.e2e.mjs <base url> <vercel-mode url> <evidence dir>
// Ids: ENTITY_PLAYER, ENTITY_CLUB, ENTITY_MATCH (defaults below, read from the public API on 9 December 2026).
// It writes evidence.json (setup, inputs, expected, actual, console) and screenshots; exit code 1 when a check fails.
import { createRequire } from "node:module";
import { mkdir, writeFile } from "node:fs/promises";
import { existsSync, readdirSync } from "node:fs";
import os from "node:os";
import path from "node:path";

const [
  base = "http://127.0.0.1:3420",
  vercel = "http://127.0.0.1:3421",
  out = path.join(os.tmpdir(), "entity-hydration-e2e"),
] = process.argv.slice(2);
await mkdir(out, { recursive: true });

const ids = {
  player: process.env.ENTITY_PLAYER || "p_2ud1kC",
  club: process.env.ENTITY_CLUB || "t_4XayA9",
  match: process.env.ENTITY_MATCH || "m_v0792951",
  withPerformances: process.env.ENTITY_PERFORMANCE_MATCH || "m_0DyXWr",
};
const season = "2026/2027";
const routes = {
  player: `/joueurs?id=${ids.player}`,
  club: `/clubs?id=${ids.club}`,
  match: `/matchs?id=${ids.match}`,
  playerSeason: `/joueurs?id=${ids.player}&season=${encodeURIComponent(season)}`,
  directory: "/joueurs",
};

function playwright() {
  const roots = [
    process.env.PLAYWRIGHT_CORE,
    ...(() => {
      const npx = path.join(os.homedir(), ".npm/_npx");
      return existsSync(npx) ? readdirSync(npx).map((d) => path.join(npx, d, "node_modules/playwright-core")) : [];
    })(),
  ].filter((p) => p && existsSync(path.join(p, "package.json")));
  if (!roots.length) throw new Error("playwright-core not found: set PLAYWRIGHT_CORE");
  return createRequire(import.meta.url)(roots[0]);
}

const results = [];
const pageErrors = [];
const mounts = {};
const profiles = {};
const consoleLog = [];
const check = (id, expected, actual, pass) => {
  results.push({ id, expected, actual, pass: Boolean(pass) });
  console.log(`${pass ? "PASS" : "FAIL"} ${id} — ${expected}\n      ${JSON.stringify(actual).slice(0, 900)}`);
};

/** The proxy's internal path for a public address (frontend/proxy.js, resolveInternalTarget), and its route. */
function internal(route) {
  const url = new URL(route, base);
  const id = url.searchParams.get("id");
  if (!id) return { path: `/loc/fr${url.pathname}`, matched: `/loc/[lang]${url.pathname}` };
  const rawSeason = url.searchParams.get("season");
  const slug = rawSeason ? `${id}~${rawSeason.replace("/", "-")}` : id;
  return { path: `/loc/fr${url.pathname}/e/${slug}`, matched: `/loc/[lang]${url.pathname}/e/[id]` };
}

/** The top bars of a served document: each one's state and whether it holds the back link. */
function servedBars(html) {
  const bars = [...html.matchAll(/<header class="topbar ([^"]*)"[\s\S]*?<\/header>/g)];
  return bars.map((bar) => ({
    state: /\bis-detail\b/.test(bar[1]) ? "detail" : /\bis-tab-root\b/.test(bar[1]) ? "tab root" : bar[1],
    back: /class="topbar-back"/.test(bar[0]),
  }));
}

const browser = await playwright().chromium.launch();
const engine = browser.version();

async function newPage(name, viewport = { width: 1280, height: 900 }) {
  const context = await browser.newContext({ viewport, locale: "fr-FR", timezoneId: "Europe/Paris", colorScheme: "dark" });
  await context.addCookies([{ name: "vega.lang", value: "fr", url: base }]);
  const page = await context.newPage();
  await page.addInitScript(() =>
    localStorage.setItem("vega.consent.v1", JSON.stringify({ measurement: false, at: "2026-11-25T12:00:00Z" })),
  );
  await page.addInitScript(() => {
    const observer = new MutationObserver(() => {
      // React may discard a hidden streaming buffer before it is ever shown.
      const heading = [...document.querySelectorAll("main[data-server-entity] .player-profile-name")]
        .find((node) => !node.closest("[hidden]"));
      if (heading) {
        window.firstPlayerHeading = heading;
        observer.disconnect();
      }
    });
    observer.observe(document, { childList: true, subtree: true });
  });
  page.__errors = [];
  page.on("pageerror", (e) => {
    const line = `pageerror ${String(e).slice(0, 200)}`;
    page.__errors.push(line);
    pageErrors.push(`${name} ${line}`);
  });
  page.on("console", (m) => {
    if (m.type() === "error") consoleLog.push(`${name} console ${m.text().slice(0, 200)}`);
  });
  return page;
}

/** Load a public address; with `asVercel`, its document is the one the vercel-mode server renders. */
async function load(page, route, { asVercel = false } = {}) {
  let html = "";
  if (asVercel) {
    const target = new URL(route, base);
    await page.route(
      (url) => url.pathname === target.pathname && url.search === target.search,
      async (intercepted) => {
        if (intercepted.request().resourceType() !== "document") return intercepted.continue();
        const { path: internalPath, matched } = internal(route);
        const response = await fetch(vercel + internalPath, {
          headers: { "x-matched-path": matched, cookie: "vega.lang=fr" },
        });
        html = await response.text();
        await intercepted.fulfill({ status: response.status, contentType: "text/html; charset=utf-8", body: html });
      },
    );
  }
  const response = await page.goto(new URL(route, base).href, { waitUntil: "load" });
  if (!asVercel) html = response ? await response.text() : "";
  await page.locator("header.topbar").first().waitFor({ state: "attached", timeout: 30000 }).catch(() => {});
  await page.waitForTimeout(2500);
  return html;
}

const drawnBar = (page) =>
  page.evaluate(() => {
    const bar = document.querySelector("header.topbar");
    if (!bar) return null;
    return {
      state: bar.classList.contains("is-detail") ? "detail" : bar.classList.contains("is-tab-root") ? "tab root" : bar.className,
      back: Boolean(bar.querySelector(".topbar-back")),
    };
  });

/** One page: its served bars, its drawn bar, its page errors. */
async function visit(name, route, { asVercel = false, viewport, shot = false } = {}) {
  const page = await newPage(name, viewport);
  const html = await load(page, route, { asVercel });
  mounts[name] = await page.evaluate(() => performance.getEntriesByName("vega:content", "mark").length);
  if (html.includes('class="player-profile-name"')) {
    profiles[name] = await page.evaluate(() => Boolean(window.firstPlayerHeading?.isConnected) &&
      window.firstPlayerHeading === document.querySelector("main[data-server-entity] .player-profile-name"));
  }
  const served = servedBars(html);
  const drawn = await drawnBar(page);
  const backVisible = await page
    .locator("header.topbar .topbar-back")
    .first()
    .isVisible()
    .catch(() => false);
  if (shot) await page.screenshot({ path: path.join(out, `${name}.png`) });
  const run = { route, served, drawn, backVisible, errors: page.__errors };
  await page.context().close();
  return run;
}

/** The page's own bar: the last one served (the loading shells come first). */
const pageBarIs = (run, state, back) => {
  const bar = run.served.at(-1);
  return run.errors.length === 0 && bar?.state === state && bar.back === back && run.drawn?.state === state && run.drawn.back === back;
};
const isState = (run, state, back) =>
  run.errors.length === 0 &&
  run.served.length > 0 &&
  run.served.every((bar) => bar.state === state && bar.back === back) &&
  run.drawn?.state === state &&
  run.drawn.back === back;

try {
  for (const [id, kind, label] of [
    ["V1", "player", "A player's page"],
    ["V2", "club", "A club's page"],
    ["V3", "match", "A match's page"],
    ["V4", "playerSeason", "A player's page with a season in its address"],
  ]) {
    const run = await visit(id, routes[kind], { asVercel: true, shot: true });
    check(id, `${label}, Vercel's document: no page error; served bars « detail » with the back link; drawn « detail »`, run, isState(run, "detail", true));
  }
  {
    const run = await visit("V5", routes.player, { asVercel: true, viewport: { width: 390, height: 844 }, shot: true });
    check("V5", "A player's page on a phone, Vercel's document: no page error; the back link is visible", run, isState(run, "detail", true) && run.backVisible);
  }
  {
    const run = await visit("V6", routes.directory, { asVercel: true });
    check("V6", "The players' directory, Vercel's document: no page error; served and drawn « tab root », no back link", run, isState(run, "tab root", false));
  }
  {
    const runs = [];
    for (const kind of ["player", "club", "match"]) runs.push(await visit(`S1-${kind}`, routes[kind]));
    check("S1", "A player's, a club's and a match's page from next start: no page error; the page's served bar = drawn bar (« detail », back link)", runs, runs.every((run) => pageBarIs(run, "detail", true)));
  }
  {
    const run = await visit("S2", routes.directory);
    check("S2", "The players' directory from next start: no page error; served and drawn « tab root »", run, isState(run, "tab root", false));
  }
  {
    await visit("home", "/", { viewport: { width: 390, height: 844 } });
    check("M1", "Each cold page mounts its workspace once", mounts, Object.values(mounts).every((count) => count === 1));
    check("M2", "The initial player heading stays mounted", profiles, Object.keys(profiles).length > 0 && Object.values(profiles).every(Boolean));
  }
  {
    const page = await newPage("S3", { width: 390, height: 844 });
    await load(page, routes.player, { asVercel: true });
    const place = () => new URL(page.url()).pathname + (new URL(page.url()).searchParams.get("id") ? "?id" : "");
    const steps = [{ at: place(), bar: await drawnBar(page) }];
    await page.locator("header.topbar .topbar-back").first().click();
    await page.waitForURL((url) => url.pathname === "/joueurs" && !url.searchParams.get("id"), { timeout: 30000 }).catch(() => {});
    await page.waitForTimeout(2500);
    steps.push({ at: place(), bar: await drawnBar(page) });
    await page.goBack({ waitUntil: "load" }).catch(() => {});
    await page.waitForTimeout(2500);
    steps.push({ at: place(), bar: await drawnBar(page) });
    await page.screenshot({ path: path.join(out, "S3.png") });
    check(
      "S3",
      "On a phone, a player's page: « detail »; its back link: the directory, « tab root »; the browser's back button: the player, « detail »; no page error",
      { steps, errors: page.__errors },
      page.__errors.length === 0 &&
        steps[0].at === "/joueurs?id" &&
        steps[0].bar?.state === "detail" &&
        steps[1].at === "/joueurs" &&
        steps[1].bar?.state === "tab root" &&
        steps[2].at === "/joueurs?id" &&
        steps[2].bar?.state === "detail",
    );
    await page.context().close();
  }
  {
    const page = await newPage("S4");
    await load(page, `/matchs?id=${ids.withPerformances}`);
    await page.locator("button.match-player-row").first().click();
    await page.locator('[role="dialog"] button.button-secondary, dialog button.button-secondary').first().click();
    const selection = page.locator("aside.compare-tray .compare-pill");
    const before = await selection.first().textContent();
    await page.locator('.performance-links a[href*="joueurs"]').first().click();
    await page.waitForURL((url) => url.pathname === "/joueurs" && url.searchParams.has("id"));
    await page.locator("main.player-page h1").first().waitFor();
    const after = await selection.allTextContents();
    if (after.includes(before)) {
      await selection.first().getByRole("button").click();
      await page.goBack();
      await page.locator("button.match-player-row").first().waitFor();
    }
    const onReturn = await selection.allTextContents();
    check(
      "S4",
      "A performance follows the player link and stays removed on return",
      { before, after, onReturn },
      before && after.includes(before) && !onReturn.includes(before),
    );
    await page.context().close();
  }
  {
    const page = await newPage("S5");
    const profile = `/joueurs?id=${process.env.ENTITY_HISTORY_PLAYER || "p_1mZO3B"}`;
    const logHtml = await load(page, `${profile}&playerView=matches`);
    const log = await page.locator("main .player-fixture-list").count();
    const profileHtml = await load(page, profile);
    const heading = await page.locator("main .player-profile-name").first().textContent();
    const served = [logHtml, profileHtml].map((html) => html.includes('class="player-profile-name"'));
    check(
      "S5",
      "The match log opens without replacing the cached player profile",
      { profile, served, log, heading, errors: page.__errors },
      served.every(Boolean) && log === 1 && heading && !page.__errors.length,
    );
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
        test: "tests/e2e/entity-hydration.e2e.mjs",
        ranAt: new Date().toISOString(),
        setup: {
          base,
          vercelMode: vercel,
          build: "next build, then next start (base) and tests/e2e/support/vercel-mode-server.cjs (vercel mode) on that build",
          engine: `chromium ${engine}`,
          viewport: "1280×900 (V5: 390×844), fr-FR, Europe/Paris, dark; vega.lang cookie fr",
          consent: "vega.consent.v1 stored (measurement off)",
        },
        inputs: { ids, season, routes, internal: Object.fromEntries(Object.entries(routes).map(([k, r]) => [k, internal(r)])) },
        rerun: `PLAYWRIGHT_CORE=<playwright-core> node tests/e2e/entity-hydration.e2e.mjs ${base} ${vercel} ${out}`,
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
