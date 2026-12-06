// E2E — the Matchs tab as a phone's list of the day (GitHub issue 436 / VI-224, phase 2 of the phone app).
// Direction: the before/after mock-up docs/maquettes/mobile-matchs-avant-apres.png, variant A, validated by
// the owner on 6 Dec 2026 (« Variant A »), after their review of v1: « je trouve ça trop compact ta version
// et aussi j'aimais bien avant avec les couleurs des % de victoire défaite et nul ». So the rows keep their
// layout and their win/draw/loss bar; what changes is around them. Written before the implementation.
//
// Failure modes and expected outcomes (French, dark theme; « phone » = 375 × 812, touch):
//  M1  Title: on a phone the page's h1 reads « Matchs », the name of its tab (it read « Calendrier »), as drawn
//      and as its accessible name; once scrolled under the top bar, the bar's title reads « Matchs » too.
//  M2  The strip of days and the filters stay under the top bar: after a 1 500 px scroll the strip's top is
//      at the bar's bottom (−2 … +16 px) and the filters are on screen.
//  M3  Filters, a day without live matches (Saturday 5 Dec 2026, results only): one group of filters with
//      « Tous » (pressed), « En direct » (disabled) and « Mes matchs » (a link to the saved list). The day
//      head's own live pill (the desktop's) is not shown on a phone.
//  M4  Filters, a day with matches in play (the clock set 20 min after the day's first kick-off still to
//      come, live settings off so the kick-off times decide): « En direct (n) » is enabled, n ≥ 1; a tap
//      presses it and leaves only the n live rows; a tap on « Tous » brings every row back.
//  M5  Groups by competition fold: each group's head gives its number of matches (= its rows); a tap on the
//      head folds it (aria-expanded="false", rows hidden, the group 64 px tall at most); the fold survives a
//      reload in the same tab; a second tap unfolds it; the head's chevron is a link that opens the
//      competition (/competitions?id=<its id>, the site's addresses drop the trailing slash) without folding.
//  M6  Rows as before (variant A): a match to come keeps its bar of three colours and its three shares; the
//      home and away shares take their bar's colour, the draw's differs from the home's; a row is 90 to
//      140 px tall (v1's 64 px rows were refused), its team names 13 to 15 px, and it fits its group.
//  M7  Desktop (1280 px) unchanged: the h1 reads « Calendrier », no filters group, no count, fold button or
//      chevron in a group's head, the week's dates and the round shown, the strip scrolls away with the page,
//      the strip's days keep their number of matches.
//      A group folded on a phone shows its rows again at 1280 px.
//  M8  Nothing to scroll sideways at 375 px (today, a day of results, a day to come).
//  M9  The coloured shares stay legible (review of the green build in the light theme: the orange « 28 % » on
//      white): in both themes the home and away shares contrast 4.5:1 at least with their row's background.
//  M10 The strip's days give no number of matches on a phone (owner, 6 Dec 2026, on the strip of the green
//      build: « enlève ces nombres du calendrier »): each day shows its weekday and date only, a day pill is
//      44 px tall at most (the counts' line gone), its accessible name still gives the count, a day without
//      match stays greyed. Desktop keeps its counts (M7).
//  M11 Live-day red dot in the strip (GH #436 scope): on a phone, a day with live matches shows a visible red
//      dot (.calendar-day-live) inside its pill; a results-only day shows none; desktop 1280 px hides it.
//  M12 Media size scale (dashboard/frontend/AGENTS.md): .calendar-crest on phone stays on the enumerated media
//      scale (16 · 20 · 24 · 28 · 32 · 40 · 48 · 64 · 96 px, specifically 24 px via --media-24, never 22 px).
//  X1  No page error and no console error, but React's #418 (hydration: « server rendered text didn't match »):
//      that one is older than this change. The calendar's page is static (ISR, revalidated every 300 s) and
//      shows the day it was rendered on; an address naming another day (?day=…, or a clock moved) hydrates
//      something else. The phase-1 build (#435) raises it the same way (?day=2026-12-04 on 6 Dec 2026). Its
//      occurrences are listed in evidence.json (knownHydration), not hidden.
//  X2  So that X1's exception hides nothing of this change: on the day the server's page shows, the phone's
//      page hydrates with no error at all (filters, counts, fold buttons and title included).
//
// Run against a local front (NEXT_PUBLIC_API_ORIGIN = the public API) or a preview:
//   PLAYWRIGHT_CORE=<playwright-core> node tests/e2e/mobile-matches-day.e2e.mjs <base url> <evidence dir>
// It writes evidence.json (setup, inputs, expected, actual, console) and screenshots; exit code 1 when a
// check fails.
import { createRequire } from "node:module";
import { mkdir, writeFile } from "node:fs/promises";
import { existsSync, readdirSync } from "node:fs";
import os from "node:os";
import path from "node:path";

