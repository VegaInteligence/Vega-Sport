// E2E — Phase 3 mobile detail pages: grand full-bleed headers with team tint and unified sticky opaque
// underlined tabs across Match, Club, Player, Competition, and Nation (GH #457 / VI-233).
// Written RED BEFORE implementing Phase 3 code (AGENTS.md).
// Scope: <= 640 px only; desktop (>= 641 px) must remain unchanged.
//
// Failure modes & expected outcomes (375x812 dark/light, 320x690 narrow, 1280x900 desktop):
//  P3-M1  Match (/matchs/?id=m_4fVjJA, 375 px): matchday carousel (.thread) hidden while round picker button
//         remains usable; compact .match-kpis strip (<= 96 px) brings .match-view-tabs up to y <= 400 px;
//         "Domicile"/"Extérieur" boilerplate hidden on phone.
//  P3-M2  Match scrolled (375 px): .match-view-tabs sticks at top bar bottom with opaque background (alpha >= 0.95);
//         condensed topbar title includes the numeric score ("1–5" / "1-5").
//  P3-C1  Club (/clubs/?id=t_41iFW3, 375 px & scrolled): full-bleed .team-hero (width >= 373, borderRadius 0,
//         keeps team-color radial-gradient tint, height <= 330 px), square form marks (borderRadius <= 4 px),
//         .research-tabs sticks under top bar with opaque background on scroll.
//  P3-P1  Player (/joueurs/?id=p_2e0FPo, 375 px & scrolled): identity/portrait (64x64 on AGENTS.md scale) sits
//         above filter controls; no clipped filter text; .research-tabs sticks under top bar with opaque background;
//         desktop floating strip stays hidden; condensed topbar title fits "Lamine Yamal" without truncation.
//  P3-K1  Competition (/competitions/?id=l_0bfbkO & l_0ErfuF, 375 px & scrolled): season label "2026/2027" is not
//         truncated; view switcher renders as sticky opaque underlined tabs (borderRadius 0) under top bar on scroll.
//  P3-N1  Nation (/nations/?id=t_486gYN, 375 px light & scrolled): full-bleed .team-hero (width >= 373, borderRadius 0,
//         keeps team-color radial-gradient tint, height <= 340 px), square form marks, .research-tabs sticky & opaque.
//  P3-S1  Zero horizontal overflow at 375 px and 320 px across all 5 detail pages; hero crests/logos/portraits stay
//         on the AGENTS.md media scale (16·20·24·28·32·40·48·64·96 px).
//  P3-D1  Desktop (1280x900) unchanged: Match keeps .thread visible; Club keeps rounded card .team-hero and pill
//         .research-tabs; Competition keeps pill .segmented-control; Player keeps .player-top above identity.
//  P3-X1  Zero uncaught page errors throughout the run.
import { createRequire } from "node:module";
import { mkdir, writeFile } from "node:fs/promises";
import { existsSync, readdirSync } from "node:fs";
import os from "node:os";
import path from "node:path";

const [base = "http://127.0.0.1:3000", out = path.join(os.tmpdir(), "mobile-detail-pages-e2e")] = process.argv.slice(2);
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

const MEDIA_SCALE = new Set([16, 20, 24, 28, 32, 40, 48, 64, 96]);
const results = [];
const pageErrors = [];
const check = (id, expected, actual, pass) => {
  results.push({ id, expected, actual, pass: Boolean(pass) });
  console.log(`${pass ? "PASS" : "FAIL"} ${id} — ${expected}\n      ${JSON.stringify(actual).slice(0, 900)}`);
};

const { chromium } = playwright();
const browser = await chromium.launch();

async function newPage(name, { width = 375, height = 812, theme = "dark" } = {}) {
  const phone = width <= 640;
  const ctx = await browser.newContext({
    viewport: { width, height },
    deviceScaleFactor: 2,
    isMobile: phone,
    hasTouch: phone,
    locale: "fr-FR",
    colorScheme: theme,
  });
  await ctx.addInitScript((th) => {
    localStorage.setItem("vega.consent.v1", JSON.stringify({ measurement: false, at: "2026-12-06T12:00:00Z" }));
    localStorage.setItem("vega.theme", th);
  }, theme);
  const page = await ctx.newPage();
  page.on("pageerror", (e) => pageErrors.push(`${name}: ${String(e).slice(0, 260)}`));
  return page;
}

