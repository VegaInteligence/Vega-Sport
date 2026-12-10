// E2E — 8-language i18n: the language rule, the footer LanguagePicker, the Cyrillic font, desktop & mobile (#111 / VI-62).
//
// The language rule (src/i18n/config.js, proxy.js, src/i18n/I18nProvider.jsx): account > cookie vega.lang > the
// browser's Accept-Language (only where the request is « hosted »: header x-vercel-id, or a country header
// x-vercel-ip-country, which this suite sends to stand for it) > IP country > French. A choice in the language menu
// (applyLanguage) writes the cookie AND its stored copy (localStorage statarena.language): a cookie with no stored
// copy was written by the proxy, nobody chose it. On a hosted request whose cookie differs from the browser's
// language the proxy writes vega.lang.ask; the page reads it and decides (languageCorrection): a stored choice that
// is not the page's language comes back; with nothing stored, where storage works, the asked language is adopted;
// the cookie is then rewritten and the page asked again ONCE. « Documents » below = the main frame's document
// responses of one visit, each read for its <html lang> as it arrives (Chromium drops the body of a document the
// page navigated away from).
//
// Checks (Chromium, desktop 1365 × 900 unless said; « the shell » = nav « Overview » item, footer « Privacy » and
// « Terms » links and its nav's aria-label « Information », the footer picker's native name, all in the language):
//  E1  First visit, country AR, browser ja-JP (outside the 8), no cookie -> Spanish <html lang> and shell,
//      vega.lang=es, no horizontal overflow.
//  E2  A chosen French (cookie fr + stored fr), country RU, browser ru-RU -> 1 document, served fr; French shell;
//      cookie fr; stored fr; no page error.
//  E2b A stored choice fr whose cookie is gone, country RU, browser ru-RU -> 2 documents, served ru (the proxy's
//      cookie) then fr (the choice back, once); French shell; cookie fr; stored fr; no page error.
//  L1-L8 The browser's language before the country (failure modes B1-B7 in tests/i18n-core.test.mjs, A1-A6 in
//      tests/i18n-language-ask.test.mjs). Each: the documents and the language each was served in, the final
//      <html lang> and shell, cookie, stored copy, no page error; « next » = the visitor's next load of the home page
//      (a navigation, not a reload): exactly 1 document, served in that language, no page error.
//      L1 browser fr-FR, country NL -> 1 document fr; cookie fr; nothing stored.
//      L2 browser en-US, country FR -> 1 document en; cookie en; nothing stored.
//      L3 browser ja-JP, country NL -> 1 document nl (the country answers a browser outside the 8); cookie nl.
//      L4 a cookie the old rule wrote (nl, nothing stored), browser fr-FR, country NL -> 2 documents, nl then fr;
//         cookie fr; nothing stored (an adoption is not a choice); next: fr.
//      L5 a choice (cookie nl + stored nl), browser fr-FR, country NL -> 1 document nl; stays Dutch; next: nl.
//      L6 the cookie nl alone with no country header (a local run) -> 1 document nl; nothing stored; next: nl.
//      L7 storage refuses (an init script makes Storage.prototype.setItem throw): cookie nl alone, browser fr-FR,
//         country NL -> 1 document nl; stays Dutch; cookie nl; nothing stored; next: nl.
//      L8 a stored choice de with no cookie, browser fr-FR, country FR -> 2 documents, fr then de; cookie de;
//         stored de; next: de.
//  E3  First visit, country JP (unmapped), browser ja-JP -> English <html lang> and shell, vega.lang=en.
//  E4  Footer picker: its 8 options; switching to en, es, de, it, nl, pt, ru updates <html lang>, nav, footer and
//      cookie with no overflow; Russian kept across a reload, with the self-hosted Cyrillic fonts.
//  E5  Mobile 393 × 852: 44 px touch targets for the footer trigger and options, the tabbar in pt and ru, the open
//      popover inside the viewport, no overflow.
//  E6  Home body: desktop English (country US), then Russian through the picker, and mobile Russian (a choice):
//      translated cards, no French, no overflow.
//  E7  The 8 directories and rankings in Russian (a choice): titles, markers, no French, no overflow.
//  E8  Shared chrome, glossary tooltip (/i18n/glossary/ru.json), countries, search placeholder and legal pages in
//      Russian, then a live switch to English on a legal page.
//  E9  Match and competition pages in Russian, og:locale ru_RU.   E10 Club and nation pages.   E11 Player page.
//  E12 Header submenus, modals, hovers, /connexion and /rapport in Russian.
//  X1a No uncaught page error in the whole run.
//  X1b No unexpected console error in the whole run. Off Vercel the API's CloudFront images refuse the 127.0.0.1
//      origin and Chromium logs each refusal: this part fails on a local run; the evidence lists the errors.
// A « chosen » language is seeded as a choice leaves it: the cookie and the stored copy (the copy written only when
// nothing is stored yet, so a switch made during the test is not overwritten on the next page). A block that throws
// records « <block>-run » FAIL and the next block still runs.
//
// Run against a production build (next build, then next start, NEXT_PUBLIC_API_ORIGIN = the public API):
//   PLAYWRIGHT_CORE=<path-to-playwright-core> node tests/e2e/i18n.e2e.mjs <base url> <evidence dir>
// It writes <evidence dir>/evidence.json (setup, inputs, rerun command, expected and actual per check, page and
// console errors) and screenshots, also when a block crashes; exit code 1 when a check fails.
import { createRequire } from "node:module";
import { mkdir, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";

const [base = "http://127.0.0.1:3199", out = path.join(os.tmpdir(), "i18n-e2e")] = process.argv.slice(2);
await mkdir(out, { recursive: true });
const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_CORE || "playwright");
const startedAt = new Date().toISOString();