const [base = "http://127.0.0.1:3000", out = path.join(os.tmpdir(), "mobile-matches-day-e2e")] = process.argv.slice(2);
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

/** A day of results only, in the past: 34 matches in 7 competitions (stable data). */
const PAST_DAY = "2026-12-05";
const results = [];
const consoleLog = [];
const inputs = { pastDay: PAST_DAY };
const check = (id, expected, actual, pass) => {
  results.push({ id, expected, actual, pass: Boolean(pass) });
  console.log(`${pass ? "PASS" : "FAIL"} ${id} — ${expected}\n      ${JSON.stringify(actual)}`);
};

const { chromium } = playwright();
const browser = await chromium.launch();

async function newPage(name, { width = 375, height = 812, clock = null, installClock = null, liveOff = false } = {}) {
  const phone = width <= 640;
  const context = await browser.newContext({
    viewport: { width, height },
    deviceScaleFactor: 2,
    isMobile: phone,
    hasTouch: phone,
    locale: "fr-FR",
    colorScheme: "dark",
  });
  if (liveOff)
    await context.route("**/live/config", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        headers: { "access-control-allow-origin": "*" },
        body: JSON.stringify({ enabled: false }),
      }),
    );
  const page = await context.newPage();
  if (installClock) await page.clock.install({ time: new Date(installClock) });
  else if (clock) await page.clock.setFixedTime(new Date(clock));
  await page.addInitScript(() =>
    localStorage.setItem("vega.consent.v1", JSON.stringify({ measurement: false, at: "2026-11-25T12:00:00Z" })),
  );
  page.on("pageerror", (e) => consoleLog.push(`${name} pageerror ${String(e).slice(0, 300)}`));
  page.on("console", (m) => {
    if (m.type() === "error") consoleLog.push(`${name} console ${m.text().slice(0, 300)}`);
  });
  return page;
}
/** The calendar never goes network-idle (live polling): wait for its rows or its empty state. */
async function open(page, route) {
  await page.goto(new URL(route, base).href, { waitUntil: "load" });
  await page.locator(".calendar-row, .calendar-empty").first().waitFor({ state: "attached", timeout: 30000 });
  await page.waitForTimeout(900);
  await page.evaluate(READERS);
}
const shot = (page, name) => page.screenshot({ path: path.join(out, `${name}.png`) }).catch(() => {});
async function scrollTo(page, y) {
  // Several steps, as a finger would: the top bar reads the scroll's direction.
  const from = await page.evaluate(() => window.scrollY);
  const steps = 8;
  for (let i = 1; i <= steps; i += 1) {
    await page.evaluate((v) => window.scrollTo(0, v), from + ((y - from) * i) / steps);
    await page.waitForTimeout(40);
  }
  await page.waitForTimeout(400);
}

const READERS = `
  window.__shown = (el) => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const cs = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && cs.visibility !== "hidden" && cs.display !== "none" && cs.opacity !== "0";
  };
  window.__rect = (el) => {
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return { top: Math.round(r.top), bottom: Math.round(r.bottom), left: Math.round(r.left), right: Math.round(r.right), height: Math.round(r.height) };
  };
`;

/** The filters as drawn: each control's text, kind and state; the day head's own live pill. */
const readFilters = (page) =>
  page.evaluate(() => {
    const group = document.querySelector(".calendar-filters");
    const controls = group && window.__shown(group) ? [...group.querySelectorAll("button, a")].filter((el) => window.__shown(el)) : [];
    return {
      shown: Boolean(group) && window.__shown(group),
      role: group?.getAttribute("role") || null,
      controls: controls.map((el) => ({
        text: el.innerText.replace(/\s+/g, " ").trim(),
        tag: el.tagName.toLowerCase(),
        pressed: el.getAttribute("aria-pressed"),
        disabled: el.tagName === "BUTTON" ? el.disabled : null,
        href: el.getAttribute("href"),
      })),
      dayHeadPill: window.__shown(document.querySelector(".calendar-day-head .calendar-live-filter")),
      rows: [...document.querySelectorAll(".calendar-row")].filter((el) => window.__shown(el)).map((el) => el.dataset.state),
    };
  });
const control = (filters, pattern) => filters.controls.find((c) => pattern.test(c.text));

/** The groups as drawn: name, the count in the head, the rows, the fold button and the chevron. */
const readGroups = (page) =>
  page.evaluate(() =>
    [...document.querySelectorAll(".calendar-group")].map((group) => {
      const fold = group.querySelector(".calendar-group-fold");
      const openLink = group.querySelector(".calendar-group-open");
      const count = group.querySelector(".calendar-group-count");
      return {
        league: group.dataset.league,
        name: group.querySelector(".calendar-group-name")?.textContent.trim(),
        count: count && window.__shown(count) ? count.textContent.trim() : null,
        rows: group.querySelectorAll(".calendar-row").length,
        rowsShown: [...group.querySelectorAll(".calendar-row")].filter((el) => window.__shown(el)).length,
        height: Math.round(group.getBoundingClientRect().height),
        expanded: fold ? fold.getAttribute("aria-expanded") : null,
        foldShown: window.__shown(fold),
        openHref: openLink?.getAttribute("href") || null,
        openShown: window.__shown(openLink),
        metaShown: window.__shown(group.querySelector(".calendar-group-meta")),
      };
    }),
  );

