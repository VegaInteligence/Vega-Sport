// E2E — the Compétitions, Nations and Power Ranking pages hydrate as they were served (GitHub issue 443).
// Found during GH #439 / VI-225 and already on main: these static directory pages (force-static, regenerated every
// 300 s) raise React #418 (« server rendered text didn't match ») and render their whole tree again in the browser.
// Written before the fix. Causes found:
//  - Country names come from the runtime's Intl.DisplayNames, whose data differs between the server (Node's ICU) and
//    the browsers: Chromium names Macao, Hong Kong, Palestine and the Falklands otherwise, WebKit (Safari) China,
//    Ivory Coast, the United States… in some languages. On /nations the server's « R.A.S. chinoise de Macao » became
//    « Macao » in the browser, and Palestine got its flag there only.
//  - /nations?id=, /competitions?id= and /power-ranking?tab= read the address in their own components, while their
//    HTML is made without it.
//  - Worse, next start regenerates a stale static page with the query of the request that found it stale: plain
//    /power-ranking then served the clubs' tab after a ?tab=clubs request, plain /nations a nation's profile after a
//    ?id= one, and every later visitor got #418. A static page's server render must not read the query.
//
// Failure modes and expected outcomes (French, 1280 × 900, Chromium unless said; « served » = the HTML of that very
// response, « drawn » = the page once loaded; a row is its text and its flag):
//  N1  /nations: no page or console error; the served table's rows are the drawn ones (same count, each row equal);
//      in the served HTML Palestine has its flag and Macao is named « Macao ».
//  N2  /nations in WebKit: no error; served rows = drawn rows.
//  N3  /nations in English, Italian, Portuguese and Russian (vega.lang cookie), Chromium and WebKit: no error;
//      served rows = drawn rows.
//  N4  /nations?id=<a nation of the index>: no error; its profile is shown (its name in the hero's heading); the
//      address keeps its id.
//  C1  /competitions?id=l_0ErfuF (LaLiga): no error; LaLiga's page (its edition heading); the address keeps its id.
//  C2  /competitions?id=l_0ErfuF&view=classement in WebKit: no error; LaLiga, « Classement » pressed; address kept.
//  C3  /competitions without an id: no error; a competition opens (the page's own choice), as before.
//  P1  /power-ranking?tab=clubs, three loads in Chromium and one in WebKit: no error; « Clubs » pressed and the
//      clubs' table shown.
//  P2  /power-ranking?role=goalkeeper: no error; « Joueurs » pressed, the position picker reads « Gardiens »; the
//      address keeps its role.
//  P3  /power-ranking, three loads: no error; the tab drawn is the one served (the page's default tab).
//  P4  Nothing else breaks: on /power-ranking?tab=clubs a tap on « Joueurs » shows the players, a tap on « Clubs »
//      brings the clubs back, without loading the page again; the address holds the tab (?tab=players / ?tab=clubs),
//      none for the default tab.
//  P5  /power-ranking in English and German (vega.lang cookie): no error; the served ranking's figures (its score
//      pills and table cells) are the drawn ones. Found while fixing: the server formats numbers through the
//      process-wide language, which stays French there, so the English page was served « 83,7 » and drawn « 83.7 ».
//  X1  No page error and no console error anywhere in the run.
// P1–P5 depend on VI-229 (GH #445), which rewrites PowerRankingPage.jsx (its default tab becomes « Clubs »: P3 and P4
// follow the default the server draws). They stay red on VI-228's branch until VI-229 is merged. VI-228 reads
// /nations' id itself (N4), as VI-229 left it (Linear, 6 December 2026).
//
// A language other than French is seeded as a choice leaves it (applyLanguage): the vega.lang cookie and its stored
// copy (localStorage statarena.language, written only when nothing is stored yet). A cookie alone is one the proxy
// wrote, which a hosted request may correct to the browser's language (tests/e2e/i18n.e2e.mjs, L4).
//
// Run against a production build (next build && next start; NEXT_PUBLIC_API_ORIGIN = the public API), with
// Playwright's Chromium and WebKit installed:
//   PLAYWRIGHT_CORE=<playwright-core> node tests/e2e/directory-hydration.e2e.mjs <base url> <evidence dir>
// Where WebKit cannot launch, its steps (N2, C2, the WebKit loads of N3 and P1) are recorded SKIP with the reason,
// the Chromium steps still run and are judged, and the summary counts the skips: such a run proves nothing for Safari.
// It writes evidence.json (setup, inputs, expected, actual, console) and screenshots; exit code 1 when a check fails.
// A development server cannot show the address defects: it renders every request with its query.
import { createRequire } from "node:module";
import { mkdir, writeFile } from "node:fs/promises";
import { existsSync, readdirSync } from "node:fs";
import os from "node:os";
import path from "node:path";

