// E2E — UI homogeneity Phase B (FAILURE_MODES § 90.3; GitHub #332, VI-186). Written before the implementation.
//
// Failure modes and expected outcomes (dark theme, 1440 px desktop & 390 px phone):
//  H1 (1440 px) « Vos joueurs cette semaine » & « Ils ont aussi brillé » render as hairline article.card with
//               transparent bg, 0 px radius, 1 px top border, internal .home-kicker, 0 .home-list-card, 2 columns,
//               <a> rows linking to /joueurs with id=, and 999 px grade pills.
//  H2 (390 px)  1 column, 5 rows visible before clicking the 40 px fold pill, all rows visible after.
//  F1           /clubs?clubsView=saved: 0 <select> in main; .matches-view-switch pill track (999 px, ivory active);
//               list pills with aria-pressed & counts; switching to « À suivre » changes rows; « + Nouvelle liste »
//               inline creation selects new pill & persists to statarena.research.v1; rows render Media & link to
//               /clubs?…id=; removing an entry updates DOM & localStorage; hairline card with kicker.
//  F2           /joueurs?playersView=lists: same Favoris checks for players.
//  F3           Empty list renders empty message + filled ivory pill CTA link.
//  C1           0 `main select` across /, /clubs?clubsView=explore, /joueurs, /nations, /competitions,
//               /matchs?id=<featured>, /matchs, /archives, /power-ranking, /clubs?id=t_41iFW3.
//  C2           Every visible `main input[type="search"]` sits inside a borderless 999 px pill with transparent input.
//  C3           Every visible .segmented-control, .matches-view-switch, .match-view-tabs and .research-tabs has
//               999 px radius and active item background rgb(244, 241, 234).
//  C4           Clubs « Pays » SelectPill opens a 22 px borderless dialog with a filter field; picking « France »
//               updates trigger text and club count.
//  C5           Competition page round SelectPill (#matchday-choice) opens its panel and picking another round
//               updates the displayed round.
//  P1           Player profile advanced & compare views (/joueurs?id=...&playerView=advanced|compare):
//               0 `main select`, >= 2 `.select-pill` triggers in advanced (Minutes minimum + Distribution Tri),
//               choosing a SelectPill option updates trigger text, and >= 1 visible `main input[type="search"]`
//               on compare passing the borderless 999 px pill / transparent input invariant.
//  P2 (390 px)  Player advanced view: 0 px page-level sideways scroll on each sub-view
//               (Synthèse du rôle, Télémétrie, Distribution complète).
//  X1           Zero uncaught page errors.
//
//   node tests/e2e/ui-homogeneity.e2e.mjs <base url> <evidence dir>
import { mkdir, writeFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { join } from "node:path";

const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_CORE || "playwright");
const [base = "http://127.0.0.1:3140", out = "/tmp/ui-homogeneity-e2e"] = process.argv.slice(2);
await mkdir(out, { recursive: true });

const IVORY = "rgb(244, 241, 234)";
const isPill = (v) => v === "999px" || parseFloat(v) >= 100;
const results = [];
const errors = [];
const check = (id, expected, actual, ok) => {
  results.push({ id, expected, actual, ok: Boolean(ok) });
  console.log(`${ok ? "PASS" : "FAIL"} ${id} — ${expected} — ${JSON.stringify(actual)}`);
};

