// E2E — a competition's and a nation's own page, as a search engine and a visitor get them.
// Found in production on 10 December 2026: /competitions?… and /nations?id=… (371 of the sitemap's 1,084
// addresses) were all served the directory's page, title and canonical; and the sitemap named competitions by
// `?league=`, which the page does not read. Failure modes L1-L14: tests/seo-listing-pages.test.mjs;
// L15: P10 below.
//
// Two servers of one production build, as in tests/e2e/entity-hydration.e2e.mjs: `next start` (<base url>) and the
// same build as Vercel runs it (tests/e2e/support/vercel-mode-server.cjs, <vercel-mode url>). « Vercel's
// document » = the page loaded from <base url> with its document taken from the vercel-mode server at the proxy's
// internal path: Vercel renders a static page with that path, the browser with the public one, and a page that
// reads the path gets two answers (React #418, 9 December 2026).
//
// Expected outcomes (1280 × 900, Chromium; « served » = the HTML of the response, « drawn » = the page settled):
//  P1 A competition's page, Vercel's document, French: served title starts with its name, description holds it,
//     canonical is /competitions?id=<id>; the served HTML already holds its heading (h1.edition-name) and the
//     drawn heading is the same; no page error. The competition is one the directory does not open by itself.
//  P2 A nation's page, Vercel's document, French: the same with /nations?id=<id> and the nation's French name;
//     the served HTML is the nation's page (not the directory's heading) and the drawn heading names it.
//  P3 The same two pages from `next start` itself: same title, canonical and headings; no page error.
//  P4 A competition's page in English (cookie vega.lang=en): the English title, the same canonical, and no
//     French heading in the served HTML.
//  P5 A well-formed id the catalogue does not hold: the directory's title and canonical; no page error.
//  P6 The two directories, Vercel's document: their own title and canonical as before; no page error.
//  P7 /sitemap.xml: competitions by `?id=`, none by `?league=`. Sampled addresses (the first two, the last, and
//     two the season does not hold, opened through the cup index): each answers its own canonical and draws a
//     competition, never « Compétition inconnue », under the name its title gives (L16). A competition of the manifest the sitemap leaves out (the
//     page cannot open it) is served the directory's title and canonical (L9).
//  P8 A direct visit to the internal address /loc/fr/competitions/e/<id> ends on /competitions?id=<id>; one that
//     is not valid percent-encoding (…/e/%) ends on /competitions, not on a 500 (L14).
//  P9 From the nations' directory, a nation's link (a soft navigation) opens that nation; no page error.
//  P10 The server keeps a language's translation pack once any page of that language was rendered with it
//     (src/i18n/details-registry.js is one per process). Found on 10 December 2026: after a player's page in
//     English, an English competition page was rendered with the pack's headings while the browser, given no
//     pack, drew the French ones: React #418 on 3 pages of 5. Expected, after a player's page in English and
//     in German: a competition's page in that language holds no French heading in its served HTML, draws the
//     same headings as served, and raises no page error (L15).
//  P11 An address that also asks for an edition and a view keeps the directory's page (title, canonical), draws
//     the address it was asked, and reads no standings of the current season (L13).
//  P12 On a competition's own page, another competition reached in the page (history.pushState, as its picker
//     does): the tab's title and the canonical name the one shown; back, the document's own return.
//  P13 What the titles say, served in French unless noted: a league « Classement », a cup « Matchs et résultats »
//     and no « Classement » (L10), a shared name its country (L11), England in Spanish « Inglaterra » (L12).
//  P14 A team of the past (West Germany): titled by its own name in French and in English (L12), and its drawn
//     page holds no « NaN » (its header read the Elo history where a figure was expected: « Vega Elo NaN »,
//     seen on 10 December 2026 for every nation the season does not rank).
//  P15 After another competition was reached in the page (as P12), a link of the header to another section (a soft
//     navigation, the link hovered first as a visitor does) and Back, Back, Forward, Forward: the section's tab
//     title is its own, never the competition's, and <head> holds exactly one <title>. Found on 10 December 2026:
//     the page's head restored its served title after Next had put the next page's in place, so /matchs read
//     « Ligue 1 — … », or a second <title> stayed for the rest of the visit.
//  X1 No page error in the whole run. Console errors are kept in the evidence, not judged.
//
// Run (NEXT_PUBLIC_API_ORIGIN = the public API at build time):
//   node node_modules/next/dist/bin/next start frontend --hostname 127.0.0.1 --port 3420        (in dashboard/)
//   NODE_ENV=production node tests/e2e/support/vercel-mode-server.cjs dashboard 3421
//   PLAYWRIGHT_CORE=<playwright-core> node tests/e2e/listing-seo.e2e.mjs <base url> <vercel-mode url> <evidence dir>
// Inputs: LISTING_COMPETITION (an id; default: the manifest's first competition of the season whose name no other
// has and the directory does not open by itself), API_ORIGIN (default: the public API). The nation is Spain
// (t_486gYN, « Espagne »); the fixed samples of P12-P13 are named there.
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
const season = manifest.defaultSeason;
const seasonChunks = (id) => new Set((manifest.seasons?.find((item) => item.id === id)?.chunks || []).map((chunk) => chunk.leagueId));
const held = seasonChunks(season);
const sameName = (name) => catalogue.filter((c) => c.name === name).length;
const competition =
  catalogue.find((c) => c.id === process.env.LISTING_COMPETITION) ||
  catalogue.find((c) => held.has(c.id) && sameName(c.name) === 1 && c.name !== "Ligue 1") ||
  catalogue[0];
