// E2E — the phone's own sizes and controls (GitHub issue 422 / VI-219). The owner, on the phase-1 build:
// « c'est beaucoup trop gros [...] on est sur mobile, le fonctionnement change et l'écran aussi, on ne peut
// pas garder les mêmes tailles et mêmes boutons ». Direction validated on the before/after mock-up
// docs/maquettes/mobile-densite-avant-apres.png (« Valide, applique », 6 Dec 2026), which follows the
// detail pages of the approved prototype docs/maquettes/mobile-app-a-b.html (actions in the top bar,
// underlined tabs, compact rows). Written before the implementation.
//
// Failure modes and expected outcomes (French, dark theme; « phone » = 375 × 812, touch):
//  D1  Type scale: on a phone the text no longer steps up. :root --text-2xs … --text-lg are 11 · 12 · 13 ·
//      14 · 16 px (they were 12 · 13 · 14 · 15 · 17); on a desktop (1280 px) they stay 10 · 11 · 12 · 13 · 15.
//  D2  Titles: a page's h1 (/joueurs/, /clubs/) and a detail's name (club, player) are 22 px at most.
//  D3  Controls: the filter pills of /joueurs/ and of the home page (season, scope, segments, search field)
//      are 32 px tall at most.
//  D4  Home: a card of the week's matches is 100 px tall and 180 px wide at most, its team names 13 px at
//      most (it was 171 × 182, names on 44 px rows).
//  D5  Page tabs are underlined: on a club's and a player's page the chosen tab has no filled background
//      and a line under it; each tab is 38 px tall at most. The match page's tabs too.
//  D6  The players list is a list: the table fits the screen (nothing to scroll sideways in it), two
//      columns shown (the player, the chosen metric), a row 64 px tall at most. The player's column takes
//      most of the row (60 % at least; the metric is a number), and its « position · club » line is text
//      alone, without a crest (review of the first green run: crest kept, « FC Barcelona » cut to « FC … »).
//  D6b Active sorted metric stays visible (PR #435 Codex P2): selecting « Buteurs » shows the Buts column
//      (aria-sort descending); tapping the Buts column heading reverses its sort (aria-sort ascending)
//      and keeps Buts as the visible metric column instead of hiding it behind Score Vega.
//  D7  A detail's actions are in the top bar: on a club's page the top bar holds the bookmark (a toggle) and
//      the report link, the page's own copies are hidden; on a player's page bookmark, compare and report;
//      on a match's page bookmark and report. No search button in a detail's top bar. A tap on the top bar's
//      bookmark toggles it (aria-pressed), a second tap restores it.
//  D8  No « ← » link in a detail page (player, match): the top bar's back button replaces them (phase-1
//      defect: a more specific page rule kept them shown).
//  D9  Key figures: a club's hero figures and a player's key figures are 20 px at most.
//  D10 The match's scoreboard: each team's name 13 px at most, on two lines at most.
//  D11 Desktop (1280 px) unchanged: a club's bookmark and report in its hero, no top-bar actions, the
//      chosen tab filled (pill), the players table with more than three columns.
//  D12 A tab's root keeps search in the top bar and no page actions.
//  D13 Home, the match of the week (owner's screenshot of the green build, 6 Dec 2026: « wtf is this »): its
//      verdict (« X a dominé les occasions… ») and its « Détail du match » button sit inside the card's
//      gutters like the rest of the card (12 px at least from each side), the verdict with rounded corners
//      (10 px at least), 8 px at least between the verdict and the button, the button 38 px tall at most.
//  D14 Media size scale (PR #435 Codex P1, dashboard/frontend/AGENTS.md): compact crests on phone
//      (.home-crest-lg on Home and .scoreboard-team > .crest on Match) stay on the enumerated media scale
//      (16 · 20 · 24 · 28 · 32 · 40 · 48 · 64 · 96 px — specifically 40 px via --media-40, never 36 px).
//  X1  No page error and no console error.
//
// Run against a local front (NEXT_PUBLIC_API_ORIGIN = the public API) or a preview:
//   PLAYWRIGHT_CORE=<playwright-core> node tests/e2e/mobile-density.e2e.mjs <base url> <evidence dir>
// It writes evidence.json (setup, inputs, expected, actual, console) and screenshots; exit code 1 when a
// check fails.
import { createRequire } from "node:module";
import { mkdir, writeFile } from "node:fs/promises";
import { existsSync, readdirSync } from "node:fs";
import os from "node:os";
import path from "node:path";