const SEED_RESEARCH = {
  version: 1,
  activeList: "main",
  lists: [
    {
      id: "main",
      name: "Ma sélection",
      entries: [
        { id: "t_41iFW3", kind: "clubs", name: "Paris Saint-Germain FC", season: "2026/2027", imageUrl: "" },
        { id: "t_0RhqmW", kind: "clubs", name: "AS Roma", season: "2026/2027", imageUrl: "" },
        { id: "t_0dVrhE", kind: "clubs", name: "FC Porto", season: "2026/2027", imageUrl: "" },
        { id: "p_1aV8Nj", kind: "players", name: "Pau Víctor", season: "2026/2027", imageUrl: "" },
        { id: "p_1XQIwf", kind: "players", name: "A. Murić", season: "2026/2027", imageUrl: "" },
        { id: "p_3dJvEM", kind: "players", name: "Abdallah Sima", season: "2026/2027", imageUrl: "" },
        { id: "p_2DQMAL", kind: "players", name: "Raphinha", season: "2026/2027", imageUrl: "" },
        { id: "t_486gYN", kind: "nations", name: "Espagne", season: "2026/2027", imageUrl: "" },
      ],
    },
    {
      id: "watch",
      name: "À suivre",
      entries: [
        { id: "t_41iFW3", kind: "clubs", name: "Paris Saint-Germain FC", season: "2026/2027", imageUrl: "" },
        { id: "p_1aV8Nj", kind: "players", name: "Pau Víctor", season: "2026/2027", imageUrl: "" },
      ],
    },
  ],
  views: [],
  templates: [],
  comparison: [],
  settings: {
    columns: ["matches", "minutes", "grade", "goals", "assists", "xg", "xa", "chancesCreated"],
    scatter: { x: "xg", y: "xa" },
    comparisonMetrics: ["grade", "goals", "assists", "xg", "xa", "chancesCreated"],
  },
};

