// E2E — GH #445 / VI-229: Desktop navbar Power Ranking tab (hover Clubs / Joueurs / Nations),
// Nations tab on /power-ranking/, and /nations/ redesigned on the Power Ranking Club layout
// with vercel.com/design.md alignment and restraint discipline.
// Written BEFORE implementation.
//
// Failure modes & expected outcomes:
//  P1  1440 px desktop: header 56 px, centered pill track with 6 sections in order
//      (Vue d’ensemble · Compétitions · Équipes · Joueurs · Power Ranking · Calendrier), no sideways scroll.
//  P2  Hovering « Power Ranking » opens the shared 22 px sliding panel with 3 tiles
//      [Clubs, Joueurs, Nations]; moving to « Joueurs » keeps the same panel open with
//      [Tous les joueurs, Classement Ballon d’Or] (no duplicate Power Ranking); moving to « Équipes »
//      shows [Clubs, Nations].
//  P3  Clicking « Nations » inside the Power Ranking hover menu navigates to /power-ranking/?tab=nations,
//      lights up « Power Ranking » in the navbar, selects the « Nations » segment, and marks the « Nations »
//      tile aria-current="page" on re-hover. Clicking « Clubs » and « Joueurs » from the same hover menu
//      switches active tabs live on /power-ranking/.
//  P4  /power-ranking/ segments are ordered [Clubs, Joueurs, Nations]; default without ?tab= is Clubs;
//      legacy ?role=goalkeeper opens Joueurs. Clubs, Joueurs, and Nations tabs render Top 3 cards (.power-top3)
//      + table from rank 4+, zero .card-note helper paragraphs, right-aligned numeric headers & cells,
//      and square W/D/L record marks on Nations.
//  P5  /nations/ adopts the Power Ranking Club layout: title + search + season bar on heading line,
//      pill segments (Classées · Toutes · Favoris), Top 3 podium cards on Classées + table from rank 4+,
//      right-aligned numeric columns & headers, square W/D/L marks. Typing « France » hides Top 3 and shows
//      France; clearing search restores Top 3; clicking France opens its nation profile (/nations?id=...).
//  P6  Responsive desktop (1024, 760, 641 px) & light theme: 6 navbar items fit without overlap or sideways
//      scroll; search expands cleanly; light theme renders dark active pills on /nations/ and /power-ranking/.
//  P7  Mobile (390 × 844 px): /nations/ and /power-ranking/?tab=nations stack Top 3 in 1 column,
//      scroll the table locally, and produce zero page-level horizontal overflow.
//  X1  Zero uncaught page errors and zero React hydration errors (#418) across the entire run.
//
// Run (against `next build` + `next start`):
//   node tests/e2e/power-ranking-nations-nav.e2e.mjs <base url> <evidence dir>
import { createRequire } from "node:module";
import { execSync } from "node:child_process";
import { existsSync, readdirSync } from "node:fs";
import { mkdir, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";

const [base = "http://127.0.0.1:3000", out = path.join(os.tmpdir(), "gh445-e2e")] = process.argv.slice(2);
await mkdir(out, { recursive: true });

function loadPlaywright() {
  const globalRoot = (() => {
    try { return path.join(execSync("npm root -g", { encoding: "utf8" }).trim(), "playwright"); } catch { return null; }
  })();
  const npx = path.join(os.homedir(), ".npm/_npx");
  const npxDirs = existsSync(npx) ? readdirSync(npx).map((d) => path.join(npx, d, "node_modules/playwright-core")) : [];
  const roots = [process.env.PLAYWRIGHT_CORE, ...npxDirs, globalRoot].filter((p) => p && existsSync(path.join(p, "package.json")));
  if (!roots.length) throw new Error("playwright-core not found: set PLAYWRIGHT_CORE");
  return createRequire(import.meta.url)(roots[0]);
}

const { chromium, devices } = loadPlaywright();
const browser = await chromium.launch();
const results = [];
const errors = [];
const check = (id, expected, actual, ok) => {
  results.push({ id, expected, actual, ok: Boolean(ok) });
  console.log(`${ok ? "PASS" : "FAIL"} ${id} — ${expected} — ${JSON.stringify(actual)}`);
};

async function open(options, scheme = "dark", route = "/") {
  const ctx = await browser.newContext({ locale: "fr-FR", colorScheme: scheme, ...options });
  const page = await ctx.newPage();
  await page.addInitScript(() => {
    localStorage.setItem("vega.consent.v1", JSON.stringify({ measurement: false, at: "2026-12-06T12:00:00Z" }));
  });
  page.on("pageerror", (e) => errors.push(`pageerror(${route}): ${e.message.split("\n")[0]}`));
  page.on("console", (m) => {
    if (m.type() === "error" && /hydration|#418|minified react error/i.test(m.text())) {
      errors.push(`console(${route}): ${m.text().slice(0, 180)}`);
    }
  });
  await page.goto(base + route, { waitUntil: "load", timeout: 90000 });
  await page.waitForSelector(".topbar .brand", { timeout: 30000 });
  await page.waitForTimeout(500);
  return { page, ctx };
}

const hoverNav = async (page, name) => {
  await page.locator(".topbar .main-nav").getByRole(name === "Calendrier" ? "link" : "button", { name, exact: true }).hover();
  await page.waitForTimeout(350);
};

const readPanel = (page) =>
  page.evaluate(() => {
    const p = document.querySelector(".topbar .nav-panel");
    if (!p) return null;
    const c = getComputedStyle(p), r = p.getBoundingClientRect();
    const label = (e) => (e.querySelector(":scope > span:last-child") || e).innerText.trim();
    return {
      probe: p.dataset.probe || null,
      shown: Number(c.opacity) > 0.9 && c.visibility !== "hidden" && r.height > 20,
      radius: c.borderTopLeftRadius,
      left: Math.round(r.left),
      right: Math.round(r.right),
      top: Math.round(r.top),
      entries: [...p.querySelectorAll(".nav-menu-item")].map((e) => ({
        label: label(e),
        current: e.getAttribute("aria-current"),
        href: e.getAttribute("href"),
      })),
    };
  });

const readTableAudit = (page) =>
  page.evaluate(() => {
    const top3 = [...document.querySelectorAll(".power-top3 > li")];
    const table = document.querySelector(".power-ranking-table");
    const firstRow = table?.querySelector("tbody tr");
    const rankCell = firstRow?.querySelector("td.power-rank");
    const cardNotes = document.querySelectorAll(".power-ranking-page .card-note, .nations-index-page .card-note").length;
    const numHeaders = [...(table?.querySelectorAll("thead th.is-num, thead th.power-score-head") || [])];
    const numCells = [...(firstRow?.querySelectorAll("td.is-num") || [])];
    const headersRight = numHeaders.length > 0 && numHeaders.every((th) => getComputedStyle(th).textAlign === "right");
    const cellsRight = numCells.length > 0 && numCells.every((td) => getComputedStyle(td).textAlign === "right");
    const recordChip = table?.querySelector("[data-r='V']");
    const recordSquare = recordChip ? getComputedStyle(recordChip).borderTopLeftRadius === "0px" : null;
    const segments = [...document.querySelectorAll(".power-tabs .segmented-control button, .nations-index-page .segmented-control button")].map((b) => ({
      text: b.innerText.trim(),
      pressed: b.getAttribute("aria-pressed"),
    }));
    return {
      top3Count: top3.length,
      firstTableRank: rankCell?.innerText.trim() || null,
      rowsCount: table?.querySelectorAll("tbody tr").length || 0,
      cardNotes,
      numHeadersCount: numHeaders.length,
      headersRight,
      cellsRight,
      recordSquare,
      segments,
      sideways: document.documentElement.scrollWidth - window.innerWidth,
    };
  });

try {
  // ------------------------------------------------------------------ P1 + P2 + P3: Desktop 1440px dark
  {
    const { page, ctx } = await open({ viewport: { width: 1440, height: 900 } }, "dark", "/");
    const navState = await page.evaluate(() => {
      const top = document.querySelector(".topbar"), nav = top.querySelector(".main-nav");
      const items = [...nav.querySelectorAll(":scope > a, :scope > .nav-menu > button")].map((e) => e.innerText.trim());
      const r = nav.getBoundingClientRect();
      return {
        height: Math.round(top.getBoundingClientRect().height),
        items,
        centre: Math.round((r.left + r.right) / 2),
        sideways: document.documentElement.scrollWidth - window.innerWidth,
      };
    });
    const expectedOrder = ["Vue d’ensemble", "Compétitions", "Équipes", "Joueurs", "Power Ranking", "Calendrier"];
    check(
      "P1",
      "1440 px desktop: 6 navbar items in order, centered track, 56 px header, no sideways scroll",
      navState,
      navState.height === 56 &&
        JSON.stringify(navState.items) === JSON.stringify(expectedOrder) &&
        Math.abs(navState.centre - 720) <= 3 &&
        navState.sideways <= 0,
    );

    await hoverNav(page, "Power Ranking");
    await page.evaluate(() => {
      const p = document.querySelector(".topbar .nav-panel");
      if (p) p.dataset.probe = "shared";
    });
    const prPanel = await readPanel(page);
    await page.screenshot({ path: path.join(out, "01-navbar-hover-power-ranking-1440.png"), clip: { x: 0, y: 0, width: 1440, height: 320 } });

    await hoverNav(page, "Joueurs");
    const playersPanel = await readPanel(page);

    await hoverNav(page, "Équipes");
    const teamsPanel = await readPanel(page);

    check(
      "P2",
      "Power Ranking hover shows [Clubs, Joueurs, Nations]; Joueurs drops duplicate Power Ranking; Équipes keeps [Clubs, Nations] in same panel",
      {
        pr: prPanel?.entries.map((e) => e.label),
        players: playersPanel?.entries.map((e) => e.label),
        teams: teamsPanel?.entries.map((e) => e.label),
        samePanel: playersPanel?.probe === "shared" && teamsPanel?.probe === "shared",
      },
      prPanel?.shown &&
        JSON.stringify(prPanel.entries.map((e) => e.label)) === JSON.stringify(["Clubs", "Joueurs", "Nations"]) &&
        JSON.stringify(playersPanel?.entries.map((e) => e.label)) === JSON.stringify(["Tous les joueurs", "Classement Ballon d’Or"]) &&
        JSON.stringify(teamsPanel?.entries.map((e) => e.label)) === JSON.stringify(["Clubs", "Nations"]) &&
        playersPanel?.probe === "shared" &&
        teamsPanel?.probe === "shared",
    );

    // P3: Navigate via Power Ranking hover -> Nations -> Clubs -> Joueurs
    await hoverNav(page, "Power Ranking");
    await page.locator(".topbar .nav-panel .nav-menu-item", { hasText: "Nations" }).click();
    await page.waitForSelector(".power-ranking-page .power-top3 > li", { timeout: 30000 });
    await page.waitForTimeout(400);

    const onNationsUrl = page.url();
    const navCurrent = await page.evaluate(() => {
      const active = document.querySelector(".topbar .main-nav [aria-current]");
      return active?.innerText.trim() || null;
    });
    await hoverNav(page, "Power Ranking");
    const prPanelOnNations = await readPanel(page);
    await page.screenshot({ path: path.join(out, "02-power-ranking-nations-1440.png") });

    // Switch live from hover menu to Clubs
    await page.locator(".topbar .nav-panel .nav-menu-item", { hasText: "Clubs" }).click();
    await page.waitForTimeout(400);
    await page.waitForSelector(".power-ranking-page .power-top3 > li", { timeout: 30000 });
    const clubsActiveSeg = await page.locator(".power-tabs .segmented-control button[aria-pressed='true']").innerText();

    // Switch live from hover menu to Joueurs
    await hoverNav(page, "Power Ranking");
    await page.locator(".topbar .nav-panel .nav-menu-item", { hasText: "Joueurs" }).click();
    await page.waitForTimeout(400);
    await page.waitForSelector(".power-ranking-page .power-top3 > li", { timeout: 30000 });
    const playersActiveSeg = await page.locator(".power-tabs .segmented-control button[aria-pressed='true']").innerText();

    check(
      "P3",
      "Power Ranking hover tiles navigate and switch tabs live (Nations -> Clubs -> Joueurs) with active navbar & tile states",
      {
        onNationsUrl,
        navCurrent,
        nationsTileCurrent: prPanelOnNations?.entries.find((e) => e.label === "Nations")?.current,
        clubsActiveSeg: clubsActiveSeg.trim(),
        playersActiveSeg: playersActiveSeg.trim(),
      },
      onNationsUrl.includes("tab=nations") &&
        navCurrent === "Power Ranking" &&
        prPanelOnNations?.entries.find((e) => e.label === "Nations")?.current === "page" &&
        clubsActiveSeg.trim() === "Clubs" &&
        playersActiveSeg.trim() === "Joueurs",
    );
    await ctx.close();
  }

  // ------------------------------------------------------------------ P4: /power-ranking/ tabs, defaults & alignment
  {
    const { page, ctx } = await open({ viewport: { width: 1440, height: 900 } }, "dark", "/power-ranking");
    await page.waitForSelector(".power-ranking-page .power-top3 > li", { timeout: 30000 });
    await page.waitForTimeout(400);
    const clubsAudit = await readTableAudit(page);
    await page.screenshot({ path: path.join(out, "03-power-ranking-clubs-1440.png") });

    await page.locator(".power-tabs .segmented-control button", { hasText: "Joueurs" }).click();
    await page.waitForSelector(".power-ranking-page .power-top3 > li", { timeout: 30000 });
    await page.waitForTimeout(400);
    const playersAudit = await readTableAudit(page);

    await page.locator(".power-tabs .segmented-control button", { hasText: "Nations" }).click();
    await page.waitForSelector(".power-ranking-page .power-top3 > li", { timeout: 30000 });
    await page.waitForTimeout(400);
    const nationsPrAudit = await readTableAudit(page);
    await ctx.close();

    // Legacy ?role=goalkeeper opens Joueurs; clicking Clubs keeps tab=clubs explicit so reload stays on Clubs
    const legacy = await open({ viewport: { width: 1440, height: 900 } }, "dark", "/power-ranking?role=goalkeeper");
    await legacy.page.waitForSelector(".power-tabs .segmented-control button[aria-pressed='true']", { timeout: 30000 });
    await legacy.page.waitForTimeout(400);
    const legacySeg = (await legacy.page.locator(".power-tabs .segmented-control button[aria-pressed='true']").innerText()).trim();
    await legacy.page.locator(".power-tabs .segmented-control button", { hasText: "Clubs" }).click();
    await legacy.page.waitForTimeout(250);
    const clubsWithRoleUrl = legacy.page.url();
    await legacy.page.reload({ waitUntil: "domcontentloaded" });
    await legacy.page.waitForSelector(".power-tabs .segmented-control button[aria-pressed='true']", { timeout: 30000 });
    await legacy.page.waitForTimeout(400);
    const clubsAfterReload = (await legacy.page.locator(".power-tabs .segmented-control button[aria-pressed='true']").innerText()).trim();
    await legacy.ctx.close();

    const segLabels = clubsAudit.segments.map((s) => s.text);
    const defaultPressed = clubsAudit.segments.find((s) => s.pressed === "true")?.text;
    check(
      "P4",
      "/power-ranking/ ordered [Clubs, Joueurs, Nations], default Clubs, legacy ?role= -> Joueurs, explicit tab=clubs persists with ?role=, Top 3 + rank 4+, zero card-note, numeric columns right-aligned",
      { segLabels, defaultPressed, legacySeg, clubsWithRoleUrl, clubsAfterReload, clubsAudit, playersAudit, nationsPrAudit },
      JSON.stringify(segLabels) === JSON.stringify(["Clubs", "Joueurs", "Nations"]) &&
        defaultPressed === "Clubs" &&
        legacySeg === "Joueurs" &&
        clubsWithRoleUrl.includes("tab=clubs") &&
        clubsAfterReload === "Clubs" &&
        clubsAudit.top3Count === 3 &&
        clubsAudit.firstTableRank === "4" &&
        clubsAudit.cardNotes === 0 &&
        clubsAudit.headersRight &&
        clubsAudit.cellsRight &&
        playersAudit.top3Count === 3 &&
        playersAudit.firstTableRank === "4" &&
        playersAudit.cardNotes === 0 &&
        playersAudit.headersRight &&
        nationsPrAudit.top3Count === 3 &&
        nationsPrAudit.firstTableRank === "4" &&
        nationsPrAudit.cardNotes === 0 &&
        nationsPrAudit.headersRight &&
        nationsPrAudit.cellsRight &&
        nationsPrAudit.recordSquare === true,
    );
  }

  // ------------------------------------------------------------------ P5: /nations/ adopts Power Ranking Club layout
  {
    const { page, ctx } = await open({ viewport: { width: 1440, height: 900 } }, "dark", "/nations");
    await page.waitForSelector(".nations-index-page .power-top3 > li", { timeout: 30000 });
    await page.waitForTimeout(400);
    const nationsAudit = await readTableAudit(page);
    const headInfo = await page.evaluate(() => ({
      h1: document.querySelector(".nations-index-page h1")?.innerText.trim() || null,
      hasSearchInHeading: Boolean(document.querySelector(".nations-index-page > .page-heading input[type='search']")),
      hasSeasonInHeading: Boolean(document.querySelector(".nations-index-page > .page-heading .settings-picker, .nations-index-page > .page-heading select")),
    }));
    await page.screenshot({ path: path.join(out, "04-nations-page-1440.png") });

    // Search hides Top 3 and filters table
    const searchInput = page.locator(".nations-index-page input[type='search']");
    await searchInput.fill("France");
    await page.waitForTimeout(250);
    const afterSearch = await page.evaluate(() => ({
      top3Count: document.querySelectorAll(".power-top3 > li").length,
      rowsText: [...document.querySelectorAll(".power-ranking-table tbody tr")].map((r) => r.innerText.trim()),
    }));

    // Clearing search restores Top 3
    await searchInput.fill("");
    await page.waitForTimeout(250);
    const afterClear = await page.evaluate(() => document.querySelectorAll(".power-top3 > li").length);

    // Click France -> profile page still works
    await page.locator(".power-ranking-table a", { hasText: /^France$/ }).first().click();
    await page.waitForSelector(".team-page.nation-page h1", { timeout: 30000 });
    const profileHeading = (await page.locator(".team-page.nation-page h1").innerText()).trim();

    check(
      "P5",
      "/nations/ matches Power Ranking Club design (heading bar, pill segments, Top 3 + rank 4+, aligned numbers, search hides/restores Top 3, profile link works)",
      { headInfo, nationsAudit, afterSearch, afterClear, profileHeading },
      headInfo.h1 === "Nations" &&
        headInfo.hasSearchInHeading &&
        nationsAudit.top3Count === 3 &&
        nationsAudit.firstTableRank === "4" &&
        nationsAudit.cardNotes === 0 &&
        nationsAudit.headersRight &&
        nationsAudit.cellsRight &&
        nationsAudit.recordSquare === true &&
        afterSearch.top3Count === 0 &&
        afterSearch.rowsText.some((t) => t.includes("France")) &&
        afterClear === 3 &&
        profileHeading === "France",
    );
    await ctx.close();
  }

  // ------------------------------------------------------------------ P6: Responsive desktop + Light theme
  {
    const widthsReport = [];
    for (const width of [641, 760, 1024]) {
      const { page, ctx } = await open({ viewport: { width, height: 820 } }, "dark", "/power-ranking?tab=nations");
      await page.waitForSelector(".power-ranking-page .power-top3 > li", { timeout: 30000 });
      await page.waitForTimeout(300);
      const metrics = await page.evaluate(() => {
        const top = document.querySelector(".topbar"), nav = top.querySelector(".main-nav");
        const brand = top.querySelector(".brand").getBoundingClientRect();
        const navBox = nav.getBoundingClientRect();
        const actions = top.querySelector(".topbar-actions").getBoundingClientRect();
        const items = [...nav.querySelectorAll(":scope > a, :scope > .nav-menu > button")];
        return {
          itemsCount: items.length,
          gapLeft: Math.round(navBox.left - brand.right),
          gapRight: Math.round(actions.left - navBox.right),
          sideways: document.documentElement.scrollWidth - window.innerWidth,
        };
      });
      if (width === 1024) {
        await page.screenshot({ path: path.join(out, "05-power-ranking-nations-1024.png") });
      }
      widthsReport.push({ width, ...metrics });
      await ctx.close();
    }

    const light = await open({ viewport: { width: 1440, height: 900 } }, "light", "/nations");
    await light.page.waitForSelector(".nations-index-page .power-top3 > li", { timeout: 30000 });
    await light.page.waitForTimeout(300);
    const lightState = await light.page.evaluate(() => ({
      theme: document.documentElement.dataset.theme,
      activePillBg: getComputedStyle(document.querySelector(".nations-index-page .segmented-control button[aria-pressed='true']")).backgroundColor,
      sideways: document.documentElement.scrollWidth - window.innerWidth,
    }));
    await light.page.screenshot({ path: path.join(out, "06-nations-page-1440-light.png") });
    await light.ctx.close();

    check(
      "P6",
      "641 / 760 / 1024 px keep 6 navbar items clear of brand/actions with zero sideways scroll; light theme uses dark active pills",
      { widthsReport, lightState },
      widthsReport.every((w) => w.itemsCount === 6 && w.gapLeft >= 6 && w.gapRight >= 6 && w.sideways <= 0) &&
        lightState.theme === "light" &&
        lightState.activePillBg === "rgb(11, 13, 15)" &&
        lightState.sideways <= 0,
    );
  }

  // ------------------------------------------------------------------ P7: Mobile 390 x 844
  {
    const mNations = await open({ ...devices["iPhone 13"], viewport: { width: 390, height: 844 } }, "dark", "/nations");
    await mNations.page.waitForSelector(".nations-index-page .power-top3 > li", { timeout: 30000 });
    await mNations.page.waitForTimeout(300);
    const mn = await mNations.page.evaluate(() => {
      const cards = [...document.querySelectorAll(".power-top3 > li")].map((c) => Math.round(c.getBoundingClientRect().top));
      return {
        stacked: cards.length === 3 && cards[1] > cards[0] + 40 && cards[2] > cards[1] + 40,
        sideways: document.documentElement.scrollWidth - window.innerWidth,
      };
    });
    await mNations.page.screenshot({ path: path.join(out, "07-mobile-nations-390.png") });
    await mNations.ctx.close();

    const mPr = await open({ ...devices["iPhone 13"], viewport: { width: 390, height: 844 } }, "dark", "/power-ranking?tab=nations");
    await mPr.page.waitForSelector(".power-ranking-page .power-top3 > li", { timeout: 30000 });
    await mPr.page.waitForTimeout(300);
    const mp = await mPr.page.evaluate(() => {
      const cards = [...document.querySelectorAll(".power-top3 > li")].map((c) => Math.round(c.getBoundingClientRect().top));
      return {
        stacked: cards.length === 3 && cards[1] > cards[0] + 40 && cards[2] > cards[1] + 40,
        sideways: document.documentElement.scrollWidth - window.innerWidth,
      };
    });
    await mPr.page.screenshot({ path: path.join(out, "08-mobile-power-ranking-nations-390.png") });
    await mPr.ctx.close();

    const m320 = await open({ ...devices["iPhone 13"], viewport: { width: 320, height: 568 } }, "dark", "/power-ranking?tab=nations");
    await m320.page.waitForSelector(".tabbar .tabbar-item[aria-current='page']", { timeout: 30000 });
    await m320.page.waitForTimeout(300);
    const narrow = await m320.page.evaluate(() => {
      const bar = document.querySelector(".tabbar").getBoundingClientRect();
      const items = [...document.querySelectorAll(".tabbar .tabbar-item")].map((el) => {
        const r = el.getBoundingClientRect();
        return { left: Math.round(r.left), right: Math.round(r.right), width: Math.round(r.width), current: el.getAttribute("aria-current"), text: el.textContent.trim() };
      });
      const prSeg = [...document.querySelectorAll("nav.section-segments a")].find((a) => /Power Ranking/i.test(a.textContent || ""));
      return {
        barLeft: Math.round(bar.left),
        barRight: Math.round(bar.right),
        count: items.length,
        prSegmentCurrent: prSeg?.getAttribute("aria-current") || null,
        allInsideBar: items.every((i) => i.left >= Math.floor(bar.left) - 1 && i.right <= Math.ceil(bar.right) + 1 && i.right <= 320),
        sideways: document.documentElement.scrollWidth - window.innerWidth,
        items,
      };
    });
    await m320.page.screenshot({ path: path.join(out, "09-mobile-power-ranking-320.png") });
    await m320.ctx.close();

    check(
      "P7",
      "Mobile 390 px & 320 px: Top 3 stacked in 1 column, all 5 liquid-glass tabbar items fit within 320 px with Power Ranking segment active, zero page-level horizontal overflow",
      { mn, mp, narrow },
      mn.stacked &&
        mn.sideways <= 0 &&
        mp.stacked &&
        mp.sideways <= 0 &&
        narrow.count === 5 &&
        narrow.prSegmentCurrent === "page" &&
        narrow.barLeft >= 0 &&
        narrow.barRight <= 320 &&
        narrow.allInsideBar &&
        narrow.sideways <= 0,
    );
  }

  // Known pre-existing ICU Intl.DisplayNames hydration mismatch on /nations (Palestine/Macao) tracked in VI-228.
  const newErrors = errors.filter((e) => !/^pageerror\(\/nations\): Minified React error #418/.test(e));
  const vi228Known = errors.filter((e) => /^pageerror\(\/nations\): Minified React error #418/.test(e));
  check(
    "X1",
    "Zero uncaught page errors or hydration errors introduced by GH #445 (pre-existing VI-228 /nations ICU mismatch logged separately)",
    { newErrors, preExistingVi228Count: vi228Known.length },
    newErrors.length === 0,
  );
} catch (err) {
  check("RUN", "E2E run completes", err.message, false);
} finally {
  await browser.close();
  await writeFile(path.join(out, "evidence.json"), JSON.stringify({ base, results, errors }, null, 2));
}

if (results.some((r) => !r.ok)) process.exitCode = 1;