const [base = "http://127.0.0.1:3000", out = path.join(os.tmpdir(), "mobile-density-e2e")] = process.argv.slice(2);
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

const ROUTES = {
  home: "/",
  players: "/joueurs/",
  clubs: "/clubs/",
  club: "/clubs/?id=t_41iFW3",
  player: "/joueurs/?id=p_2e0FPo",
  match: "/matchs/?id=m_4fVjJA",
};
const results = [];
const consoleLog = [];
const check = (id, expected, actual, pass) => {
  results.push({ id, expected, actual, pass: Boolean(pass) });
  console.log(`${pass ? "PASS" : "FAIL"} ${id} — ${expected}\n      ${JSON.stringify(actual)}`);
};

const { chromium } = playwright();
const browser = await chromium.launch();

async function newPage(name, { width = 375, height = 812 } = {}) {
  const phone = width <= 640;
  const context = await browser.newContext({
    viewport: { width, height },
    deviceScaleFactor: 2,
    isMobile: phone,
    hasTouch: phone,
    locale: "fr-FR",
    colorScheme: "dark",
  });
  const page = await context.newPage();
  await page.addInitScript(() =>
    localStorage.setItem("vega.consent.v1", JSON.stringify({ measurement: false, at: "2026-11-25T12:00:00Z" })),
  );
  page.on("pageerror", (e) => consoleLog.push(`${name} pageerror ${String(e).slice(0, 300)}`));
  page.on("console", (m) => {
    if (m.type() === "error") consoleLog.push(`${name} console ${m.text().slice(0, 300)}`);
  });
  return page;
}
async function open(page, route) {
  await page.goto(new URL(route, base).href, { waitUntil: "domcontentloaded" });
  await page.locator("#main").first().waitFor({ state: "attached", timeout: 30000 });
  await page.waitForLoadState("networkidle", { timeout: 20000 }).catch(() => {});
  await page.waitForTimeout(900);
}
const shot = (page, name) => page.screenshot({ path: path.join(out, `${name}.png`) }).catch(() => {});

/** Shared reads, run in the page. */
const READERS = `
  window.__shown = (el) => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const cs = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && cs.visibility !== "hidden" && cs.display !== "none" && cs.opacity !== "0";
  };
  window.__px = (el) => (el ? parseFloat(getComputedStyle(el).fontSize) : null);
  window.__alpha = (color) => {
    const m = color.match(/rgba?\\(([^)]+)\\)/);
    if (!m) return color === "transparent" ? 0 : 1;
    const parts = m[1].split(/[ ,/]+/).filter(Boolean);
    return parts.length > 3 ? parseFloat(parts[3]) : 1;
  };
`;
const prepare = (page) => page.evaluate(READERS);