const EXPECT = {
  fr: { native: "Français", home: "Vue d’ensemble", info: "Informations", privacy: "Confidentialité", terms: "Conditions", homeShort: "Accueil" },
  en: { native: "English", home: "Overview", info: "Information", privacy: "Privacy", terms: "Terms", homeShort: "Home" },
  es: { native: "Español", home: "Resumen", info: "Información", privacy: "Privacidad", terms: "Condiciones", homeShort: "Inicio" },
  de: { native: "Deutsch", home: "Übersicht", info: "Informationen", privacy: "Datenschutz", terms: "Bedingungen", homeShort: "Start" },
  it: { native: "Italiano", home: "Panoramica", info: "Informazioni", privacy: "Privacy", terms: "Condizioni", homeShort: "Home" },
  nl: { native: "Nederlands", home: "Overzicht", info: "Informatie", privacy: "Privacy", terms: "Voorwaarden", homeShort: "Home" },
  pt: { native: "Português (Brasil)", home: "Visão geral", info: "Informações", privacy: "Privacidade", terms: "Termos", homeShort: "Início" },
  ru: { native: "Русский", home: "Обзор", info: "Информация", privacy: "Конфиденциальность", terms: "Условия", homeShort: "Главная" },
};
const ALL_LANGS = Object.keys(EXPECT);

const results = [];
const pageErrors = [];
const consoleErrors = [];
const inputs = {};
const check = (id, expected, actual, ok) => {
  results.push({ id, expected, actual, ok: Boolean(ok) });
  console.log(ok ? "PASS" : "FAIL", id, "—", String(typeof actual === "string" ? actual : JSON.stringify(actual ?? null)).slice(0, 600));
};

const desktop = { width: 1365, height: 900 };
const mobile = { width: 393, height: 852 };
let browser = null;
let engine = null;
const openContexts = [];

async function newContext(options) {
  const context = await browser.newContext(options);
  openContexts.push(context);
  return context;
}

// One block of checks: when it throws, « <id>-run » FAIL is recorded, its contexts are closed and the next runs.
async function block(id, body) {
  try {
    await body();
  } catch (error) {
    check(`${id}-run`, "the block runs to its end", String(error?.stack || error).slice(0, 900), false);
  } finally {
    for (const context of openContexts.splice(0)) await context.close().catch(() => {});
  }
}