const [base = "http://127.0.0.1:3000", out = path.join(os.tmpdir(), "directory-hydration-e2e")] = process.argv.slice(2);
await mkdir(out, { recursive: true });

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
const consoleLog = [];
const inputs = {};
let defaultTab = null; // the tab plain /power-ranking draws (P3), for P4
const check = (id, expected, actual, pass) => {
  results.push({ id, expected, actual, pass: Boolean(pass), status: pass ? "PASS" : "FAIL" });
  console.log(`${pass ? "PASS" : "FAIL"} ${id} — ${expected}\n      ${JSON.stringify(actual).slice(0, 900)}`);
};
// A step that could not run here (its engine is not installed): recorded, neither passed nor failed.
const skip = (id, expected, reason) => {
  results.push({ id, expected, actual: reason, pass: null, status: "SKIP" });
  console.log(`SKIP ${id} — ${expected}\n      ${reason}`);
};

const pw = playwright();
const browsers = {};
const engines = {};
for (const name of ["chromium", "webkit"]) {
  try {
    browsers[name] = await pw[name].launch();
    engines[name] = browsers[name].version();
  } catch (error) {
    engines[name] = `unavailable: ${String(error).slice(0, 200)}`;
  }
}
const hasWebkit = Boolean(browsers.webkit);
const webkitMissing = `WebKit cannot launch here (${engines.webkit})`;

async function newPage(name, { engine = "chromium", lang = null } = {}) {
  const browser = browsers[engine];
  if (!browser) throw new Error(`${engine} is not available (${engines[engine]})`);
  const context = await browser.newContext({
    viewport: { width: 1280, height: 900 },
    locale: "fr-FR",
    timezoneId: "Europe/Paris",
    colorScheme: "dark",
  });
  if (lang) await context.addCookies([{ name: "vega.lang", value: lang, url: base }]);
  const page = await context.newPage();
  await page.addInitScript(() =>
    localStorage.setItem("vega.consent.v1", JSON.stringify({ measurement: false, at: "2026-11-25T12:00:00Z" })),
  );
  // The language chosen: its stored copy beside the cookie, as a choice writes both (only when nothing is stored).
  if (lang) {
    await page.addInitScript((value) => {
      try {
        if (localStorage.getItem("statarena.language") === null) localStorage.setItem("statarena.language", value);
      } catch {}
    }, lang);
  }
  page.__errors = [];
  const note = (line) => {
    page.__errors.push(line);
    consoleLog.push(`${name} [${engine}] ${line}`);
  };
  page.on("pageerror", (e) => note(`pageerror ${String(e).slice(0, 300)}`));
  page.on("console", (m) => {
    if (m.type() === "error") note(`console ${m.text().slice(0, 300)}`);
  });
  return page;
}

/** Load an address, keep what the server answered, wait for `ready` and for React to settle. */
async function load(page, route, ready) {
  const response = await page.goto(new URL(route, base).href, { waitUntil: "load" });
  const html = response ? await response.text() : "";
  if (ready) await page.locator(ready).first().waitFor({ state: "attached", timeout: 30000 }).catch(() => {});
  await page.waitForTimeout(2500);
  return html;
}

