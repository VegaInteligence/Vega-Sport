// E2E — UI polish Phase A (FAILURE_MODES § 90; GitHub #332, VI-186). Written before the implementation.
//
// Failure modes and expected outcomes (dark theme, 1440 px unless stated):
//  P1  Header account pill (signed out « Se connecter »): at 1440 px, width equals label width + horizontal
//      padding + borders (±2 px) and is well under 124 px; at 900 px (641–1023 px) a 40×40 px round; at 390 px
//      (< 641 px) a 44×44 px round. Signed-in (« Mon compte ») requires the dedicated PG16 auth stand-in and is
//      explicitly recorded as unverified in this harness.
//  P2  Shot map pitch bounds: on the home « Carte des tirs » (.home-shot-map), every .home-shot circle centre lies
//      inside 0 <= cx <= 105 and 0 <= cy <= 68; on the featured match page (.match-shot-pitch), every .shot-point
//      circle centre lies inside the drawn pitch rectangle.
//  P3  Player of the week (.home-potw-id): rendered as an <a> pointing to /joueurs/ with id=<playerId>; clicking
//      it lands on the player page with no modal opened.
//  P4  « Favoris » tabs: /clubs tab reads « Favoris » (no « Mes clubs »), /joueurs tab reads « Favoris » (no « Mes
//      listes »), /nations saved tab reads « Favoris · N » (no « Mes sélections »), ResearchLists renders no
//      duplicate « Favoris » card title; in English (vega.lang=en), tabs read « Favourites » / « Favourites · N ».
//  X1  Zero page errors.
//
//   node tests/e2e/ui-polish.e2e.mjs <base url> <evidence dir>
import { mkdir, writeFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { join } from "node:path";

const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_CORE || "playwright");
const [base = "http://127.0.0.1:3140", out = "/tmp/ui-polish-e2e"] = process.argv.slice(2);
await mkdir(out, { recursive: true });

const results = [];
const errors = [];
const check = (id, expected, actual, ok) => {
  results.push({ id, expected, actual, ok: Boolean(ok) });
  console.log(`${ok ? "PASS" : "FAIL"} ${id} — ${expected} — ${JSON.stringify(actual)}`);
};
const near = (a, b, d = 2) => Math.abs(a - b) <= d;

const browser = await chromium.launch();
async function makePage({ viewport = { width: 1440, height: 900 }, locale = "fr-FR", lang = null } = {}) {
  const context = await browser.newContext({ locale, colorScheme: "dark", viewport });
  if (lang) {
    const u = new URL(base);
    await context.addCookies([{ name: "vega.lang", value: lang, domain: u.hostname, path: "/" }]);
  }
  const page = await context.newPage();
  await page.addInitScript(() => {
    localStorage.setItem("vega.consent.v1", JSON.stringify({ measurement: false, at: "2026-12-01T00:00:00Z" }));
  });
  page.on("pageerror", (e) => errors.push(e.message.split("\n")[0]));
  return { context, page };
}

async function run(id, fn) {
  try {
    await fn();
  } catch (error) {
    check(id, "ran", String(error.message).split("\n")[0], false);
  }
}