/** The page tabs as drawn: the chosen one's fill and underline, each tab's height. */
const readTabs = (page, selector) =>
  page.evaluate((selector) => {
    const list = document.querySelector(selector);
    if (!list) return null;
    const tabs = [...list.querySelectorAll("button, [role=tab]")].filter((b) => window.__shown(b));
    const chosen = tabs.find((b) => b.getAttribute("aria-selected") === "true" || b.getAttribute("aria-pressed") === "true");
    const cs = chosen ? getComputedStyle(chosen) : null;
    const indicator = list.querySelector(".research-tabs-indicator");
    const ind = indicator && window.__shown(indicator) ? indicator.getBoundingClientRect() : null;
    return {
      count: tabs.length,
      heights: [...new Set(tabs.map((b) => Math.round(b.getBoundingClientRect().height)))],
      chosen: chosen?.textContent.trim().slice(0, 24) || null,
      fillAlpha: cs ? window.__alpha(cs.backgroundColor) : null,
      underline: cs
        ? /inset[^,]*-2px|-2px[^,]*inset|0px -2px/.test(cs.boxShadow) ||
          parseFloat(cs.borderBottomWidth) >= 2 ||
          Boolean(ind && ind.height <= 4 && ind.width > 8)
        : false,
      boxShadow: cs?.boxShadow || null,
    };
  }, selector);

/** The top bar's page actions and search, as drawn. */
const readTopActions = (page) =>
  page.evaluate(() => {
    const header = document.querySelector("header.topbar");
    const slot = header?.querySelector(".topbar-page-actions");
    const shownIn = (root) => (root ? [...root.querySelectorAll("a, button")].filter((e) => window.__shown(e)) : []);
    const items = shownIn(slot).map((e) => ({
      tag: e.tagName.toLowerCase(),
      name: e.getAttribute("aria-label") || e.textContent.trim(),
      pressed: e.getAttribute("aria-pressed"),
      href: e.getAttribute("href"),
      w: Math.round(e.getBoundingClientRect().width),
      h: Math.round(e.getBoundingClientRect().height),
    }));
    const main = document.querySelector("#main");
    const inPage = main
      ? [...main.querySelectorAll(".research-bookmark, .team-hero-report, .match-report-link, .research-toolbar a, .research-toolbar button")]
          .filter((e) => window.__shown(e))
          .map((e) => e.textContent.trim().slice(0, 20) || e.getAttribute("aria-label"))
      : [];
    return {
      items,
      bookmark: items.some((i) => i.pressed !== null && /favori/i.test(i.name)),
      report: items.some((i) => i.href && i.href.includes("/rapport")),
      compare: items.some((i) => /compar/i.test(i.name)),
      search: window.__shown(header?.querySelector(".topbar-search")),
      inPage,
    };
  });

