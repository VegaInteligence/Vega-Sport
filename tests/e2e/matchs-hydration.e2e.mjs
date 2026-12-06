// E2E — the Matchs page hydrates whatever its address and the visitor's clock (GitHub issue 439).
// Found during GH #436 / VI-224 and already on main: /matchs is a static page (force-static, regenerated every
// 300 s). Its HTML is rendered without the address's query (useSearchParams() is empty on the server) and at
// the time of its generation. The browser hydrates with the real query and its own clock: whenever either
// differs, React raises #418 (« server rendered text didn't match ») and renders the whole tree again.
// Written before the fix.
//
// Failure modes and expected outcomes (French, 1280 × 900 unless said; « served » = the day the HTML of that
// very response shows, aria-current="date", and the time it was rendered, its bootstrap's createdAt):
//  H1  /matchs?day=<another day> (the served day − 1): no page or console error; once loaded, that day is the
//      current one in the strip and its card's title names it.
//  H2  /matchs?season=…&focus=europe&day=<a day of another week> (served − 7), as the strip's arrows make it:
//      no error; that day current, the strip shows its week.
//  H3  /matchs?tab=saved (« Mes matchs »): no error; « Mes matchs » is the current tab (aria-current="page") and
//      its list is shown instead of a day.
//  H4  /matchs?season=…&focus=europe&league=<a league of the served day> (a filtered list): no error; only
//      that competition's group is shown.
//  H5  /matchs with the browser's clock on the next day (served + 1, 12:00 Paris): no error; « Aujourd'hui »
//      (is-today) is that day in the strip.
//  H6  /matchs with the browser's clock 20 min after a kick-off the served HTML still shows « to come » (live
//      settings off, so the kick-off times decide): no error; that row is live once loaded. Skipped, and said,
//      when the served HTML has no match to come.
//  H7  On a phone (375 × 812, touch), H1's address: no error, the requested day current.
//  H8  Nothing else breaks: the served day itself hydrates with no error, and a tap on another day of the
//      strip shows that day without loading the page again.
//  H9  Hydrating as served must not start the served day's live work: with the browser's clock 20 min after a
//      kick-off to come on the served day (live settings off), /matchs?day=<served − 7> (nothing there can be live)
//      reads GET /live/config 0 times while it loads, as before the fix. Added after the fix's first green run:
//      its hydration render drew the served day for one commit and its live effect asked for the settings.
//      Skipped, and said, when the served HTML has no match to come.
//  X1  No page error and no console error anywhere in the run (#418, #423 and #425 included).
//
// Run against a production build (next build && next start; NEXT_PUBLIC_API_ORIGIN = the public API):
//   PLAYWRIGHT_CORE=<playwright-core> node tests/e2e/matchs-hydration.e2e.mjs <base url> <evidence dir>
// It writes evidence.json (setup, inputs, expected, actual, console) and screenshots; exit code 1 when a
// check fails. A development server cannot show this defect: it renders every request with its query.
import { createRequire } from "node:module";
import { mkdir, writeFile } from "node:fs/promises";
import { existsSync, readdirSync } from "node:fs";
import os from "node:os";
import path from "node:path";

const [base = "http://127.0.0.1:3000", out = path.join(os.tmpdir(), "matchs-hydration-e2e")] = process.argv.slice(2);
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
const check = (id, expected, actual, pass) => {
  results.push({ id, expected, actual, pass: Boolean(pass) });
  console.log(`${pass ? "PASS" : "FAIL"} ${id} — ${expected}\n      ${JSON.stringify(actual).slice(0, 900)}`);
};
const DAY_MS = 86400000;
const shiftDay = (day, n) => new Date(Date.parse(`${day}T12:00:00Z`) + n * DAY_MS).toISOString().slice(0, 10);

const { chromium } = playwright();
const browser = await chromium.launch();