// The stored copy a choice leaves (applyLanguage), written only when nothing is stored yet: an init script runs on
// every navigation, and a switch made during the test must survive the next page.
async function seedStored(context, lang) {
  await context.addInitScript((value) => {
    try {
      if (window.localStorage.getItem("statarena.language") === null) window.localStorage.setItem("statarena.language", value);
    } catch {}
  }, lang);
}

// A language the visitor chose: the cookie and its stored copy, as applyLanguage writes them.
async function seedChoice(context, lang) {
  await context.addCookies([{ name: "vega.lang", value: lang, url: base }]);
  await seedStored(context, lang);
}

async function attachErrorTracking(page, label) {
  page.__pageErrors = [];
  page.on("pageerror", (err) => {
    pageErrors.push({ label, message: err.message });
    page.__pageErrors.push(String(err.message).slice(0, 400));
  });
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

// Until the first element of `selector` has been the same element for `quiet` ms: pages draw some parts again
// after they are shown (the home page its footer once its settings bar arrives, 0.2 s after the shell is ready;
// /power-ranking its table header twice in the first 1.3 s; both on main as well).
async function elementSettled(page, selector, { quiet = 800, timeout = 10000 } = {}) {
  await page
    .waitForFunction(
      ({ selector, quiet }) => {
        const element = document.querySelector(selector);
        if (!element) return false;
        const now = performance.now();
        const seen = (window.__e2eSettled ||= {});
        if (!seen[selector] || seen[selector].element !== element) seen[selector] = { element, since: now };
        return now - seen[selector].since >= quiet;
      },
      { selector, quiet },
      { timeout, polling: 100 },
    )
    .catch(() => {});
}
const footerSettled = (page, options) => elementSettled(page, ".site-footer", options);

// An action on an element the page may draw again under it: done again on a fresh element, once settled.
async function onRedrawn(action, settled) {
  for (let attempt = 1; ; attempt += 1) {
    try {
      return await action();
    } catch (error) {
      if (attempt >= 3 || !/not attached|detached/i.test(String(error))) throw error;
      await settled();
    }
  }
}
const onFooter = (page, action) => onRedrawn(action, () => footerSettled(page));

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
  await footerSettled(page);
}

async function readShellState(page) {
  return page.evaluate(() => {
    const lang = document.documentElement.lang;
    const footer = document.querySelector(".site-footer")?.innerText || "";
    const footerAria = document.querySelector(".site-footer nav")?.getAttribute("aria-label") || "";
    const nav = document.querySelector(".main-nav")?.innerText || "";
    const tabbar = document.querySelector(".tabbar")?.innerText || "";
    const trigger = document.querySelector('[data-language-picker="footer"]')?.innerText?.trim() || "";
    const overflow = document.documentElement.scrollWidth > window.innerWidth;
    return { lang, footer, footerAria, nav, tabbar, trigger, overflow, scrollWidth: document.documentElement.scrollWidth, innerWidth: window.innerWidth };
  });
}

// The footer in a language: its « Privacy » and « Terms » links, and its nav's aria-label « Information » (the
// footer redesign of 7 December 2026, a78a31413c, keeps that word as a label only).
const footerIn = (state, lang) =>
  state.footer.includes(EXPECT[lang].privacy) && state.footer.includes(EXPECT[lang].terms) && state.footerAria === EXPECT[lang].info;

// The shell in a language: nav, footer and the footer picker's native name.
const shellIn = (state, lang) => {
  const shell = {
    hasHome: state.nav.includes(EXPECT[lang].home),
    hasFooter: footerIn(state, lang),
    footerAria: state.footerAria,
    trigger: state.trigger,
  };
  return { ...shell, ok: shell.hasHome && shell.hasFooter && state.trigger.includes(EXPECT[lang].native) };
};
const shellExpected = (lang) => ({
  home: EXPECT[lang].home,
  footer: [EXPECT[lang].privacy, EXPECT[lang].terms],
  footerAria: EXPECT[lang].info,
  trigger: EXPECT[lang].native,
});