const HELPERS = `(() => {
  window.__alpha = (bg) => {
    if (!bg || bg === "transparent" || bg === "none") return 0;
    const m = bg.match(/rgba?\\(\\s*\\d+\\s*,\\s*\\d+\\s*,\\s*\\d+(?:\\s*,\\s*([\\d.]+))?\\s*\\)/);
    if (!m) return 0;
    return m[1] === undefined ? 1 : Number(m[1]);
  };
  window.__shown = (el) => {
    if (!el) return false;
    const cs = getComputedStyle(el);
    if (cs.display === "none" || cs.visibility === "hidden" || Number(cs.opacity) === 0) return false;
    const r = el.getBoundingClientRect();
    return r.width > 0.5 && r.height > 0.5;
  };
  window.__rect = (el) => {
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return { top: Math.round(r.top), bottom: Math.round(r.bottom), left: Math.round(r.left), right: Math.round(r.right), width: Math.round(r.width), height: Math.round(r.height) };
  };
})()`;

async function open(page, route, ready) {
  await page.goto(new URL(route, base).href, { waitUntil: "load" });
  if (ready) await page.locator(ready).first().waitFor({ state: "attached", timeout: 30000 });
  await page.waitForTimeout(1600);
  await page.evaluate(HELPERS);
}

async function scrollToY(page, y) {
  await page.evaluate((top) => window.scrollTo(0, top), y);
  await page.waitForTimeout(450);
}

const shot = (page, name) => page.screenshot({ path: path.join(out, `${name}.png`) }).catch(() => {});

const overflows = {};
const mediaAudit = {};

