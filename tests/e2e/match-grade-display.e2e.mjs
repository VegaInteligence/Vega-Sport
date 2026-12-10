// VI-32: run against the site with the Orenburg–CSKA match and the public read API available.
// The witness uses the read API's actual grade. A separate row detects when the ranking
// has reached the screen. The exact boundary is also tested with fixed inputs in Node.
// PLAYWRIGHT_CORE=/path/to/playwright-core node tests/e2e/match-grade-display.e2e.mjs <site URL> <evidence directory>
import { createRequire } from "node:module";
import { mkdir, writeFile } from "node:fs/promises";
import path from "node:path";

const { chromium, devices } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_CORE || "playwright");
const [base = "http://127.0.0.1:3000", out = "/tmp/vi-32"] = process.argv.slice(2);
const match = "m_08LEIz";
const player = "p_16En7U";
const sentinel = { id: "p_13nLyq", name: "Tataev", grade: 100 };
const compositionsUrl = new URL(`/matchs/?id=${match}&view=lineups`, base).href;
const reportUrl = new URL(`/rapport/?id=${match}`, base).href;
const ranking = (url) => {
  const request = new URL(url);
  return request.pathname === "/api/rankings/match" && request.searchParams.get("match") === match;
};
const playerRow = (page, name = /krugovoy/i) => page.locator("tbody tr").filter({ hasText: name }).first();
const gradeCell = (row) => row.locator("td").nth(1);
const pitchGrade = (page) => page.locator('[data-marker="lineup"][aria-label^="Danil Krugovoy"]').locator('[class*="markerGrade"]');
const formatted = (grade) => new Intl.NumberFormat("fr-FR", { maximumFractionDigits: 0 }).format(grade);
const cases = [];
await mkdir(out, { recursive: true });

const browser = await chromium.launch();
async function run(name, options, check) {
  const context = await browser.newContext({ locale: "fr-FR", ...options });
  const page = await context.newPage();
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  try {
    const result = await check(page);
    cases.push({ name, ...result, passed: result.passed && errors.length === 0, errors });
  } catch (error) {
    cases.push({ name, passed: false, error: error.message, errors });
  } finally {
    await context.close();
  }
}

async function matchTable(page, label, legacy = false) {
  let release;
  let requests = 0;
  let exact;
  const gate = new Promise((resolve) => { release = resolve; });
  try {
    await page.route(/\/api\/rankings\/match\?/, async (route) => {
      if (!ranking(route.request().url())) return route.continue();
      requests += 1;
      await gate;
      const response = await route.fetch();
      const body = await response.json();
      exact = body.grades.find((row) => row.playerId === player)?.gradeExact;
      const signal = body.grades.find((row) => row.playerId === sentinel.id);
      Object.assign(signal, { grade: sentinel.grade, gradeExact: sentinel.grade });
      if (legacy) for (const row of body.grades) delete row.gradeExact;
      await route.fulfill({ response, json: body });
    });
    await page.goto(compositionsUrl, { waitUntil: "domcontentloaded" });
    const row = playerRow(page);
    await row.waitFor({ timeout: 45000 });
    const cell = gradeCell(row);
    const marker = pitchGrade(page);
    const signalBefore = (await gradeCell(playerRow(page, sentinel.name)).innerText()).trim();
    const before = { table: (await cell.innerText()).trim(), pitch: (await marker.innerText()).trim() };
    await cell.screenshot({ path: path.join(out, `${label}-before.png`) });
    await marker.screenshot({ path: path.join(out, `${label}-pitch-before.png`) });
    const rankingResponse = page.waitForResponse((response) => ranking(response.url()) && response.ok());
    release();
    const response = await rankingResponse;
    const body = await response.json();
    const grade = body.grades.find((row) => row.playerId === player);
    const gradeExact = legacy ? exact : grade?.gradeExact;
    const signalAfter = String(sentinel.grade);
    await page.waitForFunction(({ name, value }) =>
      [...document.querySelectorAll("tbody tr")].some((row) =>
        row.textContent.includes(name) && row.querySelectorAll("td")[1]?.textContent.trim() === value
      ), { name: sentinel.name, value: signalAfter });
    const after = { table: (await cell.innerText()).trim(), pitch: (await marker.innerText()).trim() };
    await cell.screenshot({ path: path.join(out, `${label}-after.png`) });
    await marker.screenshot({ path: path.join(out, `${label}-pitch-after.png`) });
    const expected = Number.isFinite(gradeExact) ? formatted(gradeExact) : null;
    const boundary = expected !== null && expected !== formatted(grade.grade);
    return {
      expected, before, after, requests, grade, gradeExact, legacy, signalBefore, signalAfter,
      passed: requests > 0 && boundary && signalBefore !== signalAfter
        && [...Object.values(before), ...Object.values(after)].every((value) => value === expected),
    };
  } finally {
    release();
  }
}