async function cookieValue(context, name = "vega.lang") {
  const cookies = await context.cookies(base);
  return cookies.find((c) => c.name === name)?.value ?? null;
}

const storedValue = (page) =>
  page.evaluate(() => {
    try {
      return window.localStorage.getItem("statarena.language");
    } catch {
      return "unreadable";
    }
  });

const navigationType = (page) =>
  page.evaluate(() => performance.getEntriesByType("navigation")[0]?.type || null).catch(() => null);

// The main frame's documents, each with the language it was served in, read as the response arrives.
function trackDocuments(page) {
  const docs = [];
  page.on("response", (response) => {
    const request = response.request();
    if (!request.isNavigationRequest() || request.frame() !== page.mainFrame()) return;
    const entry = { url: response.url().replace(base, "") || "/", status: response.status(), lang: null, setCookie: [] };
    entry.ready = (async () => {
      const html = await response.text().catch(() => null);
      entry.lang = html === null ? "unreadable" : (html.match(/<html[^>]*\blang="([a-z]{2})"/) || [])[1] || null;
      entry.setCookie = (await response.headerValues("set-cookie").catch(() => [])).map((line) => line.split(";")[0]);
    })();
    docs.push(entry);
  });
  return docs;
}

async function documentsOf(docs) {
  await Promise.all(docs.map((d) => d.ready));
  return docs.map(({ ready, ...entry }) => entry);
}

// Until no new document arrives for `quiet` ms after the last one's shell is ready (a page asked again once
// reloads as soon as it hydrates).
async function settle(page, docs, { quiet = 2500, max = 45000 } = {}) {
  const started = Date.now();
  for (;;) {
    const seen = docs.length;
    await page.waitForLoadState("load").catch(() => {});
    await waitForShellReady(page).catch(() => {});
    await page.waitForTimeout(quiet);
    if (docs.length === seen || Date.now() - started > max) return;
  }
}

const sameList = (a, b) => a.length === b.length && a.every((value, i) => value === b[i]);

// One visit of the home page, judged on its documents, its final language, cookie, stored copy and page errors;
// `expected.next`: the visitor's next load (a navigation): exactly 1 document, served in that language.
async function visit(id, { locale, country = null, cookie = null, stored = null, refuseStorage = false, expected }) {
  inputs[id] = { route: "/", viewport: desktop, locale, country, cookie, stored, refuseStorage, next: expected.next ? "/" : null };
  const context = await newContext({
    viewport: desktop,
    locale,
    ...(country ? { extraHTTPHeaders: { "x-vercel-ip-country": country } } : {}),
  });
  if (cookie) await context.addCookies([{ name: "vega.lang", value: cookie, url: base }]);
  if (stored) await seedStored(context, stored);
  if (refuseStorage) {
    await context.addInitScript(() => {
      Storage.prototype.setItem = function setItem() {
        throw new DOMException("The quota has been exceeded.", "QuotaExceededError");
      };
    });
  }
  const page = await context.newPage();
  await attachErrorTracking(page, id);
  const docs = trackDocuments(page);
  await page.goto(`${base}/`, { waitUntil: "load" });
  await settle(page, docs);
  await page
    .waitForFunction((lang) => document.documentElement.lang === lang, expected.lang, { timeout: 10000 })
    .catch(() => {});
  await page
    .waitForFunction((home) => document.querySelector(".main-nav")?.innerText.includes(home), EXPECT[expected.lang].home, {
      timeout: 10000,
    })
    .catch(() => {});
  await dismissConsentIfShown(page);
  const state = await readShellState(page);
  const actual = {
    documents: await documentsOf(docs),
    navigation: await navigationType(page),
    lang: state.lang,
    cookie: await cookieValue(context),
    stored: await storedValue(page),
    shell: shellIn(state, expected.lang),
    pageErrors: [...page.__pageErrors],
  };
  await page.screenshot({ path: path.join(out, `${id.toLowerCase()}.png`) });
  if (expected.next) {
    const from = docs.length;
    const errorsFrom = page.__pageErrors.length;
    await page.goto(`${base}/`, { waitUntil: "load" });
    await settle(page, docs);
    const nextState = await readShellState(page);
    actual.next = {
      documents: (await documentsOf(docs)).slice(from),
      navigation: await navigationType(page),
      lang: nextState.lang,
      cookie: await cookieValue(context),
      pageErrors: page.__pageErrors.slice(errorsFrom),
    };
  }
  const served = (list) => list.map((d) => d.lang);
  const ok =
    sameList(served(actual.documents), expected.documents) &&
    actual.lang === expected.lang &&
    actual.cookie === expected.cookie &&
    actual.stored === expected.stored &&
    actual.shell.ok &&
    page.__pageErrors.length === 0 &&
    (!expected.next || (sameList(served(actual.next.documents), [expected.next]) && actual.next.lang === expected.next));
  check(id, { ...expected, shell: shellExpected(expected.lang), pageErrors: [] }, actual, ok);
  await context.close();
}