const browser = await chromium.launch();
async function makeContext(viewport = { width: 1440, height: 900 }, seed = SEED_RESEARCH) {
  const context = await browser.newContext({ locale: "fr-FR", colorScheme: "dark", viewport });
  const page = await context.newPage();
  await page.addInitScript((state) => {
    localStorage.setItem("vega.consent.v1", JSON.stringify({ measurement: false, at: "2026-12-01T00:00:00Z" }));
    if (state) localStorage.setItem("statarena.research.v1", JSON.stringify(state));
  }, seed);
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

async function inspectRouteControls(page, route) {
  return page.evaluate((rName) => {
    const visible = (el) => {
      const r = el.getBoundingClientRect();
      return r.width > 0 && r.height > 0 && getComputedStyle(el).visibility !== "hidden";
    };
    const selects = [...document.querySelectorAll("main select")].map((s) => ({
      route: rName,
      id: s.id || "",
      label: s.getAttribute("aria-label") || "",
    }));
    const badSearches = [];
    for (const input of document.querySelectorAll('main input[type="search"]')) {
      if (!visible(input)) continue;
      const ics = getComputedStyle(input);
      let pillAncestor = null;
      let cur = input.parentElement;
      while (cur && cur !== document.body) {
        const cs = getComputedStyle(cur);
        const rad = parseFloat(cs.borderTopLeftRadius) || 0;
        if (rad >= 100 || cs.borderTopLeftRadius === "999px") {
          pillAncestor = {
            cls: cur.className,
            radius: cs.borderTopLeftRadius,
            borderTop: parseFloat(cs.borderTopWidth) || 0,
            borderBottom: parseFloat(cs.borderBottomWidth) || 0,
          };
          break;
        }
        cur = cur.parentElement;
      }
      const transparent = ics.backgroundColor === "rgba(0, 0, 0, 0)" || ics.backgroundColor === "transparent";
      const ok = Boolean(pillAncestor && pillAncestor.borderTop === 0 && pillAncestor.borderBottom === 0 && transparent);
      if (!ok) {
        badSearches.push({
          route: rName,
          label: input.getAttribute("aria-label") || input.placeholder || "",
          inputBg: ics.backgroundColor,
          pillAncestor,
        });
      }
    }
    const badTabs = [];
    for (const el of document.querySelectorAll("main .segmented-control, main .matches-view-switch, main .match-view-tabs, main .research-tabs")) {
      if (!visible(el)) continue;
      const cs = getComputedStyle(el);
      const rad = parseFloat(cs.borderTopLeftRadius) || 0;
      const active = el.querySelector('[aria-pressed="true"], [aria-selected="true"], [aria-current="page"]');
      const acs = active ? getComputedStyle(active) : null;
      const okRad = rad >= 100 || cs.borderTopLeftRadius === "999px";
      const okActive = !active || acs.backgroundColor === "rgb(244, 241, 234)";
      if (!okRad || !okActive) {
        badTabs.push({
          route: rName,
          cls: el.className,
          radius: cs.borderTopLeftRadius,
          activeBg: acs?.backgroundColor || null,
        });
      }
    }
    return { selects, badSearches, badTabs };
  }, route);
}

try {
  // ---------- H1 (Desktop 1440) ----------
  let featuredHref = "/matchs?id=m_36394c";
  {
    const { context, page } = await makeContext({ width: 1440, height: 900 });
    await page.goto(base + "/", { waitUntil: "load", timeout: 120000 });
    await page.waitForSelector(".home-page .home-bento", { timeout: 90000 });
    await page.waitForSelector('[aria-labelledby="home-yours"]', { timeout: 25000 }).catch(() => {});
    await page.waitForSelector('[aria-labelledby="home-also"]', { timeout: 25000 });
    await page.waitForTimeout(500);

    featuredHref = (await page.locator(".home-motw a[href*='/matchs']").first().getAttribute("href").catch(() => null)) || featuredHref;

    await run("H1", async () => {
      const inspectCard = (labelledby) =>
        page.evaluate((lbl) => {
          const el = document.querySelector(`[aria-labelledby="${lbl}"]`);
          if (!el) return null;
          const cs = getComputedStyle(el);
          const rows = [...el.querySelectorAll(".home-list-row")];
          const cols = new Set(rows.map((r) => Math.round(r.getBoundingClientRect().left))).size;
          const grades = [...el.querySelectorAll(".home-grade")].map((g) => getComputedStyle(g).borderTopLeftRadius);
          return {
            tag: el.tagName,
            hasCard: el.classList.contains("card"),
            bg: cs.backgroundColor,
            radius: cs.borderTopLeftRadius,
            borderTop: cs.borderTopWidth,
            hasKicker: Boolean(el.querySelector(".home-kicker")),
            listCardCount: el.querySelectorAll(".home-list-card").length,
            rows: rows.length,
            columns: cols,
            allPlayerLinks: rows.every((r) => {
              if (r.tagName !== "A") return false;
              const href = r.getAttribute("href") || "";
              return /\/joueurs/.test(href) && /[?&]id=/.test(href);
            }),
            gradesPill: grades.length === rows.length && grades.every((r) => r === "999px" || parseFloat(r) >= 100),
          };
        }, labelledby);

      const yours = await inspectCard("home-yours");
      const also = await inspectCard("home-also");
      if (yours) await page.locator('[aria-labelledby="home-yours"]').screenshot({ path: join(out, "h1-home-yours-1440.png") });
      if (also) await page.locator('[aria-labelledby="home-also"]').screenshot({ path: join(out, "h1-home-also-1440.png") });
      const cardOk = (c) =>
        Boolean(c) &&
        c.hasCard &&
        c.bg === "rgba(0, 0, 0, 0)" &&
        c.radius === "0px" &&
        c.borderTop === "1px" &&
        c.hasKicker &&
        c.listCardCount === 0 &&
        c.rows >= 2 &&
        c.columns === 2 &&
        c.allPlayerLinks &&
        c.gradesPill;
      check("H1", "both home sections are hairline .card with kicker, 0 .home-list-card, 2 cols, player <a> links, pill grades", { yours, also }, cardOk(yours) && cardOk(also));
    });
    await context.close();
  }

  // ---------- H2 (Phone 390) ----------
  {
    const { context, page } = await makeContext({ width: 390, height: 844 });
    await page.goto(base + "/", { waitUntil: "load", timeout: 120000 });
    await page.waitForSelector('[aria-labelledby="home-also"]', { timeout: 60000 });
    await page.waitForTimeout(500);
    await run("H2", async () => {
      const card = page.locator('[aria-labelledby="home-also"]');
      await card.scrollIntoViewIfNeeded();
      const total = await card.locator(".home-list-row").count();
      const before = await card.locator(".home-list-row:visible").count();
      const cols = await card.evaluate((n) => new Set([...n.querySelectorAll(".home-list-row")].slice(0, 2).map((r) => Math.round(r.getBoundingClientRect().left))).size);
      const toggle = card.locator(".phone-fold-toggle");
      const tStyle = await toggle.evaluate((n) => ({ h: Math.round(n.getBoundingClientRect().height), radius: getComputedStyle(n).borderTopLeftRadius }));
      await card.screenshot({ path: join(out, "h2-home-also-390.png") });
      await toggle.click();
      await page.waitForTimeout(200);
      const after = await card.locator(".home-list-row:visible").count();
      check("H2", "390 px: 1 col, 5 rows visible, 40 px fold pill opens all", { total, before, after, cols, tStyle },
        total > 5 && before === 5 && after === total && cols === 1 && tStyle.h === 40 && isPill(tStyle.radius));
    });
    await context.close();
  }

  // ---------- F1, F2, F3 (Favoris Clubs / Players / Empty) ----------
  {
    const { context, page } = await makeContext({ width: 1440, height: 900 });
    await run("F1", async () => {
      await page.goto(base + "/clubs?clubsView=saved", { waitUntil: "load", timeout: 120000 });
      await page.waitForSelector(".matches-view-switch a", { timeout: 30000 });
      await page.waitForTimeout(500);
      await page.screenshot({ path: join(out, "f1-clubs-favoris-1440.png") });
      const init = await page.evaluate(() => {
        const nav = document.querySelector(".matches-view-switch");
        const activeNav = nav?.querySelector('[aria-current="page"]');
        const pills = [...document.querySelectorAll(".favorites-lists .favorites-list-pill")];
        const card = document.querySelector(".favorites-card");
        const ccs = card ? getComputedStyle(card) : null;
        const rows = [...document.querySelectorAll(".favorites-rows > li")];
        return {
          selects: document.querySelectorAll("main select").length,
          navRadius: nav ? getComputedStyle(nav).borderTopLeftRadius : null,
          navActiveBg: activeNav ? getComputedStyle(activeNav).backgroundColor : null,
          listPills: pills.map((p) => ({ text: p.textContent.trim(), pressed: p.getAttribute("aria-pressed") })),
          hasKicker: Boolean(card?.querySelector(".favorites-kicker")),
          cardHairline: Boolean(ccs && ccs.borderTopWidth === "1px" && ccs.borderTopLeftRadius === "0px" && ccs.backgroundColor === "rgba(0, 0, 0, 0)"),
          rowCount: rows.length,
          allHaveMedia: rows.every((li) => Boolean(li.querySelector("img, .crest, .media-initials"))),
          allLinkClubs: rows.every((li) => {
            const a = li.querySelector("a");
            return Boolean(a && /\/clubs/.test(a.getAttribute("href") || "") && /[?&]id=/.test(a.getAttribute("href") || ""));
          }),
        };
      });
      // Switch to « À suivre »
      await page.locator(".favorites-lists .favorites-list-pill", { hasText: "À suivre" }).click();
      await page.waitForTimeout(200);
      const watchRows = await page.locator(".favorites-rows > li").count();
      // Remove the 1 club from « À suivre »
      await page.locator(".favorites-rows .research-bookmark").first().click();
      await page.waitForTimeout(250);
      const afterRemove = await page.evaluate(() => ({
        rows: document.querySelectorAll(".favorites-rows > li").length,
        storedWatchClubs: (JSON.parse(localStorage.getItem("statarena.research.v1") || "{}").lists || [])
          .find((l) => l.id === "watch")
          ?.entries.filter((e) => e.kind === "clubs").length,
      }));
      // Check F3 (empty state right here on the now-empty « À suivre » list!)
      const emptyInfo = await page.evaluate(() => {
        const empty = document.querySelector(".favorites-empty, .favorites-card .empty");
        const cta = document.querySelector(".favorites-card a.favorites-empty-cta, .favorites-card a.button-primary");
        const ctaCs = cta ? getComputedStyle(cta) : null;
        return {
          hasEmpty: Boolean(empty && empty.textContent.trim().length > 0),
          ctaHref: cta?.getAttribute("href") || null,
          ctaBg: ctaCs?.backgroundColor || null,
          ctaRadius: ctaCs?.borderTopLeftRadius || null,
        };
      });
      // Create a new list via inline form
      await page.locator(".favorites-new-trigger").click();
      await page.locator(".favorites-new-form input").fill("Mercato été");
      await page.locator('.favorites-new-form button[type="submit"]').click();
      await page.waitForTimeout(250);
      const afterCreate = await page.evaluate(() => {
        const pills = [...document.querySelectorAll(".favorites-lists .favorites-list-pill")];
        const created = pills.find((p) => p.textContent.includes("Mercato été"));
        const stored = (JSON.parse(localStorage.getItem("statarena.research.v1") || "{}").lists || []).some((l) => l.name === "Mercato été");
        return { pressed: created?.getAttribute("aria-pressed") || null, stored };
      });
      const okF1 =
        init.selects === 0 &&
        isPill(init.navRadius) &&
        init.navActiveBg === IVORY &&
        init.listPills.length >= 2 &&
        init.hasKicker &&
        init.cardHairline &&
        init.rowCount === 3 &&
        init.allHaveMedia &&
        init.allLinkClubs &&
        watchRows === 1 &&
        afterRemove.rows === 0 &&
        afterRemove.storedWatchClubs === 0 &&
        afterCreate.pressed === "true" &&
        afterCreate.stored;
      check("F1", "Clubs Favoris: 0 select, pill track, list pills, inline create, hairline card, Media + links, remove persists",
        { init, watchRows, afterRemove, afterCreate }, okF1);
      check("F3", "Empty list shows message + filled ivory CTA pill", emptyInfo,
        emptyInfo.hasEmpty && Boolean(emptyInfo.ctaHref) && emptyInfo.ctaBg === IVORY && isPill(emptyInfo.ctaRadius));
    });

    await run("F2", async () => {
      // Switch back to main list via /joueurs?playersView=lists
      await page.evaluate(() => {
        const d = JSON.parse(localStorage.getItem("statarena.research.v1"));
        d.activeList = "main";
        localStorage.setItem("statarena.research.v1", JSON.stringify(d));
      });
      await page.goto(base + "/joueurs?playersView=lists", { waitUntil: "load", timeout: 120000 });
      await page.waitForSelector(".favorites-card", { timeout: 30000 });
      await page.waitForTimeout(400);
      await page.screenshot({ path: join(out, "f2-players-favoris-1440.png") });
      const info = await page.evaluate(() => {
        const card = document.querySelector(".favorites-card");
        const ccs = card ? getComputedStyle(card) : null;
        const rows = [...document.querySelectorAll(".favorites-rows > li")];
        return {
          selects: document.querySelectorAll("main select").length,
          hasKicker: Boolean(card?.querySelector(".favorites-kicker")),
          cardHairline: Boolean(ccs && ccs.borderTopWidth === "1px" && ccs.borderTopLeftRadius === "0px"),
          rows: rows.length,
          allHaveMedia: rows.every((li) => Boolean(li.querySelector("img, .player-avatar, .media-initials"))),
          allLinkPlayers: rows.every((li) => {
            const a = li.querySelector("a");
            return Boolean(a && /\/joueurs/.test(a.getAttribute("href") || "") && /[?&]id=/.test(a.getAttribute("href") || ""));
          }),
        };
      });
      check("F2", "Players Favoris: 0 select, hairline card + kicker, Media + player links", info,
        info.selects === 0 && info.hasKicker && info.cardHairline && info.rows === 4 && info.allHaveMedia && info.allLinkPlayers);
    });
    await context.close();
  }

  // ---------- C1, C2, C3, C4, C5 (Controls homogeneity across routes) ----------
  {
    const { context, page } = await makeContext({ width: 1440, height: 900 });
    const allSelects = [];
    const allBadSearches = [];
    const allBadTabs = [];

    const routes = [
      ["/", ".home-bento"],
      ["/clubs?clubsView=explore", ".club-directory-toolbar"],
      ["/joueurs?playersView=table", ".player-directory-toolbar"],
      ["/nations", ".segmented-control"],
      ["/competitions", ".edition-head--page, .competition-card"],
      [featuredHref, ".match-view-tabs"],
      ["/matchs", ".calendar-day-head, .home-settings"],
      ["/archives", ".home-settings"],
      ["/power-ranking", ".power-tabs"],
      ["/clubs?id=t_41iFW3", ".team-hero"],
    ];

    for (const [route, sel] of routes) {
      await page.goto(new URL(route, base).href, { waitUntil: "load", timeout: 120000 });
      await page.waitForSelector(sel, { timeout: 30000 }).catch(() => {});
      await page.waitForTimeout(500);
      const res = await inspectRouteControls(page, route);
      allSelects.push(...res.selects);
      allBadSearches.push(...res.badSearches);
      allBadTabs.push(...res.badTabs);
      if (route === "/clubs?clubsView=explore") await page.screenshot({ path: join(out, "c-clubs-explore-1440.png") });
      if (route === "/nations") await page.screenshot({ path: join(out, "c-nations-1440.png") });
      if (route === featuredHref) await page.screenshot({ path: join(out, "c-match-1440.png") });
    }

    check("C1", "0 native `main select` across all 10 routes", allSelects, allSelects.length === 0);
    check("C2", "every visible `main input[type=search]` is in a borderless 999 px pill with transparent input", allBadSearches, allBadSearches.length === 0);
    check("C3", "every visible tab/segmented control is 999 px pill track with ivory active state", allBadTabs, allBadTabs.length === 0);

    // C4: Clubs « Pays » SelectPill
    await run("C4", async () => {
      await page.goto(base + "/clubs?clubsView=explore", { waitUntil: "load", timeout: 120000 });
      await page.waitForSelector(".club-directory-toolbar", { timeout: 30000 });
      await page.waitForTimeout(400);
      const beforeSummary = await page.locator(".club-directory-summary").innerText();
      const trigger = page.locator('.club-directory-toolbar button[aria-label*="Pays"]').first();
      await trigger.click();
      const dialog = page.locator("dialog[open]");
      await dialog.waitFor({ state: "visible", timeout: 8000 });
      const panelStyle = await dialog.evaluate((d) => {
        const cs = getComputedStyle(d);
        return {
          radius: cs.borderTopLeftRadius,
          border: cs.borderTopWidth,
          hasSearch: Boolean(d.querySelector('input[type="search"]')),
        };
      });
      await dialog.locator('input[type="search"]').fill("france");
      await page.waitForTimeout(150);
      await dialog.locator(".select-pill-option", { hasText: /^France$/ }).click();
      await page.waitForTimeout(500);
      const afterText = await trigger.innerText();
      const afterSummary = await page.locator(".club-directory-summary").innerText();
      check("C4", "Clubs Pays SelectPill: 22 px borderless dialog with filter; choosing France updates trigger & count",
        { panelStyle, beforeSummary, afterText, afterSummary },
        panelStyle.radius === "22px" && parseFloat(panelStyle.border) === 0 && panelStyle.hasSearch &&
          /France/.test(afterText) && afterSummary !== beforeSummary);
    });

    // C5: Competition page round SelectPill (#matchday-choice)
    await run("C5", async () => {
      await page.goto(base + "/competitions/?id=l_3FJFUl&view=matchs", { waitUntil: "load", timeout: 120000 });
      await page.waitForSelector("#matchday-choice", { timeout: 30000 });
      await page.waitForTimeout(400);
      const trigger = page.locator("#matchday-choice");
      const beforeLabel = (await trigger.innerText()).trim();
      await trigger.click();
      await page.locator("dialog[open] .select-pill-option").first().waitFor({ timeout: 8000 });
      const optCount = await page.locator("dialog[open] .select-pill-option").count();
      const targetOpt = page.locator('dialog[open] .select-pill-option[aria-pressed="false"]').first();
      const chosenText = (await targetOpt.innerText()).trim();
      await targetOpt.click();
      await page.waitForTimeout(300);
      const afterLabel = (await trigger.innerText()).trim();
      await page.screenshot({ path: join(out, "c5-competition-round-1440.png") });
      check("C5", "#matchday-choice SelectPill opens dialog and changes round",
        { beforeLabel, optCount, chosenText, afterLabel },
        optCount > 1 && chosenText !== beforeLabel && afterLabel === chosenText);
    });

    await context.close();
  }

  // ---------- P1 (Player profile advanced selects & compare search) ----------
  {
    const { context, page } = await makeContext({ width: 1440, height: 900 });
    await run("P1", async () => {
      const playerId = "p_1aV8Nj";
      await page.goto(`${base}/joueurs?id=${playerId}&playerView=advanced`, { waitUntil: "load", timeout: 120000 });
      const advSection = page.locator('main section[aria-label="Statistiques avancées"]').first();
      await advSection.waitFor({ state: "visible", timeout: 45000 });
      await page.waitForFunction(() => {
        const sec = document.querySelector('main section[aria-label="Statistiques avancées"]');
        if (!sec) return false;
        const text = sec.textContent || "";
        return !/en cours de chargement/i.test(text);
      }, { timeout: 45000 }).catch(() => {});
      await page.waitForTimeout(400);

      const distBtn = advSection.locator('.segmented-control button').filter({ hasText: /Distribution/i }).first();
      const hasDistTab = await distBtn.isVisible().catch(() => false);
      if (hasDistTab) {
        await distBtn.click();
        await page.waitForTimeout(300);
      }

      const advControls = await inspectRouteControls(page, `/joueurs?id=${playerId}&playerView=advanced`);
      const advPills = await advSection.locator(".select-pill").count();

      let pickerChanged = false;
      let pickerTrace = null;
      if (advPills >= 1) {
        const trigger = advSection.locator(".select-pill").first();
        const beforeText = (await trigger.innerText()).trim();
        await trigger.click();
        const dialog = page.locator("dialog[open]");
        await dialog.waitFor({ state: "visible", timeout: 8000 });
        const target = dialog.locator('.select-pill-option[aria-pressed="false"]').first();
        const chosenText = (await target.innerText()).trim();
        await target.click();
        await page.waitForTimeout(300);
        const afterText = (await trigger.innerText()).trim();
        pickerChanged = chosenText !== beforeText && afterText === chosenText;
        pickerTrace = { beforeText, chosenText, afterText };
      }
      await page.screenshot({ path: join(out, "p1-player-advanced-1440.png") });

      await page.goto(`${base}/joueurs?id=${playerId}&playerView=compare`, { waitUntil: "load", timeout: 120000 });
      await page.locator('main input[type="search"]').first().waitFor({ state: "visible", timeout: 45000 });
      await page.waitForTimeout(400);
      const cmpControls = await inspectRouteControls(page, `/joueurs?id=${playerId}&playerView=compare`);
      const cmpVisibleSearches = await page.evaluate(() => {
        return [...document.querySelectorAll('main input[type="search"]')].filter((el) => {
          const r = el.getBoundingClientRect();
          return r.width > 0 && r.height > 0 && getComputedStyle(el).visibility !== "hidden";
        }).length;
      });
      await page.screenshot({ path: join(out, "p1-player-compare-1440.png") });

      const actual = {
        playerId,
        hasDistTab,
        advSelects: advControls.selects,
        advPills,
        pickerChanged,
        pickerTrace,
        cmpSelects: cmpControls.selects,
        cmpVisibleSearches,
        cmpBadSearches: cmpControls.badSearches,
      };
      check(
        "P1",
        "Player advanced (0 select, >=2 SelectPill, option change works) & compare (>=1 search pill, 0 badSearches)",
        actual,
        hasDistTab &&
          advControls.selects.length === 0 &&
          advPills >= 2 &&
          pickerChanged &&
          cmpControls.selects.length === 0 &&
          cmpVisibleSearches >= 1 &&
          cmpControls.badSearches.length === 0,
      );
    });
    await context.close();
  }

  // ---------- P2 (Phone 390 player advanced view: 0 px sideways scroll on every sub-view) ----------
  {
    const { context, page } = await makeContext({ width: 390, height: 844 });
    await run("P2", async () => {
      const playerId = "p_1aV8Nj";
      await page.goto(`${base}/joueurs?id=${playerId}&playerView=advanced`, { waitUntil: "load", timeout: 120000 });
      const advSection = page.locator('main section[aria-label="Statistiques avancées"]').first();
      await advSection.waitFor({ state: "visible", timeout: 45000 });
      await page.waitForFunction(() => {
        const sec = document.querySelector('main section[aria-label="Statistiques avancées"]');
        if (!sec) return false;
        const text = sec.textContent || "";
        return !/en cours de chargement/i.test(text);
      }, { timeout: 45000 }).catch(() => {});
      await page.waitForTimeout(400);

      const subBtns = advSection.locator(".segmented-control button").filter({ hasText: /Synthèse|Télémétrie|Distribution/i });
      const count = await subBtns.count();
      const subViews = [];
      for (let i = 0; i < count; i++) {
        const btn = subBtns.nth(i);
        const label = (await btn.innerText()).trim();
        await btn.click();
        await page.waitForTimeout(300);
        const overflowX = await page.evaluate(
          () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
        );
        subViews.push({ label, overflowX });
      }
      await page.screenshot({ path: join(out, "p2-player-advanced-390.png") });
      check(
        "P2",
        "390 px player advanced view: >= 3 sub-views with 0 px page-level sideways scroll on each",
        { count, subViews },
        count >= 3 && subViews.every((v) => v.overflowX <= 0),
      );
    });
    await context.close();
  }

  // ---------- M1 (Phone 390 match tabs: no page-level sideways scroll) ----------
  {
    const { context, page } = await makeContext({ width: 390, height: 844 });
    await run("M1", async () => {
      await page.goto(new URL(featuredHref, base).href, { waitUntil: "load", timeout: 120000 });
      await page.waitForSelector(".match-view-tabs", { timeout: 30000 });
      await page.waitForTimeout(400);
      const info = await page.evaluate(() => {
        const tabs = document.querySelector(".match-view-tabs");
        const cs = tabs ? getComputedStyle(tabs) : null;
        return {
          overflowX: document.documentElement.scrollWidth - document.documentElement.clientWidth,
          tabsRadius: cs?.borderTopLeftRadius || null,
          tabsOverflow: cs?.overflowX || null,
          tabsWidth: tabs ? Math.round(tabs.getBoundingClientRect().width) : 0,
        };
      });
      await page.screenshot({ path: join(out, "m1-match-390.png") });
      check("M1", "390 px match page: .match-view-tabs pill track with 0 page-level sideways scroll", info,
        info.overflowX <= 0 && isPill(info.tabsRadius) && info.tabsOverflow === "auto");
    });
    await context.close();
  }

  check("X1", "zero page errors", errors, errors.length === 0);
} finally {
  await browser.close();
}

await writeFile(join(out, "evidence.json"), JSON.stringify({ base, results, errors }, null, 2));
if (results.some((r) => !r.ok)) process.exit(1);