const nationId = "t_486gYN";
const nations = (await (await fetch(`${api}/api/nations?season=${encodeURIComponent(season)}`)).json())?.data?.nations || [];
const nation = nations.find((n) => n.id === nationId);
// An earlier edition of the competition (P11), and the fixed samples (P12, P13).
const olderEdition = (manifest.seasons || []).find((item) => item.id !== season && seasonChunks(item.id).has(competition?.id))?.id || null;
const SAMPLES = { league: "l_3FJFUl", cup: "l_v0000180", shared: "l_4WFCIZ" };
const sampleName = (id) => catalogue.find((c) => c.id === id)?.name || null;
const england = nations.find((n) => n.name === "England") || null;
const pastTeam = nations.find((n) => n.name === "West Germany") || null;
const FRENCH_HEADINGS = ["Joueur de la saison", "Équipe de la journée", "Prochains matchs", "Derniers résultats"];
const UNKNOWN = "Compétition inconnue";
const inputs = {
  competition: { id: competition?.id, name: competition?.name },
  nation: { id: nationId, name: nation?.name },
  season,
  olderEdition,
  samples: { ...Object.fromEntries(Object.entries(SAMPLES).map(([key, id]) => [key, { id, name: sampleName(id) }])), england: england?.id || null, pastTeam: pastTeam?.id || null },
};

const head = (html) => ({
  title: (html.match(/<title>([^<]*)<\/title>/) || [])[1]?.replace(/&amp;/g, "&") || null,
  canonical: ((html.match(/<link rel="canonical" href="([^"]*)"/) || [])[1] || "").replace(/&amp;/g, "&").replace(/^https?:\/\/[^/]+/, "") || null,
  description: (html.match(/<meta name="description" content="([^"]*)"/) || [])[1] || null,
  lang: (html.match(/<html[^>]*\blang="([a-z]{2})"/) || [])[1] || null,
  // The body as served: its h1s, whether it is a nation's page, the French headings it holds.
  h1: [...html.matchAll(/<h1[^>]*>([^<]*)/g)].map((m) => m[1].replace(/&amp;/g, "&").trim()),
  nationPage: /class="[^"]*\bnation-page\b/.test(html),
  french: FRENCH_HEADINGS.filter((text) => html.includes(`>${text}<`)),
});
const served = async (route, lang = "fr") => head(await (await fetch(base + route, { headers: { cookie: `vega.lang=${lang}` } })).text());

const browser = await chromium.launch();
const engine = browser.version();