/** The served table's rows against the drawn ones: each row's text and its flag classes. */
const compareRows = (page, html, selector = "main tbody tr") =>
  page.evaluate(
    ({ html, selector }) => {
      const doc = new DOMParser().parseFromString(html, "text/html");
      const row = (el) => ({
        text: (el.textContent || "").replace(/\s+/g, " ").trim(),
        flags: [...el.querySelectorAll("[class*='fi-'], [class*='national-flag']")]
          .map((e) => [...e.classList].filter((c) => /^fi-/.test(c)).join(" ") || "flag")
          .join(","),
      });
      const served = [...doc.querySelectorAll(selector)].map(row);
      const drawn = [...document.querySelectorAll(selector)].map(row);
      const differences = [];
      for (let i = 0; i < Math.max(served.length, drawn.length); i++) {
        const a = served[i], b = drawn[i];
        if (!a || !b || a.text !== b.text || a.flags !== b.flags) differences.push({ i, served: a || null, drawn: b || null });
      }
      return { served, drawn: drawn.length, differences };
    },
    { html, selector },
  );

const pressed = (page, scope) =>
  page.evaluate((scope) => document.querySelector(`${scope} [aria-pressed="true"]`)?.textContent.trim() || null, scope);
const tableHead = (page) =>
  page.evaluate(() => [...document.querySelectorAll("main thead th")].map((th) => th.textContent.replace(/\s+/g, " ").trim()));
const shot = (page, name) => page.screenshot({ path: path.join(out, `${name}.png`) }).catch(() => {});