try {
  // ---------- French desktop & responsive ----------
  const { context, page } = await makePage({ viewport: { width: 1440, height: 900 }, locale: "fr-FR" });
  await page.goto(base + "/", { waitUntil: "load", timeout: 120000 });
  await page.waitForSelector(".home-page .home-bento", { timeout: 90000 });
  await page.waitForSelector(".topbar .account-entry-out, .topbar .account-entry-in", { timeout: 15000 }).catch(() => {});
  await page.waitForTimeout(500);

  let featuredMatchHref = null;

  await run("P1", async () => {
    const desktop = await page.evaluate(() => {
      const btn = document.querySelector(".topbar .account-entry");
      const label = btn?.querySelector(".account-entry-label");
      if (!btn || !label) return null;
      const r = btn.getBoundingClientRect();
      const lr = label.getBoundingClientRect();
      const cs = getComputedStyle(btn);
      const pl = parseFloat(cs.paddingLeft) || 0;
      const pr = parseFloat(cs.paddingRight) || 0;
      const bl = parseFloat(cs.borderLeftWidth) || 0;
      const br = parseFloat(cs.borderRightWidth) || 0;
      return {
        text: label.textContent.trim(),
        width: Math.round(r.width * 10) / 10,
        height: Math.round(r.height * 10) / 10,
        labelWidth: Math.round(lr.width * 10) / 10,
        padding: [pl, pr],
        expectedWidth: Math.round((lr.width + pl + pr + bl + br) * 10) / 10,
        radius: cs.borderTopLeftRadius,
      };
    });
    await page.locator(".topbar").screenshot({ path: join(out, "p1-header-account-1440.png") });

    await page.setViewportSize({ width: 900, height: 900 });
    await page.waitForTimeout(250);
    const tablet = await page.evaluate(() => {
      const btn = document.querySelector(".topbar .account-entry");
      if (!btn) return null;
      const r = btn.getBoundingClientRect();
      return { width: Math.round(r.width * 10) / 10, height: Math.round(r.height * 10) / 10 };
    });

    await page.setViewportSize({ width: 390, height: 844 });
    await page.waitForTimeout(250);
    const phone = await page.evaluate(() => {
      const btn = document.querySelector(".topbar .account-entry");
      if (!btn) return null;
      const r = btn.getBoundingClientRect();
      return { width: Math.round(r.width * 10) / 10, height: Math.round(r.height * 10) / 10 };
    });

    await page.setViewportSize({ width: 1440, height: 900 });
    await page.waitForTimeout(250);

    const okDesktop =
      Boolean(desktop) &&
      near(desktop.width, desktop.expectedWidth, 2) &&
      desktop.width < 124 &&
      near(desktop.height, 40, 1);
    const okTablet = Boolean(tablet) && near(tablet.width, 40, 1) && near(tablet.height, 40, 1);
    const okPhone = Boolean(phone) && near(phone.width, 44, 1) && near(phone.height, 44, 1);
    check(
      "P1",
      "1440 px pill hugs text (±2 px, < 124 px, 40 px tall); 900 px = 40×40 round; 390 px = 44×44 round (signed-in unverified without PG16 auth stand-in)",
      { desktop, tablet, phone, signedInVerified: false },
      okDesktop && okTablet && okPhone,
    );
  });

  await run("P2-home", async () => {
    await page.waitForSelector(".home-shot-map", { timeout: 15000 });
    const homeShots = await page.evaluate(() => {
      const dots = [...document.querySelectorAll(".home-shot-map circle.home-shot")].map((c) => ({
        cx: Number(c.getAttribute("cx")),
        cy: Number(c.getAttribute("cy")),
      }));
      const outOfBounds = dots.filter((d) => !(d.cx >= 0 && d.cx <= 105 && d.cy >= 0 && d.cy <= 68));
      const link = document.querySelector(".home-motw a[href*='/matchs']")?.getAttribute("href") || null;
      return { count: dots.length, outOfBounds, link };
    });
    featuredMatchHref = homeShots.link;
    await page.locator(".home-shot-map").locator("..").locator("..").screenshot({ path: join(out, "p2-home-shotmap.png") });
    check(
      "P2-home",
      "all home shot circles within 0<=cx<=105, 0<=cy<=68",
      { count: homeShots.count, outOfBounds: homeShots.outOfBounds },
      homeShots.count > 0 && homeShots.outOfBounds.length === 0,
    );
  });

  await run("P3", async () => {
    const potw = await page.locator(".home-potw-id").first();
    await potw.waitFor({ state: "visible", timeout: 15000 });
    const info = await potw.evaluate((el) => {
      const href = el.getAttribute("href");
      const url = href ? new URL(href, window.location.origin) : null;
      return {
        tag: el.tagName,
        href,
        pathname: url?.pathname || null,
        id: url?.searchParams.get("id") || null,
        textDecoration: getComputedStyle(el).textDecorationLine,
      };
    });
    let landed = null;
    if (info.tag === "A" && info.id) {
      await Promise.all([
        page.waitForURL(/\/joueurs/, { timeout: 20000 }),
        potw.click(),
      ]);
      await page.waitForTimeout(800);
      landed = await page.evaluate(() => {
        const u = new URL(window.location.href);
        return {
          pathname: u.pathname,
          id: u.searchParams.get("id"),
          modals: document.querySelectorAll('.modal, [role="dialog"]').length,
        };
      });
      await page.screenshot({ path: join(out, "p3-potw-player-page.png") });
    }
    const ok =
      info.tag === "A" &&
      Boolean(info.pathname && info.pathname.startsWith("/joueurs")) &&
      Boolean(info.id) &&
      info.textDecoration === "none" &&
      Boolean(landed) &&
      landed.pathname.startsWith("/joueurs") &&
      landed.id === info.id &&
      landed.modals === 0;
    check(
      "P3",
      ".home-potw-id is an <a> to /joueurs/?id=<playerId> (no underline) and clicking lands on player page without opening a modal",
      { info, landed },
      ok,
    );
  });

  await run("P2-match", async () => {
    const target = featuredMatchHref || "/matchs?id=m_36394c";
    await page.goto(new URL(target, base).href, { waitUntil: "load", timeout: 120000 });
    await page.waitForSelector(".match-shot-pitch", { timeout: 30000 });
    await page.waitForTimeout(400);
    const matchShots = await page.evaluate(() => {
      const svg = document.querySelector(".match-shot-pitch");
      const pitch = svg?.querySelector("g rect");
      if (!svg || !pitch) return null;
      const x0 = Number(pitch.getAttribute("x"));
      const y0 = Number(pitch.getAttribute("y"));
      const w = Number(pitch.getAttribute("width"));
      const h = Number(pitch.getAttribute("height"));
      const dots = [...svg.querySelectorAll("circle.shot-point")].map((c) => ({
        cx: Number(c.getAttribute("cx")),
        cy: Number(c.getAttribute("cy")),
      }));
      const outOfBounds = dots.filter((d) => !(d.cx >= x0 && d.cx <= x0 + w && d.cy >= y0 && d.cy <= y0 + h));
      return { bounds: { x0, y0, x1: x0 + w, y1: y0 + h }, count: dots.length, outOfBounds };
    });
    await page.locator(".match-shot-pitch").screenshot({ path: join(out, "p2-match-shotmap.png") });
    check(
      "P2-match",
      "all match shot-map circles lie inside the drawn pitch rectangle",
      matchShots,
      Boolean(matchShots) && matchShots.count > 0 && matchShots.outOfBounds.length === 0,
    );
  });

  await run("P4-fr", async () => {
    await page.goto(base + "/clubs", { waitUntil: "load", timeout: 120000 });
    await page.waitForSelector(".matches-view-switch a", { timeout: 30000 });
    const clubTabs = await page.locator(".matches-view-switch a").allTextContents();
    await page.locator(".matches-view-switch").screenshot({ path: join(out, "p4-clubs-tabs-fr.png") });

    await page.goto(base + "/clubs?clubsView=saved", { waitUntil: "load", timeout: 120000 });
    await page.waitForSelector(".research-toolbar", { timeout: 30000 });
    const duplicateCardTitle = await page.evaluate(() =>
      [...document.querySelectorAll(".card-header .card-title")].map((e) => e.textContent.trim()),
    );

    await page.goto(base + "/joueurs", { waitUntil: "load", timeout: 120000 });
    await page.waitForSelector('.players-tabs-row [role="tab"]', { timeout: 30000 });
    const playerTabs = await page.locator('.players-tabs-row [role="tab"]').allTextContents();
    await page.locator(".players-tabs-row").screenshot({ path: join(out, "p4-players-tabs-fr.png") });

    await page.goto(base + "/nations", { waitUntil: "load", timeout: 120000 });
    await page.waitForSelector(".segmented-control button", { timeout: 30000 });
    const nationTabs = await page.locator(".segmented-control button").allTextContents();

    const okClubs = clubTabs.includes("Favoris") && !clubTabs.some((t) => /Mes clubs/i.test(t));
    const okNoDup = !duplicateCardTitle.some((t) => /Favoris|Mes listes/i.test(t));
    const okPlayers = playerTabs.includes("Favoris") && !playerTabs.some((t) => /Mes listes/i.test(t));
    const okNations = nationTabs.some((t) => /^Favoris · \d+$/.test(t.trim())) && !nationTabs.some((t) => /Mes sélections/i.test(t));
    check(
      "P4-fr",
      "FR tabs use « Favoris » / « Favoris · N » with no old labels and no duplicate ResearchLists card title",
      { clubTabs, duplicateCardTitle, playerTabs, nationTabs },
      okClubs && okNoDup && okPlayers && okNations,
    );
  });

  await context.close();

  // ---------- English locale ----------
  const en = await makePage({ viewport: { width: 1440, height: 900 }, locale: "en-GB", lang: "en" });
  await run("P4-en", async () => {
    await en.page.goto(base + "/clubs", { waitUntil: "load", timeout: 120000 });
    await en.page.waitForSelector(".matches-view-switch a", { timeout: 30000 });
    const clubTabs = await en.page.locator(".matches-view-switch a").allTextContents();

    await en.page.goto(base + "/joueurs", { waitUntil: "load", timeout: 120000 });
    await en.page.waitForSelector('.players-tabs-row [role="tab"]', { timeout: 30000 });
    const playerTabs = await en.page.locator('.players-tabs-row [role="tab"]').allTextContents();

    await en.page.goto(base + "/nations", { waitUntil: "load", timeout: 120000 });
    await en.page.waitForSelector(".segmented-control button", { timeout: 30000 });
    const nationTabs = await en.page.locator(".segmented-control button").allTextContents();

    const okClubs = clubTabs.includes("Favourites") && !clubTabs.some((t) => /My clubs|Favoris/i.test(t));
    const okPlayers = playerTabs.includes("Favourites") && !playerTabs.some((t) => /My lists|Favoris/i.test(t));
    const okNations = nationTabs.some((t) => /^Favourites · \d+$/.test(t.trim())) && !nationTabs.some((t) => /My national teams|Favoris/i.test(t));
    check(
      "P4-en",
      "EN tabs use « Favourites » / « Favourites · N » with no « Favoris » leak",
      { clubTabs, playerTabs, nationTabs },
      okClubs && okPlayers && okNations,
    );
  });
  await en.context.close();

  check("X1", "no page errors", errors, errors.length === 0);
} finally {
  await browser.close();
}

await writeFile(join(out, "evidence.json"), JSON.stringify({ base, results, errors }, null, 2));
if (results.some((r) => !r.ok)) process.exit(1);