const LOCALES = { fr: "fr-FR", en: "en-GB", de: "de-DE" };
async function newPage(name, lang = "fr") {
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 }, locale: LOCALES[lang] || "fr-FR", timezoneId: "Europe/Paris", colorScheme: "dark" });
  // A chosen language: its cookie and its stored copy, as the language menu writes them.
  await context.addCookies([{ name: "vega.lang", value: lang, url: base }]);
  const page = await context.newPage();
  await page.addInitScript((chosen) => {
    localStorage.setItem("statarena.language", chosen);
    localStorage.setItem("vega.consent.v1", JSON.stringify({ measurement: false, at: "2026-11-25T12:00:00Z" }));
  }, lang);
  page.__errors = [];
  page.__reads = [];
  page.on("request", (request) => {
    try {
      const url = new URL(request.url());
      if (url.pathname.startsWith("/api/")) page.__reads.push(url.pathname + url.search);
    } catch {}
  });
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

/** What the settled page shows (runs in the page). */
function drawnState({ names, unknown, french }) {
  const text = (node) => (node?.textContent || "").trim();
  return {
    names: names.filter((name) => document.body.innerText.includes(name)),
    address: location.pathname + location.search,
    h1: [...document.querySelectorAll("main h1")].map(text),
    nation: text(document.querySelector(".nation-page h1")) || null,
    unknown: document.body.innerText.includes(unknown),
    french: french.filter((heading) => [...document.querySelectorAll("h2")].some((node) => text(node) === heading)),
    title: document.title,
    canonical: (() => {
      const href = document.querySelector('link[rel="canonical"]')?.getAttribute("href");
      if (!href) return null;
      const url = new URL(href, location.href);
      return url.pathname + url.search;
    })(),
  };
}