const MEDIA_SCALE = new Set([16, 20, 24, 28, 32, 40, 48, 64, 96]);
let homeCrests = [];
try {
  // ---------------------------------------------------------------- D1 (phone and desktop)
  {
    const tokens = () =>
      page.evaluate(() =>
        ["--text-2xs", "--text-xs", "--text-sm", "--text-md", "--text-lg"].map((k) =>
          getComputedStyle(document.documentElement).getPropertyValue(k).trim(),
        ),
      );
    var page = await newPage("D1-phone");
    await open(page, ROUTES.clubs);
    const phone = await tokens();
    await page.context().close();
    page = await newPage("D1-desktop", { width: 1280, height: 900 });
    await open(page, ROUTES.clubs);
    const desktop = await tokens();
    await page.context().close();
    check(
      "D1",
      "phone --text-2xs…lg = 11 · 12 · 13 · 14 · 16 px; desktop 10 · 11 · 12 · 13 · 15 px",
      { phone, desktop },
      phone.join() === "11px,12px,13px,14px,16px" && desktop.join() === "10px,11px,12px,13px,15px",
    );
  }

  // ---------------------------------------------------------------- home: D3 (home), D4, D12
  {
    const page = await newPage("home");
    await open(page, ROUTES.home);
    await prepare(page);
    const home = await page.evaluate(() => {
      const ticks = [...document.querySelectorAll(".home-tick")].filter((e) => window.__shown(e)).slice(0, 4);
      const pills = [...document.querySelectorAll(".home-toolbar .home-settings-segment, .home-toolbar .filter-input-wrap")]
        .filter((e) => window.__shown(e))
        .map((e) => Math.round(e.getBoundingClientRect().height));
      return {
        ticks: ticks.map((t) => ({
          w: Math.round(t.getBoundingClientRect().width),
          h: Math.round(t.getBoundingClientRect().height),
          names: [...t.querySelectorAll(".home-tick-team span:not(.crest)")].map((s) => window.__px(s)),
        })),
        pills,
      };
    });
    await shot(page, "home-375");
    check(
      "D4",
      "home: a match card 100 px tall and 180 px wide at most, team names 13 px at most",
      home.ticks,
      home.ticks.length > 0 && home.ticks.every((t) => t.h <= 100 && t.w <= 180 && t.names.length && t.names.every((s) => s <= 13)),
    );
    const top = await readTopActions(page);
    check(
      "D12",
      "a tab's root: search in the top bar, no page actions",
      { search: top.search, items: top.items },
      top.search && top.items.length === 0,
    );
    check("D3-home", "home: the season and scope pills 32 px tall at most", home.pills, home.pills.length > 0 && home.pills.every((h) => h <= 32));
    const motw = await page.evaluate(() => {
      const card = document.querySelector(".home-motw");
      const verdict = card?.querySelector(".home-verdict");
      const fold = card ? [...card.children].find((c) => c.matches(".phone-fold-toggle")) : null;
      if (!card || !verdict || !fold) return { card: !!card, verdict: !!verdict, fold: !!fold };
      const c = card.getBoundingClientRect(), v = verdict.getBoundingClientRect(), f = fold.getBoundingClientRect();
      return {
        verdict: { inLeft: Math.round(v.left - c.left), inRight: Math.round(c.right - v.right), radius: parseFloat(getComputedStyle(verdict).borderTopLeftRadius) },
        fold: { inLeft: Math.round(f.left - c.left), inRight: Math.round(c.right - f.right), h: Math.round(f.height) },
        gap: Math.round(f.top - v.bottom),
      };
    });
    await page.locator(".home-motw").screenshot({ path: path.join(out, "home-motw-375.png") }).catch(() => {});
    check(
      "D13",
      "home, match of the week: verdict and « Détail du match » inside the card's gutters (≥ 12 px), verdict rounded (≥ 10 px), ≥ 8 px between them, the button ≤ 38 px tall",
      motw,
      !!motw.verdict && motw.verdict.inLeft >= 12 && motw.verdict.inRight >= 12 && motw.verdict.radius >= 10 &&
        motw.fold.inLeft >= 12 && motw.fold.inRight >= 12 && motw.fold.h <= 38 && motw.gap >= 8,
    );
    homeCrests = await page.evaluate(() =>
      [...document.querySelectorAll(".home-crest-lg")]
        .filter((e) => window.__shown(e))
        .map((e) => ({ w: Math.round(e.getBoundingClientRect().width), h: Math.round(e.getBoundingClientRect().height) })),
    );
    await page.context().close();
  }

  // ---------------------------------------------------------------- players list: D2, D3, D6
  {
    const page = await newPage("players");
    await open(page, ROUTES.players);
    await prepare(page);
    const list = await page.evaluate(() => {
      const h1 = document.querySelector("#main h1.page-title, #main h1");
      const pills = [...document.querySelectorAll("#main :is(.home-settings-segment, .section-segments a, .filter-input-wrap, .home-settings-search)")]
        .filter((e) => window.__shown(e))
        .map((e) => Math.round(e.getBoundingClientRect().height));
      const table = document.querySelector(".player-directory-table");
      const scroller = table?.closest(".table-scroll");
      const heads = table ? [...table.querySelectorAll("thead th")].filter((e) => window.__shown(e)).length : 0;
      const rows = table ? [...table.querySelectorAll("tbody tr")].filter((e) => window.__shown(e)).slice(0, 6) : [];
      return {
        h1: { text: h1?.textContent.trim(), px: window.__px(h1) },
        pills,
        sideways: scroller ? scroller.scrollWidth - scroller.clientWidth : null,
        tableWidth: table ? Math.round(table.getBoundingClientRect().width) : null,
        heads,
        rows: rows.map((r) => {
          const shown = [...r.children].filter((c) => window.__shown(c));
          const ctx = r.querySelector(".performance-context");
          return {
            h: Math.round(r.getBoundingClientRect().height),
            name: r.querySelector(".player-name")?.textContent.trim(),
            cells: shown.length,
            playerShare: shown.length ? +(shown[0].getBoundingClientRect().width / r.getBoundingClientRect().width).toFixed(2) : 0,
            ctxImages: ctx ? [...ctx.querySelectorAll("img, .crest, .national-flag")].filter((e) => window.__shown(e)).length : null,
          };
        }),
      };
    });
    await shot(page, "players-375");
    check("D2-players", "/joueurs/: h1 22 px at most", list.h1, list.h1.px !== null && list.h1.px <= 22);
    check("D3", "/joueurs/: filter pills, segments and search 32 px tall at most", list.pills, list.pills.length > 0 && list.pills.every((h) => h <= 32));
    check(
      "D6",
      "the players list fits the screen: nothing to scroll sideways, 2 columns, rows 64 px tall at most, the player's column 60 % of the row at least, no crest in its line",
      { sideways: list.sideways, tableWidth: list.tableWidth, heads: list.heads, rows: list.rows },
      list.sideways !== null && list.sideways <= 1 && list.heads === 2 && list.rows.length > 0 &&
        list.rows.every((r) => r.h <= 64 && r.name && r.cells === 2 && r.playerShare >= 0.6 && r.ctxImages === 0),
    );
    // D6b: selecting Buteurs ranking and tapping the Buts column heading keeps Buts visible as the active sorted metric.
    await page.locator("#player-ranking-filter").click();
    await page.waitForTimeout(300);
    await page.getByRole("button", { name: /^Buteurs$/i }).first().click();
    await page.waitForLoadState("networkidle", { timeout: 15000 }).catch(() => {});
    await page.locator(".player-directory-table thead th").filter({ hasText: /Buts/i }).first().waitFor({ state: "visible", timeout: 15000 });
    await page.waitForTimeout(300);
    const readVisibleMetricHead = () =>
      page.evaluate(() => {
        const ths = [...document.querySelectorAll(".player-directory-table thead th")].filter((e) => window.__shown(e));
        const metric = ths[1];
        return {
          count: ths.length,
          label: metric?.querySelector("button")?.textContent.replace(/[↑↓↕]/g, "").trim() || null,
          ariaSort: metric?.getAttribute("aria-sort") || null,
        };
      });
    const beforeReverse = await readVisibleMetricHead();
    await page.locator(".player-directory-table thead th").filter({ hasText: /Buts/i }).locator("button").first().click();
    await page.waitForFunction(
      () =>
        !/[?&]ranking=goals\b/.test(location.search) &&
        !document.querySelector("[data-page-loading]") &&
        document.querySelectorAll(".player-directory-table tbody tr").length > 0,
      null,
      { timeout: 20000 },
    );
    await page.waitForTimeout(200);
    const afterReverse = await readVisibleMetricHead();
    check(
      "D6b",
      "players list: selecting Buteurs and reversing the Buts sort keeps Buts visible (aria-sort ascending, 2 columns)",
      { beforeReverse, afterReverse },
      beforeReverse.count === 2 &&
        /Buts/i.test(beforeReverse.label || "") &&
        beforeReverse.ariaSort === "descending" &&
        afterReverse.count === 2 &&
        /Buts/i.test(afterReverse.label || "") &&
        afterReverse.ariaSort === "ascending",
    );
    await page.context().close();
  }

  // ---------------------------------------------------------------- club: D2, D5, D7, D9
  {
    const page = await newPage("club");
    await open(page, ROUTES.club);
    await prepare(page);
    const hero = await page.evaluate(() => {
      const name = document.querySelector(".team-hero h1, .team-hero [class*=name]");
      const figs = [...document.querySelectorAll(".team-hero .team-fig dd")].filter((e) => window.__shown(e)).map((e) => window.__px(e));
      return { name: { text: name?.textContent.trim().slice(0, 30), px: window.__px(name) }, figs };
    });
    check("D2-club", "club: its name 22 px at most", hero.name, hero.name.px !== null && hero.name.px <= 22);
    check("D9-club", "club: hero figures 20 px at most", hero.figs, hero.figs.length > 0 && hero.figs.every((s) => s <= 20));
    const tabs = await readTabs(page, "#main .research-tabs");
    check(
      "D5-club",
      "club: the chosen tab unfilled, underlined; tabs 38 px tall at most",
      tabs,
      tabs && tabs.fillAlpha === 0 && tabs.underline && tabs.heights.every((h) => h <= 38),
    );
    const top = await readTopActions(page);
    check(
      "D7-club",
      "club: bookmark and report in the top bar, no search there, none left in the page",
      top,
      top.bookmark && top.report && !top.search && top.inPage.length === 0,
    );
    // The top bar's bookmark works: a tap toggles it, a second restores it.
    const mark = page.locator("header.topbar .topbar-page-actions [aria-pressed]").first();
    let toggled = null;
    if (await mark.count()) {
      const before = await mark.getAttribute("aria-pressed");
      await mark.click();
      await page.waitForTimeout(400);
      const after = await mark.getAttribute("aria-pressed");
      await mark.click();
      await page.waitForTimeout(400);
      const restored = await mark.getAttribute("aria-pressed");
      toggled = { before, after, restored };
    }
    check(
      "D7-toggle",
      "club: a tap on the top bar's bookmark toggles it, a second tap restores it",
      toggled,
      toggled && toggled.before !== toggled.after && toggled.restored === toggled.before,
    );
    await shot(page, "club-375");
    await page.context().close();
  }

  // ---------------------------------------------------------------- player: D2, D5, D7, D8, D9
  {
    const page = await newPage("player");
    await open(page, ROUTES.player);
    await prepare(page);
    const p = await page.evaluate(() => {
      const name = document.querySelector("#main h1");
      const figs = [...document.querySelectorAll("#main [class*='_kpi'] > strong")].filter((e) => window.__shown(e)).map((e) => window.__px(e));
      return {
        name: { text: name?.textContent.trim().slice(0, 30), px: window.__px(name) },
        figs,
        back: window.__shown(document.querySelector("#main .player-back")),
      };
    });
    check("D2-player", "player: name 22 px at most", p.name, p.name.px !== null && p.name.px <= 22);
    check("D9-player", "player: key figures 20 px at most", p.figs, p.figs.length > 0 && p.figs.every((s) => s <= 20));
    check("D8-player", "player: no « ← Joueurs » link in the page", { back: p.back }, p.back === false);
    const tabs = await readTabs(page, "#main .research-tabs");
    check(
      "D5-player",
      "player: the chosen tab unfilled, underlined; tabs 38 px tall at most",
      tabs,
      tabs && tabs.fillAlpha === 0 && tabs.underline && tabs.heights.every((h) => h <= 38),
    );
    const top = await readTopActions(page);
    check(
      "D7-player",
      "player: bookmark, compare and report in the top bar, no search there, none left in the page",
      top,
      top.bookmark && top.compare && top.report && !top.search && top.inPage.length === 0,
    );
    await shot(page, "player-375");
    await page.context().close();
  }

  // ---------------------------------------------------------------- match: D5, D7, D8, D10
  {
    const page = await newPage("match");
    await open(page, ROUTES.match);
    await prepare(page);
    const m = await page.evaluate(() => ({
      back: window.__shown(document.querySelector("#main .match-head-back")),
      names: [...document.querySelectorAll(".scoreboard-team strong")].map((s) => {
        const cs = getComputedStyle(s);
        const line = parseFloat(cs.lineHeight) || parseFloat(cs.fontSize) * 1.3;
        return { text: s.textContent.trim(), px: parseFloat(cs.fontSize), lines: Math.round(s.getBoundingClientRect().height / line) };
      }),
      crests: [...document.querySelectorAll(".scoreboard-team > .crest")]
        .filter((e) => window.__shown(e))
        .map((e) => ({ w: Math.round(e.getBoundingClientRect().width), h: Math.round(e.getBoundingClientRect().height) })),
    }));
    check("D8-match", "match: no « ← Calendrier » link in the page", { back: m.back }, m.back === false);
    check(
      "D14",
      "compact crests (.home-crest-lg, .scoreboard-team > .crest) stay on the AGENTS.md media scale (16·20·24·28·32·40·48·64·96 px)",
      { homeCrests, matchCrests: m.crests },
      homeCrests.length > 0 &&
        m.crests.length === 2 &&
        [...homeCrests, ...m.crests].every((c) => c.w === c.h && MEDIA_SCALE.has(c.w)),
    );
    check(
      "D10",
      "match: each team's name 13 px at most, two lines at most",
      m.names,
      m.names.length === 2 && m.names.every((n) => n.px <= 13 && n.lines <= 2),
    );
    const tabs = await readTabs(page, "#main .match-view-tabs");
    check(
      "D5-match",
      "match: the chosen tab unfilled, underlined; tabs 38 px tall at most",
      tabs,
      tabs && tabs.fillAlpha === 0 && tabs.underline && tabs.heights.every((h) => h <= 38),
    );
    const top = await readTopActions(page);
    check(
      "D7-match",
      "match: bookmark and report in the top bar, no search there, none left in the page",
      top,
      top.bookmark && top.report && !top.search && top.inPage.length === 0,
    );
    await shot(page, "match-375");
    await page.context().close();
  }

  // ---------------------------------------------------------------- D11 desktop unchanged
  {
    const page = await newPage("desktop", { width: 1280, height: 900 });
    await open(page, ROUTES.club);
    await prepare(page);
    const club = await readTopActions(page);
    const tabs = await readTabs(page, "#main .research-tabs");
    await open(page, ROUTES.players);
    await prepare(page);
    const heads = await page.evaluate(
      () => [...document.querySelectorAll(".player-directory-table thead th")].filter((e) => window.__shown(e)).length,
    );
    await shot(page, "players-1280");
    check(
      "D11",
      "1280 px: bookmark and report in the club's hero, no top-bar actions, the chosen tab filled, the players table > 3 columns",
      { topItems: club.items, inPage: club.inPage, fill: tabs?.fillAlpha, heads },
      club.items.length === 0 && club.inPage.length >= 2 && tabs && tabs.fillAlpha > 0 && heads > 3,
    );
    await page.context().close();
  }
} catch (error) {
  check("RUN", "the run completes", String(error).slice(0, 400), false);
} finally {
  check("X1", "no page error and no console error", consoleLog, consoleLog.length === 0);
  await browser.close();
  const failed = results.filter((r) => !r.pass);
  await writeFile(
    path.join(out, "evidence.json"),
    JSON.stringify(
      {
        test: "tests/e2e/mobile-density.e2e.mjs",
        issue: "GH #422 / VI-219",
        ranAt: new Date().toISOString(),
        setup: { base, viewport: "375×812 (isMobile, touch, fr-FR, dark) and 1280×900", consent: "vega.consent.v1 stored (measurement off)", routes: ROUTES },
        rerun: `PLAYWRIGHT_CORE=<playwright-core> node tests/e2e/mobile-density.e2e.mjs ${base} ${out}`,
        summary: `${results.length - failed.length}/${results.length} checks passed`,
        results,
        console: consoleLog,
      },
      null,
      1,
    ),
  );
  console.log(`${results.length - failed.length}/${results.length} passed — ${out}`);
  process.exitCode = failed.length ? 1 : 0;
}
