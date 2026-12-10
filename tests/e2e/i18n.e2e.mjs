// E2E — 8-language i18n, IP/cookie priority, footer LanguagePicker, Cyrillic font, desktop & mobile (#111 / VI-62).
//
// Checks:
//  E1 First visit with x-vercel-ip-country: AR (no cookie), browser in a language outside the 8 (ja-JP) -> <html lang="es">, Spanish nav & footer, vega.lang=es cookie.
//  L1-L5 The browser's language before the country (10 December 2026; failure modes B1-B7 in tests/i18n-core.test.mjs):
//     L1 browser fr-FR at a Dutch address -> French, vega.lang=fr. L2 browser en-US at a French address -> English.
//     L3 browser ja-JP at a Dutch address -> Dutch (the country still answers a browser outside the 8).
//     L4 a cookie the old rule wrote (vega.lang=nl, nothing stored) with a browser fr-FR, where the hosting names
//        a country -> the proxy says so (vega.lang.ask), the page is asked again once and comes back French, cookie
//        and storage say fr, and the next load is served French. L5 a choice made (cookie nl + stored nl) with a
//        browser fr-FR -> stays Dutch. L6 the same cookie alone with no country header (a local run, every other
//        suite) -> stays Dutch, nothing stored (failure modes A1-A5 in tests/i18n-language-ask.test.mjs).
//  E2 Visit with a chosen French (cookie vega.lang=fr and its stored copy, as a choice writes both) +
//     x-vercel-ip-country: RU, browser ru-RU -> stays <html lang="fr">, French nav & footer, cookie stays fr.
//  E3 First visit with x-vercel-ip-country: JP (no cookie), browser ja-JP -> <html lang="en">, English nav & footer, vega.lang=en cookie.
//  E4 Footer LanguagePicker cycles through all 8 languages (fr, en, es, de, it, nl, pt, ru): immediate UI switch,
//     <html lang> updated, vega.lang cookie persisted across reload, Russian Cyrillic rendered with self-hosted font,
//     zero horizontal overflow at desktop 1365x900.
//  E5 Mobile 393x852: 44px touch targets for footer trigger & options, localized tabbar + footer on pt & ru, zero overflow.
//  E6 Home body localization: desktop EN + switch to RU and mobile 393px RU render translated home cards with zero French leakage and zero overflow.
//  E7 Directories & rankings localization (Lot B2): all 8 routes (/power-ranking, /classement-joueurs, /matchs, /competitions, /clubs, /joueurs, /nations, /archives) render in RU with localized titles, zero French chrome leakage, zero horizontal overflow, and screenshots.
//  E8 Shared chrome, static JSON glossary tooltip (/i18n/glossary/ru.json), localized countries, GlobalSearch placeholder, and server-only legal pages (/confidentialite, /conditions-generales-de-vente) in RU.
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
    if (msg.type() !== "error") return;
    const text = msg.text();
    const url = msg.location()?.url || "";
    // Optional player return-from-injury endpoint intentionally returns HTTP 404 when the player is not returning from an absence (player-return.js:42).
    if (/Failed to load resource:.*404/.test(text) && /\/api\/players\/[^/]+\/return(?:\?|$)/.test(url)) return;
    consoleErrors.push({ label, text, url });
  });
}

async function dismissConsentIfShown(page) {
  const refuse = page.locator(".consent-button").nth(1);
  if (await refuse.isVisible().catch(() => false)) {
    await refuse.click();
  }
}

