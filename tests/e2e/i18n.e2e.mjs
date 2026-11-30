// E2E — 8-language i18n, IP/cookie priority, footer LanguagePicker, Cyrillic font, desktop & mobile (#111 / VI-62).
//
// Checks:
//  E1 First visit with x-vercel-ip-country: AR (no cookie) -> <html lang="es">, Spanish nav & footer, vega.lang=es cookie.
//  E2 Visit with cookie vega.lang=fr + x-vercel-ip-country: RU -> stays <html lang="fr">, French nav & footer, cookie stays fr.
//  E3 First visit with x-vercel-ip-country: JP (no cookie) -> <html lang="en">, English nav & footer, vega.lang=en cookie.
//  E4 Footer LanguagePicker cycles through all 8 languages (fr, en, es, de, it, nl, pt, ru): immediate UI switch,
//     <html lang> updated, vega.lang cookie persisted across reload, Russian Cyrillic rendered with self-hosted font,
//     zero horizontal overflow at desktop 1365x900.
//  E5 Mobile 393x852: 44px touch targets for footer trigger & options, localized tabbar + footer on pt & ru, zero overflow.
//  X1 Zero uncaught page errors and zero unexpected console errors.
//
// Run against a local production build (`next start`):
//   PLAYWRIGHT_CORE=<path-to-playwright-core> node tests/e2e/i18n.e2e.mjs <base url> <evidence dir>
import { createRequire } from "node:module";
import { mkdir, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";

const [base = "http://127.0.0.1:3199", out = path.join(os.tmpdir(), "i18n-e2e")] = process.argv.slice(2);
await mkdir(out, { recursive: true });
const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_CORE || "playwright");

const EXPECT = {
  fr: { native: "Français", home: "Vue d’ensemble", info: "Informations", privacy: "Confidentialité", homeShort: "Accueil" },
  en: { native: "English", home: "Overview", info: "Information", privacy: "Privacy", homeShort: "Home" },
  es: { native: "Español", home: "Resumen", info: "Información", privacy: "Privacidad", homeShort: "Inicio" },
  de: { native: "Deutsch", home: "Übersicht", info: "Informationen", privacy: "Datenschutz", homeShort: "Start" },
  it: { native: "Italiano", home: "Panoramica", info: "Informazioni", privacy: "Privacy", homeShort: "Home" },
  nl: { native: "Nederlands", home: "Overzicht", info: "Informatie", privacy: "Privacy", homeShort: "Home" },
  pt: { native: "Português (Brasil)", home: "Visão geral", info: "Informações", privacy: "Privacidade", homeShort: "Início" },
  ru: { native: "Русский", home: "Обзор", info: "Информация", privacy: "Конфиденциальность", homeShort: "Главная" },
};
const ALL_LANGS = Object.keys(EXPECT);

const results = [];
const pageErrors = [];
const consoleErrors = [];
const check = (id, expected, actual, ok) => {
  results.push({ id, expected, actual, ok: Boolean(ok) });
  console.log(ok ? "PASS" : "FAIL", id, "—", String(typeof actual === "string" ? actual : JSON.stringify(actual ?? null)).slice(0, 320));
};

const browser = await chromium.launch();
const desktop = { width: 1365, height: 900 };
const mobile = { width: 393, height: 852 };

async function attachErrorTracking(page, label) {
  page.on("pageerror", (err) => pageErrors.push({ label, message: err.message }));
  page.on("console", (msg) => {
    if (msg.type() === "error") consoleErrors.push({ label, text: msg.text() });
  });
}

async function dismissConsentIfShown(page) {
  const refuse = page.locator(".consent-button").nth(1);
  if (await refuse.isVisible().catch(() => false)) {
    await refuse.click();
  }
}

async function readShellState(page) {
  return page.evaluate(() => {
    const lang = document.documentElement.lang;
    const footer = document.querySelector(".site-footer")?.innerText || "";
    const nav = document.querySelector(".main-nav")?.innerText || "";
    const tabbar = document.querySelector(".tabbar")?.innerText || "";
    const trigger = document.querySelector('[data-language-picker="footer"]')?.innerText?.trim() || "";
    const overflow = document.documentElement.scrollWidth > window.innerWidth;
    return { lang, footer, nav, tabbar, trigger, overflow, scrollWidth: document.documentElement.scrollWidth, innerWidth: window.innerWidth };
  });
}

async function cookieValue(context, name = "vega.lang") {
  const cookies = await context.cookies(base);
  return cookies.find((c) => c.name === name)?.value ?? null;
}

