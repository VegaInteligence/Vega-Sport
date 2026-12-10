// E2E — the phone's app shell (GitHub issue 422 / VI-219, phase 1 of 3): a liquid-glass tab bar of five
// labelled tabs, a top bar with a back button and a compact title, one remembered page per tab, and the
// pages of a section as segments. Direction validated by the owner on the HTML prototype
// docs/maquettes/mobile-app-a-b.html (« A + idées de B », 5 Dec 2026; liquid glass « Oui, le verre »,
// 6 Dec 2026). Written before the implementation; it replaces navbar.e2e.mjs N11 (the old floating pill
// whose sections opened in a sheet).
//
// Failure modes and expected outcomes (French, dark theme unless said; « phone » = 375 × 812, touch):
//  M1  The tab bar: one nav « Navigation principale » with five links, in order Accueil · Matchs ·
//      Compétitions · Équipes · Joueurs, each label drawn whole (no ellipsis); no search button and no
//      button that opens a sheet in it. On the home page Accueil is aria-current="page".
//  M2  Glass: the bar floats (fixed, 10 px at least from each side and from the bottom), is a capsule
//      (radius ≥ 24 px), blurs what is behind it (backdrop-filter has blur), and its lens lies under the
//      current tab (±3 px on left and width).
//  M3  320 px wide: the five labels are still whole; no sideways scroll at 320 and 375 px.
//  M4  A tap on « Compétitions » opens /competitions/; the tab is current, the lens moves under it.
//  M5  Dragging a finger from « Compétitions » to « Joueurs » and lifting it opens /joueurs/ (one
//      navigation, no stray tap on the tab where the drag started).
//  M6  Minimise: scrolled down past 140 px, the bar shrinks to its current tab (only one tab shown,
//      the bar 90 px wide at most); scrolled back up, the five tabs again. A tap on the shrunken bar
//      expands it without leaving the page.
//  M6b Keyboard access when minimised (PR #435 Codex P2): hidden inactive tabs are removed from the tab
//      order (tabIndex = -1) while minimised; focusing the active tab expands the bar (all 5 tabs visible
//      and tabbable) so keyboard users never encounter invisible links or swallowed Enter presses.
//  M7  Memory: on /joueurs/ open a player (URL with ?id=p_…); tap Accueil (/), then Joueurs: the same
//      player page opens again; a tap on Joueurs, the current tab, then opens /joueurs/ itself. A detail
//      page opened from a tab stays in that tab: a match opened from the home page keeps Accueil current.
//  M7b External deep link ownership (PR #435 Codex P2): after visiting Home (/), opening a player deep link
//      directly in the same browser tab (fresh document navigation, empty referrer) assigns that player to
//      Joueurs (not Accueil) and keeps Home's remembered URL at /.
//  M7c Per-history-entry detail ownership (PR #435 Codex P2): opening the same player URL from Accueil and
//      later from Joueurs, then navigating browser Back twice, restores Accueil on the original entry (and
//      browser Forward twice restores Joueurs on the second entry) without cross-tab clobbering.
//  M8  The top bar on a tab's root (home): the logo shown, no back button; a search button named
//      « Rechercher un joueur, un club ou une compétition » (44 px at least) opens the search dialog with
//      its field focused; Escape closes it; no calendar button in the top bar.
//  M9  The top bar on a detail page (a player): a back button (44 px at least, named « Retour … »), no
//      logo; scrolled until the page's h1 is under the bar, the bar shows that h1's text as its title;
//      the back button returns to the page before.
//  M9c Back button without Navigation API after replaceState (PR #435 Codex P2): with window.navigation
//      absent, opening a player detail directly and switching its analysis tab (history.replaceState) does
//      not create a fake back entry; tapping TopBarBack opens the fallback (/joueurs/) instead of leaving
//      the site or doing nothing.
//  M9d Standings-only club profile detail detection (PR #435 Codex rev 3 P2): /clubs/?clubLeague=...&clubSeason=...&clubTeam=...
//      is classified as a detail page (not root): TopBarBack is shown (>=44 px), logo and segments are hidden,
//      and tapping the active Équipes tab returns to /clubs/.
//  M10 Segments: /clubs/ shows the section's pages Clubs · Nations as segments, Clubs current, each label
//      whole and at the phone's pill height (30 px, the density validated on 6 Dec 2026, mobile-density.e2e.mjs
//      D3); a tap on Nations opens /nations/ (Nations current) and Équipes stays the current tab.
//      /joueurs/ has three segments, /competitions/ two. A detail page has none.
//  M11 Nothing under the bar: scrolled to the very end of the home page, the last of the page's content
//      ends above the bar's top.
//  M12 Reduced motion: the lens and the bar have no transition.
//  M13 Desktop (1280 px): no tab bar, no segments, no back button in the top bar; the header's menus shown.
//  M14 WebKit (Safari engine, 390 × 844): the bar shown with its five labels, blurred (-webkit-backdrop-filter
//      or backdrop-filter has blur).
//  X1  No page error and no console error (resource load failures of third parties aside).
//
// Run against a local front (NEXT_PUBLIC_API_ORIGIN = the public API) or a preview:
//   PLAYWRIGHT_CORE=<playwright-core> node tests/e2e/mobile-app-shell.e2e.mjs <base url> <evidence dir>
// It writes evidence.json (setup, inputs, expected, actual, console) and screenshots; exit code 1 when a
// check fails.
import { createRequire } from "node:module";
import { mkdir, writeFile } from "node:fs/promises";
import { existsSync, readdirSync } from "node:fs";
import os from "node:os";
import path from "node:path";

const [base = "http://127.0.0.1:3000", out = path.join(os.tmpdir(), "mobile-app-shell-e2e")] =
  process.argv.slice(2);
await mkdir(out, { recursive: true });