try {
  browser = await chromium.launch();
  engine = browser.version();

  // E1: First visit from Argentina (no cookie) -> Spanish + vega.lang=es cookie
  await block("E1", async () => {
    inputs.E1 = { route: "/", viewport: desktop, locale: "ja-JP", country: "AR" };
    const context = await newContext({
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
    const shell = shellIn(state, "es");
    check(
      "E1-AR-es",
      { lang: "es", cookie: "es", ...shellExpected("es"), overflow: false },
      { lang: state.lang, cookie: ck, ...shell, overflow: state.overflow },
      state.lang === "es" && ck === "es" && shell.ok && !state.overflow,
    );
    await onFooter(page, () => page.locator(".site-footer").scrollIntoViewIfNeeded());
    await page.screenshot({ path: path.join(out, "e1-ar-es-desktop.png") });
    await context.close();
  });

  // E2: a chosen French (cookie and stored copy) while travelling in Russia (IP RU, browser ru-RU) -> stays French,
  // without being asked again (the proxy says the browser asks for ru; a stored choice wins).
  await block("E2", () =>
    visit("E2-FR-choice-beats-RU-browser-and-IP", {
      locale: "ru-RU",
      country: "RU",
      cookie: "fr",
      stored: "fr",
      expected: { documents: ["fr"], lang: "fr", cookie: "fr", stored: "fr" },
    }),
  );

  // E2b: the cookie expired, the stored choice fr remains, IP RU, browser ru-RU -> the proxy serves ru and writes
  // its cookie; the page brings the choice back once and rewrites the cookie (languageCorrection).
  await block("E2b", () =>
    visit("E2b-stored-choice-restores-lost-cookie", {
      locale: "ru-RU",
      country: "RU",
      stored: "fr",
      expected: { documents: ["ru", "fr"], lang: "fr", cookie: "fr", stored: "fr" },
    }),
  );

  // L1-L8: the browser's language before the address's country.
  await block("L1", () =>
    visit("L1-browser-fr-at-NL-address", {
      locale: "fr-FR",
      country: "NL",
      expected: { documents: ["fr"], lang: "fr", cookie: "fr", stored: null },
    }),
  );
  await block("L2", () =>
    visit("L2-browser-en-at-FR-address", {
      locale: "en-US",
      country: "FR",
      expected: { documents: ["en"], lang: "en", cookie: "en", stored: null },
    }),
  );
  await block("L3", () =>
    visit("L3-browser-ja-at-NL-address", {
      locale: "ja-JP",
      country: "NL",
      expected: { documents: ["nl"], lang: "nl", cookie: "nl", stored: null },
    }),
  );
  await block("L4", () =>
    visit("L4-old-cookie-nl-browser-fr", {
      locale: "fr-FR",
      country: "NL",
      cookie: "nl",
      // An adoption is not a choice: nothing is stored, so the browser is followed again if its language changes.
      expected: { documents: ["nl", "fr"], lang: "fr", cookie: "fr", stored: null, next: "fr" },
    }),
  );
  await block("L5", () =>
    visit("L5-chosen-nl-browser-fr", {
      locale: "fr-FR",
      country: "NL",
      cookie: "nl",
      stored: "nl",
      expected: { documents: ["nl"], lang: "nl", cookie: "nl", stored: "nl", next: "nl" },
    }),
  );
  await block("L6", () =>
    visit("L6-cookie-nl-browser-fr-no-country", {
      locale: "fr-FR",
      country: null,
      cookie: "nl",
      expected: { documents: ["nl"], lang: "nl", cookie: "nl", stored: null, next: "nl" },
    }),
  );
  await block("L7", () =>
    visit("L7-storage-refused-cookie-nl-browser-fr", {
      locale: "fr-FR",
      country: "NL",
      cookie: "nl",
      refuseStorage: true,
      expected: { documents: ["nl"], lang: "nl", cookie: "nl", stored: null, next: "nl" },
    }),
  );
  await block("L8", () =>
    visit("L8-stored-de-no-cookie-browser-fr-at-FR", {
      locale: "fr-FR",
      country: "FR",
      stored: "de",
      expected: { documents: ["fr", "de"], lang: "de", cookie: "de", stored: "de", next: "de" },
    }),
  );

  // E3: First visit from unmapped country JP (no cookie) -> English fallback + vega.lang=en cookie
  await block("E3", async () => {
    inputs.E3 = { route: "/", viewport: desktop, locale: "ja-JP", country: "JP" };
    const context = await newContext({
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
    const shell = shellIn(state, "en");
    check(
      "E3-JP-en-fallback",
      { lang: "en", cookie: "en", ...shellExpected("en") },
      { lang: state.lang, cookie: ck, ...shell },
      state.lang === "en" && ck === "en" && shell.ok,
    );
    await onFooter(page, () => page.locator(".site-footer").scrollIntoViewIfNeeded());
    await page.screenshot({ path: path.join(out, "e3-jp-en-desktop.png") });
    await context.close();
  });

  // E4: Footer LanguagePicker cycles through all 8 languages + persists across reload + Cyrillic font
  await block("E4", async () => {
    inputs.E4 = { route: "/", viewport: desktop, locale: "default", country: null, cookie: null, stored: null };
    const context = await newContext({ viewport: desktop });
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
    await onFooter(page, () => trigger.scrollIntoViewIfNeeded());

    // Open menu and verify all 8 native language options are rendered
    await onFooter(page, () => trigger.click());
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
      await onFooter(page, () => trigger.click());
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
        { lang: code, cookie: code, home: EXPECT[code].home, footer: [EXPECT[code].privacy, EXPECT[code].terms], footerAria: EXPECT[code].info },
        { lang: state.lang, cookie: ck, hasHome: state.nav.includes(EXPECT[code].home), hasFooter: footerIn(state, code), footer: state.footer, footerAria: state.footerAria, overflow: state.overflow },
        state.lang === code && ck === code && state.nav.includes(EXPECT[code].home) && footerIn(state, code) && !state.overflow,
      );
    }

    // Screenshot Russian with footer popover open
    await onFooter(page, () => trigger.click());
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
      { lang: "ru", hasHome: true, footer: [EXPECT.ru.privacy, EXPECT.ru.terms], footerAria: EXPECT.ru.info, hasInter: true, cyrillicStatus: 200, garamondStatus: 200 },
      { lang: reloaded.lang, hasHome: reloaded.nav.includes(EXPECT.ru.home), hasFooter: footerIn(reloaded, "ru"), footerAria: reloaded.footerAria, hasInter: fontCheck.hasInter, cyrillicStatus: cyrillicFetch.status(), garamondStatus: garamondCyrillicFetch.status(), fontResponses },
      reloaded.lang === "ru" && reloaded.nav.includes(EXPECT.ru.home) && footerIn(reloaded, "ru") && fontCheck.hasInter && cyrillicFetch.status() === 200 && garamondCyrillicFetch.status() === 200,
    );
    await context.close();
  });

  // E5: Mobile 393x852 touch targets, zero overflow, pt-BR & ru switching
  await block("E5", async () => {
    inputs.E5 = { route: "/", viewport: mobile, locale: "default", country: null, cookie: null, stored: null };
    const context = await newContext({ viewport: mobile });
    const page = await context.newPage();
    await attachErrorTracking(page, "E5-mobile");
    await page.goto(`${base}/`, { waitUntil: "load" });
    await waitForShellReady(page);
    await dismissConsentIfShown(page);

    const trigger = page.locator('[data-language-picker="footer"]');
    await onFooter(page, () => trigger.scrollIntoViewIfNeeded());
    const triggerBox = await trigger.boundingBox();
    await onFooter(page, () => trigger.click());
    const optionBox = await page.locator('[data-lang-option="pt"]').boundingBox();
    await page.locator('[data-lang-option="pt"]').click();
    await page.waitForFunction(() => document.documentElement.lang === "pt", null, { timeout: 10000 });
    const ptState = await readShellState(page);

    await onFooter(page, () => trigger.click());
    await page.locator('[data-lang-option="ru"]').click();
    await page.waitForFunction(() => document.documentElement.lang === "ru", null, { timeout: 10000 });
    const ruState = await readShellState(page);
    await onFooter(page, () => trigger.click());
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
  });

  // E6: Home page body localization (EN + RU desktop, RU mobile 393px) with zero French leakage
  await block("E6", async () => {
    inputs.E6 = {
      desktop: { route: "/", viewport: desktop, locale: "default", country: "US", then: "picker -> ru" },
      mobile: { route: "/", viewport: mobile, chosen: "ru (cookie + stored copy)" },
    };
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
    const context = await newContext({
      viewport: desktop,
      extraHTTPHeaders: { "x-vercel-ip-country": "US" },
    });
    const page = await context.newPage();
    await attachErrorTracking(page, "E6-home-body-desktop");
    await page.goto(`${base}/`, { waitUntil: "load" });
    await page.waitForSelector(".home-settings", { timeout: 20000 });
    await page.waitForSelector(".home-bento, .empty", { timeout: 20000 });
    await footerSettled(page);
    await dismissConsentIfShown(page);

    const enBody = await inspectHomeBody(page, EN_MARKERS);

    const trigger = page.locator('[data-language-picker="footer"]');
    await onFooter(page, () => trigger.scrollIntoViewIfNeeded());
    await onFooter(page, () => trigger.click());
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

    // Mobile 393px, Russian chosen (cookie + stored copy)
    const mobileCtx = await newContext({ viewport: mobile });
    await seedChoice(mobileCtx, "ru");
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
  });

  // E7: Directories & rankings localization (Lot B2 — all 8 routes in RU)
  await block("E7", async () => {
    inputs.E7 = { viewport: desktop, chosen: "ru (cookie + stored copy)" };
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

    const context = await newContext({ viewport: desktop });
    await seedChoice(context, "ru");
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
  });

  // E8: Lot B3a shared chrome, static JSON glossary tooltip, localized countries, GlobalSearch & server-only legal pages in Russian
  await block("E8", async () => {
    inputs.E8 = { viewport: desktop, chosen: "ru (cookie + stored copy)", then: "picker -> en on /confidentialite" };
    const context = await newContext({ viewport: desktop });
    await seedChoice(context, "ru");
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
    const hintSettled = () => elementSettled(page, "thead th .hint", { quiet: 1500 });
    await hintSettled();
    await onRedrawn(() => firstHint.scrollIntoViewIfNeeded(), hintSettled);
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
    await onFooter(page, () => legalTrigger.scrollIntoViewIfNeeded());
    await onFooter(page, () => legalTrigger.click());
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
  });

  // E9: Match detail + Competition detail sub-views in Russian + SSR entity SEO (Lot B3b-1)
  await block("E9", async () => {
    inputs.E9 = { viewport: desktop, chosen: "ru (cookie + stored copy)" };
    const context = await newContext({ viewport: desktop });
    await seedChoice(context, "ru");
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
  });

  // E10: Club Detail + Nation Detail in Russian + SSR entity SEO (Lot B3b-2)
  await block("E10", async () => {
    inputs.E10 = { viewport: desktop, chosen: "ru (cookie + stored copy)" };
    const context = await newContext({ viewport: desktop });
    await seedChoice(context, "ru");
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
  });

  // E11: Player Detail (Overview + secondary tabs) in Russian + SSR entity SEO (Lot B3b-3)
  await block("E11", async () => {
    inputs.E11 = { viewport: desktop, chosen: "ru (cookie + stored copy)" };
    const context = await newContext({ viewport: desktop });
    await seedChoice(context, "ru");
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
  });

  // E12: Interactive hovers, header submenus, click-opened modals/cards, /connexion, and /rapport in Russian
  await block("E12", async () => {
    inputs.E12 = { viewport: desktop, chosen: "ru (cookie + stored copy)" };
    const context = await newContext({ viewport: desktop });
    await seedChoice(context, "ru");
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
      // Power Ranking left the Players menu for its own (GH #448, 235ebcef61, on main since 6 December 2026).
      ["players", "Игроки", ["Все игроки", "Гонка за Золотой мяч"]],
      ["power-ranking", "Рейтинг силы", ["Клубы", "Игроки", "Сборные"]],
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

    // 6. /rapport/?id=<playerId> Thread text & 6 slide captions in Russian. A player of the power ranking: its
    // players' tab (the page opens on the clubs' since GH #448, and then holds no player link).
    await page.goto(`${base}/power-ranking?tab=players`, { waitUntil: "load" });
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
      submenuResults["power-ranking"]?.ok &&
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
        all4HeaderSubmenusRu: true,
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
  });
} catch (error) {
  check("RUN", "the run completes", String(error?.stack || error).slice(0, 900), false);
} finally {
  check("X1a-zero-page-errors", { pageErrors: 0 }, { pageErrors }, pageErrors.length === 0);
  check(
    "X1b-zero-console-errors",
    { consoleErrors: 0, note: "fails off Vercel: the API's CloudFront images refuse the 127.0.0.1 origin" },
    { count: consoleErrors.length, consoleErrors },
    consoleErrors.length === 0,
  );
  for (const context of openContexts.splice(0)) await context.close().catch(() => {});
  if (browser) await browser.close().catch(() => {});
  const failed = results.filter((r) => !r.ok);
  const summary = {
    test: "tests/e2e/i18n.e2e.mjs",
    startedAt,
    finishedAt: new Date().toISOString(),
    setup: {
      base,
      build: "next build, then next start (proxy.js resolves the language); NEXT_PUBLIC_API_ORIGIN = the public API",
      engine: engine ? `chromium ${engine}` : "chromium did not launch",
      viewports: { desktop, mobile },
      hostedStandIn: "x-vercel-ip-country header (the proxy takes a country header for a hosted request)",
      chosenLanguage: "cookie vega.lang + localStorage statarena.language (the copy written only when nothing is stored)",
    },
    inputs,
    rerun: `PLAYWRIGHT_CORE=${process.env.PLAYWRIGHT_CORE || "<playwright-core>"} node tests/e2e/i18n.e2e.mjs ${base} ${out}`,
    summary: `${results.length - failed.length}/${results.length} checks passed`,
    passed: results.length - failed.length,
    failed: failed.length,
    failedIds: failed.map((r) => r.id),
    results,
    pageErrors,
    consoleErrors,
  };
  await writeFile(path.join(out, "evidence.json"), JSON.stringify(summary, null, 2));
  console.log(`\nSummary: ${summary.passed} passed, ${summary.failed} failed — ${path.join(out, "evidence.json")}`);
  process.exitCode = failed.length ? 1 : 0;
}