try {
  // E1: First visit from Argentina (no cookie) -> Spanish + vega.lang=es cookie
  {
    const context = await browser.newContext({
      viewport: desktop,
      extraHTTPHeaders: { "x-vercel-ip-country": "AR" },
    });
    const page = await context.newPage();
    await attachErrorTracking(page, "E1-AR");
    await page.goto(`${base}/`, { waitUntil: "domcontentloaded" });
    await page.waitForSelector('[data-language-picker="footer"]', { timeout: 15000 });
    await dismissConsentIfShown(page);
    const state = await readShellState(page);
    const ck = await cookieValue(context);
    check(
      "E1-AR-es",
      { lang: "es", cookie: "es", home: EXPECT.es.home, info: EXPECT.es.info, trigger: EXPECT.es.native },
      { lang: state.lang, cookie: ck, hasHome: state.nav.includes(EXPECT.es.home), hasInfo: state.footer.includes(EXPECT.es.info), trigger: state.trigger, overflow: state.overflow },
      state.lang === "es" && ck === "es" && state.nav.includes(EXPECT.es.home) && state.footer.includes(EXPECT.es.info) && state.trigger.includes(EXPECT.es.native) && !state.overflow,
    );
    await page.locator(".site-footer").scrollIntoViewIfNeeded();
    await page.screenshot({ path: path.join(out, "e1-ar-es-desktop.png") });
    await context.close();
  }

  // E2: Visitor has vega.lang=fr cookie and travels to Russia (IP RU) -> stays French!
  {
    const baseUrl = new URL(base);
    const context = await browser.newContext({
      viewport: desktop,
      extraHTTPHeaders: { "x-vercel-ip-country": "RU", "accept-language": "ru-RU,ru;q=0.9" },
    });
    await context.addCookies([{ name: "vega.lang", value: "fr", domain: baseUrl.hostname, path: "/" }]);
    const page = await context.newPage();
    await attachErrorTracking(page, "E2-FR-in-RU");
    await page.goto(`${base}/`, { waitUntil: "domcontentloaded" });
    await page.waitForSelector('[data-language-picker="footer"]', { timeout: 15000 });
    await dismissConsentIfShown(page);
    const state = await readShellState(page);
    const ck = await cookieValue(context);
    check(
      "E2-FR-cookie-beats-RU-IP",
      { lang: "fr", cookie: "fr", home: EXPECT.fr.home, info: EXPECT.fr.info, trigger: EXPECT.fr.native },
      { lang: state.lang, cookie: ck, hasHome: state.nav.includes(EXPECT.fr.home), hasInfo: state.footer.includes(EXPECT.fr.info), trigger: state.trigger },
      state.lang === "fr" && ck === "fr" && state.nav.includes(EXPECT.fr.home) && state.footer.includes(EXPECT.fr.info) && state.trigger.includes(EXPECT.fr.native),
    );
    await page.locator(".site-footer").scrollIntoViewIfNeeded();
    await page.screenshot({ path: path.join(out, "e2-fr-cookie-in-ru-desktop.png") });
    await context.close();
  }

  // E2b: Visitor cookie expired/absent, localStorage holds statarena.language="fr", IP is RU -> restores FR & rewrites cookie
  {
    const context = await browser.newContext({
      viewport: desktop,
      extraHTTPHeaders: { "x-vercel-ip-country": "RU", "accept-language": "ru-RU,ru;q=0.9" },
    });
    await context.addInitScript(() => {
      try {
        window.localStorage.setItem("statarena.language", "fr");
      } catch {}
    });
    const page = await context.newPage();
    await attachErrorTracking(page, "E2b-storage-fallback");
    await page.goto(`${base}/`, { waitUntil: "domcontentloaded" });
    await page.waitForSelector('[data-language-picker="footer"]', { timeout: 15000 });
    await page.waitForFunction(() => document.documentElement.lang === "fr", null, { timeout: 10000 });
    await page.waitForFunction(
      (expectedHome) => document.querySelector(".main-nav")?.innerText.includes(expectedHome),
      EXPECT.fr.home,
      { timeout: 10000 },
    );
    await dismissConsentIfShown(page);
    const state = await readShellState(page);
    const ck = await cookieValue(context);
    check(
      "E2b-localStorage-restores-expired-cookie",
      { lang: "fr", cookie: "fr", home: EXPECT.fr.home, info: EXPECT.fr.info, trigger: EXPECT.fr.native },
      { lang: state.lang, cookie: ck, hasHome: state.nav.includes(EXPECT.fr.home), hasInfo: state.footer.includes(EXPECT.fr.info), trigger: state.trigger },
      state.lang === "fr" && ck === "fr" && state.nav.includes(EXPECT.fr.home) && state.footer.includes(EXPECT.fr.info) && state.trigger.includes(EXPECT.fr.native),
    );
    await context.close();
  }

  // E3: First visit from unmapped country JP (no cookie) -> English fallback + vega.lang=en cookie
  {
    const context = await browser.newContext({
      viewport: desktop,
      extraHTTPHeaders: { "x-vercel-ip-country": "JP" },
    });
    const page = await context.newPage();
    await attachErrorTracking(page, "E3-JP");
    await page.goto(`${base}/`, { waitUntil: "domcontentloaded" });
    await page.waitForSelector('[data-language-picker="footer"]', { timeout: 15000 });
    await dismissConsentIfShown(page);
    const state = await readShellState(page);
    const ck = await cookieValue(context);
    check(
      "E3-JP-en-fallback",
      { lang: "en", cookie: "en", home: EXPECT.en.home, info: EXPECT.en.info, trigger: EXPECT.en.native },
      { lang: state.lang, cookie: ck, hasHome: state.nav.includes(EXPECT.en.home), hasInfo: state.footer.includes(EXPECT.en.info), trigger: state.trigger },
      state.lang === "en" && ck === "en" && state.nav.includes(EXPECT.en.home) && state.footer.includes(EXPECT.en.info) && state.trigger.includes(EXPECT.en.native),
    );
    await page.locator(".site-footer").scrollIntoViewIfNeeded();
    await page.screenshot({ path: path.join(out, "e3-jp-en-desktop.png") });
    await context.close();
  }

  // E4: Footer LanguagePicker cycles through all 8 languages + persists across reload + Cyrillic font
  {
    const context = await browser.newContext({ viewport: desktop });
    const page = await context.newPage();
    await attachErrorTracking(page, "E4-8-languages");
    const fontResponses = [];
    page.on("response", (res) => {
      if (res.url().includes("/fonts/")) fontResponses.push({ url: res.url(), status: res.status() });
    });
    await page.goto(`${base}/`, { waitUntil: "domcontentloaded" });
    await page.waitForSelector('[data-language-picker="footer"]', { timeout: 15000 });
    await dismissConsentIfShown(page);

    const trigger = page.locator('[data-language-picker="footer"]');
    await trigger.scrollIntoViewIfNeeded();

    // Open menu and verify all 8 native language options are rendered
    await trigger.click();
    const options = await page.locator("[data-lang-option]").evaluateAll((nodes) =>
      nodes.map((n) => ({ code: n.getAttribute("data-lang-option"), text: n.innerText.trim() })),
    );
    check(
      "E4a-all-8-options-present",
      ALL_LANGS,
      options,
      options.length === 8 && ALL_LANGS.every((c, idx) => options[idx]?.code === c && options[idx]?.text.includes(EXPECT[c].native)),
    );
    await page.keyboard.press("Escape");

    // Cycle through en, es, de, it, nl, pt, ru, then back to fr? Stay on ru to test reload + Cyrillic!
    const cycleOrder = ["en", "es", "de", "it", "nl", "pt", "ru"];
    for (const code of cycleOrder) {
      await trigger.click();
      await page.locator(`[data-lang-option="${code}"]`).click();
      await page.waitForFunction((expected) => document.documentElement.lang === expected, code, { timeout: 10000 });
      await page.waitForFunction(
        ({ expectedHome }) => document.querySelector(".main-nav")?.innerText.includes(expectedHome),
        { expectedHome: EXPECT[code].home },
        { timeout: 10000 },
      );
      const state = await readShellState(page);
      const ck = await cookieValue(context);
      check(
        `E4-switch-${code}`,
        { lang: code, cookie: code, home: EXPECT[code].home, info: EXPECT[code].info, privacy: EXPECT[code].privacy },
        { lang: state.lang, cookie: ck, hasHome: state.nav.includes(EXPECT[code].home), hasInfo: state.footer.includes(EXPECT[code].info), hasPrivacy: state.footer.includes(EXPECT[code].privacy), overflow: state.overflow },
        state.lang === code && ck === code && state.nav.includes(EXPECT[code].home) && state.footer.includes(EXPECT[code].info) && state.footer.includes(EXPECT[code].privacy) && !state.overflow,
      );
    }

    // Screenshot Russian with footer popover open
    await trigger.click();
    await page.waitForSelector(".lang-popover");
    await page.screenshot({ path: path.join(out, "e4-ru-footer-open-desktop.png") });
    await page.keyboard.press("Escape");

    // Reload and verify Russian persists + Cyrillic self-hosted font loaded
    await page.reload({ waitUntil: "domcontentloaded" });
    await page.waitForSelector('[data-language-picker="footer"]', { timeout: 15000 });
    await page.evaluate(() => document.fonts.ready);
    const reloaded = await readShellState(page);
    const fontCheck = await page.evaluate(() => {
      const loaded = [...document.fonts].filter((f) => f.status === "loaded").map((f) => `${f.family}:${f.unicodeRange}`);
      return { loaded, hasInter: loaded.some((x) => x.includes("STATARENA Inter")) };
    });
    const cyrillicFetch = await page.request.get(`${base}/fonts/inter-cyrillic.woff2`);
    const garamondCyrillicFetch = await page.request.get(`${base}/fonts/eb-garamond-cyrillic.woff2`);
    check(
      "E4-reload-ru-and-cyrillic-font",
      { lang: "ru", hasHome: true, hasInter: true, cyrillicStatus: 200, garamondStatus: 200 },
      { lang: reloaded.lang, hasHome: reloaded.nav.includes(EXPECT.ru.home), hasInfo: reloaded.footer.includes(EXPECT.ru.info), hasInter: fontCheck.hasInter, cyrillicStatus: cyrillicFetch.status(), garamondStatus: garamondCyrillicFetch.status(), fontResponses },
      reloaded.lang === "ru" && reloaded.nav.includes(EXPECT.ru.home) && reloaded.footer.includes(EXPECT.ru.info) && fontCheck.hasInter && cyrillicFetch.status() === 200 && garamondCyrillicFetch.status() === 200,
    );
    await context.close();
  }

  // E5: Mobile 393x852 touch targets, zero overflow, pt-BR & ru switching
  {
    const context = await browser.newContext({ viewport: mobile });
    const page = await context.newPage();
    await attachErrorTracking(page, "E5-mobile");
    await page.goto(`${base}/`, { waitUntil: "domcontentloaded" });
    await page.waitForSelector('[data-language-picker="footer"]', { timeout: 15000 });
    await dismissConsentIfShown(page);

    const trigger = page.locator('[data-language-picker="footer"]');
    await trigger.scrollIntoViewIfNeeded();
    const triggerBox = await trigger.boundingBox();
    await trigger.click();
    const optionBox = await page.locator('[data-lang-option="pt"]').boundingBox();
    await page.locator('[data-lang-option="pt"]').click();
    await page.waitForFunction(() => document.documentElement.lang === "pt", { timeout: 10000 });
    const ptState = await readShellState(page);

    await trigger.click();
    await page.locator('[data-lang-option="ru"]').click();
    await page.waitForFunction(() => document.documentElement.lang === "ru", { timeout: 10000 });
    const ruState = await readShellState(page);
    await trigger.click();
    await page.waitForSelector(".lang-popover");
    const popoverBox = await page.locator(".lang-popover").boundingBox();
    const openState = await readShellState(page);
    await page.screenshot({ path: path.join(out, "e5-ru-mobile-393.png") });
    const popoverInBounds = Boolean(
      popoverBox && popoverBox.x >= 0 && popoverBox.x + popoverBox.width <= mobile.width,
    );

    check(
      "E5-mobile-touch-and-overflow",
      { triggerMinH: 44, optionMinH: 44, ptTabbar: EXPECT.pt.homeShort, ruTabbar: EXPECT.ru.homeShort, overflow: false, popoverInBounds: true },
      {
        triggerH: Math.round(triggerBox?.height || 0),
        optionH: Math.round(optionBox?.height || 0),
        ptLang: ptState.lang,
        ptHasShort: ptState.tabbar.includes(EXPECT.pt.homeShort),
        ruLang: ruState.lang,
        ruHasShort: ruState.tabbar.includes(EXPECT.ru.homeShort),
        ptOverflow: ptState.overflow,
        ruOverflow: ruState.overflow,
        openOverflow: openState.overflow,
        popoverBox: popoverBox ? { x: Math.round(popoverBox.x), w: Math.round(popoverBox.width), right: Math.round(popoverBox.x + popoverBox.width) } : null,
      },
      (triggerBox?.height || 0) >= 44 &&
        (optionBox?.height || 0) >= 44 &&
        ptState.lang === "pt" &&
        ptState.tabbar.includes(EXPECT.pt.homeShort) &&
        ruState.lang === "ru" &&
        ruState.tabbar.includes(EXPECT.ru.homeShort) &&
        !ptState.overflow &&
        !ruState.overflow &&
        !openState.overflow &&
        popoverInBounds,
    );
    await context.close();
  }

  check(
    "X1-zero-page-errors",
    { pageErrors: 0, consoleErrors: 0 },
    { pageErrors, consoleErrors },
    pageErrors.length === 0 && consoleErrors.length === 0,
  );
} finally {
  await browser.close();
}

const summary = {
  base,
  out,
  passed: results.filter((r) => r.ok).length,
  failed: results.filter((r) => !r.ok).length,
  results,
  pageErrors,
  consoleErrors,
};
await writeFile(path.join(out, "evidence.json"), JSON.stringify(summary, null, 2));
console.log(`\nSummary: ${summary.passed} passed, ${summary.failed} failed`);
if (summary.failed > 0) process.exit(1);