async function waitForShellReady(page) {
  await page.waitForFunction(
    () => {
      if (document.querySelector("[data-page-loader]")) return false;
      const pickers = document.querySelectorAll('[data-language-picker="footer"]');
      const footers = document.querySelectorAll(".site-footer");
      return pickers.length === 1 && footers.length === 1 && pickers[0].offsetParent !== null;
    },
    null,
    { timeout: 20000 },
  );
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
      locale: "ja-JP",
      extraHTTPHeaders: { "x-vercel-ip-country": "AR" },
    });
    const page = await context.newPage();
    await attachErrorTracking(page, "E1-AR");
    await page.goto(`${base}/`, { waitUntil: "load" });
    await waitForShellReady(page);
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
    // A choice writes the cookie and a stored copy (applyLanguage); the cookie alone would be the proxy's, which a
    // browser asking for another language corrects (L4).
    await context.addInitScript(() => {
      try {
        window.localStorage.setItem("statarena.language", "fr");
      } catch {}
    });
    const page = await context.newPage();
    await attachErrorTracking(page, "E2-FR-in-RU");
    await page.goto(`${base}/`, { waitUntil: "load" });
    await waitForShellReady(page);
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
    await page.goto(`${base}/`, { waitUntil: "load" });
    await waitForShellReady(page);
    // A wait that fails is a FAIL line below, not the end of the file (the page is asked again once: the proxy
    // wrote a cookie for the address before the stored choice was read).
    await page.waitForFunction(() => document.documentElement.lang === "fr", null, { timeout: 10000 }).catch(() => {});
    await page
      .waitForFunction(
        (expectedHome) => document.querySelector(".main-nav")?.innerText.includes(expectedHome),
        EXPECT.fr.home,
        { timeout: 10000 },
      )
      .catch(() => {});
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

  // L1-L6: the browser's language before the address's country.
  {
    const baseUrl = new URL(base);
    // The header Chromium sends for each locale used below.
    const ACCEPT = { "fr-FR": "fr-FR,fr;q=0.9", "en-US": "en-US,en;q=0.9", "ja-JP": "ja-JP,ja;q=0.9" };
    const visit = async (id, { locale, country, cookie = null, stored = null, expected }) => {
      const context = await browser.newContext({
        viewport: desktop,
        locale,
        ...(country ? { extraHTTPHeaders: { "x-vercel-ip-country": country } } : {}),
      });
      if (cookie) await context.addCookies([{ name: "vega.lang", value: cookie, domain: baseUrl.hostname, path: "/" }]);
      if (stored) {
        await context.addInitScript((value) => {
          try {
            window.localStorage.setItem("statarena.language", value);
          } catch {}
        }, stored);
      }
      const page = await context.newPage();
      await attachErrorTracking(page, id);
      // What the server answers this visitor, read outside the page: the page may be asked again as soon as it
      // runs (L4), and the browser then no longer holds the first document's body.
      const servedLang = async () => {
        const headers = { "accept-language": ACCEPT[locale] };
        if (country) headers["x-vercel-ip-country"] = country;
        const cookies = await context.cookies(base);
        if (cookies.length) headers.cookie = cookies.map((c) => `${c.name}=${c.value}`).join("; ");
        const html = await (await fetch(`${base}/`, { headers, redirect: "manual" })).text();
        return (html.match(/<html[^>]*\blang="([a-z]{2})"/) || [])[1] || null;
      };
      const served = await servedLang();
      await page.goto(`${base}/`, { waitUntil: "load" });
      await waitForShellReady(page);
      await page
        .waitForFunction((lang) => document.documentElement.lang === lang, expected.lang, { timeout: 10000 })
        .catch(() => {});
      await page
        .waitForFunction(
          (home) => document.querySelector(".main-nav")?.innerText.includes(home),
          EXPECT[expected.lang].home,
          { timeout: 10000 },
        )
        .catch(() => {});
      await dismissConsentIfShown(page);
      const state = await readShellState(page);
      const ck = await cookieValue(context);
      const kept = await page.evaluate(() => {
        try {
          return window.localStorage.getItem("statarena.language");
        } catch {
          return "unreadable";
        }
      });
      const actual = { served, lang: state.lang, cookie: ck, stored: kept, hasHome: state.nav.includes(EXPECT[expected.lang].home) };
      let ok =
        served === expected.served &&
        state.lang === expected.lang &&
        ck === expected.cookie &&
        kept === expected.stored &&
        actual.hasHome;
      if (expected.reloadServed) {
        actual.reloadServed = await servedLang();
        ok = ok && actual.reloadServed === expected.reloadServed;
      }
      check(id, expected, actual, ok);
      await page.screenshot({ path: path.join(out, `${id.toLowerCase()}.png`) });
      await context.close();
    };
    await visit("L1-browser-fr-at-NL-address", {
      locale: "fr-FR",
      country: "NL",
      expected: { served: "fr", lang: "fr", cookie: "fr", stored: null },
    });
    await visit("L2-browser-en-at-FR-address", {
      locale: "en-US",
      country: "FR",
      expected: { served: "en", lang: "en", cookie: "en", stored: null },
    });
    await visit("L3-browser-ja-at-NL-address", {
      locale: "ja-JP",
      country: "NL",
      expected: { served: "nl", lang: "nl", cookie: "nl", stored: null },
    });
    await visit("L4-old-cookie-nl-browser-fr", {
      locale: "fr-FR",
      country: "NL",
      cookie: "nl",
      expected: { served: "nl", lang: "fr", cookie: "fr", stored: "fr", reloadServed: "fr" },
    });
    await visit("L5-chosen-nl-browser-fr", {
      locale: "fr-FR",
      country: "NL",
      cookie: "nl",
      stored: "nl",
      expected: { served: "nl", lang: "nl", cookie: "nl", stored: "nl", reloadServed: "nl" },
    });
    await visit("L6-cookie-nl-browser-fr-no-country", {
      locale: "fr-FR",
      country: null,
      cookie: "nl",
      expected: { served: "nl", lang: "nl", cookie: "nl", stored: null, reloadServed: "nl" },
    });
  }

  // E3: First visit from unmapped country JP (no cookie) -> English fallback + vega.lang=en cookie
  {
    const context = await browser.newContext({
      viewport: desktop,
      locale: "ja-JP",
      extraHTTPHeaders: { "x-vercel-ip-country": "JP" },
    });
    const page = await context.newPage();
    await attachErrorTracking(page, "E3-JP");
    await page.goto(`${base}/`, { waitUntil: "load" });
    await waitForShellReady(page);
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
    await page.goto(`${base}/`, { waitUntil: "load" });
    await waitForShellReady(page);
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
    await page.reload({ waitUntil: "load" });
    await waitForShellReady(page);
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
    await page.goto(`${base}/`, { waitUntil: "load" });
    await waitForShellReady(page);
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

  // E6: Home page body localization (EN + RU desktop, RU mobile 393px) with zero French leakage
  {
    const FR_LEAK_MARKERS = [
      "Le match de la semaine",
      "Joueur de la semaine",
      "Ils ont aussi brillé",
      "Le classement n’est pas encore publié",
      "Course au titre",
      "Dernière semaine jouée",
      "Analyse complète du match",
    ];
    const EN_MARKERS = [
      "Top 7 Europe + UEFA",
      "Match of the week",
      "Player of the week",
      "Title race",
      "Also shone",
      "The ranking is not published yet",
      "Latest matchweek",
      "This week",
      "In front of goal",
      "Season top scorers",
      "Full match analysis",
    ];
    const RU_MARKERS = [
      "Топ-7 Европы + УЕФА",
      "Матч недели",
      "Игрок недели",
      "Борьба за титул",
      "Также отличились",
      "Рейтинг ещё не опубликован",
      "Последняя игровая неделя",
      "Текущая неделя",
      "Реализация",
      "Бомбардиры сезона",
      "Полный разбор матча",
    ];
    const inspectHomeBody = async (page, expectedMarkers) =>
      page.evaluate(
        ({ frMarkers, targetMarkers }) => {
          const body = document.querySelector("main")?.innerText || document.body.innerText || "";
          const leakedFr = frMarkers.filter((m) => body.includes(m));
          const matched = targetMarkers.filter((m) => body.includes(m));
          const overflow = document.documentElement.scrollWidth > window.innerWidth;
          return {
            lang: document.documentElement.lang,
            title: document.title,
            leakedFr,
            matched,
            overflow,
            scrollWidth: document.documentElement.scrollWidth,
            innerWidth: window.innerWidth,
            hasBento: Boolean(document.querySelector(".home-bento")),
          };
        },
        { frMarkers: FR_LEAK_MARKERS, targetMarkers: expectedMarkers },
      );

    // Desktop EN -> switch to RU
    const context = await browser.newContext({
      viewport: desktop,
      extraHTTPHeaders: { "x-vercel-ip-country": "US" },
    });
    const page = await context.newPage();
    await attachErrorTracking(page, "E6-home-body-desktop");
    await page.goto(`${base}/`, { waitUntil: "load" });
    await page.waitForSelector(".home-settings", { timeout: 20000 });
    await page.waitForSelector(".home-bento, .empty", { timeout: 20000 });
    await dismissConsentIfShown(page);

    const enBody = await inspectHomeBody(page, EN_MARKERS);

    const trigger = page.locator('[data-language-picker="footer"]');
    await trigger.scrollIntoViewIfNeeded();
    await trigger.click();
    await page.locator('[data-lang-option="ru"]').click();
    await page.waitForFunction(() => document.documentElement.lang === "ru", null, { timeout: 10000 });
    await page.waitForFunction(
      () => (document.querySelector("main")?.innerText || "").includes("Топ-7 Европы + УЕФА"),
      null,
      { timeout: 10000 },
    );
    await page.evaluate(() => document.fonts.ready);
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.waitForTimeout(150);

    const ruBody = await inspectHomeBody(page, RU_MARKERS);
    await page.screenshot({ path: path.join(out, "e6-ru-home-desktop.png") });
    await context.close();

    // Mobile 393px RU cookie
    const baseUrl = new URL(base);
    const mobileCtx = await browser.newContext({ viewport: mobile });
    await mobileCtx.addCookies([{ name: "vega.lang", value: "ru", domain: baseUrl.hostname, path: "/" }]);
    const mobilePage = await mobileCtx.newPage();
    await attachErrorTracking(mobilePage, "E6-home-body-mobile");
    await mobilePage.goto(`${base}/`, { waitUntil: "load" });
    await mobilePage.waitForSelector(".home-settings", { timeout: 20000 });
    await mobilePage.waitForSelector(".home-bento, .empty", { timeout: 20000 });
    await dismissConsentIfShown(mobilePage);
    await mobilePage.evaluate(() => document.fonts.ready);
    await mobilePage.evaluate(() => window.scrollTo(0, 0));
    await mobilePage.waitForTimeout(150);

    const ruMobileBody = await inspectHomeBody(mobilePage, RU_MARKERS);
    await mobilePage.screenshot({ path: path.join(out, "e6-ru-home-mobile-393.png") });
    await mobileCtx.close();

    check(
      "E6-home-body-localized",
      {
        enLang: "en",
        enMinMarkers: 3,
        enLeakedFr: 0,
        ruLang: "ru",
        ruMinMarkers: 3,
        ruLeakedFr: 0,
        ruOverflow: false,
        ruMobileLang: "ru",
        ruMobileMinMarkers: 3,
        ruMobileLeakedFr: 0,
        ruMobileOverflow: false,
      },
      {
        en: { lang: enBody.lang, title: enBody.title, matched: enBody.matched, leakedFr: enBody.leakedFr, overflow: enBody.overflow },
        ruDesktop: { lang: ruBody.lang, title: ruBody.title, matched: ruBody.matched, leakedFr: ruBody.leakedFr, overflow: ruBody.overflow },
        ruMobile: { lang: ruMobileBody.lang, title: ruMobileBody.title, matched: ruMobileBody.matched, leakedFr: ruMobileBody.leakedFr, overflow: ruMobileBody.overflow },
      },
      enBody.lang === "en" &&
        enBody.matched.length >= 3 &&
        enBody.leakedFr.length === 0 &&
        !enBody.overflow &&
        ruBody.lang === "ru" &&
        ruBody.matched.length >= 3 &&
        ruBody.leakedFr.length === 0 &&
        !ruBody.overflow &&
        ruMobileBody.lang === "ru" &&
        ruMobileBody.matched.length >= 3 &&
        ruMobileBody.leakedFr.length === 0 &&
        !ruMobileBody.overflow,
    );
  }

  // E7: Directories & rankings localization (Lot B2 — all 8 routes in RU)
  {
    const ROUTES = [
      {
        path: "/power-ranking",
        titleIncludes: "Рейтинг силы",
        readySelector: ".power-top3, .power-ranking-table tbody tr td.power-rank, .empty",
        markers: ["Рейтинг игроков", "Игроки", "Клубы", "Центрфорвард"],
        leakedFr: ["Classement des joueurs", "Classement des clubs", "Avant-centre", "Défenseur central", "Milieu défensif"],
        screenshot: "e7-ru-power-ranking.png",
      },
      {
        path: "/classement-joueurs",
        titleIncludes: "Золотой мяч",
        readySelector: ".podium-place, .rank-list .rank-row",
        markers: ["Золотой мяч", "Места с 4-го по 30-е", "Как строится рейтинг"],
        leakedFr: ["Ballon d’Or", "Rangs 4 à 30", "Comment le classement est construit", "Avant-centre", "Défenseur central"],
      },
      {
        path: "/matchs",
        titleIncludes: "Календарь",
        readySelector: ".calendar-day-head, .calendar .empty",
        markers: ["Календарь", "Мои матчи", "время Парижа", "На этой неделе матчей нет.", "Предстоящие", "Результаты"],
        leakedFr: ["Mes matchs", "Aucun match cette semaine.", "Cette semaine", "heure de Paris"],
        screenshot: "e7-ru-calendar.png",
      },
      {
        path: "/competitions",
        titleIncludes: "Турниры",
        readySelector: "main table, .competition-card, .competitions-section, main .empty",
        markers: ["Турниры", "Главные", "Чемпионат мира", "Другие лиги и кубки", "Таблица", "Матчи"],
        leakedFr: ["Mes compétitions", "Autres ligues et coupes"],
      },
      {
        path: "/clubs",
        titleIncludes: "Клубы",
        readySelector: ".club-card, .clubs-grid a, main .data-table tbody tr, main .empty",
        markers: ["Клубы", "Обзор", "Избранное", "Все страны"],
        leakedFr: ["Mes clubs", "Favoris", "Tous les pays"],
      },
      {
        path: "/joueurs",
        titleIncludes: "Игроки",
        readySelector: ".table-player, main .empty",
        markers: ["Игроки", "Показатели", "Замена", "Всего", "За 90 мин."],
        leakedFr: ["Mes listes", "Favoris", "Par 90 min"],
        screenshot: "e7-ru-players.png",
      },
      {
        path: "/nations",
        titleIncludes: "Сборные",
        readySelector: "main .data-table tbody tr, main .empty",
        markers: ["Сборные", "В рейтинге сезона", "Все сборные", "Динамика"],
        leakedFr: ["Classées cette saison", "Toutes les sélections", "Mes sélections", "Favoris"],
      },
      {
        path: "/archives",
        titleIncludes: "Архив",
        readySelector: ".archive-attribution, main table, main .empty",
        markers: ["Архив", "Ограничения покрытия", "Покрытие зависит от турнира"],
        leakedFr: ["Limites de couverture", "La couverture varie selon les compétitions"],
      },
    ];

    const baseUrl = new URL(base);
    const context = await browser.newContext({ viewport: desktop });
    await context.addCookies([{ name: "vega.lang", value: "ru", domain: baseUrl.hostname, path: "/" }]);
    const page = await context.newPage();
    await attachErrorTracking(page, "E7-directories-ru");

    const routeReports = [];
    for (const route of ROUTES) {
      await page.goto(`${base}${route.path}`, { waitUntil: "load" });
      await page.waitForSelector("main", { timeout: 20000 });
      await dismissConsentIfShown(page);
      if (route.readySelector) {
        await page.waitForSelector(route.readySelector, { timeout: 25000 }).catch(() => {});
      }
      // Wait for at least 2 expected Russian markers in <main> after data settles
      await page
        .waitForFunction(
          (markers) => {
            const text = document.querySelector("main")?.innerText || "";
            return markers.filter((m) => text.includes(m)).length >= 2;
          },
          route.markers,
          { timeout: 20000 },
        )
        .catch(() => {});
      await page.evaluate(() => document.fonts.ready);
      await page.waitForTimeout(300);

      const inspected = await page.evaluate(
        ({ markers, leakedFr }) => {
          const text = document.querySelector("main")?.innerText || document.body.innerText || "";
          const matched = markers.filter((m) => text.includes(m));
          const leaked = leakedFr.filter((m) => text.includes(m));
          const overflow = document.documentElement.scrollWidth > window.innerWidth;
          return {
            lang: document.documentElement.lang,
            title: document.title,
            matched,
            leaked,
            overflow,
            scrollWidth: document.documentElement.scrollWidth,
            innerWidth: window.innerWidth,
          };
        },
        { markers: route.markers, leakedFr: route.leakedFr },
      );

      if (route.screenshot) {
        await page.evaluate(() => window.scrollTo(0, 0));
        await page.waitForTimeout(100);
        await page.screenshot({ path: path.join(out, route.screenshot) });
      }

      const ok =
        inspected.lang === "ru" &&
        inspected.title.includes(route.titleIncludes) &&
        inspected.matched.length >= 2 &&
        inspected.leaked.length === 0 &&
        !inspected.overflow;
      routeReports.push({ path: route.path, ok, ...inspected });
    }
    await context.close();

    check(
      "E7-directories-and-rankings-localized",
      { routes: ROUTES.length, allRu: true, allLocalizedTitles: true, zeroLeakedFr: true, zeroOverflow: true },
      routeReports,
      routeReports.every((r) => r.ok),
    );
  }

  // E8: Lot B3a shared chrome, static JSON glossary tooltip, localized countries, GlobalSearch & server-only legal pages in Russian
  {
    const baseUrl = new URL(base);
    const context = await browser.newContext({ viewport: desktop });
    await context.addCookies([{ name: "vega.lang", value: "ru", domain: baseUrl.hostname, path: "/" }]);
    const page = await context.newPage();
    await attachErrorTracking(page, "E8-shared-chrome-glossary-legal-ru");

    const glossaryStatuses = [];
    page.on("response", (res) => {
      if (res.url().includes("/i18n/glossary/ru.json")) glossaryStatuses.push(res.status());
    });

    // 1. /joueurs: shared filter chrome, SCOUT_METRICS headers, PerformanceContext positions, ResearchUI
    await page.goto(`${base}/joueurs`, { waitUntil: "load" });
    await page.waitForSelector(".table-player, main .empty", { timeout: 25000 }).catch(() => {});
    await dismissConsentIfShown(page);
    await page
      .waitForFunction(
        () => {
          const text = document.querySelector("main")?.innerText || "";
          return text.includes("Расширенные фильтры") && text.includes("Голы");
        },
        null,
        { timeout: 15000 },
      )
      .catch(() => {});
    await page.evaluate(() => document.fonts.ready);
    await page.waitForTimeout(250);
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.screenshot({ path: path.join(out, "e8-ru-players-full.png") });
    const playersCheck = await page.evaluate(() => {
      const main = document.querySelector("main")?.innerText || "";
      const expected = ["Выходили на поле", "Расширенные фильтры", "Голы", "Голевые передачи", "Сохранённые виды"];
      const matched = expected.filter((m) => main.includes(m));
      const leakedFr = ["Attaquant", "Milieu", "Défenseur", "Gardien", "Filtres avancés", "Passes décisives"].filter(
        (m) => main.includes(m),
      );
      return {
        lang: document.documentElement.lang,
        matched,
        leakedFr,
        overflow: document.documentElement.scrollWidth > window.innerWidth,
      };
    });

    // 2. /power-ranking: click a glossary-backed .hint (Elo / Rang) and confirm Russian Cyrillic tooltip from /i18n/glossary/ru.json
    await page.goto(`${base}/power-ranking`, { waitUntil: "load" });
    await page.waitForSelector("main .data-table tbody tr, main .empty", { timeout: 25000 }).catch(() => {});
    await dismissConsentIfShown(page);
    await page.waitForFunction(() => Boolean(document.querySelector("th .hint")), null, { timeout: 15000 });
    // Target the first table header .hint (Rang -> glossary-backed, NOT Score which uses explicit hint prop)
    // Hover opens .hint-bubble cleanly (Hint toggles closed if click fires right after mouseenter+focus).
    const firstHint = page.locator("thead th .hint").first();
    await firstHint.scrollIntoViewIfNeeded();
    await page.waitForTimeout(300);
    await firstHint.hover();
    await page.waitForSelector(".hint-bubble", { timeout: 10000 });
    await page
      .waitForFunction(
        () => /[А-Яа-яЁё]{4,}/.test(document.querySelector(".hint-bubble")?.textContent || ""),
        null,
        { timeout: 10000 },
      )
      .catch(() => {});
    const glossaryCheck = await page.evaluate(() => {
      const bubble = document.querySelector(".hint-bubble")?.textContent?.trim() || "";
      return {
        bubble,
        hasCyrillic: /[А-Яа-яЁё]{4,}/.test(bubble),
        hasFrenchLeak: /classement|position|puissance/i.test(bubble),
      };
    });

    // 3. /matchs: localized countries + GlobalSearch placeholder
    await page.goto(`${base}/matchs`, { waitUntil: "load" });
    await page.waitForSelector(".calendar-day-head, .calendar .empty", { timeout: 25000 }).catch(() => {});
    await dismissConsentIfShown(page);
    await page.evaluate(() => document.fonts.ready);
    await page.waitForTimeout(250);
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.screenshot({ path: path.join(out, "e8-ru-calendar-countries.png") });
    const calendarCheck = await page.evaluate(() => {
      const metas = [...document.querySelectorAll(".calendar-group-meta")].map((el) => el.textContent?.trim() || "");
      const metaText = metas.join(" | ");
      const searchInput = document.querySelector('.global-search input[type="search"]');
      const placeholder = searchInput?.getAttribute("placeholder") || "";
      const leakedFr = ["Espagne", "Italie", "Portugal", "Angleterre", "Allemagne", "Pays-Bas", "France"].filter((m) =>
        metaText.includes(m),
      );
      return {
        metas,
        hasCyrillicCountry: metas.length === 0 || /[А-Яа-яЁё]{4,}/.test(metaText),
        placeholder,
        placeholderOk: placeholder === "Поиск игрока, клуба, турнира…" || placeholder === "Найти игрока, клуб…",
        leakedFr,
        overflow: document.documentElement.scrollWidth > window.innerWidth,
      };
    });

    // 4. Legal pages: /confidentialite and /conditions-generales-de-vente
    const inspectLegal = async (routePath, expectedTitle, screenshotName = null) => {
      await page.goto(`${base}${routePath}`, { waitUntil: "load" });
      await page.waitForSelector(".legal-title", { timeout: 15000 });
      await dismissConsentIfShown(page);
      await page.evaluate(() => document.fonts.ready);
      await page.waitForTimeout(200);
      if (screenshotName) {
        await page.evaluate(() => window.scrollTo(0, 0));
        await page.screenshot({ path: path.join(out, screenshotName) });
      }
      return page.evaluate((titlePart) => {
        const notice = document.querySelector("[data-legal-language-notice]")?.textContent?.trim() || "";
        const factsTitle = document.querySelector("#legal-facts-title")?.textContent?.trim() || "";
        const tocTitle = document.querySelector(".legal-toc-title")?.textContent?.trim() || "";
        const h1 = document.querySelector(".legal-title")?.textContent?.trim() || "";
        return {
          lang: document.documentElement.lang,
          title: document.title,
          h1,
          factsTitle,
          tocTitle,
          notice,
          titleOk: document.title.includes(titlePart) && h1.includes(titlePart),
          factsOk: factsTitle === "Кратко",
          tocOk: tocTitle === "Содержание",
          noticeOk: /[А-Яа-яЁё]{6,}/.test(notice),
          overflow: document.documentElement.scrollWidth > window.innerWidth,
        };
      }, expectedTitle);
    };

    const saleCheck = await inspectLegal("/conditions-generales-de-vente", "Условия продажи");
    const privacyCheck = await inspectLegal("/confidentialite", "Конфиденциальность", "e8-ru-legal-privacy.png");
    // Verify switching language in footer on a server-rendered legal page refreshes legal copy live (router.refresh)
    const legalTrigger = page.locator('[data-language-picker="footer"]');
    await legalTrigger.scrollIntoViewIfNeeded();
    await legalTrigger.click();
    await page.locator('[data-lang-option="en"]').click();
    await page.waitForFunction(
      () =>
        (document.querySelector(".legal-title")?.textContent || "").includes("Privacy") &&
        (document.querySelector("[data-legal-language-notice]")?.textContent || "").includes("English"),
      null,
      { timeout: 15000 },
    );
    const legalLiveSwitch = await page.evaluate(() => ({
      lang: document.documentElement.lang,
      h1: document.querySelector(".legal-title")?.textContent?.trim() || "",
      factsTitle: document.querySelector("#legal-facts-title")?.textContent?.trim() || "",
      tocTitle: document.querySelector(".legal-toc-title")?.textContent?.trim() || "",
      notice: document.querySelector("[data-legal-language-notice]")?.textContent?.trim() || "",
    }));
    await context.close();

    const legalSwitchOk =
      legalLiveSwitch.lang === "en" &&
      legalLiveSwitch.h1.includes("Privacy") &&
      legalLiveSwitch.factsTitle === "In brief" &&
      legalLiveSwitch.tocTitle === "Contents" &&
      legalLiveSwitch.notice.includes("English");

    const ok =
      playersCheck.lang === "ru" &&
      playersCheck.matched.length >= 4 &&
      playersCheck.leakedFr.length === 0 &&
      !playersCheck.overflow &&
      glossaryStatuses.includes(200) &&
      glossaryCheck.hasCyrillic &&
      !glossaryCheck.hasFrenchLeak &&
      calendarCheck.placeholderOk &&
      calendarCheck.hasCyrillicCountry &&
      calendarCheck.leakedFr.length === 0 &&
      !calendarCheck.overflow &&
      privacyCheck.lang === "ru" &&
      privacyCheck.titleOk &&
      privacyCheck.factsOk &&
      privacyCheck.tocOk &&
      privacyCheck.noticeOk &&
      !privacyCheck.overflow &&
      legalSwitchOk &&
      saleCheck.lang === "ru" &&
      saleCheck.titleOk &&
      saleCheck.factsOk &&
      saleCheck.tocOk &&
      saleCheck.noticeOk &&
      !saleCheck.overflow;

    check(
      "E8-shared-chrome-glossary-legal-ru",
      {
        playersLocalized: true,
        glossaryJson200AndCyrillic: true,
        calendarCountriesAndSearchRu: true,
        legalChromeFactsTocNoticeRu: true,
        legalLiveSwitchRuToEn: true,
        zeroOverflow: true,
      },
      { playersCheck, glossaryStatuses, glossaryCheck, calendarCheck, privacyCheck, legalLiveSwitch, saleCheck },
      ok,
    );
  }

  // E9: Match detail + Competition detail sub-views in Russian + SSR entity SEO (Lot B3b-1)
  {
    const context = await browser.newContext({ viewport: desktop });
    await context.addCookies([{ name: "vega.lang", value: "ru", url: base }]);
    const page = await context.newPage();
    await attachErrorTracking(page, "E9-match-and-competition-details-ru");

    // 1. Find a real finished match detail URL from / (home MOTW / ticker) so we exercise full finished-match tabs & zero upcoming-odds 404
    await page.goto(`${base}/`, { waitUntil: "load" });
    await waitForShellReady(page);
    await dismissConsentIfShown(page);
    await page.waitForSelector('a[href*="/matchs"][href*="id="]', { timeout: 25000 }).catch(() => {});
    let matchHref = await page.evaluate(() => {
      const links = [...document.querySelectorAll('a[href*="/matchs"][href*="id="]')];
      const motw = links.find((a) => /Полный разбор матча|Full match analysis/i.test(a.innerText || ""));
      const finished = links.find((a) => /\d+\s*[–-]\s*\d+/.test(a.innerText || "") && !/tab=upcoming/.test(a.getAttribute("href") || ""));
      return (motw || finished || links[0])?.getAttribute("href") || null;
    });
    if (!matchHref) {
      await page.goto(`${base}/matchs`, { waitUntil: "load" });
      await waitForShellReady(page);
      await page.waitForSelector('a[href*="/matchs"][href*="id="]', { timeout: 25000 }).catch(() => {});
      matchHref = await page.evaluate(() => {
        const links = [...document.querySelectorAll('a[href*="/matchs"][href*="id="]')];
        return links[0]?.getAttribute("href") || null;
      });
    }

    let matchCheck = { found: false };
    let seoCheck = { ok: false };
    if (matchHref) {
      const matchUrl = new URL(matchHref, base).toString();
      const ssrRes = await page.request.get(matchUrl, { headers: { Cookie: "vega.lang=ru" } });
      const ssrHtml = await ssrRes.text();
      seoCheck = {
        status: ssrRes.status(),
        hasOgLocaleRu: ssrHtml.includes('content="ru_RU"'),
        hasLangRuOg: !ssrHtml.includes("/api/og?") || ssrHtml.includes("lang=ru"),
        ok: ssrRes.status() === 200 && ssrHtml.includes('content="ru_RU"'),
      };

      await page.goto(matchUrl, { waitUntil: "load" });
      await waitForShellReady(page);
      await dismissConsentIfShown(page);
      await page
        .waitForSelector(".match-detail-head, .match-hero, .match-tabs, .match-kpis, main .segmented, main .card", {
          timeout: 25000,
        })
        .catch(() => {});
      await page.evaluate(() => document.fonts.ready);
      await page.waitForTimeout(800);
      await page.evaluate(() => window.scrollTo(0, 0));
      await page.screenshot({ path: path.join(out, "e9-ru-match-detail.png") });
      matchCheck = await page.evaluate(() => {
        const main = document.querySelector("main")?.innerText || "";
        const expectedRu = [
          "Обзор",
          "Статистика",
          "Составы",
          "События",
          "Удары",
          "Игроки",
          "Таблица",
          "Анализ",
          "Превью",
          "Прямой эфир",
          "Лучшие оценки",
          "Карта ударов",
          "Ход матча по минутам",
          "Статистика команд",
          "Матч по модели",
          "Ожидаемые голы",
          "Форма перед матчем",
        ];
        const forbiddenFr = [
          "Compositions",
          "Statistiques",
          "Avant-match",
          "Meilleures notes",
          "Carte des tirs",
          "Le match minute par minute",
          "Statistiques équipes",
          "Forme avant le match",
          "Repères de la saison",
        ];
        const frMonthMatch = main.match(/\b(?:janv\.|févr\.|avr\.|juil\.|août|nov\.|déc\.)/i);
        return {
          found: true,
          url: location.href,
          lang: document.documentElement.lang,
          matched: expectedRu.filter((m) => main.includes(m)),
          leakedFr: [...forbiddenFr.filter((m) => main.includes(m)), ...(frMonthMatch ? [frMonthMatch[0]] : [])],
          overflow: document.documentElement.scrollWidth > window.innerWidth,
        };
      });
    }

    // 2. Competition detail sub-views (/competitions in RU)
    await page.goto(`${base}/competitions`, { waitUntil: "load" });
    await waitForShellReady(page);
    await dismissConsentIfShown(page);
    await page
      .waitForSelector(".competition-highlights, .competition-standings, .competition-detail", { timeout: 25000 })
      .catch(() => {});
    await page.evaluate(() => document.fonts.ready);
    await page.waitForTimeout(800);
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.screenshot({ path: path.join(out, "e9-ru-competition-detail.png") });
    const compCheck = await page.evaluate(() => {
      const main = document.querySelector("main")?.innerText || "";
      const expectedRu = [
        "Ближайшие матчи",
        "Последние результаты",
        "Таблица",
        "Матчи",
        "Прогноз",
        "Игрок сезона",
        "Сборная тура",
        "Смотреть все",
        "По парижскому времени",
      ];
      const forbiddenFr = [
        "Prochains matchs",
        "Derniers résultats",
        "Niveau du championnat",
        "Équipe de la journée",
        "Joueur de la saison",
        "Heures de Paris",
        "Voir tout",
        "Aucune rencontre à venir",
      ];
      return {
        lang: document.documentElement.lang,
        matched: expectedRu.filter((m) => main.includes(m)),
        leakedFr: forbiddenFr.filter((m) => main.includes(m)),
        overflow: document.documentElement.scrollWidth > window.innerWidth,
      };
    });
    await context.close();

    const ok =
      matchCheck.found &&
      matchCheck.lang === "ru" &&
      matchCheck.matched.length >= 2 &&
      matchCheck.leakedFr.length === 0 &&
      !matchCheck.overflow &&
      seoCheck.ok &&
      compCheck.lang === "ru" &&
      compCheck.matched.length >= 2 &&
      compCheck.leakedFr.length === 0 &&
      !compCheck.overflow;

    check(
      "E9-match-and-competition-details-ru",
      {
        matchDetailRuZeroFrench: true,
        matchSeoOgLocaleRu: true,
        competitionSubViewsRuZeroFrench: true,
        zeroOverflow: true,
      },
      { matchCheck, seoCheck, compCheck },
      ok,
    );
  }

  // E10: Club Detail + Nation Detail in Russian + SSR entity SEO (Lot B3b-2)
  {
    const context = await browser.newContext({ viewport: desktop });
    await context.addCookies([{ name: "vega.lang", value: "ru", url: base }]);
    const page = await context.newPage();
    await attachErrorTracking(page, "E10-club-and-nation-details-ru");

    // 1. Pick a real top-flight club with full match stats (from /competitions standings, fallback to /clubs 6-char PitchAPI ID)
    await page.goto(`${base}/competitions`, { waitUntil: "load" });
    await waitForShellReady(page);
    await dismissConsentIfShown(page);
    await page.waitForSelector('a[href*="/clubs"][href*="id=t_"]', { timeout: 25000 }).catch(() => {});
    let clubHref = await page.evaluate(() => {
      const links = [...document.querySelectorAll('a[href*="/clubs"][href*="id=t_"]')];
      const sixChar = links.find((a) => /id=t_[A-Za-z0-9]{6}(?:&|$)/.test(a.getAttribute("href") || ""));
      return (sixChar || links[0])?.getAttribute("href") || null;
    });
    if (!clubHref) {
      await page.goto(`${base}/clubs`, { waitUntil: "load" });
      await waitForShellReady(page);
      await dismissConsentIfShown(page);
      await page.waitForSelector('a[href*="/clubs"][href*="id=t_"]', { timeout: 25000 }).catch(() => {});
      clubHref = await page.evaluate(() => {
        const links = [...document.querySelectorAll('a[href*="/clubs"][href*="id=t_"]')];
        const sixChar = links.find((a) => /id=t_[A-Za-z0-9]{6}(?:&|$)/.test(a.getAttribute("href") || ""));
        return (sixChar || links[0])?.getAttribute("href") || null;
      });
    }

    let clubCheck = { found: false };
    let clubSeoCheck = { ok: false };
    if (clubHref) {
      const clubUrl = new URL(clubHref, base).toString();
      const ssrRes = await page.request.get(clubUrl, { headers: { Cookie: "vega.lang=ru" } });
      const ssrHtml = await ssrRes.text();
      clubSeoCheck = {
        status: ssrRes.status(),
        hasOgLocaleRu: ssrHtml.includes('content="ru_RU"'),
        ok: ssrRes.status() === 200 && ssrHtml.includes('content="ru_RU"'),
      };

      await page.goto(clubUrl, { waitUntil: "load" });
      await waitForShellReady(page);
      await dismissConsentIfShown(page);
      await page.waitForSelector(".team-hero", { timeout: 35000 }).catch(() => {});
      await page.waitForSelector("#club-profile-panel", { timeout: 35000 }).catch(() => {});
      await page.evaluate(() => document.fonts.ready);
      await page.waitForTimeout(800);
      await page.evaluate(() => window.scrollTo(0, 0));
      await page.screenshot({ path: path.join(out, "e10-ru-club-detail.png") });
      clubCheck = await page.evaluate(() => {
        const main = document.querySelector("main")?.innerText || "";
        const expectedRu = [
          "Обзор",
          "Статистика",
          "Продвинутая статистика",
          "Стиль игры",
          "Матчи и тренды",
          "Состав",
          "Сравнение",
          "Похожие клубы",
          "Индекс Vega",
          "Баланс",
          "Голы",
          "Форма",
          "Профиль эффективности",
          "Последние матчи",
          "Ближайшие матчи",
          "Отчёт",
        ];
        const forbiddenFr = [
          "Vue d’ensemble",
          "Statistiques",
          "Stats avancées",
          "Style de jeu",
          "Matchs et tendances",
          "Effectif",
          "Comparaison",
          "Clubs similaires",
          "Force Club",
          "Indice Vega",
          "Derniers matchs",
          "Prochains matchs",
          "Entraîneur",
          "Le club en bref",
          "Profil tactique",
          "Profil de performance",
          "Résultats et attendus",
          "Europe · niveau comparable",
          "Top 7 Europe + UEFA",
        ];
        const frMonthMatch = main.match(/\b(?:janv\.|févr\.|avr\.|juil\.|août|nov\.|déc\.)/i);
        return {
          found: true,
          url: location.href,
          lang: document.documentElement.lang,
          matched: expectedRu.filter((m) => main.includes(m)),
          leakedFr: [...forbiddenFr.filter((m) => main.includes(m)), ...(frMonthMatch ? [frMonthMatch[0]] : [])],
          overflow: document.documentElement.scrollWidth > window.innerWidth,
        };
      });
    }

    // 2. Pick a real national team from /nations
    await page.goto(`${base}/nations`, { waitUntil: "load" });
    await waitForShellReady(page);
    await dismissConsentIfShown(page);
    await page.waitForSelector('a[href*="/nations"][href*="id="]', { timeout: 25000 }).catch(() => {});
    const nationIndexCheck = await page.evaluate(() => {
      const links = [...document.querySelectorAll('a[href*="/nations"][href*="id="]')];
      const names = links.slice(0, 10).map((a) => a.innerText?.trim() || "");
      return {
        href: links[0]?.getAttribute("href") || null,
        sampleNames: names,
        hasCyrillicNames: names.some((n) => /[А-Яа-яЁё]{4,}/.test(n)),
      };
    });

    let nationCheck = { found: false };
    let nationSeoCheck = { ok: false };
    if (nationIndexCheck.href) {
      const nationUrl = new URL(nationIndexCheck.href, base).toString();
      const ssrRes = await page.request.get(nationUrl, { headers: { Cookie: "vega.lang=ru" } });
      const ssrHtml = await ssrRes.text();
      nationSeoCheck = {
        status: ssrRes.status(),
        hasOgLocaleRu: ssrHtml.includes('content="ru_RU"'),
        ok: ssrRes.status() === 200 && ssrHtml.includes('content="ru_RU"'),
      };

      await page.goto(nationUrl, { waitUntil: "load" });
      await waitForShellReady(page);
      await dismissConsentIfShown(page);
      await page.waitForSelector(".team-hero", { timeout: 25000 }).catch(() => {});
      await page.waitForSelector("#nation-panel", { timeout: 25000 }).catch(() => {});
      await page.evaluate(() => document.fonts.ready);
      await page.waitForTimeout(800);
      await page.evaluate(() => window.scrollTo(0, 0));
      await page.screenshot({ path: path.join(out, "e10-ru-nation-detail.png") });
      nationCheck = await page.evaluate(() => {
        const main = document.querySelector("main")?.innerText || "";
        const expectedRu = [
          "Национальная сборная",
          "Рейтинг Vega",
          "Vega Elo",
          "Баланс",
          "Голы",
          "Форма",
          "Обзор",
          "Матчи",
          "Игроки",
          "Динамика Elo",
          "Крупные турниры",
          "Последние результаты",
          "Ближайшие матчи",
        ];
        const forbiddenFr = [
          "Sélection nationale",
          "Classement Vega",
          "Vue d’ensemble",
          "Grands tournois",
          "Derniers résultats",
          "Prochains matchs",
          "Évolution de l’Elo",
          "Toutes les nations",
          "Phase de groupes",
          "Demi-finale",
          "Quart de finale",
        ];
        const frMonthMatch = main.match(/\b(?:janv\.|févr\.|avr\.|juil\.|août|nov\.|déc\.)/i);
        return {
          found: true,
          url: location.href,
          lang: document.documentElement.lang,
          matched: expectedRu.filter((m) => main.includes(m)),
          leakedFr: [...forbiddenFr.filter((m) => main.includes(m)), ...(frMonthMatch ? [frMonthMatch[0]] : [])],
          overflow: document.documentElement.scrollWidth > window.innerWidth,
        };
      });
    }
    await context.close();

    const ok =
      clubCheck.found &&
      clubCheck.lang === "ru" &&
      clubCheck.matched.length >= 6 &&
      clubCheck.leakedFr.length === 0 &&
      !clubCheck.overflow &&
      clubSeoCheck.ok &&
      nationIndexCheck.hasCyrillicNames &&
      nationCheck.found &&
      nationCheck.lang === "ru" &&
      nationCheck.matched.length >= 5 &&
      nationCheck.leakedFr.length === 0 &&
      !nationCheck.overflow &&
      nationSeoCheck.ok;

    check(
      "E10-club-and-nation-details-ru",
      {
        clubDetailRuZeroFrench: true,
        clubSeoOgLocaleRu: true,
        nationIndexCyrillicNames: true,
        nationDetailRuZeroFrench: true,
        nationSeoOgLocaleRu: true,
        zeroOverflow: true,
      },
      { clubCheck, clubSeoCheck, nationIndexCheck, nationCheck, nationSeoCheck },
      ok,
    );
  }

  // E11: Player Detail (Overview + secondary tabs) in Russian + SSR entity SEO (Lot B3b-3)
  {
    const context = await browser.newContext({ viewport: desktop });
    await context.addCookies([{ name: "vega.lang", value: "ru", url: base }]);
    const page = await context.newPage();
    await attachErrorTracking(page, "E11-player-detail-ru");

    // 1. Pick a real top-flight player from /power-ranking (fallback /joueurs)
    await page.goto(`${base}/power-ranking`, { waitUntil: "load" });
    await waitForShellReady(page);
    await dismissConsentIfShown(page);
    await page.waitForSelector('a[href*="/joueurs"][href*="id=p_"]', { timeout: 25000 }).catch(() => {});
    let playerHref = await page.evaluate(() => {
      const links = [...document.querySelectorAll('a[href*="/joueurs"][href*="id=p_"]')];
      const sixChar = links.find((a) => /id=p_[A-Za-z0-9]{6}(?:&|$)/.test(a.getAttribute("href") || ""));
      return (sixChar || links[0])?.getAttribute("href") || null;
    });
    if (!playerHref) {
      await page.goto(`${base}/joueurs`, { waitUntil: "load" });
      await waitForShellReady(page);
      await dismissConsentIfShown(page);
      await page.waitForSelector('a[href*="/joueurs"][href*="id=p_"]', { timeout: 25000 }).catch(() => {});
      playerHref = await page.evaluate(() => {
        const links = [...document.querySelectorAll('a[href*="/joueurs"][href*="id=p_"]')];
        const sixChar = links.find((a) => /id=p_[A-Za-z0-9]{6}(?:&|$)/.test(a.getAttribute("href") || ""));
        return (sixChar || links[0])?.getAttribute("href") || null;
      });
    }

    const forbiddenFr = [
      "Vue d’ensemble",
      "Vue d'ensemble",
      "Statistiques",
      "Stats avancées",
      "Valeur marchande",
      "Indice Vega",
      "Profil par rôle",
      "Postes occupés",
      "Disponibilité",
      "Profil statistique",
      "Forme récente",
      "Points forts et faibles",
      "Lecture du scout",
      "Profil de jeu",
      "Temps de jeu",
      "Pied fort",
      "Fin de contrat",
      "Carrière et marché",
      "Profils similaires",
      "Europe · niveau comparable",
      "Top 7 Europe + UEFA",
    ];

    let playerSeoCheck = { ok: false };
    let overviewCheck = { found: false };
    let tabCheck = { found: false };
    let gamesCheck = { found: false };

    if (playerHref) {
      const playerUrl = new URL(playerHref, base).toString();
      const ssrRes = await page.request.get(playerUrl, { headers: { Cookie: "vega.lang=ru" } });
      const ssrHtml = await ssrRes.text();
      playerSeoCheck = {
        status: ssrRes.status(),
        hasOgLocaleRu: ssrHtml.includes('content="ru_RU"'),
        ok: ssrRes.status() === 200 && ssrHtml.includes('content="ru_RU"'),
      };

      await page.goto(playerUrl, { waitUntil: "load" });
      await waitForShellReady(page);
      await dismissConsentIfShown(page);
      await page.waitForSelector("#player-profile-panel", { timeout: 35000 }).catch(() => {});
      await page
        .waitForFunction(
          () => {
            const text = document.querySelector("main")?.innerText || "";
            return text.includes("Обзор") && text.includes("Карьера и рынок") && !text.includes("Загрузка данных сезона");
          },
          null,
          { timeout: 35000 },
        )
        .catch(() => {});
      await page.evaluate(() => document.fonts.ready);
      await page.waitForTimeout(1000);
      await page.evaluate(() => window.scrollTo(0, 0));
      await page.screenshot({ path: path.join(out, "e11-ru-player-detail.png") });

      overviewCheck = await page.evaluate((badFr) => {
        const main = document.querySelector("main")?.innerText || "";
        const expectedRu = [
          "Обзор",
          "Продвинутая статистика",
          "Физика",
          "Сравнение",
          "Похожие профили",
          "Карьера и рынок",
          "Прогноз",
          "Матчи",
          "Текущая форма",
          "Резюме скаута",
          "Отчёт",
        ];
        const frMonthMatch = main.match(/\b(?:janv\.|févr\.|avr\.|juil\.|août|nov\.|déc\.)/i);
        return {
          found: true,
          url: location.href,
          lang: document.documentElement.lang,
          matched: expectedRu.filter((m) => main.includes(m)),
          leakedFr: [...badFr.filter((m) => main.includes(m)), ...(frMonthMatch ? [frMonthMatch[0]] : [])],
          overflow: document.documentElement.scrollWidth > window.innerWidth,
        };
      }, forbiddenFr);

      // 2. Click secondary tab ("Статистика") and wait for full stats table + shot/action cards
      const statsTab = page.locator('button[role="tab"]').filter({ hasText: /^Статистика$/ }).first();
      if (await statsTab.count()) {
        await statsTab.click();
        await page
          .waitForFunction(
            () => {
              const panel = document.querySelector("#player-profile-panel");
              const text = panel?.innerText || "";
              const hasRows = (panel?.querySelectorAll("table tbody tr")?.length || 0) >= 3;
              return text.includes("Подробная статистика") && hasRows;
            },
            null,
            { timeout: 25000 },
          )
          .catch(() => {});
        await page.waitForTimeout(600);
        await page.evaluate(() => window.scrollTo(0, 0));
        await page.screenshot({ path: path.join(out, "e11-ru-player-detail-tab.png") });
        tabCheck = await page.evaluate((badFr) => {
          const main = document.querySelector("main")?.innerText || "";
          const expectedRu = ["Подробная статистика", "Показатель", "Карта ударов", "Перцентиль по позиции", "Выборка"];
          const frMonthMatch = main.match(/\b(?:janv\.|févr\.|avr\.|juil\.|août|nov\.|déc\.)/i);
          return {
            found: true,
            tab: "stats",
            lang: document.documentElement.lang,
            matched: expectedRu.filter((m) => main.includes(m)),
            leakedFr: [...badFr.filter((m) => main.includes(m)), ...(frMonthMatch ? [frMonthMatch[0]] : [])],
            overflow: document.documentElement.scrollWidth > window.innerWidth,
          };
        }, forbiddenFr);
      }

      // 3. Also spot-check "Матчи" tab (uses loaded season rows, no optional 404 endpoints)
      const gamesTab = page.locator('button[role="tab"]').filter({ hasText: /^Матчи$/ }).first();
      if (await gamesTab.count()) {
        await gamesTab.click();
        await page
          .waitForFunction(
            () => {
              const panel = document.querySelector("#player-profile-panel")?.innerText || "";
              return panel.includes("По турнирам") || panel.includes("Оценки") || panel.includes("Матч");
            },
            null,
            { timeout: 15000 },
          )
          .catch(() => {});
        await page.waitForTimeout(400);
        gamesCheck = await page.evaluate((badFr) => {
          const main = document.querySelector("main")?.innerText || "";
          const frMonthMatch = main.match(/\b(?:janv\.|févr\.|avr\.|juil\.|août|nov\.|déc\.)/i);
          return {
            found: true,
            tab: "games",
            lang: document.documentElement.lang,
            hasCyrillic: /[А-Яа-яЁё]{4,}/.test(main),
            leakedFr: [...badFr.filter((m) => main.includes(m)), ...(frMonthMatch ? [frMonthMatch[0]] : [])],
            overflow: document.documentElement.scrollWidth > window.innerWidth,
          };
        }, forbiddenFr);
      }
    }
    await context.close();

    const ok =
      playerSeoCheck.ok &&
      overviewCheck.found &&
      overviewCheck.lang === "ru" &&
      overviewCheck.matched.length >= 6 &&
      overviewCheck.leakedFr.length === 0 &&
      !overviewCheck.overflow &&
      tabCheck.found &&
      tabCheck.lang === "ru" &&
      tabCheck.matched.length >= 2 &&
      tabCheck.leakedFr.length === 0 &&
      !tabCheck.overflow &&
      gamesCheck.found &&
      gamesCheck.lang === "ru" &&
      gamesCheck.hasCyrillic &&
      gamesCheck.leakedFr.length === 0 &&
      !gamesCheck.overflow;

    check(
      "E11-player-detail-ru",
      {
        playerSeoOgLocaleRu: true,
        overviewRuZeroFrench: true,
        statsTabRuZeroFrench: true,
        gamesTabRuZeroFrench: true,
        zeroOverflow: true,
      },
      { playerSeoCheck, overviewCheck, tabCheck, gamesCheck },
      ok,
    );
  }

  // E12: Interactive hovers, header submenus, click-opened modals/cards, /connexion, and /rapport in Russian
  {
    const context = await browser.newContext({ viewport: desktop });
    await context.addCookies([{ name: "vega.lang", value: "ru", url: base }]);
    const page = await context.newPage();
    await attachErrorTracking(page, "E12-interactive-hovers-submenus-modals-ru");

    const badFrInteractive = [
      "Toutes les compétitions",
      "Tous les joueurs",
      "Ligue des champions",
      "Ma sélection",
      "Recherches enregistrées",
      "Afficher le mot de passe",
      "Pas encore de compte",
      "Déjà un compte",
      "Créer un compte",
      "Se connecter",
      "Renvoyer le code",
      "en six images",
      "La saison en chiffres",
      "Profil par phase de jeu",
      "Valeur marchande",
      "Ses meilleurs matchs",
      "buts et passes décisives",
      "Voir tout le classement",
      "Plans officiels",
      "Capacité maximale",
      "1re mi-temps",
      "2e mi-temps",
      "Fermer l’alerte",
    ];
    const checkNoFr = (text) => {
      const frMonth = text.match(/\b(?:janv\.|févr\.|avr\.|juil\.|août|nov\.|déc\.)/i);
      return [...badFrInteractive.filter((m) => text.includes(m)), ...(frMonth ? [frMonth[0]] : [])];
    };

    // 1. Header submenus (Турниры, Команды, Игроки)
    await page.goto(`${base}/`, { waitUntil: "load" });
    await waitForShellReady(page);
    await dismissConsentIfShown(page);
    const submenuResults = {};
    for (const [key, label, expectedItems] of [
      ["competitions", "Турниры", ["Разделы", "Лиги", "Все турниры", "Архив", "Лига чемпионов"]],
      ["teams", "Команды", ["Клубы", "Сборные"]],
      ["players", "Игроки", ["Все игроки", "Рейтинг силы", "Гонка за Золотой мяч"]],
    ]) {
      const btn = page.locator(".topbar .main-nav .nav-menu > button").filter({ hasText: label }).first();
      await btn.hover();
      await page.waitForSelector(".topbar .nav-panel.is-open .nav-menu-panel", { timeout: 5000 });
      await page
        .waitForFunction(
          (firstExpected) => (document.querySelector(".topbar .nav-panel.is-open .nav-menu-panel")?.innerText || "").includes(firstExpected),
          expectedItems[0],
          { timeout: 5000 },
        )
        .catch(() => {});
      await page.waitForTimeout(220);
      if (key === "competitions") {
        await page.screenshot({ path: path.join(out, "e12-ru-header-submenu.png") });
      }
      const panelText = await page.locator(".topbar .nav-panel.is-open .nav-menu-panel").innerText();
      const lowerPanel = panelText.toLowerCase();
      submenuResults[key] = {
        matched: expectedItems.filter((item) => lowerPanel.includes(item.toLowerCase())),
        leakedFr: checkNoFr(panelText),
        ok: expectedItems.every((item) => lowerPanel.includes(item.toLowerCase())) && checkNoFr(panelText).length === 0,
      };
    }
    await page.mouse.move(10, 10);
    await page.waitForTimeout(250);

    // Grab a real finished match link from / while we are here
    const matchHref = await page.evaluate(() => {
      const links = [...document.querySelectorAll('a[href*="/matchs"][href*="id="]')];
      const motw = links.find((a) => /Полный разбор матча|Full match analysis/i.test(a.innerText || ""));
      const finished = links.find((a) => /\d+\s*[–-]\s*\d+/.test(a.innerText || "") && !/tab=upcoming/.test(a.getAttribute("href") || ""));
      return (motw || finished || links[0])?.getAttribute("href") || null;
    });

    // 2. Players directory interactive modals & panels (/joueurs)
    await page.goto(`${base}/joueurs`, { waitUntil: "load" });
    await waitForShellReady(page);
    await dismissConsentIfShown(page);
    await page.waitForSelector(".table-player, main .empty", { timeout: 25000 }).catch(() => {});
    const savedBtn = page.locator("main button").filter({ hasText: "Сохранённые виды" }).first();
    let savedModalCheck = { ok: false };
    if (await savedBtn.count()) {
      await savedBtn.click();
      await page.waitForSelector("dialog.modal[open]", { timeout: 5000 });
      savedModalCheck = await page.evaluate((badFr) => {
        const dlg = document.querySelector("dialog.modal[open]");
        const text = dlg?.innerText || "";
        const closeAria = dlg?.querySelector("button.modal-close")?.getAttribute("aria-label") || "";
        const leakedFr = badFr.filter((m) => text.includes(m));
        return {
          titleOk: text.includes("Сохранённые выборки"),
          closeAria,
          leakedFr,
          ok: text.includes("Сохранённые выборки") && closeAria === "Закрыть" && leakedFr.length === 0,
        };
      }, badFrInteractive);
      await page.locator("dialog.modal[open] button.modal-close").click();
      await page.waitForTimeout(150);
    }

    // Open Favorites list tab (ResearchLists) & confirm default list name is localized ("Моя подборка", not "Ma sélection")
    const readFavLists = () =>
      page.evaluate(() => {
        const labels = [...document.querySelectorAll(".favorites-list-pill, .favorites-kicker, main select option")].map(
          (el) => el.textContent?.trim() || "",
        );
        const hasRuDefault = labels.some((t) => t.includes("Моя подборка"));
        const hasFrDefault = labels.some((t) => t.includes("Ma sélection"));
        return { labels, hasRuDefault, hasFrDefault, ok: hasRuDefault && !hasFrDefault };
      });
    let listsCheck = { ok: false };
    const favTabBtn = page.locator("main button").filter({ hasText: /^Избранное$/ }).first();
    if (await favTabBtn.count()) {
      await favTabBtn.click();
      await page.waitForSelector(".favorites-list-pill, main select option", { timeout: 5000 }).catch(() => {});
      await page.waitForTimeout(250);
      listsCheck = await readFavLists();
    } else {
      // If no favorites tab is visible until an item is bookmarked, bookmark one player and check
      const bookmarkBtn = page.locator("button.research-bookmark").first();
      if (await bookmarkBtn.count()) {
        await bookmarkBtn.click();
        await page.waitForTimeout(300);
        const favTab2 = page.locator("main button").filter({ hasText: /^Избранное/ }).first();
        if (await favTab2.count()) {
          await favTab2.click();
          await page.waitForSelector(".favorites-list-pill, main select option", { timeout: 5000 }).catch(() => {});
          await page.waitForTimeout(300);
          listsCheck = await readFavLists();
        }
      }
    }

    // 3. Match detail hover bubbles (MatchKpis + MatchLineups) & click-opened PlayerDialog modal
    let matchKpiHoverCheck = { ok: false };
    let lineupHoverCheck = { ok: false };
    let playerDialogCheck = { ok: false };
    if (matchHref) {
      await page.goto(new URL(matchHref, base).toString(), { waitUntil: "load" });
      await waitForShellReady(page);
      await dismissConsentIfShown(page);
      await page.waitForSelector(".match-kpis [role='button']", { timeout: 25000 }).catch(() => {});
      const firstKpi = page.locator(".match-kpis [role='button']").first();
      if (await firstKpi.count()) {
        await firstKpi.hover();
        await page.waitForSelector('[role="tooltip"]', { timeout: 5000 }).catch(() => {});
        const tipText = await page.locator('[role="tooltip"]').first().innerText().catch(() => "");
        const leakedFr = checkNoFr(tipText);
        matchKpiHoverCheck = {
          text: tipText.slice(0, 200),
          hasCyrillic: /[А-Яа-яЁё]{3,}/.test(tipText),
          leakedFr,
          ok: /[А-Яа-яЁё]{3,}/.test(tipText) && leakedFr.length === 0,
        };
        await page.mouse.move(10, 10);
      }

      // Switch to Составы (MatchLineups), hover a starter marker, then click it to open PlayerDialog modal
      const lineupsTab = page.locator('button[role="tab"], main .segmented-control button').filter({ hasText: /^Составы$/ }).first();
      if (await lineupsTab.count()) {
        await lineupsTab.click();
        await page.waitForSelector('button[data-marker="lineup"]', { timeout: 20000 }).catch(() => {});
        const starter = page.locator('button[data-marker="lineup"]').first();
        if (await starter.count()) {
          await starter.hover();
          await page.waitForSelector('[role="tooltip"]', { timeout: 5000 }).catch(() => {});
          await page.waitForTimeout(250);
          await page.screenshot({ path: path.join(out, "e12-ru-match-hover-bubble.png") });
          const bubbleText = await page.locator('[role="tooltip"]').first().innerText().catch(() => "");
          const leakedFr = checkNoFr(bubbleText);
          lineupHoverCheck = {
            text: bubbleText.slice(0, 200),
            hasCyrillic: /[А-Яа-яЁё]{2,}/.test(bubbleText),
            hasLatinMin: /\b\d+\s*min\b/.test(bubbleText),
            leakedFr,
            ok: /[А-Яа-яЁё]{2,}/.test(bubbleText) && !/\b\d+\s*min\b/.test(bubbleText) && leakedFr.length === 0,
          };

          // Click starter to open PlayerDialog modal
          await starter.click();
          await page.waitForSelector("dialog.modal[open]", { timeout: 10000 }).catch(() => {});
          await page.waitForTimeout(400);
          const dlgText = await page.locator("dialog.modal[open]").innerText().catch(() => "");
          const dlgLeaks = checkNoFr(dlgText);
          playerDialogCheck = {
            snippet: dlgText.slice(0, 220),
            hasCyrillic: /[А-Яа-яЁё]{4,}/.test(dlgText),
            leakedFr: dlgLeaks,
            ok: /[А-Яа-яЁё]{4,}/.test(dlgText) && dlgLeaks.length === 0,
          };
          const closeBtn = page.locator("dialog.modal[open] button.modal-close").first();
          if (await closeBtn.count()) await closeBtn.click();
        }
      }
    }

    // 4. Club detail click-opened RankingDialog modal
    await page.goto(`${base}/competitions`, { waitUntil: "load" });
    await waitForShellReady(page);
    await dismissConsentIfShown(page);
    await page.waitForSelector('a[href*="/clubs"][href*="id=t_"]', { timeout: 25000 }).catch(() => {});
    const clubHref = await page.evaluate(() => {
      const links = [...document.querySelectorAll('a[href*="/clubs"][href*="id=t_"]')];
      const sixChar = links.find((a) => /id=t_[A-Za-z0-9]{6}(?:&|$)/.test(a.getAttribute("href") || ""));
      return (sixChar || links[0])?.getAttribute("href") || null;
    });
    let rankingModalCheck = { ok: false };
    if (clubHref) {
      await page.goto(new URL(clubHref, base).toString(), { waitUntil: "load" });
      await waitForShellReady(page);
      await dismissConsentIfShown(page);
      await page.waitForSelector("#club-profile-panel", { timeout: 30000 }).catch(() => {});
      await page.waitForTimeout(500);
      // Click any RankingTrigger button (has ↗ inside or title in Russian)
      const rankTrigger = page.locator("#club-profile-panel button").filter({ hasText: "↗" }).first();
      if (await rankTrigger.count()) {
        await rankTrigger.click();
        await page.waitForSelector("dialog.modal[open]", { timeout: 10000 }).catch(() => {});
        await page.waitForTimeout(400);
        await page.screenshot({ path: path.join(out, "e12-ru-ranking-modal.png") });
        const dlgText = await page.locator("dialog.modal[open]").innerText().catch(() => "");
        const dlgLeaks = checkNoFr(dlgText);
        rankingModalCheck = {
          snippet: dlgText.slice(0, 220),
          hasCyrillic: /[А-Яа-яЁё]{4,}/.test(dlgText),
          leakedFr: dlgLeaks,
          ok: /[А-Яа-яЁё]{4,}/.test(dlgText) && dlgLeaks.length === 0,
        };
        const closeBtn = page.locator("dialog.modal[open] button.modal-close").first();
        if (await closeBtn.count()) await closeBtn.click();
      }
    }

    // 5. /connexion Sign-In, Sign-Up, and Forgot Password flows in Russian
    const authHandler = (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: "null" });
    await page.route("**/api/auth/**", authHandler);
    const signInRes = await page.goto(`${base}/connexion`, { waitUntil: "load" });
    let signInCheck = { ok: false };
    if (signInRes && signInRes.status() === 404) {
      signInCheck = { skipped: "accounts-disabled", ok: true };
    } else {
      await page.waitForSelector(".signin-form", { timeout: 15000 });
      await page.evaluate(() => document.fonts.ready);
      await page.waitForTimeout(200);
      await page.screenshot({ path: path.join(out, "e12-ru-signin.png") });
      const signInState = await page.evaluate((badFr) => {
        const main = document.querySelector("main")?.innerText || "";
        const eyeAria = document.querySelector(".signin-eye")?.getAttribute("aria-label") || "";
        const leakedFr = badFr.filter((m) => main.includes(m) || eyeAria.includes(m));
        return {
          hasSignIn: main.includes("Вход") && main.includes("Нет аккаунта?") && main.includes("Создать аккаунт"),
          eyeAria,
          leakedFr,
        };
      }, badFrInteractive);
      await page.locator(".signin-switch button").click();
      await page.waitForTimeout(150);
      const signUpText = await page.locator("main").innerText();
      await page.locator(".signin-switch button").click();
      await page.waitForTimeout(150);
      await page.locator(".signin-forgot").click();
      await page.waitForTimeout(150);
      const forgotText = await page.locator("main").innerText();
      signInCheck = {
        ...signInState,
        signUpOk: signUpText.includes("Уже есть аккаунт?") && signUpText.includes("Войти") && checkNoFr(signUpText).length === 0,
        forgotOk: forgotText.includes("Забыли пароль") && forgotText.includes("Назад") && checkNoFr(forgotText).length === 0,
        ok:
          signInState.hasSignIn &&
          signInState.eyeAria === "Показать пароль" &&
          signInState.leakedFr.length === 0 &&
          signUpText.includes("Уже есть аккаунт?") &&
          forgotText.includes("Назад") &&
          checkNoFr(signUpText).length === 0 &&
          checkNoFr(forgotText).length === 0,
      };
    }
    await page.unroute("**/api/auth/**", authHandler);

    // 6. /rapport/?id=<playerId> Thread text & 6 slide captions in Russian
    await page.goto(`${base}/power-ranking`, { waitUntil: "load" });
    await waitForShellReady(page);
    await page.waitForSelector('a[href*="/joueurs"][href*="id=p_"]', { timeout: 25000 }).catch(() => {});
    const playerId = await page.evaluate(() => {
      const links = [...document.querySelectorAll('a[href*="/joueurs"][href*="id=p_"]')];
      for (const a of links) {
        const m = /id=(p_[A-Za-z0-9]{6})(?:&|$)/.exec(a.getAttribute("href") || "");
        if (m) return m[1];
      }
      return null;
    });
    let reportCheck = { ok: false };
    if (playerId) {
      await page.goto(`${base}/rapport/?id=${encodeURIComponent(playerId)}`, { waitUntil: "load" });
      await waitForShellReady(page);
      await dismissConsentIfShown(page);
      await page.waitForSelector("textarea.report-text", { timeout: 25000 }).catch(() => {});
      await page.evaluate(() => document.fonts.ready);
      await page.waitForTimeout(500);
      await page.evaluate(() => window.scrollTo(0, 0));
      await page.screenshot({ path: path.join(out, "e12-ru-report.png") });
      reportCheck = await page.evaluate((badFr) => {
        const threadText = document.querySelector("textarea.report-text")?.value || "";
        const captions = [...document.querySelectorAll(".report-image figcaption span")].map((el) => el.textContent?.trim() || "");
        const combined = `${threadText}\n${captions.join("\n")}`;
        const leakedFr = badFr.filter((m) => combined.includes(m));
        const expectedCaptions = ["Игрок", "Сезон в цифрах", "Профиль по фазам игры", "Матч за матчем", "Рыночная стоимость", "Лучшие матчи"];
        const matchedCaptions = expectedCaptions.filter((c) => captions.some((cap) => cap.includes(c)));
        return {
          threadText,
          captions,
          hasRuThread: threadText.includes("в шести карточках"),
          matchedCaptionsCount: matchedCaptions.length,
          leakedFr,
          ok: threadText.includes("в шести карточках") && matchedCaptions.length === 6 && leakedFr.length === 0,
        };
      }, badFrInteractive);
    }
    await context.close();

    const ok =
      submenuResults.competitions?.ok &&
      submenuResults.teams?.ok &&
      submenuResults.players?.ok &&
      savedModalCheck.ok &&
      listsCheck.ok &&
      matchKpiHoverCheck.ok &&
      lineupHoverCheck.ok &&
      playerDialogCheck.ok &&
      rankingModalCheck.ok &&
      signInCheck.ok &&
      reportCheck.ok;

    check(
      "E12-interactive-hovers-submenus-modals-ru",
      {
        all3HeaderSubmenusRu: true,
        savedViewsAndDefaultListRu: true,
        matchKpiAndLineupHoversRu: true,
        playerDialogAndRankingModalsRu: true,
        signInAndReportThreadRu: true,
      },
      {
        submenuResults,
        savedModalCheck,
        listsCheck,
        matchKpiHoverCheck,
        lineupHoverCheck,
        playerDialogCheck,
        rankingModalCheck,
        signInCheck,
        reportCheck,
      },
      ok,
    );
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