try {
  const desktop = { viewport: { width: 1440, height: 900 } };
  const iPhone = { ...devices["iPhone 15"], viewport: { width: 393, height: 852 } };
  await run("desktop delayed ranking", desktop, (page) => matchTable(page, "desktop"));
  await run("iPhone delayed ranking", iPhone, (page) => matchTable(page, "iphone"));
  await run("older ranking payload", desktop, (page) => matchTable(page, "older-ranking", true));
  await run("match summary", desktop, async (page) => {
    const grade = 99.5;
    const gradeExact = 99.47;
    let name;
    await page.route(/\/api\/rankings\/match\?/, async (route) => {
      if (!ranking(route.request().url())) return route.continue();
      const response = await route.fetch();
      const body = await response.json();
      const first = body.grades.find((row) => row.rank === 1);
      name = first.name;
      Object.assign(first, { grade, gradeExact });
      await route.fulfill({ response, json: body });
    });
    const ranked = page.waitForResponse((response) => ranking(response.url()) && response.ok());
    await page.goto(new URL(`/matchs/?id=${match}`, base).href, { waitUntil: "domcontentloaded" });
    await ranked;
    const card = page.locator("[data-match-leaders] > button").first();
    const chip = page.locator(".match-leaders-list .match-player-row").filter({ hasText: name }).first().locator(".rating-pill");
    const leadingGrade = card.locator("strong").first();
    const expected = formatted(gradeExact);
    const old = formatted(grade);
    // Either display proves that the synthetic boundary grade reached both surfaces.
    await page.waitForFunction(({ name, expected, old }) => {
      const leader = document.querySelector("[data-match-leaders] > button");
      const row = [...document.querySelectorAll(".match-leaders-list .match-player-row")].find((r) => r.textContent.includes(name));
      return [leader?.querySelector("strong"), row?.querySelector(".rating-pill")].every((el) =>
        [expected, old].includes(el?.textContent.trim())
      );
    }, { name, expected, old });
    const actual = { leader: (await leadingGrade.innerText()).trim(), chip: (await chip.innerText()).trim() };
    await card.screenshot({ path: path.join(out, "summary-leader.png") });
    await chip.screenshot({ path: path.join(out, "summary-chip.png") });
    return { expected, actual, player: name, grade, gradeExact, passed: Object.values(actual).every((value) => value === expected) };
  });
  await run("technical match report", desktop, async (page) => {
    const reportResponse = page.waitForResponse((response) => {
      const url = new URL(response.url());
      return url.pathname === "/api/rapport" && url.searchParams.get("id") === match;
    });
    await page.goto(reportUrl, { waitUntil: "domcontentloaded" });
    const report = await (await reportResponse).json();
    const grade = report.grades?.find((row) => row.id === player);
    if (!Number.isFinite(grade?.gradeExact)) throw new Error("The report has no exact grade for the witness");
    await page.getByRole("button", { name: /technique/i }).click();
    const cell = playerRow(page).locator(".rating-pill");
    const actual = (await cell.innerText()).trim();
    await cell.screenshot({ path: path.join(out, "report-grade.png") });
    const expected = formatted(grade.gradeExact);
    return { expected, actual, grade, passed: expected !== formatted(grade.grade) && actual === expected };
  });
} finally {
  await browser.close();
  await writeFile(path.join(out, "evidence.json"), JSON.stringify({
    ranAt: new Date().toISOString(), base, match, player, compositionsUrl, reportUrl,
    rerun: `PLAYWRIGHT_CORE=${process.env.PLAYWRIGHT_CORE || "playwright"} node tests/e2e/match-grade-display.e2e.mjs ${base} ${out}`,
    cases,
  }, null, 2));
}
for (const c of cases) console.log(c.passed ? "PASS" : "FAIL", JSON.stringify(c));
if (cases.some((c) => !c.passed)) process.exitCode = 1;