/** One page: what was served, what is drawn, its page errors and its API reads. */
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
  const drawn = await page.evaluate(drawnState, { names, unknown: UNKNOWN, french: FRENCH_HEADINGS });
  if (shot) await page.screenshot({ path: path.join(out, `${name}.png`) });
  const run = { route, served: head(html), drawn, errors: page.__errors, reads: page.__reads };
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
  // The body: a competition's heading is in the served HTML and is the one drawn; a nation's page is served as
  // such (its skeleton, not the directory's heading) and names the nation once drawn.
  const competitionBody = (run, name) => run.served.h1.includes(name) && run.drawn.h1[0] === name && !run.drawn.unknown;
  const nationBody = (run, name) => run.served.nationPage && !run.served.h1.includes("Nations") && Boolean(run.drawn.nation?.includes(name));
  {
    const run = await visit("P1", competitionRoute, { asVercel: true, names: [competition.name], shot: true });
    check("P1", `A competition's page, Vercel's document: title « ${competition.name} — … », own description and canonical; its heading served and drawn; no page error`, run, own(run, competition.name, competitionRoute) && competitionBody(run, competition.name));
  }
  {
    const run = await visit("P2", nationRoute, { asVercel: true, names: ["Espagne"], shot: true });
    check("P2", "A nation's page, Vercel's document: title « Espagne — … », own description and canonical; served as the nation's page, drawn with its name; no page error", run, own(run, "Espagne", nationRoute) && nationBody(run, "Espagne"));
  }
  {
    const runs = [await visit("P3-competition", competitionRoute, { names: [competition.name] }), await visit("P3-nation", nationRoute, { names: ["Espagne"] })];
    check("P3", "The same two pages from next start: own title, canonical and headings; no page error", runs, own(runs[0], competition.name, competitionRoute) && competitionBody(runs[0], competition.name) && own(runs[1], "Espagne", nationRoute) && nationBody(runs[1], "Espagne"));
  }
  {
    const run = await visit("P4", competitionRoute, { asVercel: true, lang: "en", names: [competition.name] });
    check("P4", "A competition's page in English: the English title, the same canonical, no French heading served", run, run.errors.length === 0 && run.served.lang === "en" && / — (?:Standings, fixtures and results|Fixtures and results)$/.test(run.served.title?.replace(/ — [^—]*$/, "") || "") && run.served.title.startsWith(`${competition.name} — `) && run.served.canonical === competitionRoute && run.served.french.length === 0);
  }
  {
    const run = await visit("P5", "/competitions?id=l_000000", { asVercel: true });
    check("P5", "An id the catalogue does not hold: the directory's title and canonical; no page error", run, run.errors.length === 0 && run.served.title?.startsWith("Compétitions") && run.served.canonical === "/competitions");
  }
  {
    const runs = [await visit("P6-competitions", "/competitions", { asVercel: true }), await visit("P6-nations", "/nations", { asVercel: true })];
    check("P6", "The two directories, Vercel's document: their own title and canonical; no page error", runs, runs.every((run) => run.errors.length === 0) && runs[0].served.title?.startsWith("Compétitions") && runs[0].served.canonical === "/competitions" && runs[1].served.title?.startsWith("Nations") && runs[1].served.canonical === "/nations");
  }
  const xml = await (await fetch(`${base}/sitemap.xml`)).text();
  const locs = [...xml.matchAll(/<loc>([^<]*)<\/loc>/g)].map((m) => m[1].replace(/&amp;/g, "&"));
  const byId = locs.filter((u) => /\/competitions\?id=l_/.test(u));
  const listed = byId.map((u) => new URL(u).searchParams.get("id"));
  {
    const byLeague = locs.filter((u) => /league=/.test(u));
    const outOfSeason = listed.filter((id) => !held.has(id));
    const sample = [...new Set([...listed.slice(0, 2), ...outOfSeason.slice(0, 2), listed.at(-1)])].filter(Boolean);
    const sampled = [];
    for (const id of sample) {
      const route = `/competitions?id=${id}`;
      const run = await visit(`P7-${id}`, route, {});
      sampled.push({ route, inSeason: held.has(id), title: run.served.title, canonical: run.served.canonical, servedH1: run.served.h1, drawnH1: run.drawn.h1, unknown: run.drawn.unknown, errors: run.errors });
    }
    const leftOut = [];
    for (const item of catalogue.filter((c) => !listed.includes(c.id)).slice(0, 2)) {
      leftOut.push({ id: item.id, name: item.name, ...(await served(`/competitions?id=${item.id}`)) });
    }
    check(
      "P7",
      "The sitemap: competitions by ?id=, none by ?league=; sampled ones answer their own canonical and draw a competition; one it leaves out is served the directory's head",
      { addresses: locs.length, byId: byId.length, manifest: catalogue.length, outOfSeason: outOfSeason.length, byLeague: byLeague.length, sampled, leftOut: leftOut.map(({ id, name, title, canonical, h1 }) => ({ id, name, title, canonical, h1 })) },
      byId.length > 0 &&
        byLeague.length === 0 &&
        sampled.length >= Math.min(3, byId.length) &&
        sampled.every((item) => item.canonical === item.route && !item.unknown && item.errors.length === 0 && Boolean(item.drawnH1[0]) && item.drawnH1[0] !== "Compétitions" && /^ — | \(/.test(item.title?.slice(item.drawnH1[0].length, item.drawnH1[0].length + 3) || "") && Boolean(item.title?.startsWith(item.drawnH1[0]))) &&
        leftOut.every((item) => item.canonical === "/competitions" && item.title?.startsWith("Compétitions")),
    );
  }
  {
    const redirect = async (address) => {
      const response = await fetch(`${base}${address}`, { redirect: "manual" });
      const location = response.headers.get("location") || "";
      const to = location ? new URL(location, base) : null;
      return { address, status: response.status, path: to?.pathname.replace(/\/$/, "") || null, id: to?.searchParams.get("id") ?? null };
    };
    const runs = [await redirect(`/loc/fr/competitions/e/${competition.id}`), await redirect("/loc/fr/competitions/e/%"), await redirect("/loc/fr/nations/e/%E0%A4%A")];
    check("P8", "The internal address is sent back to the public one; a malformed one to its section, not a 500", runs, runs[0].status === 307 && runs[0].path === "/competitions" && runs[0].id === competition.id && runs[1].status === 307 && runs[1].path === "/competitions" && runs[1].id === null && runs[2].status === 307 && runs[2].path === "/nations" && runs[2].id === null);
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
  {
    // The premise: the French page of the sample league holds the headings the pack translates.
    const premise = await served(`/competitions?id=${SAMPLES.league}`);
    const player = locs.map((u) => new URL(u)).find((url) => /\/joueurs\/?$/.test(url.pathname) && /^p_/.test(url.searchParams.get("id") || ""));
    const playerRoute = player ? player.pathname + player.search : null;
    const leagues = [...new Set([SAMPLES.league, competition.id, ...listed.filter((id) => held.has(id)).slice(-2)])];
    const runs = [];
    for (const lang of ["en", "de"]) {
      // A player's page in the language first: it is rendered with the language's pack, which the server keeps.
      const seeded = playerRoute ? (await fetch(base + playerRoute, { headers: { cookie: `vega.lang=${lang}` } })).status : null;
      for (const id of leagues) {
        const run = await visit(`P10-${lang}-${id}`, `/competitions?id=${id}`, { lang });
        runs.push({ lang, id, playerPage: seeded, servedLang: run.served.lang, servedFrench: run.served.french, drawnFrench: run.drawn.french, errors: run.errors });
      }
    }
    check(
      "P10",
      "After a player's page in English and German, a competition's page in that language: no French heading served or drawn, no page error",
      { playerRoute, premiseFrenchHeadings: premise.french, runs },
      Boolean(playerRoute) && premise.french.length > 0 && runs.length === leagues.length * 2 && runs.every((run) => run.playerPage === 200 && run.servedLang === run.lang && run.servedFrench.length === 0 && run.drawnFrench.length === 0 && run.errors.length === 0),
    );
  }
  {
    const route = `/competitions?id=${competition.id}&edition=${encodeURIComponent(olderEdition || "")}&view=matchs`;
    const run = await visit("P11", route, { names: [competition.name], shot: true });
    const standings = run.reads.filter((read) => read.startsWith("/api/standings") && new URLSearchParams(read.split("?")[1] || "").get("season") === season);
    check(
      "P11",
      "An address that also asks for an edition and a view: the directory's page and head, the asked address drawn, no standings of the current season read",
      { route, olderEdition, served: run.served, drawn: run.drawn, currentSeasonStandings: standings, reads: run.reads.length, errors: run.errors },
      Boolean(olderEdition) && run.errors.length === 0 && run.served.title?.startsWith("Compétitions") && run.served.canonical === "/competitions" && run.served.h1.includes("Compétitions") && run.drawn.h1[0] === competition.name && standings.length === 0,
    );
  }
  {
    const other = { id: SAMPLES.league, name: sampleName(SAMPLES.league) };
    const page = await newPage("P12");
    const headOf = () => page.evaluate(drawnState, { names: [], unknown: UNKNOWN, french: [] });
    const shows = (name) => page.waitForFunction((text) => document.querySelector("main h1")?.textContent?.trim() === text, name, { timeout: 30000 }).catch(() => {});
    await page.goto(base + competitionRoute, { waitUntil: "load" });
    await shows(competition.name);
    await page.waitForTimeout(2000);
    const before = await headOf();
    // As the page's own picker does (CompetitionsPage, chooseCompetition): the address changes, no document is asked.
    await page.evaluate((next) => window.history.pushState(null, "", `/competitions/?id=${next}`), other.id);
    await shows(other.name);
    await page.waitForTimeout(1000);
    const after = await headOf();
    await page.screenshot({ path: path.join(out, "P12.png") });
    await page.goBack();
    await shows(competition.name);
    await page.waitForTimeout(1000);
    const back = await headOf();
    const pick = ({ title, canonical, h1, address }) => ({ title, canonical, h1, address });
    check(
      "P12",
      "Another competition reached in the page: the title and the canonical name the one shown; back, the document's own return",
      { before: pick(before), after: pick(after), back: pick(back), errors: page.__errors },
      page.__errors.length === 0 &&
        before.title.startsWith(`${competition.name} — `) &&
        before.canonical === competitionRoute &&
        after.h1[0] === other.name &&
        after.title.startsWith(`${other.name} — `) &&
        after.canonical === `/competitions?id=${other.id}` &&
        back.h1[0] === competition.name &&
        back.title === before.title &&
        back.canonical === before.canonical,
    );
    await page.context().close();
  }
  {
    const other = { id: SAMPLES.league, name: sampleName(SAMPLES.league) };
    const section = await served("/matchs");
    const page = await newPage("P15");
    const headNow = () =>
      page.evaluate(() => ({ title: document.title, titles: document.querySelectorAll("title").length, address: location.pathname + location.search }));
    const shows = (name) => page.waitForFunction((text) => document.querySelector("main h1")?.textContent?.trim() === text, name, { timeout: 30000 }).catch(() => {});
    const settle = () => page.waitForTimeout(1500);
    await page.goto(base + competitionRoute, { waitUntil: "load" });
    await shows(competition.name);
    await page.waitForTimeout(2000);
    await page.evaluate((next) => window.history.pushState(null, "", `/competitions/?id=${next}`), other.id);
    await shows(other.name);
    await settle();
    const link = page.locator("header.topbar a.nav-button[href^='/matchs']").first();
    await link.hover().catch(() => {});
    await page.waitForTimeout(1000);
    await link.click();
    await page.waitForURL((url) => url.pathname.replace(/\/$/, "") === "/matchs", { timeout: 30000 }).catch(() => {});
    await settle();
    const away = await headNow();
    await page.goBack();
    await settle();
    await page.goBack();
    await settle();
    await page.goForward();
    await settle();
    await page.goForward();
    await page.waitForURL((url) => url.pathname.replace(/\/$/, "") === "/matchs", { timeout: 30000 }).catch(() => {});
    await settle();
    const again = await headNow();
    await page.screenshot({ path: path.join(out, "P15.png") });
    check(
      "P15",
      "Leaving a competition's page for another section after another competition was shown: the section's own tab title, one <title>, also after Back, Back, Forward, Forward",
      { sectionTitle: section.title, away, again, errors: page.__errors },
      Boolean(section.title) &&
        page.__errors.length === 0 &&
        away.address.startsWith("/matchs") &&
        away.title === section.title &&
        away.titles === 1 &&
        again.address.startsWith("/matchs") &&
        again.title === section.title &&
        again.titles === 1,
    );
    await page.context().close();
  }
  {
    const league = await served(`/competitions?id=${SAMPLES.league}`);
    const cup = await served(`/competitions?id=${SAMPLES.cup}`);
    const shared = await served(`/competitions?id=${SAMPLES.shared}`);
    const englandEs = england ? await served(`/nations?id=${england.id}`, "es") : null;
    const brief = (run) => (run ? { title: run.title, description: run.description, canonical: run.canonical } : null);
    check(
      "P13",
      "The titles say what the page shows: a league « Classement », a cup « Matchs et résultats » without it, a shared name its country, England in Spanish",
      { league: brief(league), cup: brief(cup), shared: brief(shared), englandEs: brief(englandEs) },
      Boolean(league.title?.includes("Classement")) &&
        Boolean(cup.title?.includes("Matchs et résultats")) &&
        !/classement|clubs/i.test(`${cup.title} ${cup.description}`) &&
        Boolean(shared.title?.startsWith(`${sampleName(SAMPLES.shared)} (Angleterre) — `)) &&
        Boolean(englandEs?.title?.startsWith("Inglaterra — ")),
    );
  }
  {
    const route = pastTeam ? `/nations?id=${pastTeam.id}` : null;
    const run = route ? await visit("P14", route, { names: ["Allemagne de l’Ouest"], shot: true }) : null;
    const english = route ? await served(route, "en") : null;
    const page = route ? await newPage("P14-text") : null;
    let text = "";
    if (page) {
      await page.goto(base + route, { waitUntil: "load" });
      await page.locator(".nation-page h1").first().waitFor({ state: "visible", timeout: 30000 }).catch(() => {});
      await page.waitForTimeout(2500);
      text = await page.locator(".nation-page").first().innerText().catch(() => "");
      await page.context().close();
    }
    const nan = text.split("\n").filter((line) => /\bNaN\b/.test(line));
    check(
      "P14",
      "A team of the past: its own name in the French and the English title; no « NaN » on its drawn page",
      { route, french: run?.served.title || null, english: english?.title || null, drawn: run?.drawn.nation || null, textLength: text.length, nan, errors: run?.errors || [] },
      Boolean(route) && run.errors.length === 0 && Boolean(run.served.title?.startsWith("Allemagne de l’Ouest — ")) && Boolean(english.title?.startsWith("West Germany — ")) && text.length > 200 && nan.length === 0,
    );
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
          viewport: "1280×900, fr-FR, Europe/Paris, dark; language chosen (vega.lang cookie and stored copy) fr; P4 and P10: en-GB / de-DE, language en / de",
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