function playwright() {
  const roots = [
    process.env.PLAYWRIGHT_CORE,
    ...(() => {
      const npx = path.join(os.homedir(), ".npm/_npx");
      return existsSync(npx)
        ? readdirSync(npx).map((d) => path.join(npx, d, "node_modules/playwright-core"))
        : [];
    })(),
  ].filter((p) => p && existsSync(path.join(p, "package.json")));
  if (!roots.length) throw new Error("playwright-core not found: set PLAYWRIGHT_CORE");
  return createRequire(import.meta.url)(roots[0]);
}

const TABS = ["Accueil", "Matchs", "Compétitions", "Équipes", "Joueurs"];
const SEARCH_NAME = "Rechercher un joueur, un club ou une compétition";
const results = [];
const consoleLog = [];
const check = (id, expected, actual, pass) => {
  results.push({ id, expected, actual, pass: Boolean(pass) });
  console.log(`${pass ? "PASS" : "FAIL"} ${id} — ${expected}\n      ${JSON.stringify(actual)}`);
};
const settle = (page, ms = 650) => page.waitForTimeout(ms);
const pathOf = (page) => {
  const url = new URL(page.url());
  return url.pathname + url.search;
};

const { chromium, webkit } = playwright();
const browser = await chromium.launch();

async function phonePage(name, { width = 375, height = 812, reducedMotion = "no-preference" } = {}) {
  const context = await browser.newContext({
    viewport: { width, height },
    deviceScaleFactor: 2,
    isMobile: true,
    hasTouch: true,
    locale: "fr-FR",
    colorScheme: "dark",
    reducedMotion,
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
  await page.locator(".tabbar").first().waitFor({ state: "attached", timeout: 30000 });
  await page.waitForLoadState("networkidle", { timeout: 20000 }).catch(() => {});
  await settle(page);
}
const bar = (page) => page.locator("nav.tabbar");
const tab = (page, label) => bar(page).getByRole("link", { name: label, exact: true });

/** The bar, its tabs and its lens, as drawn. */
const readBar = (page) =>
  page.evaluate(() => {
    const nav = document.querySelector("nav.tabbar");
    if (!nav) return null;
    const cs = getComputedStyle(nav);
    const box = nav.getBoundingClientRect();
    const items = [...nav.querySelectorAll("a.tabbar-item")].map((a) => {
      const r = a.getBoundingClientRect();
      const label = a.querySelector(".tabbar-label");
      const shown = r.width > 1 && getComputedStyle(a).opacity !== "0" && getComputedStyle(a).visibility !== "hidden";
      return {
        name: a.textContent.trim(),
        current: a.getAttribute("aria-current"),
        left: r.left,
        width: r.width,
        shown,
        whole: label ? label.scrollWidth <= label.clientWidth + 1 : false,
      };
    });
    const lens = nav.querySelector(".tabbar-lens");
    const lr = lens?.getBoundingClientRect();
    return {
      display: cs.display,
      position: cs.position,
      radius: parseFloat(cs.borderTopLeftRadius),
      blur: `${cs.backdropFilter || ""} ${cs.webkitBackdropFilter || ""}`,
      left: box.left,
      right: window.innerWidth - box.right,
      bottom: window.innerHeight - box.bottom,
      top: box.top,
      width: box.width,
      mini: nav.classList.contains("is-mini"),
      buttons: nav.querySelectorAll("button").length,
      items,
      lens: lr ? { left: lr.left, width: lr.width, transition: getComputedStyle(lens).transitionDuration } : null,
      barTransition: cs.transitionDuration,
      sideways: document.documentElement.scrollWidth - window.innerWidth,
    };
  });
const lensUnder = (b, label) => {
  const item = b?.items.find((i) => i.name === label);
  return Boolean(item && b.lens && Math.abs(item.left - b.lens.left) <= 3 && Math.abs(item.width - b.lens.width) <= 3);
};
async function scrollTo(page, y) {
  // Several steps, as a finger would: the bar reads the scroll's direction.
  const from = await page.evaluate(() => window.scrollY);
  const steps = 8;
  for (let i = 1; i <= steps; i += 1) {
    await page.evaluate((v) => window.scrollTo(0, v), from + ((y - from) * i) / steps);
    await page.waitForTimeout(40);
  }
  await settle(page, 600);
}

try {
  // ---------- M1, M2, M8, M11 on the home page ----------
  const phone = await phonePage("phone");
  await open(phone, "/");
  let b = await readBar(phone);
  check(
    "M1",
    "five labelled tab links in order, labels whole, no button in the bar, Accueil current",
    b && { names: b.items.map((i) => i.name), whole: b.items.map((i) => i.whole), buttons: b.buttons, current: b.items.filter((i) => i.current === "page").map((i) => i.name) },
    b &&
      JSON.stringify(b.items.map((i) => i.name)) === JSON.stringify(TABS) &&
      b.items.every((i) => i.whole && i.shown) &&
      b.buttons === 0 &&
      b.items.filter((i) => i.current === "page").map((i) => i.name).join() === "Accueil",
  );
  check(
    "M2",
    "glass capsule: fixed, ≥10 px from the sides and bottom, radius ≥ 24, blurred, lens under Accueil",
    b && { position: b.position, left: b.left, right: b.right, bottom: b.bottom, radius: b.radius, blur: b.blur, lens: b.lens },
    b &&
      b.position === "fixed" &&
      b.left >= 10 && b.right >= 10 && b.bottom >= 10 &&
      b.radius >= 24 &&
      /blur\(/.test(b.blur) &&
      lensUnder(b, "Accueil"),
  );
  await phone.screenshot({ path: path.join(out, "m1-home-375.png") });

  // M8: the top bar on a root page.
  const top = await phone.evaluate(() => {
    const header = document.querySelector("header.topbar");
    const vis = (el) => {
      if (!el) return false;
      const r = el.getBoundingClientRect();
      const cs = getComputedStyle(el);
      return r.width > 0 && r.height > 0 && cs.visibility !== "hidden" && cs.display !== "none" && cs.opacity !== "0";
    };
    const search = header?.querySelector(".topbar-search");
    const sr = search?.getBoundingClientRect();
    return {
      brand: vis(header?.querySelector(".brand")),
      back: vis(header?.querySelector(".topbar-back")),
      calendar: vis(header?.querySelector(".topbar-calendar")),
      search: search ? { name: search.getAttribute("aria-label"), w: sr.width, h: sr.height, shown: vis(search) } : null,
    };
  });
  await phone.locator("header.topbar .topbar-search").click();
  await settle(phone, 400);
  const dialog = await phone.evaluate(() => {
    const d = document.querySelector(".search-sheet[role='dialog']");
    return { open: Boolean(d), focused: document.activeElement?.matches?.("input[type='search']") || false };
  });
  await phone.screenshot({ path: path.join(out, "m8-search-open.png") });
  await phone.keyboard.press("Escape");
  await settle(phone, 300);
  const closed = await phone.evaluate(() => !document.querySelector(".search-sheet"));
  if (!closed) {
    await phone.keyboard.press("Escape");
    await settle(phone, 300);
  }
  const closedAfter = await phone.evaluate(() => !document.querySelector(".search-sheet"));
  check(
    "M8",
    "root top bar: logo, no back, no calendar; search button (≥44 px, named) opens a focused search dialog; Escape closes",
    { ...top, dialog, closed: closedAfter },
    top.brand && !top.back && !top.calendar &&
      top.search?.shown && top.search.name === SEARCH_NAME && top.search.w >= 44 && top.search.h >= 44 &&
      dialog.open && dialog.focused && closedAfter,
  );

  // M11: the end of the page stays above the bar.
  await phone.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
  await settle(phone, 700);
  const end = await phone.evaluate(() => {
    const nav = document.querySelector("nav.tabbar").getBoundingClientRect();
    const shell = document.querySelector(".app-shell");
    // The last drawn box of the page: the footer, or the main column.
    const last = [...shell.children].filter((el) => !el.matches("nav.tabbar") && el.getBoundingClientRect().height > 0).pop();
    const lastText = [...(last?.querySelectorAll("a, p, span, h2, h3, li") || [])].filter((el) => el.getBoundingClientRect().height > 0).pop();
    return { barTop: nav.top, lastBottom: lastText ? lastText.getBoundingClientRect().bottom : null, last: last?.className || last?.tagName };
  });
  check("M11", "scrolled to the end, the last content ends above the bar", end, end.lastBottom !== null && end.lastBottom <= end.barTop + 1);
  await phone.screenshot({ path: path.join(out, "m11-home-end.png") });

  // ---------- M4: a tap ----------
  await open(phone, "/");
  await tab(phone, "Compétitions").tap();
  await phone.waitForURL(/\/competitions\/?(\?|$)/, { timeout: 20000 }).catch(() => {});
  await settle(phone, 900);
  b = await readBar(phone);
  check(
    "M4",
    "a tap on Compétitions opens /competitions/, the tab current, the lens under it",
    { url: pathOf(phone), current: b?.items.filter((i) => i.current === "page").map((i) => i.name), lens: b?.lens },
    /^\/competitions\/?(\?|$)/.test(pathOf(phone)) && b.items.find((i) => i.name === "Compétitions")?.current === "page" && lensUnder(b, "Compétitions"),
  );

  // ---------- M10 (competitions): two segments ----------
  const segments = (page) =>
    page.evaluate(() => {
      const nav = document.querySelector("nav.section-segments");
      if (!nav || getComputedStyle(nav).display === "none") return null;
      return [...nav.querySelectorAll("a")].map((a) => ({
        name: a.textContent.trim(),
        current: a.getAttribute("aria-current"),
        whole: a.scrollWidth <= a.clientWidth + 1,
        h: a.getBoundingClientRect().height,
      }));
    });
  const compSeg = await segments(phone);

  // ---------- M5: a drag from Compétitions to Joueurs ----------
  const from = await tab(phone, "Compétitions").boundingBox();
  const to = await tab(phone, "Joueurs").boundingBox();
  const startUrl = pathOf(phone);
  await phone.mouse.move(from.x + from.width / 2, from.y + from.height / 2);
  await phone.mouse.down();
  for (let i = 1; i <= 10; i += 1) {
    await phone.mouse.move(from.x + from.width / 2 + ((to.x - from.x) * i) / 10, from.y + from.height / 2);
    await phone.waitForTimeout(25);
  }
  const dragging = await readBar(phone);
  await phone.mouse.up();
  await phone.waitForURL(/\/joueurs\/?(\?|$)/, { timeout: 20000 }).catch(() => {});
  await settle(phone, 900);
  b = await readBar(phone);
  check(
    "M5",
    "a drag from Compétitions to Joueurs opens /joueurs/ (the lens followed the finger)",
    { from: startUrl, url: pathOf(phone), lensWhileDragging: dragging?.lens, current: b?.items.filter((i) => i.current === "page").map((i) => i.name) },
    /^\/joueurs\/?(\?|$)/.test(pathOf(phone)) &&
      b.items.find((i) => i.name === "Joueurs")?.current === "page" &&
      dragging?.lens && dragging.lens.left > from.x,
  );
  const playerSeg = await segments(phone);

  // ---------- M6: minimise on scroll ----------
  await phone.waitForLoadState("networkidle", { timeout: 20000 }).catch(() => {});
  const tall = await phone.evaluate(() => document.documentElement.scrollHeight - window.innerHeight);
  await scrollTo(phone, Math.min(700, tall));
  const mini = await readBar(phone);
  await phone.screenshot({ path: path.join(out, "m6-minimised.png") });
  await scrollTo(phone, Math.max(0, Math.min(700, tall) - 260));
  const back = await readBar(phone);
  // A tap on the shrunken bar expands it.
  await scrollTo(phone, Math.min(700, tall));
  const beforeTap = pathOf(phone);
  await bar(phone).tap();
  await settle(phone, 700);
  const tapped = await readBar(phone);
  check(
    "M6",
    "scrolled down: one tab, ≤ 90 px; scrolled up: five tabs; a tap on the shrunken bar expands it in place",
    {
      scrollable: tall,
      mini: mini && { mini: mini.mini, width: mini.width, shown: mini.items.filter((i) => i.shown).map((i) => i.name) },
      up: back && { mini: back.mini, shown: back.items.filter((i) => i.shown).length },
      tap: tapped && { mini: tapped.mini, url: pathOf(phone), before: beforeTap },
    },
    tall > 400 &&
      mini.mini && mini.width <= 90 && mini.items.filter((i) => i.shown).length === 1 &&
      !back.mini && back.items.filter((i) => i.shown).length === 5 &&
      !tapped.mini && pathOf(phone) === beforeTap,
  );

  // M6b: keyboard access while minimised (PR #435 Codex P2).
  await scrollTo(phone, 0);
  await scrollTo(phone, Math.min(700, tall));
  const kbMini = await phone.evaluate(() => {
    const nav = document.querySelector("nav.tabbar");
    const items = [...(nav?.querySelectorAll("a.tabbar-item") || [])];
    return {
      mini: Boolean(nav?.classList.contains("is-mini")),
      inactiveTabIndexes: items
        .filter((a) => a.getAttribute("aria-current") !== "page")
        .map((a) => a.tabIndex),
      activeTabIndex: items.find((a) => a.getAttribute("aria-current") === "page")?.tabIndex ?? null,
    };
  });
  await phone.evaluate(() => {
    document.querySelector("nav.tabbar a.tabbar-item[aria-current='page']")?.focus();
  });
  await settle(phone, 650);
  const kbAfterFocus = await readBar(phone);
  const kbTabIndexesAfter = await phone.evaluate(() =>
    [...document.querySelectorAll("nav.tabbar a.tabbar-item")].map((a) => a.tabIndex),
  );
  check(
    "M6b",
    "minimised tabbar hides inactive links from tab order (tabIndex=-1) and expands on keyboard focus",
    { kbMini, expandedMini: kbAfterFocus?.mini, expandedShown: kbAfterFocus?.items.filter((i) => i.shown).length, kbTabIndexesAfter },
    kbMini.mini &&
      kbMini.inactiveTabIndexes.length === 4 &&
      kbMini.inactiveTabIndexes.every((i) => i === -1) &&
      kbMini.activeTabIndex === 0 &&
      kbAfterFocus &&
      !kbAfterFocus.mini &&
      kbAfterFocus.items.filter((i) => i.shown).length === 5 &&
      kbTabIndexesAfter.every((i) => i === 0),
  );

  // ---------- M7 + M9: memory and the detail page's top bar ----------
  await open(phone, "/joueurs/");
  const playerLink = phone.locator("#main a[href*='id=p_']").first();
  await playerLink.waitFor({ timeout: 30000 });
  await playerLink.click();
  await phone.waitForURL(/[?&]id=p_/, { timeout: 30000 });
  await phone.locator("#main h1").first().waitFor({ timeout: 30000 });
  await settle(phone, 900);
  const playerUrl = pathOf(phone);
  const detailTop = await phone.evaluate(() => {
    const header = document.querySelector("header.topbar");
    const vis = (el) => {
      if (!el) return false;
      const r = el.getBoundingClientRect();
      const cs = getComputedStyle(el);
      return r.width > 0 && r.height > 0 && cs.visibility !== "hidden" && cs.display !== "none" && cs.opacity !== "0";
    };
    const backEl = header?.querySelector(".topbar-back");
    const r = backEl?.getBoundingClientRect();
    return {
      brand: vis(header?.querySelector(".brand")),
      back: backEl ? { shown: vis(backEl), w: r.width, h: r.height, name: (backEl.getAttribute("aria-label") || backEl.textContent).trim() } : null,
      segments: Boolean(document.querySelector("nav.section-segments") && getComputedStyle(document.querySelector("nav.section-segments")).display !== "none"),
      h1: document.querySelector("#main h1")?.textContent.trim(),
    };
  });
  await phone.screenshot({ path: path.join(out, "m9-player-top.png") });
  const h1Bottom = await phone.evaluate(() => document.querySelector("#main h1").getBoundingClientRect().bottom + window.scrollY);
  await scrollTo(phone, h1Bottom + 40);
  const condensed = await phone.evaluate(() => {
    const t = document.querySelector("header.topbar .topbar-title");
    return {
      text: t?.textContent.trim() || "",
      shown: t ? getComputedStyle(t).opacity !== "0" && t.getBoundingClientRect().width > 0 : false,
      cls: document.querySelector("header.topbar")?.className,
    };
  });
  await phone.screenshot({ path: path.join(out, "m9-player-condensed.png") });
  check(
    "M9a",
    "detail top bar: back button (≥44 px, named « Retour … »), no logo, no segments; the h1's text in the bar once scrolled under it",
    { detailTop, condensed },
    detailTop.back?.shown && detailTop.back.w >= 44 && detailTop.back.h >= 44 && /^Retour/.test(detailTop.back.name) &&
      !detailTop.brand && !detailTop.segments &&
      condensed.shown && condensed.text && condensed.text === detailTop.h1,
  );

  // M7: the memory. Scrolled down for M9a, the bar shows its current tab only (M6): back to the top first,
  // as a finger would, so the five tabs are there to tap.
  await scrollTo(phone, 0);
  await tab(phone, "Accueil").tap();
  await phone.waitForURL((u) => new URL(u).pathname === "/", { timeout: 20000 }).catch(() => {});
  await settle(phone, 700);
  const atHome = pathOf(phone);
  await tab(phone, "Joueurs").tap();
  await phone.waitForURL(/[?&]id=p_/, { timeout: 20000 }).catch(() => {});
  await settle(phone, 900);
  const remembered = pathOf(phone);
  await tab(phone, "Joueurs").tap();
  await phone.waitForURL((u) => /^\/joueurs\/?$/.test(new URL(u).pathname) && !new URL(u).searchParams.get("id"), { timeout: 20000 }).catch(() => {});
  await settle(phone, 700);
  const root = pathOf(phone);
  // A match opened from the home page keeps Accueil current.
  await open(phone, "/");
  const matchLink = phone.locator("#main a[href*='id=m_']").first();
  let fromHome = null;
  if (await matchLink.count()) {
    await matchLink.click();
    await phone.waitForURL(/[?&]id=m_/, { timeout: 30000 }).catch(() => {});
    await settle(phone, 900);
    const hb = await readBar(phone);
    fromHome = { url: pathOf(phone), current: hb?.items.filter((i) => i.current === "page").map((i) => i.name) };
  }
  check(
    "M7",
    "Joueurs → player → Accueil → Joueurs reopens the player; Joueurs again opens /joueurs/; a match opened from home keeps Accueil current",
    { playerUrl, atHome, remembered, root, fromHome },
    remembered === playerUrl && /^\/joueurs\/?$/.test(root.split("?")[0]) && !/[?&]id=/.test(root) &&
      fromHome && /[?&]id=m_/.test(fromHome.url) && fromHome.current?.join() === "Accueil",
  );

  // M9b: the back button returns to the page before.
  await open(phone, "/joueurs/");
  await phone.locator("#main a[href*='id=p_']").first().click();
  await phone.waitForURL(/[?&]id=p_/, { timeout: 30000 });
  await settle(phone, 700);
  await phone.locator("header.topbar .topbar-back").tap();
  await phone.waitForURL((u) => !new URL(u).searchParams.get("id"), { timeout: 20000 }).catch(() => {});
  await settle(phone, 500);
  check("M9b", "the back button returns to /joueurs/", pathOf(phone), /^\/joueurs\/?(\?|$)/.test(pathOf(phone)) && !/[?&]id=/.test(pathOf(phone)));

  // M7b: external deep link ownership after visiting Home (PR #435 Codex P2).
  await open(phone, "/");
  await open(phone, playerUrl);
  const extBar = await readBar(phone);
  const extCurrent = extBar?.items.filter((i) => i.current === "page").map((i) => i.name) || [];
  // Switch to Compétitions then back to Accueil to verify Home's remembered URL stayed at / (not overwritten).
  await tab(phone, "Compétitions").tap();
  await phone.waitForURL(/\/competitions\/?(\?|$)/, { timeout: 20000 }).catch(() => {});
  await settle(phone, 500);
  await tab(phone, "Accueil").tap();
  await phone.waitForURL((u) => new URL(u).pathname === "/" && !new URL(u).searchParams.get("id"), { timeout: 20000 }).catch(() => {});
  await settle(phone, 700);
  const extHomeUrl = pathOf(phone);
  check(
    "M7b",
    "external deep link to a player after visiting Home selects Joueurs and leaves Home's remembered URL at /",
    { playerUrl, extCurrent, extHomeUrl },
    extCurrent.join() === "Joueurs" && extHomeUrl.split("?")[0] === "/" && !/[?&]id=/.test(extHomeUrl),
  );

  // M7c: per-history-entry detail ownership across same URL visited from two different tabs (PR #435 Codex P2).
  {
    const histPage = await phonePage("m7c-history");
    await open(histPage, "/");
    const homePlayerLink = histPage.locator("#main a[href*='id=p_']").first();
    await homePlayerLink.waitFor({ timeout: 30000 });
    const sharedPlayerHref = await homePlayerLink.getAttribute("href");
    const sharedPlayerId = new URL(sharedPlayerHref, base).searchParams.get("id");
    // 1. Open player A from Home (Accueil owns this entry).
    await homePlayerLink.click();
    await histPage.waitForURL(new RegExp(`[?&]id=${sharedPlayerId}\\b`), { timeout: 30000 });
    await histPage.locator("#main h1").first().waitFor({ timeout: 30000 });
    await settle(histPage, 800);
    const sharedPlayerName = (await histPage.locator("#main h1").first().textContent())?.trim() || "";
    const firstVisitTab = (await readBar(histPage))?.items.filter((i) => i.current === "page").map((i) => i.name) || [];
    // 2. Tap Joueurs root.
    await tab(histPage, "Joueurs").tap();
    await histPage.waitForURL((u) => /^\/joueurs\/?$/.test(new URL(u).pathname) && !new URL(u).searchParams.get("id"), { timeout: 20000 });
    await settle(histPage, 800);
    // 3. Open the exact same player A from Joueurs (click matching link, or search for it if not on page 1).
    let playersMatch = histPage.locator(`#main a[href*='id=${sharedPlayerId}']`).first();
    if (!(await playersMatch.count()) && sharedPlayerName) {
      const searchBox = histPage.locator("#main input[type='search'], #main .players-search input").first();
      await searchBox.fill(sharedPlayerName);
      await settle(histPage, 1000);
      playersMatch = histPage.locator(`#main a[href*='id=${sharedPlayerId}']`).first();
    }
    await playersMatch.waitFor({ timeout: 20000 });
    await playersMatch.click();
    await histPage.waitForURL(new RegExp(`[?&]id=${sharedPlayerId}\\b`), { timeout: 30000 });
    await settle(histPage, 800);
    const secondVisitTab = (await readBar(histPage))?.items.filter((i) => i.current === "page").map((i) => i.name) || [];
    // 4. Press browser Back twice: must land on the original Home-owned player A entry with Accueil active.
    await histPage.goBack();
    await settle(histPage, 700);
    await histPage.goBack();
    await settle(histPage, 800);
    const backTwiceUrl = pathOf(histPage);
    const backTwiceTab = (await readBar(histPage))?.items.filter((i) => i.current === "page").map((i) => i.name) || [];
    // 5. Press browser Forward twice: must restore the Joueurs-owned entry.
    await histPage.goForward();
    await settle(histPage, 700);
    await histPage.goForward();
    await settle(histPage, 800);
    const fwdTwiceTab = (await readBar(histPage))?.items.filter((i) => i.current === "page").map((i) => i.name) || [];
    check(
      "M7c",
      "same player URL opened from Accueil then Joueurs: Back twice restores Accueil, Forward twice restores Joueurs",
      { sharedPlayerId, firstVisitTab, secondVisitTab, backTwiceUrl, backTwiceTab, fwdTwiceTab },
      firstVisitTab.join() === "Accueil" &&
        secondVisitTab.join() === "Joueurs" &&
        backTwiceUrl.includes(`id=${sharedPlayerId}`) &&
        backTwiceTab.join() === "Accueil" &&
        fwdTwiceTab.join() === "Joueurs",
    );
    // M7d (PR #435 Codex rev 4 P2): when two tabs remember the same detail URL, tapping the inactive tab
    // updates active highlight, lens, and TopBarBack fallback even when no URL navigation occurs.
    const beforeM7d = await histPage.evaluate(() => ({
      url: location.pathname + location.search,
      store: sessionStorage.getItem("vega:tabs"),
      homeHref: document.querySelector("nav.tabbar [data-tab='overview']")?.getAttribute("href"),
      playersHref: document.querySelector("nav.tabbar [data-tab='players']")?.getAttribute("href"),
    }));
    await tab(histPage, "Accueil").tap();
    await settle(histPage, 500);
    const sameUrlHomeBar = await readBar(histPage);
    const sameUrlHomeBack = await histPage.evaluate(() => document.querySelector("header.topbar .topbar-back")?.getAttribute("href") || null);
    const afterHomeTapUrl = pathOf(histPage);
    await tab(histPage, "Joueurs").tap();
    await settle(histPage, 500);
    const sameUrlPlayersBar = await readBar(histPage);
    const sameUrlPlayersBack = await histPage.evaluate(() => document.querySelector("header.topbar .topbar-back")?.getAttribute("href") || null);
    const afterPlayersTapUrl = pathOf(histPage);
    await tab(histPage, "Joueurs").tap();
    await histPage.waitForURL((u) => /^\/joueurs\/?$/.test(new URL(u).pathname) && !new URL(u).searchParams.get("id"), { timeout: 15000 }).catch(() => {});
    await settle(histPage, 500);
    const afterSecondPlayersTap = pathOf(histPage);
    check(
      "M7d",
      "switching between two tabs remembering the same detail URL updates active tab, lens, header fallback, and active-tab root tap",
      {
        beforeM7d,
        afterHomeTapUrl,
        homeCurrent: sameUrlHomeBar?.items.filter((i) => i.current === "page").map((i) => i.name),
        homeLens: sameUrlHomeBar ? lensUnder(sameUrlHomeBar, "Accueil") : false,
        homeBackHref: sameUrlHomeBack,
        afterPlayersTapUrl,
        playersCurrent: sameUrlPlayersBar?.items.filter((i) => i.current === "page").map((i) => i.name),
        playersLens: sameUrlPlayersBar ? lensUnder(sameUrlPlayersBar, "Joueurs") : false,
        playersBackHref: sameUrlPlayersBack,
        afterSecondPlayersTap,
      },
      sameUrlHomeBar?.items.find((i) => i.name === "Accueil")?.current === "page" &&
        lensUnder(sameUrlHomeBar, "Accueil") &&
        /^\/(\?|$)/.test(sameUrlHomeBack || "") &&
        sameUrlPlayersBar?.items.find((i) => i.name === "Joueurs")?.current === "page" &&
        lensUnder(sameUrlPlayersBar, "Joueurs") &&
        /^\/joueurs\/?(\?|$)/.test(sameUrlPlayersBack || "") &&
        /^\/joueurs\/?(\?|$)/.test(afterSecondPlayersTap) &&
        !/[?&]id=/.test(afterSecondPlayersTap),
    );
    await histPage.context().close();
  }

  // M9c: TopBarBack without Navigation API after replaceState tab switch (PR #435 Codex P2).
  {
    const noNav = await phonePage("no-nav-api");
    await noNav.addInitScript(() => {
      try {
        Object.defineProperty(window, "navigation", { value: undefined, configurable: true });
      } catch {
        delete window.navigation;
      }
    });
    await open(noNav, playerUrl);
    await noNav.locator("#main .research-tabs button").nth(1).click();
    await settle(noNav, 500);
    const afterTabUrl = pathOf(noNav);
    await noNav.locator("header.topbar .topbar-back").tap();
    await noNav.waitForURL((u) => /^\/joueurs\/?$/.test(new URL(u).pathname) && !new URL(u).searchParams.get("id"), { timeout: 15000 }).catch(() => {});
    await settle(noNav, 500);
    const afterBackHref = noNav.url();
    const afterBackPath = /^https?:/.test(afterBackHref) ? pathOf(noNav) : afterBackHref;
    check(
      "M9c",
      "without Navigation API: direct player open + replaceState tab switch -> TopBarBack opens /joueurs/ fallback",
      { playerUrl, afterTabUrl, afterBackPath },
      afterTabUrl !== playerUrl && /^\/joueurs\/?(\?|$)/.test(afterBackPath) && !/[?&]id=/.test(afterBackPath),
    );
    await noNav.context().close();
  }

  // M9e (PR #435 Codex rev 4 P2): without Navigation API, direct open Player A -> Club -> Player A pushes a new
  // entry (A -> Club -> A) rather than popping Club from the fallback trail; TopBarBack returns to Club.
  {
    const loopPage = await phonePage("no-nav-loop");
    await loopPage.addInitScript(() => {
      try {
        Object.defineProperty(window, "navigation", { value: undefined, configurable: true });
      } catch {
        delete window.navigation;
      }
    });
    const playerId = new URL(playerUrl, base).searchParams.get("id");
    await open(loopPage, playerUrl);
    const clubLink = loopPage.locator("#main a[href*='/clubs'][href*='id=t_']").first();
    await clubLink.waitFor({ timeout: 20000 });
    await clubLink.click();
    await loopPage.waitForURL((u) => /^\/clubs\/?$/.test(new URL(u).pathname) && Boolean(new URL(u).searchParams.get("id")), { timeout: 20000 });
    await settle(loopPage, 900);
    const clubUrl = pathOf(loopPage);
    let backToPlayer = loopPage.locator(`#main a[href*='id=${playerId}']:visible`).first();
    if (!(await backToPlayer.count())) {
      const squadTab = loopPage.locator("#main .research-tabs button").filter({ hasText: /Effectif/i }).first();
      await squadTab.scrollIntoViewIfNeeded();
      await squadTab.click();
      await settle(loopPage, 900);
      backToPlayer = loopPage.locator(`#main a[href*='id=${playerId}']:visible`).first();
    }
    await backToPlayer.waitFor({ timeout: 20000 });
    await backToPlayer.scrollIntoViewIfNeeded();
    await backToPlayer.click();
    await loopPage.waitForURL(new RegExp(`[?&]id=${playerId}\\b`), { timeout: 20000 });
    await settle(loopPage, 800);
    const revisitUrl = pathOf(loopPage);
    await loopPage.locator("header.topbar .topbar-back").tap();
    await loopPage.waitForURL((u) => /^\/(clubs|joueurs)\/?$/.test(new URL(u).pathname), { timeout: 15000 }).catch(() => {});
    await settle(loopPage, 800);
    const afterLoopBack = pathOf(loopPage);
    check(
      "M9e",
      "without Navigation API: Player A -> Club -> Player A keeps Club in fallback trail so TopBarBack returns to Club",
      { playerUrl, clubUrl, revisitUrl, afterLoopBack },
      /^\/clubs\/?(\?|$)/.test(clubUrl) &&
        revisitUrl.includes(`id=${playerId}`) &&
        /^\/clubs\/?(\?|$)/.test(afterLoopBack) &&
        /[?&]id=t_/.test(afterLoopBack),
    );
    await loopPage.context().close();
  }

  // M9d: standings-only club profile (/clubs/?clubLeague=...&clubSeason=...&clubTeam=...) is a detail page (PR #435 Codex rev 3 P2).
  {
    const stPage = await phonePage("standings-club");
    const standingsClubUrl = "/clubs/?clubLeague=l_0ErfuF&clubLeagueName=Premier%20League&clubSeason=2026%2F2027&clubTeam=Arsenal";
    await open(stPage, standingsClubUrl);
    const stTop = await stPage.evaluate(() => {
      const header = document.querySelector("header.topbar");
      const vis = (el) => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const cs = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && cs.visibility !== "hidden" && cs.display !== "none" && cs.opacity !== "0";
      };
      const backEl = header?.querySelector(".topbar-back");
      const r = backEl?.getBoundingClientRect();
      return {
        isDetail: Boolean(header?.classList.contains("is-detail")),
        brand: vis(header?.querySelector(".brand")),
        back: backEl ? { shown: vis(backEl), w: Math.round(r.width), h: Math.round(r.height) } : null,
        segments: vis(document.querySelector("nav.section-segments")),
      };
    });
    await tab(stPage, "Équipes").tap();
    await stPage.waitForURL((u) => /^\/clubs\/?$/.test(new URL(u).pathname) && !new URL(u).searchParams.get("clubTeam"), { timeout: 15000 }).catch(() => {});
    await settle(stPage, 600);
    const afterEquipesTap = pathOf(stPage);
    check(
      "M9d",
      "standings-only club profile is a detail page: TopBarBack shown (>=44 px), no logo/segments, tapping active Équipes tab opens /clubs/",
      { stTop, afterEquipesTap },
      stTop.isDetail &&
        !stTop.brand &&
        stTop.back?.shown &&
        stTop.back.w >= 44 &&
        stTop.back.h >= 44 &&
        !stTop.segments &&
        /^\/clubs\/?(\?|$)/.test(afterEquipesTap) &&
        !/[?&]clubTeam=/.test(afterEquipesTap),
    );
    await stPage.context().close();
  }

  // ---------- M10: segments ----------
  await open(phone, "/clubs/");
  const clubSeg = await segments(phone);
  await phone.screenshot({ path: path.join(out, "m10-clubs-segments.png") });
  await phone.locator("nav.section-segments").getByRole("link", { name: "Nations" }).tap();
  await phone.waitForURL(/\/nations\/?(\?|$)/, { timeout: 20000 }).catch(() => {});
  await settle(phone, 700);
  const nationSeg = await segments(phone);
  b = await readBar(phone);
  check(
    "M10",
    "segments: Clubs · Nations (Clubs current, whole, ≥ 30 px), Nations opens /nations/ with Équipes current; 3 on /joueurs/, 2 on /competitions/",
    { clubSeg, nationSeg, url: pathOf(phone), currentTab: b?.items.filter((i) => i.current === "page").map((i) => i.name), playerSeg, compSeg },
    clubSeg?.map((s) => s.name).join() === "Clubs,Nations" &&
      clubSeg[0].current === "page" && clubSeg.every((s) => s.whole && s.h >= 30) &&
      /^\/nations\/?(\?|$)/.test(pathOf(phone)) &&
      nationSeg?.find((s) => s.name === "Nations")?.current === "page" &&
      b.items.find((i) => i.name === "Équipes")?.current === "page" &&
      playerSeg?.length === 3 && playerSeg.every((s) => s.whole) &&
      compSeg?.length === 2 && compSeg.every((s) => s.whole),
  );

  // ---------- M3: 320 px ----------
  const narrow = await phonePage("narrow", { width: 320, height: 640 });
  await open(narrow, "/");
  const nb = await readBar(narrow);
  await narrow.screenshot({ path: path.join(out, "m3-home-320.png") });
  b = await (async () => {
    await open(phone, "/");
    return readBar(phone);
  })();
  check(
    "M3",
    "320 px: five whole labels; no sideways scroll at 320 and 375 px",
    { whole320: nb?.items.map((i) => i.whole), sideways320: nb?.sideways, sideways375: b?.sideways },
    nb && nb.items.length === 5 && nb.items.every((i) => i.whole && i.shown) && nb.sideways <= 0 && b.sideways <= 0,
  );

  // ---------- M12: reduced motion ----------
  const calm = await phonePage("calm", { reducedMotion: "reduce" });
  await open(calm, "/");
  const cb = await readBar(calm);
  const zero = (v) => !v || v.split(",").every((d) => parseFloat(d) === 0);
  check("M12", "reduced motion: no transition on the lens nor the bar", { lens: cb?.lens?.transition, bar: cb?.barTransition }, cb && zero(cb.lens?.transition) && zero(cb.barTransition));

  // ---------- M13: desktop unchanged ----------
  const desk = await browser.newContext({ viewport: { width: 1280, height: 900 }, locale: "fr-FR", colorScheme: "dark" });
  const dp = await desk.newPage();
  await dp.addInitScript(() => localStorage.setItem("vega.consent.v1", JSON.stringify({ measurement: false, at: "2026-11-25T12:00:00Z" })));
  dp.on("pageerror", (e) => consoleLog.push(`desktop pageerror ${String(e).slice(0, 300)}`));
  await dp.goto(new URL("/clubs/", base).href, { waitUntil: "domcontentloaded" });
  await dp.waitForLoadState("networkidle", { timeout: 20000 }).catch(() => {});
  await settle(dp);
  const deskState = await dp.evaluate(() => {
    const shown = (sel) => {
      const el = document.querySelector(sel);
      if (!el) return false;
      const cs = getComputedStyle(el);
      const r = el.getBoundingClientRect();
      return cs.display !== "none" && cs.visibility !== "hidden" && r.width > 0 && r.height > 0;
    };
    return { tabbar: shown("nav.tabbar"), segments: shown("nav.section-segments"), back: shown("header.topbar .topbar-back"), menus: shown("header.topbar .main-nav"), search: shown("header.topbar .topbar-search") };
  });
  await dp.screenshot({ path: path.join(out, "m13-desktop-clubs.png") });
  check("M13", "1280 px: no tab bar, no segments, no back button, no phone search button; header menus shown", deskState,
    !deskState.tabbar && !deskState.segments && !deskState.back && !deskState.search && deskState.menus);
  await desk.close();

  // ---------- M14: WebKit ----------
  let wk = null;
  try {
    const wkb = await webkit.launch();
    const wctx = await wkb.newContext({ viewport: { width: 390, height: 844 }, locale: "fr-FR", colorScheme: "dark", hasTouch: true });
    const wp = await wctx.newPage();
    await wp.addInitScript(() => localStorage.setItem("vega.consent.v1", JSON.stringify({ measurement: false, at: "2026-11-25T12:00:00Z" })));
    wp.on("pageerror", (e) => consoleLog.push(`webkit pageerror ${String(e).slice(0, 300)}`));
    await open(wp, "/");
    wk = await readBar(wp);
    await wp.screenshot({ path: path.join(out, "m14-webkit-390.png") });
    await wkb.close();
  } catch (error) {
    wk = { error: String(error).slice(0, 300) };
  }
  check("M14", "WebKit 390 px: five whole labels, blurred bar", wk && { names: wk.items?.map((i) => i.name), whole: wk.items?.map((i) => i.whole), blur: wk.blur, error: wk.error },
    wk?.items?.length === 5 && wk.items.every((i) => i.whole && i.shown) && /blur\(/.test(wk.blur));

  // ---------- Light theme screenshot (evidence only) ----------
  const light = await browser.newContext({ viewport: { width: 375, height: 812 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true, locale: "fr-FR", colorScheme: "light" });
  const lp = await light.newPage();
  await lp.addInitScript(() => {
    localStorage.setItem("vega.consent.v1", JSON.stringify({ measurement: false, at: "2026-11-25T12:00:00Z" }));
    localStorage.setItem("statarena.theme", "light");
  });
  await open(lp, "/");
  await lp.screenshot({ path: path.join(out, "light-home-375.png") });
  await light.close();
} catch (error) {
  check("RUN", "the run completes", String(error.stack || error).slice(0, 600), false);
} finally {
  await browser.close();
}

const errors = consoleLog.filter((line) => !/Failed to load resource|ERR_|net::|vercel|_vercel|speed-insights/i.test(line));
check("X1", "no page error and no console error", errors.slice(0, 20), errors.length === 0);

const passed = results.filter((r) => r.pass).length;
await writeFile(
  path.join(out, "evidence.json"),
  JSON.stringify(
    {
      test: "tests/e2e/mobile-app-shell.e2e.mjs",
      issue: "GH #422 / VI-219",
      ranAt: new Date().toISOString(),
      setup: { base, viewport: "375×812 (isMobile, touch, fr-FR, dark), 320×640, 1280×900, WebKit 390×844", consent: "vega.consent.v1 stored (measurement off)" },
      rerun: `PLAYWRIGHT_CORE=<playwright-core> node tests/e2e/mobile-app-shell.e2e.mjs ${base} ${out}`,
      summary: `${passed}/${results.length} checks passed`,
      results,
      console: consoleLog,
    },
    null,
    2,
  ),
);
console.log(`\n${passed}/${results.length} checks passed — evidence in ${out}`);
process.exit(passed === results.length ? 0 : 1);