try {
  // ------------------------------------------------------------------ Match (375 px dark)
  {
    const page = await newPage("match-375");
    await open(page, "/matchs/?id=m_4fVjJA", ".match-scoreboard");
    await shot(page, "match-375-top");
    const topState = await page.evaluate(() => {
      const thread = document.querySelector("[class*='MatchNav_thread'], [class*='thread']");
      const pickerBtn = document.querySelector("[class*='MatchNav_center'], button[class*='center']");
      const kpis = document.querySelector(".match-kpis");
      const tabs = document.querySelector(".match-view-tabs");
      const teamSpans = [...document.querySelectorAll(".scoreboard-team span:not(.crest):not(.image-fallback)")].map((s) => (s.innerText || "").replace(/\s+/g, " ").trim());
      const crests = [...document.querySelectorAll(".scoreboard-team > .crest")].map((el) => ({
        w: Math.round(el.getBoundingClientRect().width),
        h: Math.round(el.getBoundingClientRect().height),
      }));
      return {
        threadShown: window.__shown(thread),
        pickerShown: window.__shown(pickerBtn),
        kpis: window.__rect(kpis),
        tabs: window.__rect(tabs),
        teamSpans,
        crests,
        overflow: document.documentElement.scrollWidth,
      };
    });
    overflows["match-375"] = topState.overflow;
    mediaAudit.match = topState.crests;

    await scrollToY(page, 620);
    await shot(page, "match-375-scrolled");
    const scrolled = await page.evaluate(() => {
      const bar = document.querySelector("header.topbar");
      const tabs = document.querySelector(".match-view-tabs");
      const titleEl = document.querySelector("header.topbar .topbar-title");
      const csTabs = tabs ? getComputedStyle(tabs) : null;
      const csTitle = titleEl ? getComputedStyle(titleEl) : null;
      return {
        bar: window.__rect(bar),
        tabs: window.__rect(tabs),
        tabsPos: csTabs?.position || null,
        tabsBg: csTabs?.backgroundColor || null,
        tabsAlpha: window.__alpha(csTabs?.backgroundColor),
        title: titleEl?.textContent.trim() || "",
        titleOpacity: csTitle ? Number(csTitle.opacity) : 0,
      };
    });

    const venueNoise = topState.teamSpans.some((s) => /\b(Domicile|Extérieur|Home|Away)\b/i.test(s));
    check(
      "P3-M1",
      "Match 375 px: .thread hidden, round picker shown, compact KPIs <= 96 px, tabs y <= 400 px, no Domicile/Extérieur noise",
      { threadShown: topState.threadShown, pickerShown: topState.pickerShown, kpisH: topState.kpis?.height, tabsTop: topState.tabs?.top, teamSpans: topState.teamSpans },
      !topState.threadShown &&
        topState.pickerShown &&
        Boolean(topState.kpis && topState.kpis.height <= 96) &&
        Boolean(topState.tabs && topState.tabs.top <= 400) &&
        !venueNoise,
    );
    check(
      "P3-M2",
      "Match scrolled: .match-view-tabs sticky & opaque (alpha >= 0.95) under topbar; topbar title shows score",
      scrolled,
      scrolled.tabsPos === "sticky" &&
        scrolled.bar &&
        scrolled.tabs &&
        scrolled.tabs.top >= scrolled.bar.bottom - 2 &&
        scrolled.tabs.top <= scrolled.bar.bottom + 6 &&
        scrolled.tabsAlpha >= 0.95 &&
        scrolled.titleOpacity >= 0.9 &&
        /\d+\s*[–-]\s*\d+/.test(scrolled.title),
    );
    // P3-M2b (PR #465 Codex P2): updating data-phone-title (e.g. a live goal) while scrolled below the scoreboard
    // refreshes the condensed topbar title immediately without requiring another scroll event.
    const nextLiveTitle = scrolled.title.replace(/(\d+)(\s*[–-]\s*\d+)/, (_, a, rest) => `${Number(a) + 1}${rest}`);
    await page.evaluate((next) => {
      const h1 = document.querySelector("#main h1");
      if (h1) h1.dataset.phoneTitle = next;
    }, nextLiveTitle);
    await page.waitForTimeout(250);
    const liveTitle = await page.evaluate(() => document.querySelector("header.topbar .topbar-title")?.textContent.trim() || "");
    check(
      "P3-M2b",
      "Match scrolled: live data-phone-title update refreshes topbar title without scrolling",
      { before: scrolled.title, expected: nextLiveTitle, actual: liveTitle },
      Boolean(nextLiveTitle) && nextLiveTitle !== scrolled.title && liveTitle === nextLiveTitle,
    );
    await page.context().close();
  }

  // ------------------------------------------------------------------ Club (375 px dark)
  {
    const page = await newPage("club-375");
    await open(page, "/clubs/?id=t_41iFW3", ".research-tabs");
    await shot(page, "club-375-top");
    const topState = await page.evaluate(() => {
      const hero = document.querySelector(".team-hero");
      const csHero = hero ? getComputedStyle(hero) : null;
      const crest = document.querySelector(".team-hero-mark > *");
      const marks = [...document.querySelectorAll(".team-fig-form b, .team-fig-form span[data-r], .team-fig-form [class*='dot'], .team-fig-form [class*='mark'], .team-fig-form [class*='form'] > *")]
        .filter((el) => window.__shown(el) && el.textContent.trim().length === 1)
        .slice(0, 5)
        .map((el) => ({ text: el.textContent.trim(), r: parseFloat(getComputedStyle(el).borderRadius) || 0 }));
      return {
        hero: window.__rect(hero),
        radius: csHero ? parseFloat(csHero.borderRadius) || 0 : -1,
        bgImg: csHero?.backgroundImage || "",
        crest: crest ? { w: Math.round(crest.getBoundingClientRect().width), h: Math.round(crest.getBoundingClientRect().height) } : null,
        marks,
        overflow: document.documentElement.scrollWidth,
      };
    });
    overflows["club-375"] = topState.overflow;
    mediaAudit.club = topState.crest ? [topState.crest] : [];

    await scrollToY(page, 620);
    await shot(page, "club-375-scrolled");
    const scrolled = await page.evaluate(() => {
      const bar = document.querySelector("header.topbar");
      const tabs = document.querySelector(".research-tabs");
      const csTabs = tabs ? getComputedStyle(tabs) : null;
      const titleEl = document.querySelector("header.topbar .topbar-title");
      return {
        bar: window.__rect(bar),
        tabs: window.__rect(tabs),
        tabsPos: csTabs?.position || null,
        tabsBg: csTabs?.backgroundColor || null,
        tabsAlpha: window.__alpha(csTabs?.backgroundColor),
        title: titleEl?.textContent.trim() || "",
      };
    });

    check(
      "P3-C1",
      "Club 375 px: full-bleed .team-hero (width >= 373, radius 0, keeps radial-gradient tint, height <= 330 px), square form marks (<= 4 px), sticky opaque .research-tabs",
      { hero: topState.hero, radius: topState.radius, hasTint: /radial-gradient/.test(topState.bgImg), marks: topState.marks, scrolled },
      Boolean(topState.hero && topState.hero.width >= 373 && topState.hero.height <= 330) &&
        topState.radius === 0 &&
        /radial-gradient/.test(topState.bgImg) &&
        topState.marks.length >= 3 &&
        topState.marks.every((m) => m.r <= 4) &&
        scrolled.tabsPos === "sticky" &&
        scrolled.bar &&
        scrolled.tabs &&
        scrolled.tabs.top >= scrolled.bar.bottom - 2 &&
        scrolled.tabs.top <= scrolled.bar.bottom + 6 &&
        scrolled.tabsAlpha >= 0.95,
    );
    await page.context().close();
  }

  // ------------------------------------------------------------------ Player (375 px dark)
  {
    const page = await newPage("player-375");
    await open(page, "/joueurs/?id=p_2e0FPo", ".player-profile-name");
    await shot(page, "player-375-top");
    const topState = await page.evaluate(() => {
      const name = document.querySelector(".player-profile-name");
      const topBar = document.querySelector(".player-top");
      const portrait = document.querySelector(".season-player-portrait");
      const pills = [...document.querySelectorAll(".player-top .home-settings-segment, .player-top select, .player-top button")]
        .filter((el) => window.__shown(el))
        .map((el) => ({ text: el.textContent.replace(/\s+/g, " ").trim(), sw: el.scrollWidth, cw: el.clientWidth, right: Math.round(el.getBoundingClientRect().right) }));
      return {
        name: window.__rect(name),
        topBar: window.__rect(topBar),
        portrait: portrait ? { w: Math.round(portrait.getBoundingClientRect().width), h: Math.round(portrait.getBoundingClientRect().height) } : null,
        pills,
        overflow: document.documentElement.scrollWidth,
      };
    });
    overflows["player-375"] = topState.overflow;
    mediaAudit.player = topState.portrait ? [topState.portrait] : [];

    await scrollToY(page, 620);
    await shot(page, "player-375-scrolled");
    const scrolled = await page.evaluate(() => {
      const bar = document.querySelector("header.topbar");
      const tabs = document.querySelector(".research-tabs");
      const csTabs = tabs ? getComputedStyle(tabs) : null;
      const floating = document.querySelector("[class*='PlayerScout_floating'], [class*='floating']");
      const titleEl = document.querySelector("header.topbar .topbar-title");
      return {
        bar: window.__rect(bar),
        tabs: window.__rect(tabs),
        tabsPos: csTabs?.position || null,
        tabsBg: csTabs?.backgroundColor || null,
        tabsAlpha: window.__alpha(csTabs?.backgroundColor),
        floatingShown: window.__shown(floating),
        title: titleEl?.textContent.trim() || "",
        titleClipped: titleEl ? titleEl.scrollWidth > titleEl.clientWidth + 1 : true,
      };
    });

    const clippedPills = topState.pills.filter((p) => p.right > 375 || p.sw > p.cw + 2);
    check(
      "P3-P1",
      "Player 375 px: identity above filters, no clipped filters, 64x64 portrait, sticky opaque tabs, floating bar hidden, full topbar title",
      { nameTop: topState.name?.top, filtersTop: topState.topBar?.top, portrait: topState.portrait, clippedPills, scrolled },
      Boolean(topState.name && topState.topBar && topState.name.top < topState.topBar.top) &&
        clippedPills.length === 0 &&
        Boolean(topState.portrait && topState.portrait.w === 64 && topState.portrait.h === 64) &&
        scrolled.tabsPos === "sticky" &&
        scrolled.bar &&
        scrolled.tabs &&
        scrolled.tabs.top >= scrolled.bar.bottom - 2 &&
        scrolled.tabs.top <= scrolled.bar.bottom + 6 &&
        scrolled.tabsAlpha >= 0.95 &&
        !scrolled.floatingShown &&
        scrolled.title === "Lamine Yamal" &&
        !scrolled.titleClipped,
    );
    await page.context().close();
  }

  // ------------------------------------------------------------------ Competition Cup (375 px dark)
  {
    const page = await newPage("comp-cup-375");
    await open(page, "/competitions/?id=l_0bfbkO", "h1.edition-name");
    await shot(page, "comp-cup-375-top");
    const topState = await page.evaluate(() => {
      const seasonBtn = document.querySelector(".edition-bar .home-settings-segment");
      const seasonSpan = seasonBtn?.querySelector("span") || seasonBtn;
      const logo = document.querySelector(".edition-head--page .edition-logo");
      return {
        season: seasonBtn ? { text: seasonBtn.textContent.replace(/\s+/g, " ").trim(), sw: seasonSpan.scrollWidth, cw: seasonSpan.clientWidth } : null,
        logo: logo ? { w: Math.round(logo.getBoundingClientRect().width), h: Math.round(logo.getBoundingClientRect().height) } : null,
        overflow: document.documentElement.scrollWidth,
      };
    });
    overflows["comp-375"] = topState.overflow;
    mediaAudit.competition = topState.logo ? [topState.logo] : [];

    await scrollToY(page, 620);
    await shot(page, "comp-cup-375-scrolled");
    const scrolled = await page.evaluate(() => {
      const bar = document.querySelector("header.topbar");
      const tools = document.querySelector(".edition-head--page .edition-tools");
      const seg = document.querySelector(".edition-head--page .segmented-control");
      const activeBtn = seg?.querySelector('button[aria-pressed="true"]');
      const stickyEl = tools && getComputedStyle(tools).position === "sticky" ? tools : seg;
      const csSticky = stickyEl ? getComputedStyle(stickyEl) : null;
      const csSeg = seg ? getComputedStyle(seg) : null;
      const csActive = activeBtn ? getComputedStyle(activeBtn) : null;
      return {
        bar: window.__rect(bar),
        stickyRect: window.__rect(stickyEl),
        stickyPos: csSticky?.position || null,
        stickyAlpha: window.__alpha(csSticky?.backgroundColor),
        segRadius: csSeg ? parseFloat(csSeg.borderRadius) || 0 : -1,
        activeBgAlpha: window.__alpha(csActive?.backgroundColor),
        activeShadow: csActive?.boxShadow || "",
      };
    });

    check(
      "P3-K1",
      "Competition 375 px: season 2026/2027 not truncated; views render as sticky opaque underlined tabs (radius 0, no pill fill)",
      { season: topState.season, scrolled },
      Boolean(topState.season && /2026\/2027/.test(topState.season.text) && topState.season.sw <= topState.season.cw + 2) &&
        scrolled.stickyPos === "sticky" &&
        scrolled.bar &&
        scrolled.stickyRect &&
        scrolled.stickyRect.top >= scrolled.bar.bottom - 2 &&
        scrolled.stickyRect.top <= scrolled.bar.bottom + 6 &&
        scrolled.stickyAlpha >= 0.95 &&
        scrolled.segRadius === 0 &&
        scrolled.activeBgAlpha === 0,
    );
    await page.context().close();
  }

  // ------------------------------------------------------------------ Nation (375 px light)
  {
    const page = await newPage("nation-375-light", { theme: "light" });
    await open(page, "/nations/?id=t_486gYN", ".team-hero-name");
    await shot(page, "nation-375-light-top");
    const topState = await page.evaluate(() => {
      const hero = document.querySelector(".team-hero");
      const csHero = hero ? getComputedStyle(hero) : null;
      const crest = document.querySelector(".team-hero-mark > *");
      const marks = [...document.querySelectorAll(".team-fig-form b, .team-fig-form span[data-r], .team-fig-form [class*='dot'], .team-fig-form [class*='mark'], .team-fig-form [class*='form'] > *")]
        .filter((el) => window.__shown(el) && el.textContent.trim().length === 1)
        .slice(0, 6)
        .map((el) => ({ text: el.textContent.trim(), r: parseFloat(getComputedStyle(el).borderRadius) || 0 }));
      return {
        hero: window.__rect(hero),
        radius: csHero ? parseFloat(csHero.borderRadius) || 0 : -1,
        bgImg: csHero?.backgroundImage || "",
        crest: crest ? { w: Math.round(crest.getBoundingClientRect().width), h: Math.round(crest.getBoundingClientRect().height) } : null,
        marks,
        overflow: document.documentElement.scrollWidth,
      };
    });
    overflows["nation-375"] = topState.overflow;
    mediaAudit.nation = topState.crest ? [topState.crest] : [];

    await scrollToY(page, 620);
    await shot(page, "nation-375-light-scrolled");
    const scrolled = await page.evaluate(() => {
      const bar = document.querySelector("header.topbar");
      const tabs = document.querySelector(".research-tabs");
      const csTabs = tabs ? getComputedStyle(tabs) : null;
      return {
        bar: window.__rect(bar),
        tabs: window.__rect(tabs),
        tabsPos: csTabs?.position || null,
        tabsBg: csTabs?.backgroundColor || null,
        tabsAlpha: window.__alpha(csTabs?.backgroundColor),
      };
    });

    check(
      "P3-N1",
      "Nation 375 px light: full-bleed .team-hero (width >= 373, radius 0, keeps radial-gradient tint, height <= 340 px), square form marks, sticky opaque .research-tabs",
      { hero: topState.hero, radius: topState.radius, hasTint: /radial-gradient/.test(topState.bgImg), marks: topState.marks, scrolled },
      Boolean(topState.hero && topState.hero.width >= 373 && topState.hero.height <= 340) &&
        topState.radius === 0 &&
        /radial-gradient/.test(topState.bgImg) &&
        topState.marks.length >= 3 &&
        topState.marks.every((m) => m.r <= 4) &&
        scrolled.tabsPos === "sticky" &&
        scrolled.bar &&
        scrolled.tabs &&
        scrolled.tabs.top >= scrolled.bar.bottom - 2 &&
        scrolled.tabs.top <= scrolled.bar.bottom + 6 &&
        scrolled.tabsAlpha >= 0.95,
    );
    await page.context().close();
  }

  // ------------------------------------------------------------------ Narrow 320 px overflow check
  for (const [k, url, ready] of [
    ["match-320", "/matchs/?id=m_4fVjJA", ".match-scoreboard"],
    ["club-320", "/clubs/?id=t_41iFW3", ".team-hero-name"],
    ["player-320", "/joueurs/?id=p_2e0FPo", ".player-profile-name"],
    ["comp-320", "/competitions/?id=l_0bfbkO", "h1.edition-name"],
    ["nation-320", "/nations/?id=t_486gYN", ".team-hero-name"],
  ]) {
    const page = await newPage(k, { width: 320, height: 690 });
    await open(page, url, ready);
    overflows[k] = await page.evaluate(() => document.documentElement.scrollWidth);
    await page.context().close();
  }

  const allMedia = Object.values(mediaAudit).flat();
  const badMedia = allMedia.filter((m) => !(m.w === m.h && MEDIA_SCALE.has(m.w)));
  const badOverflows = Object.entries(overflows).filter(([k, w]) => w > (k.endsWith("-320") ? 320 : 375));
  check(
    "P3-S1",
    "All 5 detail pages have 0 px horizontal overflow at 375 px and 320 px, and hero media stays on AGENTS.md scale",
    { overflows, mediaAudit, badMedia, badOverflows },
    badOverflows.length === 0 && allMedia.length >= 5 && badMedia.length === 0,
  );

  // ------------------------------------------------------------------ Desktop 1280x900 unchanged
  {
    const desk = {};
    const p1 = await newPage("desk-match", { width: 1280, height: 900 });
    await open(p1, "/matchs/?id=m_4fVjJA", ".match-scoreboard");
    desk.matchThreadShown = await p1.evaluate(() => window.__shown(document.querySelector("[class*='MatchNav_thread'], [class*='thread']")));
    await p1.context().close();

    const p2 = await newPage("desk-club", { width: 1280, height: 900 });
    await open(p2, "/clubs/?id=t_41iFW3", ".team-hero-name");
    desk.club = await p2.evaluate(() => {
      const hero = document.querySelector(".team-hero");
      const tabs = document.querySelector(".research-tabs");
      return {
        heroRadius: hero ? parseFloat(getComputedStyle(hero).borderRadius) || 0 : 0,
        tabsPos: tabs ? getComputedStyle(tabs).position : null,
        tabsRadius: tabs ? parseFloat(getComputedStyle(tabs).borderRadius) || 0 : 0,
      };
    });
    await p2.context().close();

    const p3 = await newPage("desk-comp", { width: 1280, height: 900 });
    await open(p3, "/competitions/?id=l_0bfbkO", "h1.edition-name");
    desk.compSegRadius = await p3.evaluate(() => {
      const seg = document.querySelector(".edition-head--page .segmented-control");
      return seg ? parseFloat(getComputedStyle(seg).borderRadius) || 0 : 0;
    });
    await p3.context().close();

    const p4 = await newPage("desk-player", { width: 1280, height: 900 });
    await open(p4, "/joueurs/?id=p_2e0FPo", ".player-profile-name");
    desk.playerOrderOk = await p4.evaluate(() => {
      const top = document.querySelector(".player-top");
      const name = document.querySelector(".player-profile-name");
      return Boolean(top && name && top.getBoundingClientRect().top < name.getBoundingClientRect().top);
    });
    await p4.context().close();

    check(
      "P3-D1",
      "Desktop 1280x900 unchanged: Match thread visible, Club rounded card + pill tabs, Competition pill tabs, Player topbar above hero",
      desk,
      desk.matchThreadShown &&
        desk.club?.heroRadius >= 18 &&
        desk.club?.tabsPos !== "sticky" &&
        desk.club?.tabsRadius >= 20 &&
        desk.compSegRadius >= 20 &&
        desk.playerOrderOk,
    );
  }
} catch (error) {
  check("RUN", "suite completes", String(error).slice(0, 400), false);
} finally {
  check("P3-X1", "zero uncaught page errors across the run", pageErrors, pageErrors.length === 0);
  await browser.close();
  const failed = results.filter((r) => !r.pass);
  await writeFile(
    path.join(out, "evidence.json"),
    JSON.stringify(
      {
        test: "tests/e2e/mobile-detail-pages.e2e.mjs",
        issue: "GH #457 / VI-233",
        ranAt: new Date().toISOString(),
        base,
        rerun: `node tests/e2e/mobile-detail-pages.e2e.mjs ${base} ${out}`,
        summary: `${results.length - failed.length}/${results.length} passed`,
        results,
        pageErrors,
      },
      null,
      1,
    ),
  );
  console.log(`${results.length - failed.length}/${results.length} passed — ${out}`);
  process.exitCode = failed.length ? 1 : 0;
}