async function newPage(name, { width = 1280, height = 900, clock = null, liveOff = false } = {}) {
  const phone = width <= 640;
  const context = await browser.newContext({
    viewport: { width, height },
    deviceScaleFactor: phone ? 2 : 1,
    isMobile: phone,
    hasTouch: phone,
    locale: "fr-FR",
    timezoneId: "Europe/Paris",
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
  if (clock) await page.clock.setFixedTime(new Date(clock));
  await page.addInitScript(() =>
    localStorage.setItem("vega.consent.v1", JSON.stringify({ measurement: false, at: "2026-11-25T12:00:00Z" })),
  );
  page.__errors = [];
  const note = (line) => {
    page.__errors.push(line);
    consoleLog.push(`${name} ${line}`);
  };
  page.on("pageerror", (e) => note(`pageerror ${String(e).slice(0, 300)}`));
  page.on("console", (m) => {
    if (m.type() === "error") note(`console ${m.text().slice(0, 300)}`);
  });
  return page;
}

/** What the served HTML shows: its current day, its render time, its days to come. */
function served(html) {
  const day = html.match(/aria-current="date"[^>]*href="[^"]*day=(\d{4}-\d{2}-\d{2})/)?.[1] || null;
  const createdAt = Number(html.match(/\\?"createdAt\\?":(\d{13})/)?.[1]) || null;
  const today = html.match(/class="calendar-day is-today[^"]*"[^>]*href="[^"]*day=(\d{4}-\d{2}-\d{2})/)?.[1] || null;
  const upcoming = [...html.matchAll(/data-state="upcoming" data-fixture-id="([^"]+)"[^>]*>[\s\S]*?<time dateTime="([^"]+)"/g)].map(
    (m) => ({ id: m[1], kickoff: m[2] }),
  );
  return { day, today, createdAt: createdAt ? new Date(createdAt).toISOString() : null, upcoming };
}

/** Load an address, keep what the server answered, wait for the calendar and React to settle. */
async function load(page, route) {
  const response = await page.goto(new URL(route, base).href, { waitUntil: "load" });
  const html = response ? await response.text() : "";
  await page
    .locator(".calendar-row, .calendar-empty, .calendar-saved-list")
    .first()
    .waitFor({ state: "attached", timeout: 30000 })
    .catch(() => {});
  await page.waitForTimeout(2500);
  return served(html);
}

/** The page as drawn now. */
const read = (page) =>
  page.evaluate(() => {
    const day = (a) => (a ? new URL(a.href).searchParams.get("day") : null);
    const current = document.querySelector('.calendar-day[aria-current="date"]');
    return {
      current: day(current),
      today: day(document.querySelector(".calendar-day.is-today")),
      week: [...document.querySelectorAll(".calendar-day")].map(day),
      title: document.querySelector(".calendar-day-head h2")?.textContent.trim() || "",
      groups: [...document.querySelectorAll(".calendar-group")].map(
        (g) => g.querySelector(".calendar-group-name")?.textContent.trim() || "",
      ),
      rows: document.querySelectorAll(".calendar-row").length,
      savedTab: document.querySelector(".calendar-saved")?.getAttribute("aria-current") || null,
      savedList: Boolean(document.querySelector(".calendar-saved-list")),
      states: Object.fromEntries(
        [...document.querySelectorAll(".calendar-row[data-fixture-id]")].map((r) => [r.dataset.fixtureId, r.dataset.state || ""]),
      ),
    };
  });
const dayName = (day) =>
  new Intl.DateTimeFormat("fr-FR", { day: "numeric", month: "long", timeZone: "UTC" }).format(new Date(`${day}T12:00:00Z`));
const shot = (page, name) => page.screenshot({ path: path.join(out, `${name}.png`) }).catch(() => {});

try {
  // ------------------------------------------------------------------ the static page as served
  // A first read may only start its regeneration: the next one is fresh.
  await fetch(new URL("/matchs", base)).then((r) => r.text()).catch(() => "");
  await new Promise((resolve) => setTimeout(resolve, 4000));
  const first = served(await (await fetch(new URL("/matchs", base))).text());
  inputs.served = first;
  if (!first.day) throw new Error("the served /matchs HTML gives no current day");

  // ------------------------------------------------------------------ H8 (first half): the served day itself
  {
    const page = await newPage("served-day");
    const html = await load(page, `/matchs?day=${first.day}`);
    const drawn = await read(page);
    inputs.servedDay = { html, drawn: { current: drawn.current, groups: drawn.groups, rows: drawn.rows } };
    const target = drawn.week.find((d) => d && d !== drawn.current);
    let after = null;
    if (target) {
      const loads = [];
      page.on("framenavigated", (frame) => {
        if (frame === page.mainFrame()) loads.push(frame.url());
      });
      const marker = await page.evaluate(() => (window.__sameDocument = Math.random()));
      await page.locator(`.calendar-day[href*="day=${target}"]`).first().click();
      await page.waitForFunction((d) => document.querySelector('.calendar-day[aria-current="date"]')?.href.includes(`day=${d}`), target, { timeout: 15000 }).catch(() => {});
      await page.waitForTimeout(1200);
      after = {
        target,
        current: (await read(page)).current,
        url: new URL(page.url()).search,
        sameDocument: (await page.evaluate(() => window.__sameDocument)) === marker,
      };
    }
    check(
      "H8",
      "the served day hydrates with no error; a tap on another day of the strip shows it without loading the page again",
      { day: html.day, errors: page.__errors, after },
      html.day && page.__errors.length === 0 && after && after.current === after.target && after.sameDocument,
    );
    await page.context().close();
  }

  // ------------------------------------------------------------------ H1: another day
  {
    const day = shiftDay(first.day, -1);
    const page = await newPage("day-before");
    const html = await load(page, `/matchs?day=${day}`);
    const drawn = await read(page);
    await shot(page, "h1-day-before");
    check(
      "H1",
      "/matchs?day=<served − 1>: no error; that day current and named by the day's title",
      { requested: day, served: html.day, current: drawn.current, title: drawn.title, errors: page.__errors },
      html.day && html.day !== day && page.__errors.length === 0 && drawn.current === day && drawn.title.includes(dayName(day)),
    );
    await page.context().close();
  }

  // ------------------------------------------------------------------ H2: a day of another week, as the arrows write it
  {
    const day = shiftDay(first.day, -7);
    const page = await newPage("week-before");
    const html = await load(page, `/matchs?season=2026%2F2027&focus=europe&day=${day}`);
    const drawn = await read(page);
    check(
      "H2",
      "/matchs?season=…&focus=europe&day=<served − 7>: no error; that day current, the strip on its week",
      { requested: day, served: html.day, current: drawn.current, week: drawn.week, errors: page.__errors },
      html.day && page.__errors.length === 0 && drawn.current === day && drawn.week.includes(day),
    );
    await page.context().close();
  }

  // ------------------------------------------------------------------ H3: « Mes matchs »
  {
    const page = await newPage("saved");
    const html = await load(page, "/matchs?tab=saved");
    const drawn = await read(page);
    await shot(page, "h3-saved");
    check(
      "H3",
      "/matchs?tab=saved: no error; « Mes matchs » current (aria-current=page) and its list shown",
      { served: html.day, savedTab: drawn.savedTab, savedList: drawn.savedList, current: drawn.current, errors: page.__errors },
      page.__errors.length === 0 && drawn.savedTab === "page" && drawn.savedList && drawn.current === null,
    );
    await page.context().close();
  }

  // ------------------------------------------------------------------ H4: a league in the address
  {
    const probe = await newPage("league-probe");
    await load(probe, `/matchs?day=${first.day}`);
    // The second group when there is one: the first may be the one the page puts first anyway.
    const league = await probe.evaluate(() => {
      const groups = [...document.querySelectorAll(".calendar-group[data-league]")];
      const group = groups[1] || groups[0];
      return group
        ? { id: group.dataset.league, name: group.querySelector(".calendar-group-name")?.textContent.trim() || null }
        : null;
    });
    await probe.context().close();
    inputs.league = league;
    const page = await newPage("league");
    const html = league
      ? await load(page, `/matchs?season=2026%2F2027&focus=europe&league=${league.id}&day=${first.day}`)
      : { day: null };
    const drawn = league ? await read(page) : null;
    check(
      "H4",
      "/matchs?…&league=<a league of the served day>: no error; only that competition's group",
      { league, served: html.day, groups: drawn?.groups, errors: page.__errors },
      league && page.__errors.length === 0 && drawn.groups.length === 1 && drawn.groups[0] === league.name,
    );
    await page.context().close();
  }

  // ------------------------------------------------------------------ H5: the visitor's clock on the next day
  {
    const next = shiftDay(first.day, 1);
    const page = await newPage("clock-next-day", { clock: `${next}T11:00:00Z` });
    const html = await load(page, "/matchs");
    const drawn = await read(page);
    check(
      "H5",
      "/matchs with the browser's clock on served + 1 (12:00 Paris): no error; « Aujourd'hui » is that day",
      { clock: `${next}T11:00:00Z`, served: html, today: drawn.today, current: drawn.current, errors: page.__errors },
      html.day && page.__errors.length === 0 && drawn.today === next,
    );
    await page.context().close();
  }

  // ------------------------------------------------------------------ H6: a kick-off passed since the HTML was made
  {
    const row = first.upcoming.find((r) => !first.createdAt || Date.parse(r.kickoff) > Date.parse(first.createdAt));
    if (!row) {
      check("H6", "a match to come in the served HTML (skipped: none to come)", first, true);
      inputs.h6 = "skipped: the served HTML had no match to come";
    } else {
      const clock = new Date(Date.parse(row.kickoff) + 20 * 60000).toISOString();
      const page = await newPage("clock-kickoff", { clock, liveOff: true });
      const html = await load(page, `/matchs?day=${first.day}`);
      const drawn = await read(page);
      const state = drawn.states[row.id] || null;
      check(
        "H6",
        "/matchs with the browser's clock 20 min after a kick-off the HTML shows to come: no error; that row live",
        { row, clock, servedUpcoming: html.upcoming.some((r) => r.id === row.id), state, errors: page.__errors },
        page.__errors.length === 0 && state === "live",
      );
      await page.context().close();
    }
  }

  // ------------------------------------------------------------------ H9: the served day's live work is not started
  {
    const row = first.upcoming.find((r) => !first.createdAt || Date.parse(r.kickoff) > Date.parse(first.createdAt));
    if (!row) {
      check("H9", "a match to come in the served HTML (skipped: none to come)", first, true);
      inputs.h9 = "skipped: the served HTML had no match to come";
    } else {
      const clock = new Date(Date.parse(row.kickoff) + 20 * 60000).toISOString();
      const day = shiftDay(first.day, -7);
      const page = await newPage("live-not-started", { clock, liveOff: true });
      const liveReads = [];
      page.on("request", (request) => {
        if (new URL(request.url()).pathname.endsWith("/live/config")) liveReads.push(request.url());
      });
      const html = await load(page, `/matchs?season=2026%2F2027&focus=europe&day=${day}`);
      const drawn = await read(page);
      check(
        "H9",
        "clock 20 min after a kick-off of the served day, /matchs?…&day=<served − 7>: no GET /live/config while it loads; no error",
        { row, clock, requested: day, served: html.day, current: drawn.current, liveReads, errors: page.__errors },
        page.__errors.length === 0 && drawn.current === day && liveReads.length === 0,
      );
      await page.context().close();
    }
  }

  // ------------------------------------------------------------------ H7: a phone, another day
  {
    const day = shiftDay(first.day, -1);
    const page = await newPage("phone-day-before", { width: 375, height: 812 });
    const html = await load(page, `/matchs?day=${day}`);
    const drawn = await read(page);
    await shot(page, "h7-phone-day-before");
    check(
      "H7",
      "phone, /matchs?day=<served − 1>: no error; that day current",
      { requested: day, served: html.day, current: drawn.current, errors: page.__errors },
      page.__errors.length === 0 && drawn.current === day,
    );
    await page.context().close();
  }
} catch (error) {
  check("RUN", "the run completes", String(error).slice(0, 400), false);
} finally {
  check("X1", "no page error and no console error in the whole run (#418, #423, #425 included)", consoleLog, consoleLog.length === 0);
  await browser.close();
  const failed = results.filter((r) => !r.pass);
  await writeFile(
    path.join(out, "evidence.json"),
    JSON.stringify(
      {
        test: "tests/e2e/matchs-hydration.e2e.mjs",
        issue: "GH #439",
        ranAt: new Date().toISOString(),
        setup: {
          base,
          build: "next build && next start (production): a development server renders every request with its query",
          viewport: "1280×900 (H7: 375×812, isMobile, touch), fr-FR, Europe/Paris, dark",
          consent: "vega.consent.v1 stored (measurement off)",
          clocks: "H5: served + 1 at 11:00 UTC; H6 and H9: 20 min after a kick-off to come in the served HTML, GET /live/config answered { enabled: false }",
        },
        inputs,
        rerun: `PLAYWRIGHT_CORE=<playwright-core> node tests/e2e/matchs-hydration.e2e.mjs ${base} ${out}`,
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