try {
  // ------------------------------------------------------------------ N1: /nations, as served
  let nation = null;
  {
    const page = await newPage("nations");
    const html = await load(page, "/nations", "main tbody tr");
    const rows = await compareRows(page, html);
    const palestine = rows.served.find((r) => /Palestine/.test(r.text)) || null;
    const macao = rows.served.find((r) => /\bfi-mo\b/.test(r.flags)) || null;
    nation = await page.evaluate(() => {
      const link = document.querySelector('main tbody tr a[href*="id="]');
      return link ? { id: new URL(link.href).searchParams.get("id"), name: link.textContent.replace(/\s+/g, " ").trim() } : null;
    });
    inputs.nations = { rows: rows.served.length, palestine, macao, nation };
    await shot(page, "n1-nations");
    check(
      "N1",
      "/nations: no error; served rows = drawn rows; served Palestine has its flag and Macao is named « Macao »",
      { errors: page.__errors, rows: rows.served.length, drawn: rows.drawn, differences: rows.differences.slice(0, 6), palestine, macao },
      page.__errors.length === 0 &&
        rows.served.length > 0 &&
        rows.differences.length === 0 &&
        palestine?.flags.includes("fi-ps") &&
        // The row's text runs its cells together (« 204Macao1 074 »): no word boundary around the name.
        /Macao/.test(macao?.text || "") &&
        !/R\.A\.S\./.test(macao?.text || ""),
    );
    await page.context().close();
  }

  // ------------------------------------------------------------------ N2: /nations in WebKit
  if (!hasWebkit) skip("N2", "/nations in WebKit: no error; served rows = drawn rows", webkitMissing);
  else {
    const page = await newPage("nations-webkit", { engine: "webkit" });
    const html = await load(page, "/nations", "main tbody tr");
    const rows = await compareRows(page, html);
    check(
      "N2",
      "/nations in WebKit: no error; served rows = drawn rows",
      { errors: page.__errors, rows: rows.served.length, drawn: rows.drawn, differences: rows.differences.slice(0, 6) },
      page.__errors.length === 0 && rows.served.length > 0 && rows.differences.length === 0,
    );
    await page.context().close();
  }

  // ------------------------------------------------------------------ N3: /nations in four other languages, both engines
  {
    const runs = [];
    const n3Engines = hasWebkit ? ["chromium", "webkit"] : ["chromium"];
    if (!hasWebkit) skip("N3-webkit", "/nations in en, it, pt and ru, WebKit: no error; served rows = drawn rows", webkitMissing);
    for (const lang of ["en", "it", "pt", "ru"])
      for (const engine of n3Engines) {
        const page = await newPage(`nations-${lang}`, { engine, lang });
        const html = await load(page, "/nations", "main tbody tr");
        const rows = await compareRows(page, html);
        const served = html.match(/<html[^>]*\blang="([^"]+)"/)?.[1] || null;
        runs.push({ lang, engine, served, errors: page.__errors, rows: rows.served.length, differences: rows.differences.slice(0, 4) });
        await page.context().close();
      }
    check(
      "N3",
      `/nations in en, it, pt and ru, ${n3Engines.join(" and ")}: no error; served rows = drawn rows`,
      runs,
      runs.every((r) => r.served === r.lang && r.errors.length === 0 && r.rows > 0 && r.differences.length === 0),
    );
  }

  // ------------------------------------------------------------------ N4: a nation's profile
  {
    const page = await newPage("nation-profile");
    const route = `/nations?id=${encodeURIComponent(nation?.id || "")}`;
    await load(page, route, ".team-hero-name");
    const drawn = await page.evaluate(() => ({
      heading: document.querySelector(".team-hero-name")?.textContent.trim() || null,
      id: new URL(location.href).searchParams.get("id"),
    }));
    check(
      "N4",
      "/nations?id=<a nation of the index>: no error; its profile names it; the address keeps its id",
      { route, nation, drawn, errors: page.__errors },
      nation && page.__errors.length === 0 && drawn.heading === nation.name && drawn.id === nation.id,
    );
    await page.context().close();
  }

  // ------------------------------------------------------------------ C1: a competition by its id
  {
    const page = await newPage("competition-id");
    await load(page, "/competitions?id=l_0ErfuF", "h1.edition-name");
    const drawn = await page.evaluate(() => ({
      heading: document.querySelector("h1.edition-name")?.textContent.trim() || null,
      id: new URL(location.href).searchParams.get("id"),
    }));
    await shot(page, "c1-competition-id");
    check(
      "C1",
      "/competitions?id=l_0ErfuF: no error; LaLiga's page; the address keeps its id",
      { drawn, errors: page.__errors },
      page.__errors.length === 0 && drawn.heading === "LaLiga" && drawn.id === "l_0ErfuF",
    );
    await page.context().close();
  }

  // ------------------------------------------------------------------ C2: its standings, in WebKit
  if (!hasWebkit)
    skip("C2", "/competitions?id=l_0ErfuF&view=classement in WebKit: no error; LaLiga, « Classement » pressed; address kept", webkitMissing);
  else {
    const page = await newPage("competition-view-webkit", { engine: "webkit" });
    await load(page, "/competitions?id=l_0ErfuF&view=classement", "h1.edition-name");
    const drawn = await page.evaluate(() => ({
      heading: document.querySelector("h1.edition-name")?.textContent.trim() || null,
      pressed: [...document.querySelectorAll('[aria-pressed="true"]')].map((b) => b.textContent.trim()),
      search: location.search,
    }));
    check(
      "C2",
      "/competitions?id=l_0ErfuF&view=classement in WebKit: no error; LaLiga, « Classement » pressed; address kept",
      { drawn, errors: page.__errors },
      page.__errors.length === 0 &&
        drawn.heading === "LaLiga" &&
        drawn.pressed.includes("Classement") &&
        /id=l_0ErfuF/.test(drawn.search) &&
        /view=classement/.test(drawn.search),
    );
    await page.context().close();
  }

  // ------------------------------------------------------------------ C3: no id, the page's own choice
  {
    const page = await newPage("competition-default");
    await load(page, "/competitions", "h1.edition-name");
    const heading = await page.evaluate(() => document.querySelector("h1.edition-name")?.textContent.trim() || null);
    check(
      "C3",
      "/competitions without an id: no error; a competition opens",
      { heading, errors: page.__errors },
      page.__errors.length === 0 && Boolean(heading),
    );
    await page.context().close();
  }

  // ------------------------------------------------------------------ P1: the clubs' ranking by its address
  {
    const runs = [];
    const p1Engines = hasWebkit ? ["chromium", "chromium", "chromium", "webkit"] : ["chromium", "chromium", "chromium"];
    if (!hasWebkit) skip("P1-webkit", "/power-ranking?tab=clubs, 1 load in WebKit: no error; « Clubs » pressed, the clubs' table shown", webkitMissing);
    for (const engine of p1Engines) {
      const page = await newPage("ranking-clubs", { engine });
      await load(page, "/power-ranking?tab=clubs", ".power-tabs");
      const head = await tableHead(page);
      runs.push({ engine, pressed: await pressed(page, ".power-tabs"), head: head.slice(0, 4), errors: page.__errors });
      if (runs.length === 1) await shot(page, "p1-ranking-clubs");
      await page.context().close();
    }
    check(
      "P1",
      `/power-ranking?tab=clubs, 3 loads in Chromium${hasWebkit ? " and 1 in WebKit" : ""}: no error; « Clubs » pressed, the clubs' table shown`,
      runs,
      runs.every((r) => r.errors.length === 0 && r.pressed === "Clubs" && r.head.includes("Pays")),
    );
  }

  // ------------------------------------------------------------------ P2: a position by its address
  {
    const page = await newPage("ranking-role");
    await load(page, "/power-ranking?role=goalkeeper", ".power-tabs");
    const drawn = await page.evaluate(() => ({
      bar: document.querySelector(".power-bar")?.textContent.replace(/\s+/g, " ").trim() || null,
      role: new URL(location.href).searchParams.get("role"),
    }));
    const tab = await pressed(page, ".power-tabs");
    check(
      "P2",
      "/power-ranking?role=goalkeeper: no error; « Joueurs » pressed, the position picker reads « Gardiens »; address kept",
      { tab, drawn, errors: page.__errors },
      page.__errors.length === 0 && tab === "Joueurs" && /Gardiens/.test(drawn.bar || "") && drawn.role === "goalkeeper",
    );
    await page.context().close();
  }

  // ------------------------------------------------------------------ P3: the ranking as served
  {
    const runs = [];
    for (let i = 0; i < 3; i++) {
      const page = await newPage("ranking");
      const html = await load(page, "/power-ranking", ".power-tabs");
      const served = await page.evaluate((html) => {
        const doc = new DOMParser().parseFromString(html, "text/html");
        return doc.querySelector('.power-tabs [aria-pressed="true"]')?.textContent.trim() || null;
      }, html);
      runs.push({ served, pressed: await pressed(page, ".power-tabs"), errors: page.__errors });
      await page.context().close();
    }
    defaultTab = runs[0].served;
    inputs.defaultTab = defaultTab;
    check(
      "P3",
      "/power-ranking, 3 loads: no error; the tab drawn is the one served (the default tab)",
      runs,
      runs.every((r) => r.errors.length === 0 && ["Joueurs", "Clubs"].includes(r.served) && r.pressed === r.served),
    );
  }

  // ------------------------------------------------------------------ P4: the tabs still work
  {
    const page = await newPage("ranking-tabs");
    await load(page, "/power-ranking?tab=clubs", ".power-tabs");
    const marker = await page.evaluate(() => (window.__sameDocument = Math.random()));
    const steps = [];
    for (const [label, wanted] of [
      ["Joueurs", "Joueur"],
      ["Clubs", "Pays"],
    ]) {
      await page.locator(".power-tabs button", { hasText: label }).first().click();
      await page.waitForTimeout(1500);
      steps.push({
        tapped: label,
        pressed: await pressed(page, ".power-tabs"),
        head: (await tableHead(page)).slice(0, 4),
        wanted,
        search: await page.evaluate(() => location.search),
      });
    }
    const sameDocument = (await page.evaluate(() => window.__sameDocument)) === marker;
    // The address names the tab, but for the default one (the tab /power-ranking draws, from P3).
    const holds = (step, key) =>
      step.tapped === defaultTab ? !/[?&]tab=/.test(step.search) : new RegExp(`[?&]tab=${key}(&|$)`).test(step.search);
    check(
      "P4",
      "on /power-ranking?tab=clubs, « Joueurs » shows the players, « Clubs » brings the clubs back; the address holds the tab, none for the default; no reload",
      { defaultTab, steps, sameDocument, errors: page.__errors },
      page.__errors.length === 0 &&
        sameDocument &&
        steps[0].pressed === "Joueurs" &&
        steps[0].head.includes("Joueur") &&
        holds(steps[0], "players") &&
        steps[1].pressed === "Clubs" &&
        steps[1].head.includes("Pays") &&
        holds(steps[1], "clubs"),
    );
    await page.context().close();
  }

  // ------------------------------------------------------------------ P5: the ranking's figures in other languages
  {
    const runs = [];
    for (const lang of ["en", "de"]) {
      const page = await newPage(`ranking-${lang}`, { lang });
      const html = await load(page, "/power-ranking", "main tbody tr");
      const figures = await page.evaluate((html) => {
        const read = (root) =>
          [...root.querySelectorAll("main .power-score, main tbody td")]
            .slice(0, 60)
            .map((el) => (el.textContent || "").replace(/\s+/g, " ").trim())
            .filter((text) => /\d/.test(text));
        return { served: read(new DOMParser().parseFromString(html, "text/html")), drawn: read(document) };
      }, html);
      const differences = figures.served
        .map((text, i) => (text === figures.drawn[i] ? null : { i, served: text, drawn: figures.drawn[i] ?? null }))
        .filter(Boolean);
      runs.push({
        lang,
        served: html.match(/<html[^>]*\blang="([^"]+)"/)?.[1] || null,
        figures: figures.served.length,
        sample: figures.served.slice(0, 4),
        differences: differences.slice(0, 4),
        errors: page.__errors,
      });
      await page.context().close();
    }
    check(
      "P5",
      "/power-ranking in en and de: no error; served figures = drawn figures",
      runs,
      runs.every((r) => r.served === r.lang && r.errors.length === 0 && r.figures > 0 && r.differences.length === 0),
    );
  }
} catch (error) {
  check("RUN", "the run completes", String(error).slice(0, 400), false);
} finally {
  check("X1", "no page error and no console error in the whole run (#418 included)", consoleLog, consoleLog.length === 0);
  for (const browser of Object.values(browsers)) await browser.close();
  const failed = results.filter((r) => r.status === "FAIL");
  const skipped = results.filter((r) => r.status === "SKIP");
  const judged = results.length - skipped.length;
  const summary = `${judged - failed.length}/${judged} checks passed${skipped.length ? `, ${skipped.length} skipped (${skipped.map((r) => r.id).join(", ")}: ${webkitMissing})` : ""}`;
  await writeFile(
    path.join(out, "evidence.json"),
    JSON.stringify(
      {
        test: "tests/e2e/directory-hydration.e2e.mjs",
        issue: "GH #443",
        ranAt: new Date().toISOString(),
        setup: {
          base,
          build: "next build && next start (production): a development server renders every request with its query",
          engines,
          viewport: "1280×900, fr-FR, Europe/Paris, dark; N3 and P5: language chosen (vega.lang cookie and stored copy) en / it / pt / ru / de",
          consent: "vega.consent.v1 stored (measurement off)",
        },
        inputs,
        rerun: `PLAYWRIGHT_CORE=<playwright-core> node tests/e2e/directory-hydration.e2e.mjs ${base} ${out}`,
        summary,
        results,
        console: consoleLog,
      },
      null,
      1,
    ),
  );
  console.log(`${summary} — ${out}`);
  process.exitCode = failed.length ? 1 : 0;
}