/** A day's rows to come, as drawn (the first twelve). */
const readRows = (page) =>
  page.evaluate(() => {
    const color = (el) => (el ? getComputedStyle(el).color : null);
    const fill = (el) => (el ? getComputedStyle(el).backgroundColor : null);
    return [...document.querySelectorAll('.calendar-row[data-state="upcoming"]')].slice(0, 12).map((row) => {
      const r = row.getBoundingClientRect();
      const group = row.closest(".calendar-group")?.getBoundingClientRect();
      const bar = row.querySelector(".list-forecast-bar");
      const shares = row.querySelector(".list-forecast-shares");
      const seg = (side) => bar?.querySelector(`[data-side="${side}"]`);
      const share = (side) => shares?.querySelector(`b[data-side="${side}"]`);
      return {
        id: row.dataset.fixtureId,
        height: Math.round(r.height),
        fits: group ? r.left >= group.left - 0.5 && r.right <= group.right + 0.5 && row.scrollWidth <= row.clientWidth + 1 : false,
        nameSize: parseFloat(getComputedStyle(row.querySelector(".calendar-team-name")).fontSize),
        segments: bar ? bar.querySelectorAll("[data-side]").length : 0,
        shares: shares ? shares.querySelectorAll("b[data-side]").length : 0,
        bar: { home: fill(seg("home")), away: fill(seg("away")) },
        text: { home: color(share("home")), draw: color(share("draw")), away: color(share("away")) },
      };
    });
  });
const overflow = (page) => page.evaluate(() => document.documentElement.scrollWidth);

/** The strip's days as drawn: whether the count shows, the accessible name, the pill's height, live dot. */
const readStripDays = (page) =>
  page.evaluate(() =>
    [...document.querySelectorAll(".calendar-day")].map((a) => {
      const dot = a.querySelector(".calendar-day-live");
      const dr = dot && window.__shown(dot) ? dot.getBoundingClientRect() : null;
      return {
        day: new URL(a.href).searchParams.get("day"),
        current: a.getAttribute("aria-current") === "date",
        empty: a.classList.contains("is-empty"),
        countShown: window.__shown(a.querySelector(".calendar-day-count")),
        liveDot: dr ? { w: Math.round(dr.width), h: Math.round(dr.height) } : null,
        label: a.getAttribute("aria-label") || "",
        height: Math.round(a.getBoundingClientRect().height),
      };
    }),
  );
/** The contrast of each share of the first rows to come with the background under it (WCAG 2 ratio). */
const readShareContrast = (page) =>
  page.evaluate(() => {
    const parse = (value) => {
      const srgb = value.match(/color\(srgb ([\d.]+) ([\d.]+) ([\d.]+)(?: \/ ([\d.]+))?\)/);
      if (srgb) return { rgb: srgb.slice(1, 4).map((v) => Number(v) * 255), a: srgb[4] === undefined ? 1 : Number(srgb[4]) };
      const rgb = value.match(/rgba?\(([^)]+)\)/);
      if (!rgb) return { rgb: [0, 0, 0], a: 0 };
      const parts = rgb[1].split(/[ ,/]+/).filter(Boolean).map(Number);
      return { rgb: parts.slice(0, 3), a: parts.length > 3 ? parts[3] : 1 };
    };
    const lum = ([r, g, b]) =>
      [r, g, b]
        .map((v) => v / 255)
        .map((v) => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4))
        .reduce((sum, v, i) => sum + v * [0.2126, 0.7152, 0.0722][i], 0);
    const under = (el) => {
      for (let node = el; node; node = node.parentElement) {
        const bg = parse(getComputedStyle(node).backgroundColor);
        if (bg.a >= 0.99) return bg.rgb;
      }
      return [255, 255, 255];
    };
    const ratio = (a, b) => {
      const [hi, lo] = [lum(a), lum(b)].sort((x, y) => y - x);
      return Math.round(((hi + 0.05) / (lo + 0.05)) * 100) / 100;
    };
    return [...document.querySelectorAll('.calendar-row[data-state="upcoming"] .list-forecast-shares')].slice(0, 6).map((shares) => {
      const out = {};
      for (const side of ["home", "draw", "away"]) {
        const b = shares.querySelector(`b[data-side="${side}"]`);
        out[side] = b ? ratio(parse(getComputedStyle(b).color).rgb, under(b)) : null;
      }
      return out;
    });
  });
/** The h1 as drawn (generated text included) and whether that is also its accessible name. */
async function readTitle(page) {
  const drawn = await page.evaluate(() => {
    const h1 = document.querySelector("#main h1");
    if (!h1) return null;
    const before = getComputedStyle(h1, "::before").content;
    const generated = before && before !== "none" && before !== "normal" ? before.replace(/^"|"$/g, "") : "";
    return `${generated} ${h1.innerText}`.replace(/\s+/g, " ").trim();
  });
  const named = drawn ? await page.locator("#main").getByRole("heading", { level: 1, name: drawn, exact: true }).count() : 0;
  return { drawn, named: named === 1 };
}
const sameColour = (a, b) => Boolean(a && b) && a.replace(/\s/g, "") === b.replace(/\s/g, "");

try {
  // ---------------------------------------------------------------- today: title, sticky strip, overflow
  {
    const page = await newPage("today-375");
    await open(page, "/matchs/");
    const title = await readTitle(page);
    const days = await page.evaluate(() =>
      [...document.querySelectorAll(".calendar-day")].map((a) => new URL(a.href).searchParams.get("day")),
    );
    const today = await page.evaluate(() => {
      const el = document.querySelector(".calendar-day.is-today");
      return el ? new URL(el.href).searchParams.get("day") : null;
    });
    inputs.today = today;
    inputs.week = days;
    await shot(page, "today-375");
    const width = await overflow(page);
    await scrollTo(page, 1500);
    const stuck = await page.evaluate(() => {
      const bar = document.querySelector("header.topbar");
      return {
        scrollY: Math.round(window.scrollY),
        bar: window.__rect(bar),
        barTitle: document.querySelector("header.topbar .topbar-title")?.textContent.trim() || "",
        strip: window.__shown(document.querySelector(".calendar-strip")) ? window.__rect(document.querySelector(".calendar-strip")) : null,
        filters: window.__shown(document.querySelector(".calendar-filters")) ? window.__rect(document.querySelector(".calendar-filters")) : null,
      };
    });
    await shot(page, "today-375-scrolled");
    check(
      "M1",
      "phone: the h1 reads « Matchs », and the top bar's title too once scrolled",
      { title, barTitle: stuck.barTitle },
      title.drawn === "Matchs" && title.named && stuck.barTitle === "Matchs",
    );
    check(
      "M2",
      "after 1 500 px the strip sits at the top bar's bottom (−2 … +16 px) and the filters are on screen",
      stuck,
      stuck.scrollY >= 1400 &&
        stuck.bar &&
        stuck.strip &&
        stuck.strip.top >= stuck.bar.bottom - 2 &&
        stuck.strip.top <= stuck.bar.bottom + 16 &&
        stuck.filters &&
        stuck.filters.top >= stuck.bar.bottom - 2 &&
        stuck.filters.bottom <= 812,
    );

    // The first day from today (this week, then the next) with a match still to come: M4 and M6 use it.
    const candidates = [];
    if (today) for (let i = 0; i < 9; i += 1) candidates.push(new Date(Date.parse(`${today}T12:00:00Z`) + i * 86400000).toISOString().slice(0, 10));
    for (const day of candidates) {
      if (day !== today) await open(page, `/matchs/?day=${day}`);
      const kickoff = await page.evaluate(() =>
        document.querySelector('.calendar-row[data-state="upcoming"] time[datetime]')?.getAttribute("datetime") || null,
      );
      if (kickoff) {
        inputs.upcomingDay = day;
        inputs.firstKickoff = kickoff;
        break;
      }
    }
    inputs.todayWidth = width;
    await page.context().close();
  }

  // ---------------------------------------------------------------- a day of results: filters, groups
  {
    const page = await newPage("past-375");
    await open(page, `/matchs/?day=${PAST_DAY}`);
    const filters = await readFilters(page);
    const all = control(filters, /^Tous$/);
    const live = control(filters, /^En direct/);
    const saved = control(filters, /^Mes matchs$/);
    check(
      "M3",
      "a day of results: « Tous » pressed, « En direct » disabled, « Mes matchs » a link to the saved list; no day-head live pill",
      { shown: filters.shown, role: filters.role, controls: filters.controls, dayHeadPill: filters.dayHeadPill },
      filters.shown &&
        filters.role === "group" &&
        all?.pressed === "true" &&
        live?.tag === "button" &&
        live.disabled === true &&
        saved?.tag === "a" &&
        /tab=saved/.test(saved.href || "") &&
        !filters.dayHeadPill,
    );
    const stripDays = await readStripDays(page);
    const current = stripDays.find((d) => d.current);
    inputs.pastLiveDots = stripDays.filter((d) => d.liveDot).map((d) => d.day);
    check(
      "M10",
      "phone: no number of matches under the strip's days, a day pill ≤ 44 px, the count kept in its accessible name",
      { days: stripDays },
      stripDays.length === 7 &&
        stripDays.every((d) => !d.countShown && d.height > 0 && d.height <= 44) &&
        current &&
        /\b34\b/.test(current.label),
    );
    const MEDIA_SCALE = new Set([16, 20, 24, 28, 32, 40, 48, 64, 96]);
    const media = await page.evaluate(() => ({
      crests: [...document.querySelectorAll(".calendar-crest")]
        .filter((el) => window.__shown(el))
        .slice(0, 6)
        .map((el) => ({ w: Math.round(el.getBoundingClientRect().width), h: Math.round(el.getBoundingClientRect().height) })),
      groupLogos: [...document.querySelectorAll(".calendar-group-logo")]
        .filter((el) => window.__shown(el))
        .slice(0, 6)
        .map((el) => ({ w: Math.round(el.getBoundingClientRect().width), h: Math.round(el.getBoundingClientRect().height) })),
    }));
    const onScale = (list) => list.length > 0 && list.every((c) => c.w === c.h && MEDIA_SCALE.has(c.w));
    check(
      "M12",
      "phone: .calendar-crest and .calendar-group-logo stay on the AGENTS.md media scale (16·20·24·28·32·40·48·64·96 px)",
      media,
      onScale(media.crests) && onScale(media.groupLogos),
    );
    const pastWidth = await overflow(page);

    const before = await readGroups(page);
    const first = page.locator(".calendar-group").first();
    const counted = before.filter((g) => g.count !== null && Number(g.count) === g.rows);
    await first.locator(".calendar-group-head").tap().catch(() => {});
    await page.waitForTimeout(300);
    const folded = (await readGroups(page))[0];
    await shot(page, "past-375-folded");
    await page.reload({ waitUntil: "load" });
    await page.locator(".calendar-row").first().waitFor({ state: "attached", timeout: 30000 });
    await page.waitForTimeout(900);
    await page.evaluate(READERS);
    const reloaded = (await readGroups(page))[0];

    // M7 (second half): a group folded on the phone shows its rows on a wide screen.
    await page.setViewportSize({ width: 1280, height: 900 });
    await page.waitForTimeout(300);
    const wide = (await readGroups(page))[0];
    await page.setViewportSize({ width: 375, height: 812 });
    await page.waitForTimeout(300);

    await page.locator(".calendar-group").first().locator(".calendar-group-head").tap().catch(() => {});
    await page.waitForTimeout(300);
    const unfolded = (await readGroups(page))[0];
    check(
      "M5a",
      "each group's head gives its number of matches; a tap folds the first (aria-expanded false, rows hidden, ≤ 64 px), a reload keeps it folded, a second tap unfolds it",
      {
        counts: before.map((g) => ({ name: g.name, count: g.count, rows: g.rows })),
        before: before[0] && { expanded: before[0].expanded, rowsShown: before[0].rowsShown, height: before[0].height },
        folded: folded && { expanded: folded.expanded, rowsShown: folded.rowsShown, height: folded.height },
        reloaded: reloaded && { expanded: reloaded.expanded, rowsShown: reloaded.rowsShown },
        unfolded: unfolded && { expanded: unfolded.expanded, rowsShown: unfolded.rowsShown },
      },
      before.length > 1 &&
        counted.length === before.length &&
        before[0].expanded === "true" &&
        before[0].rowsShown === before[0].rows &&
        folded?.expanded === "false" &&
        folded.rowsShown === 0 &&
        folded.height <= 64 &&
        reloaded?.expanded === "false" &&
        reloaded.rowsShown === 0 &&
        unfolded?.expanded === "true" &&
        unfolded.rowsShown === unfolded.rows,
    );

    const target = before[1] || before[0];
    const chevron = page.locator(".calendar-group").nth(before[1] ? 1 : 0).locator(".calendar-group-open");
    let landed = null;
    if (target?.openShown) {
      await Promise.all([page.waitForURL(/\/competitions\/?\?/, { timeout: 15000 }).catch(() => {}), chevron.tap().catch(() => {})]);
      landed = new URL(page.url());
    }
    check(
      "M5b",
      "the head's chevron is a link to the competition and opens it",
      { league: target?.league, href: target?.openHref, landed: landed && landed.pathname + landed.search },
      Boolean(target?.openShown) &&
        new RegExp(`^/competitions/?\\?.*id=${target.league}`).test(target.openHref || "") &&
        /^\/competitions\/?$/.test(landed?.pathname || "") &&
        landed.searchParams.get("id") === target.league,
    );
    inputs.pastWidth = pastWidth;
    inputs.wideFolded = wide && { expanded: wide.expanded, rowsShown: wide.rowsShown, rows: wide.rows };
    await page.context().close();
  }

  // ---------------------------------------------------------------- a day to come: rows as before
  if (inputs.upcomingDay) {
    const page = await newPage("upcoming-375");
    await open(page, `/matchs/?day=${inputs.upcomingDay}`);
    const rows = await readRows(page);
    await shot(page, "upcoming-375");
    const bad = rows.filter(
      (r) =>
        !(
          r.height >= 90 &&
          r.height <= 140 &&
          r.fits &&
          r.nameSize >= 13 &&
          r.nameSize <= 15 &&
          r.segments === 3 &&
          r.shares === 3 &&
          sameColour(r.text.home, r.bar.home) &&
          sameColour(r.text.away, r.bar.away) &&
          !sameColour(r.text.draw, r.text.home)
        ),
    );
    check(
      "M6",
      "rows to come: 90–140 px, names 13–15 px, inside their group, a bar of 3 and 3 shares, home/away shares in their bar's colour",
      { day: inputs.upcomingDay, checked: rows.length, sample: rows.slice(0, 2), bad: bad.slice(0, 3) },
      rows.length > 0 && bad.length === 0,
    );
    inputs.darkContrast = await readShareContrast(page);
    const widths = { today: inputs.todayWidth, past: inputs.pastWidth, upcoming: await overflow(page) };
    check("M8", "nothing to scroll sideways at 375 px", widths, Object.values(widths).every((w) => w <= 375));
    await page.context().close();
  } else {
    check("M6", "a day with matches to come within 9 days", inputs, false);
    check("M8", "nothing to scroll sideways at 375 px", inputs, false);
  }

  // ---------------------------------------------------------------- the shares' contrast, both themes
  if (inputs.upcomingDay) {
    const page = await newPage("upcoming-375-light");
    await page.emulateMedia({ colorScheme: "light" });
    await open(page, `/matchs/?day=${inputs.upcomingDay}`);
    const theme = await page.evaluate(() => document.documentElement.dataset.theme || null);
    const light = await readShareContrast(page);
    await shot(page, "upcoming-375-light");
    const legible = (list) => list.length > 0 && list.every((r) => r.home >= 4.5 && r.away >= 4.5);
    check(
      "M9",
      "the home and away shares contrast 4.5:1 at least with their row, in the dark and the light theme",
      { theme, dark: inputs.darkContrast?.slice(0, 3), light: light.slice(0, 3) },
      theme === "light" && legible(inputs.darkContrast || []) && legible(light),
    );
    await page.context().close();
  } else {
    check("M9", "a day with matches to come within 9 days", inputs, false);
  }

  // ---------------------------------------------------------------- matches in play: the live filter
  if (inputs.firstKickoff) {
    const clock = Date.parse(inputs.firstKickoff) + 20 * 60_000;
    inputs.liveClock = new Date(clock).toISOString();
    const page = await newPage("live-375", { clock, liveOff: true });
    await open(page, `/matchs/?day=${inputs.upcomingDay}`);
    const start = await readFilters(page);
    const liveStrip = await readStripDays(page);
    const liveDayDot = liveStrip.find((d) => d.day === inputs.upcomingDay)?.liveDot || null;
    const live = control(start, /^En direct/);
    const n = Number(live?.text.match(/\((\d+)\)/)?.[1] || 0);
    await page.locator(".calendar-filters").getByRole("button", { name: /^En direct/ }).tap().catch(() => {});
    await page.waitForTimeout(400);
    const pressed = await readFilters(page);
    await shot(page, "live-375-filtered");
    await page.locator(".calendar-filters").getByRole("button", { name: /^Tous$/ }).tap().catch(() => {});
    await page.waitForTimeout(400);
    const back = await readFilters(page);
    check(
      "M4",
      "matches in play: « En direct (n) » enabled (n ≥ 1); pressed, only the n live rows; « Tous » brings every row back",
      {
        clock: inputs.liveClock,
        start: { live, rows: start.rows.length },
        pressed: { live: control(pressed, /^En direct/)?.pressed, all: control(pressed, /^Tous$/)?.pressed, rows: pressed.rows },
        back: { all: control(back, /^Tous$/)?.pressed, rows: back.rows.length },
      },
      n >= 1 &&
        live.disabled === false &&
        control(pressed, /^En direct/)?.pressed === "true" &&
        control(pressed, /^Tous$/)?.pressed === "false" &&
        pressed.rows.length === n &&
        pressed.rows.every((s) => s === "live") &&
        control(back, /^Tous$/)?.pressed === "true" &&
        back.rows.length === start.rows.length,
    );
    check(
      "M11",
      "phone: live day pill shows a visible red dot (.calendar-day-live, 4–8 px); results-only day (PAST_DAY) has none",
      { liveDay: inputs.upcomingDay, liveDayDot, pastLiveDots: inputs.pastLiveDots || [] },
      Boolean(liveDayDot && liveDayDot.w >= 4 && liveDayDot.w <= 8 && liveDayDot.h >= 4 && liveDayDot.h <= 8) &&
        !(inputs.pastLiveDots || []).includes(PAST_DAY),
    );
    await page.context().close();

    // M11b (Codex P2 on PR #453): while viewing a results-only day in the same week, advancing the clock across an
    // unselected day's kick-off turns on that day's live dot without reloading or switching tabs.
    const sameWeek = (inputs.week || []).includes(inputs.upcomingDay) && (inputs.week || []).includes(PAST_DAY);
    if (sameWeek) {
      // Find the earliest upcoming kick-off and match IDs on upcomingDay.
      const probe = await newPage("earliest-probe", { clock: Date.parse(`${inputs.upcomingDay}T00:05:00Z`), liveOff: true });
      await open(probe, `/matchs/?day=${inputs.upcomingDay}`);
      const probeData = await probe.evaluate(() => {
        const rows = [...document.querySelectorAll('.calendar-row[data-state="upcoming"]')];
        const times = rows
          .map((r) => Date.parse(r.querySelector("time[datetime]")?.getAttribute("datetime")))
          .filter(Number.isFinite);
        const ids = rows
          .map((r) => {
            const href = r.getAttribute("href") || r.querySelector("a[href]")?.getAttribute("href") || "";
            try { return new URL(href, location.origin).searchParams.get("id"); } catch { return null; }
          })
          .filter(Boolean);
        return { earliest: times.length ? Math.min(...times) : null, ids };
      });
      await probe.context().close();
      const earliest = probeData.earliest;
      if (earliest) {
        const beforeMs = earliest - 20_000;
        const p = await newPage("live-unselected-375", { installClock: beforeMs, liveOff: true });
        await open(p, `/matchs/?day=${PAST_DAY}`);
        const stripBefore = await readStripDays(p);
        const dotBefore = stripBefore.find((d) => d.day === inputs.upcomingDay)?.liveDot || null;
        await p.clock.fastForward(65_000);
        await p.waitForTimeout(300);
        const stripAfter = await readStripDays(p);
        const dotAfter = stripAfter.find((d) => d.day === inputs.upcomingDay)?.liveDot || null;
        check(
          "M11b",
          "phone: on a results-only day, an unselected day's live dot appears when its kick-off passes without reload",
          { selectedDay: PAST_DAY, targetDay: inputs.upcomingDay, earliest: new Date(earliest).toISOString(), dotBefore, dotAfter },
          dotBefore === null && Boolean(dotAfter && dotAfter.w >= 4 && dotAfter.w <= 8),
        );
        await p.context().close();

        // M11c (Codex P2 on PR #453 rev 2): on a results-only day, if the live feed reports every active match on an
        // unselected day as finished, live-score subscription includes that day so its live dot turns off.
        const pf = await newPage("live-unselected-finished-375", { clock: earliest + 20 * 60_000, liveOff: false });
        let scoresReads = 0;
        await pf.context().routeWebSocket("**/event/realtime*", (ws) => {
          ws.onMessage(() => {});
        });
        await pf.context().route("**/live/config", (route) =>
          route.fulfill({
            status: 200,
            contentType: "application/json",
            headers: { "access-control-allow-origin": "*" },
            body: JSON.stringify({
              enabled: true,
              http: "https://live.example.invalid/event",
              realtime: "wss://live.example.invalid/event/realtime",
              key: "test-key",
            }),
          }),
        );
        await pf.context().route("**/live/scores*", (route) => {
          scoresReads += 1;
          const matches = Object.fromEntries(
            probeData.ids.map((id) => [id, { matchId: id, status: "finished", homeScore: 1, awayScore: 0, revision: 1 }]),
          );
          return route.fulfill({
            status: 200,
            contentType: "application/json",
            headers: { "access-control-allow-origin": "*" },
            body: JSON.stringify({ matches }),
          });
        });
        await open(pf, `/matchs/?day=${PAST_DAY}`);
        await pf.waitForTimeout(900);
        const stripFin = await readStripDays(pf);
        const dotWhenFinished = stripFin.find((d) => d.day === inputs.upcomingDay)?.liveDot || null;
        check(
          "M11c",
          "phone: on a results-only day, live-score subscription covers unselected week days so finished matches clear the live dot",
          { selectedDay: PAST_DAY, targetDay: inputs.upcomingDay, ids: probeData.ids.length, scoresReads, dotWhenFinished },
          probeData.ids.length > 0 && scoresReads > 0 && dotWhenFinished === null,
        );
        await pf.context().close();
      } else {
        check("M11b", "an unplayed match on upcomingDay to verify unselected live-dot transition", { upcomingDay: inputs.upcomingDay }, false);
      }
    }
  } else {
    check("M4", "a kick-off to come within 9 days, to set the clock after it", inputs, false);
    check("M11", "a kick-off to come within 9 days, to check live-day red dot", inputs, false);
  }

  // ---------------------------------------------------------------- the server's own day hydrates cleanly
  {
    let x2 = null;
    for (let attempt = 0; attempt < 3 && !x2; attempt += 1) {
      const page = await newPage(`server-day-${attempt}`);
      // The static page's day (a first read may only start its regeneration: the next one is the fresh page).
      const html = await (await fetch(new URL("/matchs/", base))).text();
      const day = html.match(/aria-current="date"[^>]*href="[^"]*day=(\d{4}-\d{2}-\d{2})/)?.[1];
      if (day) {
        const response = await page.goto(new URL(`/matchs/?day=${day}`, base).href, { waitUntil: "load" });
        const served = (await response.text()).match(/aria-current="date"[^>]*href="[^"]*day=(\d{4}-\d{2}-\d{2})/)?.[1];
        await page.locator(".calendar-row, .calendar-empty").first().waitFor({ state: "attached", timeout: 30000 });
        await page.waitForTimeout(2500);
        if (served === day) {
          const mine = consoleLog.filter((line) => line.startsWith(`server-day-${attempt} `));
          const drawn = await page.evaluate(() => ({
            filters: document.querySelectorAll(".calendar-filters .calendar-filter").length,
            folds: document.querySelectorAll(".calendar-group-fold").length,
          }));
          x2 = { day, attempt, drawn: { ...drawn, title: (await readTitle(page)).drawn }, errors: mine };
        }
      }
      await page.context().close();
    }
    check(
      "X2",
      "on the day the server's page shows, the phone's page hydrates with no error at all",
      x2 || "the static page's day could not be read three times in a row",
      x2 && x2.errors.length === 0 && x2.drawn.title === "Matchs" && x2.drawn.filters === 2 && x2.drawn.folds > 0,
    );
  }

  // ---------------------------------------------------------------- desktop unchanged
  {
    const page = await newPage("past-1280", { width: 1280, height: 900 });
    await open(page, `/matchs/?day=${PAST_DAY}`);
    const desk = await page.evaluate(() => ({
      filters: window.__shown(document.querySelector(".calendar-filters")),
      week: window.__shown(document.querySelector(".calendar-week")),
    }));
    desk.title = (await readTitle(page)).drawn;
    const deskStrip = await readStripDays(page);
    desk.dayCounts = deskStrip.filter((d) => d.countShown).length;
    desk.liveDots = deskStrip.filter((d) => d.liveDot).length;
    const groups = await readGroups(page);
    await shot(page, "past-1280");
    await scrollTo(page, 1500);
    const strip = await page.evaluate(() => window.__rect(document.querySelector(".calendar-strip")));
    check(
      "M7",
      "1280 px: h1 « Calendrier », no filters group, no count/fold/chevron in a head, the round shown, the strip scrolls away, the days keep their counts; a group folded on a phone shows its rows",
      {
        ...desk,
        heads: groups.slice(0, 3).map((g) => ({ name: g.name, count: g.count, fold: g.foldShown, open: g.openShown, meta: g.metaShown })),
        stripAfterScroll: strip,
        foldedOnPhoneAt1280: inputs.wideFolded,
      },
      desk.title === "Calendrier" &&
        !desk.filters &&
        desk.dayCounts === 7 &&
        desk.liveDots === 0 &&
        desk.week &&
        groups.length > 1 &&
        groups.every((g) => g.count === null && !g.foldShown && !g.openShown && g.metaShown) &&
        strip &&
        strip.bottom < 0 &&
        inputs.wideFolded &&
        inputs.wideFolded.rowsShown === inputs.wideFolded.rows,
    );
    await page.context().close();
  }
} catch (error) {
  check("RUN", "the run completes", String(error).slice(0, 400), false);
} finally {
  const KNOWN = /Minified React error #418\b/;
  const knownHydration = consoleLog.filter((line) => KNOWN.test(line));
  const errors = consoleLog.filter((line) => !KNOWN.test(line));
  check("X1", "no page error and no console error (React #418 listed apart: older than this change)", { errors, knownHydration }, errors.length === 0);
  await browser.close();
  const failed = results.filter((r) => !r.pass);
  await writeFile(
    path.join(out, "evidence.json"),
    JSON.stringify(
      {
        test: "tests/e2e/mobile-matches-day.e2e.mjs",
        issue: "GH #436 / VI-224",
        ranAt: new Date().toISOString(),
        setup: {
          base,
          viewport: "375×812 (isMobile, touch, fr-FR, dark) and 1280×900",
          consent: "vega.consent.v1 stored (measurement off)",
          live: "M4 only: the clock fixed 20 min after the first kick-off to come, GET /live/config answered { enabled: false }",
        },
        inputs,
        rerun: `PLAYWRIGHT_CORE=<playwright-core> node tests/e2e/mobile-matches-day.e2e.mjs ${base} ${out}`,
        summary: `${results.length - failed.length}/${results.length} checks passed`,
        results,
        console: consoleLog,
        knownHydration: consoleLog.filter((line) => /Minified React error #418\b/.test(line)),
      },
      null,
      1,
    ),
  );
  console.log(`${results.length - failed.length}/${results.length} passed — ${out}`);
  process.exitCode = failed.length ? 1 : 0;
}
